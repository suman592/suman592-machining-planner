"""End-to-end analysis: model (+ drawing) -> features, setups, tooling, face info, mesh."""
from __future__ import annotations

import os
import pathlib
import tempfile
import time

import numpy as np
from dataclasses import dataclass, field

from .assess import assess
from .drawing import Callouts, read_drawing
from .facetext import face_info
from .features import Feature, analyze_features
from .geometry import bounding_box, face_table, geometry_check, load_shape
from .materials import Material, from_subgroup
from .mesh import build_mesh, decode_mesh, merge_meshes  # noqa: F401  (re-exported for callers and tests)
from . import assembly
from . import catalog
from .dynamic import dynamic_options
from .setups import plan_setups
from .tooling import recommend

ALLOWED = {".step", ".stp", ".iges", ".igs"}
MAX_BYTES = 20 * 1024 * 1024


@dataclass
class Analysis:
    result: dict
    mesh: bytes
    features: list = field(default_factory=list)
    shape: object = field(default=None, repr=False)   # kept in memory only, for toolpath generation
    faces: list = field(default=None, repr=False)
    components: dict = field(default_factory=dict, repr=False)   # assembly: cid -> Analysis of that part
    parts: dict = field(default_factory=dict, repr=False)        # assembly: cid -> assembly.Component
    ctx: dict = field(default_factory=dict, repr=False)          # assembly: callouts/drawing for later parts


def choose_material(drawing_material: Material, subgroup: str | None, hardness) -> Material:
    """Explicit choice wins; otherwise the drawing's material; never a default."""
    if subgroup:
        base = drawing_material if drawing_material.subgroup == subgroup else None
        return from_subgroup(subgroup, hardness or (base.hardness_hrc if base else None),
                             base.designation if base else None, base.condition if base else None,
                             base.source_text if base else "selected by user")
    if drawing_material.status == "resolved" and hardness:
        drawing_material.hardness_hrc = tuple(hardness)
    return drawing_material


def local_depth_fn(faces, bbox):
    """f -> (local top, feature bottom, feature top) along f.approach, from the part height map in that direction:
    the reach a tool needs is the depth below the highest material around the feature, not below the part's bbox."""
    from types import SimpleNamespace

    from .camgeo import make_frame
    from .stocksim import _corners_local, part_heightfield, stock_grid

    shim = SimpleNamespace(faces=faces, result={"bbox": list(bbox)}, shape=None)
    cache = {}

    def fn(f):
        key = tuple(round(float(x), 4) for x in f.approach)
        if key not in cache:
            fr = make_frame(list(key), list(bbox))
            g0 = stock_grid(shim, fr)
            cache[key] = (fr, *part_heightfield(shim, fr, cell=max(g0.cell, 0.4)))
        fr, g, H = cache[key]
        L = _corners_local(fr, f.dims["bbox"])
        m = 2.0
        i0, i1 = max(0, int((L[:, 0].min() - m - g.x0) / g.cell)), min(g.nx, int((L[:, 0].max() + m - g.x0) / g.cell) + 1)
        j0, j1 = max(0, int((L[:, 1].min() - m - g.y0) / g.cell)), min(g.ny, int((L[:, 1].max() + m - g.y0) / g.cell) + 1)
        zlo, zhi = float(L[:, 2].min()), float(L[:, 2].max())
        sub = H[j0:j1, i0:i1]
        top = max(float(sub.max()) if sub.size else zhi, zhi)
        return top, zlo, zhi

    return fn


def tooling_block(features, setups_edm_material: Material, machine="standard", bbox=None, faces=None):
    local = local_depth_fn(faces, bbox) if faces is not None and bbox is not None else None
    plan_setups(features)        # pre-pass: decides face vs wall milling of every angled plane before tooling
    modes = {f.id: f.dims.get("mill_mode") for f in features}
    plan = recommend(features, setups_edm_material, machine, part_bbox=bbox, local=local)
    edm = {s.feature_id for s in plan.steps if s.action == "Wire EDM"}
    setups = plan_setups(features, frozenset(edm))
    if any(f.dims.get("mill_mode") != modes[f.id] for f in features):
        plan = recommend(features, setups_edm_material, machine, part_bbox=bbox, local=local)
    return plan, setups


def analyze(model_bytes: bytes, filename: str, drawing_bytes: bytes | None = None, material_subgroup: str | None = None,
            hardness=None, machine: str = "standard", progress=None) -> Analysis:
    say = progress or (lambda stage, pct: None)
    ext = pathlib.Path(filename).suffix.lower()
    if ext not in ALLOWED:
        raise ValueError(f"Unsupported file type '{ext}'. Use STEP, STP, IGES or IGS.")
    if len(model_bytes) > MAX_BYTES:
        raise ValueError("The model is larger than 20 MB.")
    t0 = time.time()
    say("Reading drawing", 5)
    drawing = read_drawing(drawing_bytes) if drawing_bytes else None
    callouts = drawing.callouts if drawing else Callouts()
    material = choose_material(drawing.material if drawing else Material(status="unresolved"), material_subgroup, hardness)
    say("Loading model", 10)
    fd, tmp = tempfile.mkstemp(suffix=ext)
    instances = None
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(model_bytes)
        shape = load_shape(tmp)
        if count_solids(shape) > 1:
            instances = assembly.consolidate(assembly.read_instances(tmp))
    finally:
        os.unlink(tmp)
    dctx = {"provided": bool(drawing_bytes), "material_text": drawing.material_text if drawing else "",
            "callouts": callouts}
    if instances and len(instances) > 1:
        return analyze_assembly(instances, filename, dctx, material, machine, say, t0)
    a = analyze_shape(shape, filename, dctx, material, machine, say)
    a.result["seconds"] = round(time.time() - t0, 2)
    say("Done", 100)
    return a


def annotate(plan: dict) -> dict:
    """Readable status, sizing requirement and special-tool spec on every tool (UI cards, Excel, MCP)."""
    from .excel import req_text, special_text, status_text
    for t in plan.get("tools", []):
        t["status_text"], t["requirement_text"], t["special_text"] = status_text(t), req_text(t), special_text(t)
    return plan


def setup_dicts(features, setups, faces, bbox) -> list[dict]:
    """Setups with every feature's position in that setup's own work coordinate system (the CAM frame: Z = tool
    axis, origin at the stock's lower-left corner on top), so an oblique hole reads as X/Y on its plane plus a
    depth along the tool axis."""
    from .camgeo import make_frame
    F = {f.id: f for f in features}
    out = []
    for s in setups:
        d = s.to_dict()
        frame = make_frame(s.approach, bbox)
        z = np.asarray(frame.R[2])
        d["frame"] = {"x": [round(float(v), 4) for v in frame.R[0]], "y": [round(float(v), 4) for v in frame.R[1]],
                      "z": [round(float(v), 4) for v in z], "origin": [round(float(v), 3) for v in frame.origin]}
        pos = []
        for fid in s.feature_ids:
            f = F.get(fid)
            if f is None or faces is None:
                continue
            fr = [faces[i] for i in f.face_ids]
            pts = []
            if f.kind == "hole":
                for c in fr:
                    if c.kind != "cylinder" or c.axis is None or abs(abs(float(np.dot(c.axis, z))) - 1) > 5e-4:
                        continue
                    o, ax = np.asarray(c.origin, float), np.asarray(c.axis, float)
                    loc = [frame.local(o + ax * t) for t in (c.axial or (0.0, 0.0))]
                    x, y, zt = float(loc[0][0]), float(loc[0][1]), float(max(q[2] for q in loc))
                    hit = next((p for p in pts if abs(p["x"] - x) < 1e-3 and abs(p["y"] - y) < 1e-3), None)
                    if hit:
                        hit["z"] = max(hit["z"], zt)
                    else:
                        pts.append({"x": x, "y": y, "z": zt})
                first = f.dims.get("counterbore_depth") or f.dims.get("length") or 0.0
                for p in pts:
                    p["depth"] = round(first, 3)
                    p["hole_depth"] = f.dims.get("length")
            else:
                for c in fr:
                    q = frame.local(c.centre)
                    pts.append({"x": float(q[0]), "y": float(q[1]), "z": float(q[2])})
            for p in pts:
                for k in ("x", "y", "z"):
                    p[k] = round(p[k], 3)
            plane = {"normal": d["approach"], "angle_deg": d["tilt_deg"]}
            if f.dims.get("normal") is not None:
                plane["face_normal"] = f.dims["normal"]
                plane["mill_mode"] = f.dims.get("mill_mode")
            pos.append({"feature_id": fid, "points": pts, "plane": plane})
        d["positions"] = pos
        out.append(d)
    return out


def count_solids(shape) -> int:
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    n, ex = 0, TopExp_Explorer(shape, TopAbs_SOLID)
    while ex.More():
        n += 1
        ex.Next()
    return n


def analyze_shape(shape, filename: str, dctx: dict, material: Material, machine: str = "standard",
                  progress=None, lo: int = 25, hi: int = 95) -> Analysis:
    """Features, setups, tooling, face info and mesh of one solid part (already loaded)."""
    say = progress or (lambda stage, pct: None)
    pct = (lambda f: int(lo + (hi - lo) * f))
    t0 = time.time()
    callouts = dctx["callouts"]
    say("Reading surfaces", pct(0))
    faces = face_table(shape)
    bb = bounding_box(shape)
    say("Recognising features", pct(.3))
    features = analyze_features(shape, callouts, faces)
    say("Planning setups and tools", pct(.65))
    plan, setups = tooling_block(features, material, machine, bb, faces)
    say("Building 3D view", pct(.85))
    owner = {}
    for f in features:
        for i in f.face_ids:
            owner[i] = f
    infos = [face_info(f, owner.get(f.id), callouts, bb) for f in faces]
    mesh = build_mesh(shape, faces)
    result = {
        "file": filename,
        "bbox": [round(v, 4) for v in bb],
        "size": [round(bb[3] - bb[0], 2), round(bb[4] - bb[1], 2), round(bb[5] - bb[2], 2)],
        "material": material.to_dict(),
        "drawing": {"provided": dctx["provided"], "material_text": dctx["material_text"],
                    "callouts": callouts.to_dict()},
        "features": [f.to_dict() for f in features],
        "setups": setup_dicts(features, setups, faces, bb),
        "plan": annotate(catalog.enrich(plan.to_dict(), material)),
        "dynamic": dynamic_options(features, material, plan),
        "faces": infos,
        "machine": machine,
        "geometry_check": geometry_check(shape, faces, skip={i for f in features if f.kind == "marking"
                                                             for i in f.face_ids}),
    }
    result["assessment"] = assess(result)
    result["seconds"] = round(time.time() - t0, 2)
    return Analysis(result=result, mesh=mesh, features=features, shape=shape, faces=faces)


MAX_EAGER_COMPONENTS = 12


def analyze_assembly(instances, filename, dctx, material, machine, say, t0) -> Analysis:
    """Split into components, plan each machined part separately, and keep the whole for the exploded view."""
    say(f"Assembly: {len(instances)} parts – grouping identical parts", 15)
    comps = assembly.group(instances)
    say("Working out the exploded view", 20)
    offsets = assembly.explode(instances)
    analyses, rows = {}, []
    machined = [c for c in comps if not c.purchased]
    for c in comps:
        status = "purchased" if c.purchased else "pending"
        if not c.purchased and len(analyses) < MAX_EAGER_COMPONENTS:
            k = len(analyses)
            lo = 25 + int(65 * k / max(1, min(len(machined), MAX_EAGER_COMPONENTS)))
            hi = 25 + int(65 * (k + 1) / max(1, min(len(machined), MAX_EAGER_COMPONENTS)))
            name = c.name
            analyses[c.cid] = analyze_shape(c.shape, f"{filename} › {c.name}", dctx, material, machine,
                                            lambda st, p, n=name: say(f"{n}: {st}", p), lo, hi)
            _tag_component(analyses[c.cid], c)
            status = "planned"
        d = c.to_dict()
        d["status"] = status
        rows.append(d)
    say("Building assembly view", 92)
    by_iid = {i.iid: i for i in instances}
    order = [iid for c in comps for iid in c.iids]
    bufs, infos = [], []
    for iid in order:
        i = by_iid[iid]
        fs = face_table(i.shape)
        bufs.append(build_mesh(i.shape, fs))
        c = next(x for x in comps if x.cid == i.cid)
        infos += [{"k": None, "c": i.cid, "i": iid, "big": c.name,
                   "lines": [f"{c.qty} off · {'purchased part' if c.purchased else 'machined part'}",
                             "Click to open this part"], "call": None, "dl": None} for _ in fs]
    mesh, ranges = merge_meshes(bufs)
    inst_rows = []
    for iid, rg in zip(order, ranges):
        i = by_iid[iid]
        inst_rows.append({"iid": iid, "cid": i.cid, "name": i.name, **rg, "offset": offsets[iid],
                          "centroid": [round(v, 4) for v in i.centroid], "bbox": [round(v, 4) for v in i.bbox]})
    lo3 = [min(i.bbox[k] for i in instances) for k in range(3)]
    hi3 = [max(i.bbox[3 + k] for i in instances) for k in range(3)]
    asm = {"components": rows, "instances": inst_rows}
    asm["combined"] = assembly.combine(asm, analyses)
    result = {
        "file": filename, "kind": "assembly",
        "bbox": [round(v, 4) for v in lo3 + hi3], "size": [round(hi3[k] - lo3[k], 2) for k in range(3)],
        "material": material.to_dict(),
        "drawing": {"provided": dctx["provided"], "material_text": dctx["material_text"],
                    "callouts": dctx["callouts"].to_dict()},
        "features": [], "setups": [], "dynamic": [], "faces": infos, "machine": machine,
        "plan": {"steps": [], "tools": [], "warnings": [
            f"Assembly of {len(instances)} parts ({len(comps)} different). Pick a part to see its operations and "
            "tooling; the Assembly tab shows the combined sequence."]},
        "assembly": asm,
        "seconds": round(time.time() - t0, 2),
    }
    say("Done", 100)
    return Analysis(result=result, mesh=mesh, components=analyses, parts={c.cid: c for c in comps},
                    ctx={"dctx": dctx, "machine": machine, "file": filename})


def _tag_component(a: Analysis, c) -> None:
    a.result["component"] = {"cid": c.cid, "name": c.name, "qty": c.qty}


def analyze_component(parent: Analysis, cid: str, material: Material | None = None) -> Analysis:
    """Plan a part of an assembly that was not planned up front (a purchased part, or beyond the first 12)."""
    c = parent.parts.get(cid)
    if c is None:
        raise ValueError(f"No component {cid} in this assembly.")
    if cid not in parent.components:
        mat = material or from_dict_material(parent.result["material"])
        a = analyze_shape(c.shape, f"{parent.ctx['file']} › {c.name}", parent.ctx["dctx"], mat,
                          parent.ctx["machine"])
        _tag_component(a, c)
        parent.components[cid] = a
        for row in parent.result["assembly"]["components"]:
            if row["cid"] == cid:
                row["status"] = "planned"
    return parent.components[cid]


def from_dict_material(d: dict) -> Material:
    if d.get("status") == "resolved" and d.get("subgroup"):
        return from_subgroup(d["subgroup"], tuple(d["hardness_hrc"]) if d.get("hardness_hrc") else None,
                             d.get("designation"), d.get("condition"), d.get("source_text") or "")
    return Material(status="unresolved")


def retool(analysis: Analysis, material: Material, machine: str = "standard") -> Analysis:
    """Re-run tooling with another material without re-reading the geometry (every part, for an assembly)."""
    if analysis.parts:
        for a in analysis.components.values():
            retool(a, material, machine)
        analysis.result["material"] = material.to_dict()
        analysis.ctx["machine"] = machine
        return analysis
    plan, setups = tooling_block(analysis.features, material, machine, analysis.result.get("bbox"), analysis.faces)
    analysis.result["material"] = material.to_dict()
    analysis.result["plan"] = annotate(catalog.enrich(plan.to_dict(), material))
    analysis.result["dynamic"] = dynamic_options(analysis.features, material, plan)
    analysis.result["setups"] = setup_dicts(analysis.features, setups, analysis.faces, analysis.result["bbox"])
    analysis.result["assessment"] = assess(analysis.result)
    return analysis


def features_from_dicts(ds) -> list[Feature]:
    out = []
    for d in ds:
        d = dict(d)
        d["approach"] = tuple(d["approach"])
        d["axis"] = tuple(d["axis"]) if d.get("axis") else None
        out.append(Feature(**d))
    return out
