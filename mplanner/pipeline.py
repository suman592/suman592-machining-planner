"""End-to-end analysis: model (+ drawing) -> features, setups, tooling, face info, mesh."""
from __future__ import annotations

import os
import pathlib
import tempfile
import time
from dataclasses import dataclass, field

from .drawing import Callouts, read_drawing
from .facetext import face_info
from .features import Feature, analyze_features
from .geometry import bounding_box, face_table, load_shape
from .materials import Material, from_subgroup
from .mesh import build_mesh, decode_mesh  # noqa: F401  (re-exported for callers and tests)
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
    plan = recommend(features, setups_edm_material, machine, part_bbox=bbox, local=local)
    edm = {s.feature_id for s in plan.steps if s.action == "Wire EDM"}
    setups = plan_setups(features, frozenset(edm))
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
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(model_bytes)
        shape = load_shape(tmp)
    finally:
        os.unlink(tmp)
    say("Reading surfaces", 25)
    faces = face_table(shape)
    bb = bounding_box(shape)
    say("Recognising features", 45)
    features = analyze_features(shape, callouts, faces)
    say("Planning setups and tools", 70)
    plan, setups = tooling_block(features, material, machine, bb, faces)
    say("Building 3D view", 85)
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
        "drawing": {"provided": bool(drawing_bytes), "material_text": drawing.material_text if drawing else "",
                    "callouts": callouts.to_dict()},
        "features": [f.to_dict() for f in features],
        "setups": [s.to_dict() for s in setups],
        "plan": catalog.enrich(plan.to_dict(), material),
        "dynamic": dynamic_options(features, material, plan),
        "faces": infos,
        "machine": machine,
        "seconds": round(time.time() - t0, 2),
    }
    say("Done", 100)
    return Analysis(result=result, mesh=mesh, features=features, shape=shape, faces=faces)


def retool(analysis: Analysis, material: Material, machine: str = "standard") -> Analysis:
    """Re-run tooling with another material without re-reading the geometry."""
    plan, setups = tooling_block(analysis.features, material, machine, analysis.result.get("bbox"), analysis.faces)
    analysis.result["material"] = material.to_dict()
    analysis.result["plan"] = catalog.enrich(plan.to_dict(), material)
    analysis.result["dynamic"] = dynamic_options(analysis.features, material, plan)
    analysis.result["setups"] = [s.to_dict() for s in setups]
    return analysis


def features_from_dicts(ds) -> list[Feature]:
    out = []
    for d in ds:
        d = dict(d)
        d["approach"] = tuple(d["approach"])
        d["axis"] = tuple(d["axis"]) if d.get("axis") else None
        out.append(Feature(**d))
    return out
