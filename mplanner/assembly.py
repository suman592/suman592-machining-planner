"""Assemblies: split a multi-part model into components, group identical parts, explode them cleanly,
and combine the per-component plans into one sequence.

Names come from the STEP product structure (XCAF) when the file has one; a plain multi-solid file gets
"Body 1..n". Standard parts (ISO/DIN screws, dowel pins, bearings...) are flagged as purchased, not machined.
"""
from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass, field

import numpy as np
from OCP.Bnd import Bnd_Box
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS
from OCP.OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as TopTools_IndexedMapOfShape

MAX_INSTANCES = 200
STANDARD_PART = re.compile(
    r"\b(ISO|DIN|EN|ANSI|ASME|JIS|IS)[\s_-]?\d{2,5}\b|screw|bolt|\bnut\b|washer|bearing|circlip|retaining ring|"
    r"o-?ring|spring|rivet|grub|set ?screw|helicoil|thread insert|bush(ing)? (din|iso)|shcs|socket head",
    re.I)

GENERIC_NAME = re.compile(r"^(open cascade step translator.*|part|solid|body|shape|component|assembly|unnamed.*|"
                          r"nauo\d*|product\d*|\d+)$", re.I)


@dataclass
class Instance:
    iid: str
    name: str
    shape: object = field(repr=False)
    key: str = ""                 # product reference (same key = same part)
    cid: str = ""
    volume: float = 0.0
    area: float = 0.0
    centroid: tuple = (0.0, 0.0, 0.0)
    bbox: tuple = (0.0,) * 6
    nfaces: int = 0


@dataclass
class Component:
    cid: str
    name: str
    shape: object = field(repr=False)
    qty: int = 1
    iids: list = field(default_factory=list)
    volume: float = 0.0
    size: tuple = (0.0, 0.0, 0.0)
    purchased: bool = False
    reason: str = ""

    def to_dict(self):
        return {"cid": self.cid, "name": self.name, "qty": self.qty, "instances": self.iids,
                "volume_cm3": round(self.volume / 1000, 3), "size": [round(v, 2) for v in self.size],
                "purchased": self.purchased, "reason": self.reason}


# ------------------------------------------------------------------ reading
def _props(shape):
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g)
    a = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, a)
    c = g.CentreOfMass()
    b = Bnd_Box()
    BRepBndLib.Add_s(shape, b, True)
    lo, hi = b.CornerMin(), b.CornerMax()
    fm = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, fm)
    return (abs(g.Mass()), a.Mass(), (c.X(), c.Y(), c.Z()), (lo.X(), lo.Y(), lo.Z(), hi.X(), hi.Y(), hi.Z()),
            fm.Extent())


def _solids(shape):
    out, ex = [], TopExp_Explorer(shape, TopAbs_SOLID)
    while ex.More():
        out.append(TopoDS.Solid(ex.Current()))
        ex.Next()
    return out


def _xcaf_leaves(path):
    """[(name, key, located shape)] from the STEP product structure, or None if it cannot be read that way."""
    try:
        from OCP.OCP.collections import Sequence_TDF_Label
        from OCP.STEPCAFControl import STEPCAFControl_Reader
        from OCP.TCollection import TCollection_AsciiString, TCollection_ExtendedString
        from OCP.TDataStd import TDataStd_Name
        from OCP.TDF import TDF_Label, TDF_Tool
        from OCP.TDocStd import TDocStd_Document
        from OCP.XCAFApp import XCAFApp_Application
        from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ShapeTool
    except ImportError:
        return None
    doc = TDocStd_Document(TCollection_ExtendedString("XmlXCAF"))
    XCAFApp_Application.GetApplication_s().InitDocument(doc)
    r = STEPCAFControl_Reader()
    r.SetNameMode(True)
    try:
        if str(r.ReadFile(str(path))).split(".")[-1] != "IFSelect_RetDone" or not r.Transfer(doc):
            return None
    except Exception:
        return None
    st = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())

    def name_of(lab):
        a = TDataStd_Name()
        if lab.FindAttribute(TDataStd_Name.GetID_s(), a):
            s = a.Get().ToExtString().strip()
            return None if not s or GENERIC_NAME.match(s) else s
        return None

    def entry(lab):
        s = TCollection_AsciiString()
        TDF_Tool.Entry_s(lab, s)
        return s.ToCString()

    out = []

    def walk(lab, loc, inst_name):
        if XCAFDoc_ShapeTool.IsAssembly_s(lab):
            comps = Sequence_TDF_Label()
            XCAFDoc_ShapeTool.GetComponents_s(lab, comps, False)
            for i in range(1, comps.Length() + 1):
                c = comps.Value(i)
                ref = TDF_Label()
                if not XCAFDoc_ShapeTool.GetReferredShape_s(c, ref):
                    continue
                walk(ref, loc.Multiplied(XCAFDoc_ShapeTool.GetLocation_s(c)), name_of(c))
            return
        shape = XCAFDoc_ShapeTool.GetShape_s(lab)
        if shape is None or shape.IsNull():
            return
        out.append((name_of(lab) or inst_name, entry(lab), shape.Moved(loc)))

    free = Sequence_TDF_Label()
    st.GetFreeShapes(free)
    for i in range(1, free.Length() + 1):
        walk(free.Value(i), TopLoc_Location(), None)
    return out


def read_instances(path) -> list[Instance]:
    """Every solid of the model as a placed instance. One solid = not an assembly (returns that one)."""
    path = pathlib.Path(path)
    leaves = _xcaf_leaves(path) if path.suffix.lower() in (".step", ".stp") else None
    if not leaves:
        from .geometry import load_shape
        leaves = [(None, None, load_shape(path))]
    raw = []
    for name, key, shape in leaves:
        solids = _solids(shape)
        for k, s in enumerate(solids):
            nm = name if len(solids) == 1 else (f"{name} body {k + 1}" if name else None)
            raw.append((nm, f"{key}#{k}" if key else None, s))
    if len(raw) > MAX_INSTANCES:
        raise ValueError(f"The assembly has {len(raw)} solids; the limit is {MAX_INSTANCES}.")
    out = []
    for n, (name, key, s) in enumerate(raw, 1):
        vol, area, cen, bb, nf = _props(s)
        out.append(Instance(iid=f"I{n}", name=name or f"Body {n}", shape=s, key=key or "", volume=vol, area=area,
                            centroid=cen, bbox=bb, nfaces=nf))
    return out


def consolidate(instances: list[Instance], frac=0.005) -> list[Instance]:
    """Drop modelling leftovers: a tiny body (marking text, a sliver, < 0.5 % of the largest part) belongs to the
    part of the same product, or else to the part whose envelope contains it. Returns the real parts."""
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound
    if len(instances) < 2:
        return instances
    vmax = max(i.volume for i in instances)
    big = [i for i in instances if i.volume >= frac * vmax]
    small = [i for i in instances if i.volume < frac * vmax]
    extra: dict = {}
    for s in small:
        prod = s.key.split("#")[0] if s.key else None
        owner = next((b for b in big if prod and b.key.split("#")[0] == prod), None)
        if owner is None:
            c = np.asarray(s.centroid)
            inside = [b for b in big if all(b.bbox[k] - 1e-3 <= c[k] <= b.bbox[3 + k] + 1e-3 for k in range(3))]
            owner = min(inside or big, key=lambda b: float(np.linalg.norm(np.asarray(b.centroid) - c)))
        extra.setdefault(owner.iid, []).append(s)
    for b in big:
        prod = b.key.split("#")[0] if b.key else None
        if prod and sum(1 for x in big if x.key and x.key.split("#")[0] == prod) == 1:
            b.name = re.sub(r" body \d+$", "", b.name)      # the product's only real body: use the product name
        if b.iid not in extra:
            continue
        comp, bb = TopoDS_Compound(), BRep_Builder()
        bb.MakeCompound(comp)
        for x in [b] + extra[b.iid]:
            bb.Add(comp, x.shape)
        b.shape = comp
        b.volume, b.area, b.centroid, b.bbox, b.nfaces = _props(comp)
    return big


# ------------------------------------------------------------------ grouping
def _signature(i: Instance):
    """Identical parts in any placement: same volume, area and face count; same sorted bbox only if axis-aligned."""
    return (round(i.volume, 1), round(i.area, 1), i.nfaces)


def purchased_reason(name: str) -> str:
    m = STANDARD_PART.search(name or "")
    return f"Standard part ('{m.group(0)}' in the name): purchased, not machined" if m else ""


def group(instances: list[Instance]) -> list[Component]:
    """One component per distinct part; machined parts first (largest volume first), then purchased parts."""
    buckets: dict = {}
    for i in instances:
        k = ("k", i.key.split("#")[0], i.key.split("#")[-1]) if i.key else ("g",) + _signature(i)
        # parts with the same name and geometry but different product entries are still the same part
        sig = ("n", i.name) + _signature(i)
        hit = buckets.get(k) or buckets.get(sig)
        if hit is None:
            hit = []
            buckets[k] = hit
        buckets.setdefault(sig, hit)
        hit.append(i)
    seen, comps = set(), []
    for members in buckets.values():
        if id(members) in seen:
            continue
        seen.add(id(members))
        f = members[0]
        bb = f.bbox
        reason = purchased_reason(f.name)
        comps.append(Component(cid="", name=f.name, shape=f.shape, qty=len(members), iids=[m.iid for m in members],
                               volume=f.volume, size=(bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]),
                               purchased=bool(reason), reason=reason))
    comps.sort(key=lambda c: (c.purchased, -c.volume, c.name))
    by_iid = {i.iid: i for i in instances}
    for n, c in enumerate(comps, 1):
        c.cid = f"C{n}"
        for iid in c.iids:
            by_iid[iid].cid = c.cid
    return comps


# ------------------------------------------------------------------ exploded view
DIRS = [np.array(v, float) for v in ((0, 1, 0), (0, 0, 1), (1, 0, 0), (0, -1, 0), (0, 0, -1), (-1, 0, 0))]


def _samples(i: Instance, n=6):
    """Points just inside the instance: a grid over its bbox, kept where the point lies in the solid."""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN
    lo, hi = np.asarray(i.bbox[:3]), np.asarray(i.bbox[3:])
    cls = BRepClass3d_SolidClassifier(i.shape)
    pts = []
    for fx in np.linspace(0.1, 0.9, n):
        for fy in np.linspace(0.1, 0.9, n):
            for fz in np.linspace(0.1, 0.9, n):
                p = lo + (hi - lo) * np.array([fx, fy, fz])
                cls.Perform(gp_Pnt(*p), 1e-6)
                if cls.State() == TopAbs_IN:
                    pts.append(p)
    return pts or [np.asarray(i.centroid)]


def _overlap_2d(a, b, d, tol=1e-6):
    """Do the bboxes a and b overlap in the plane perpendicular to axis direction d?"""
    ax = int(np.argmax(np.abs(d)))
    for k in range(3):
        if k == ax:
            continue
        if min(a[3 + k], b[3 + k]) - max(a[k], b[k]) <= tol:
            return False
    return True


def explode(instances: list[Instance], gap_frac=0.08) -> dict:
    """iid -> offset [x, y, z] for a fully exploded view. The largest part stays; every other part moves along
    the axis direction it can leave by (fewest rays blocked by the other parts), far enough to clear what is
    already out on that side."""
    from .geometry import RayCaster
    if len(instances) < 2:
        return {i.iid: [0.0, 0.0, 0.0] for i in instances}
    base = max(instances, key=lambda i: i.volume)
    lo = np.min([i.bbox[:3] for i in instances], axis=0)
    hi = np.max([i.bbox[3:] for i in instances], axis=0)
    gap = gap_frac * float(np.linalg.norm(hi - lo))
    casters = {i.iid: RayCaster(i.shape) for i in instances} if len(instances) <= 40 else {}
    bc = np.asarray(base.centroid)
    pref = [3, 2, 1, 0, 0, 0]
    choice = {}
    for i in instances:
        if i is base:
            continue
        away = np.asarray(i.centroid) - bc
        n = np.linalg.norm(away)
        away = away / n if n > 1e-9 else np.zeros(3)
        others = [o for o in instances if o is not i]
        pts = _samples(i) if casters else []
        best = None
        for k, d in enumerate(DIRS):
            blocked = 0
            if casters:
                near = [o for o in others if _overlap_2d(i.bbox, o.bbox, d)]
                for p in pts:
                    if any(casters[o.iid].hit(p, d) is not None for o in near):
                        blocked += 1
            score = (blocked, -round(float(np.dot(d, away)), 3), -pref[k])
            if best is None or score < best[0]:
                best = (score, d)
        choice[i.iid] = best[1]
    off = {base.iid: np.zeros(3)}
    # nearest parts first, so outer parts stack beyond them
    order = sorted((i for i in instances if i is not base),
                   key=lambda i: float(np.dot(np.asarray(i.centroid) - bc, choice[i.iid])))
    for i in order:
        d = choice[i.iid]
        ax, sgn = int(np.argmax(np.abs(d))), float(np.sign(d[int(np.argmax(np.abs(d)))]))
        my_near = i.bbox[ax] if sgn > 0 else -i.bbox[3 + ax]
        need = 0.0
        for iid, o_off in off.items():
            o = next(x for x in instances if x.iid == iid)
            ob = np.asarray(o.bbox, float) + np.concatenate([o_off, o_off])
            if not _overlap_2d(i.bbox, ob, d):
                continue
            o_far = ob[3 + ax] if sgn > 0 else -ob[ax]
            need = max(need, o_far - my_near + gap)
        off[i.iid] = d * need
    return {k: [round(float(x), 4) for x in v] for k, v in off.items()}


# ------------------------------------------------------------------ combined plan
def _tool_key(t: dict) -> str:
    a = t.get("article") or {}
    if a.get("art"):
        return f"art:{a['art']}"
    if t.get("special"):
        s = t["special"]
        return "sp:" + "|".join(f"{k}={s[k]}" for k in sorted(s) if k not in ("reason", "base_family"))
    return f"{t.get('type')}|{t.get('dia')}|{t.get('family')}"


def combine(asm: dict, analyses: dict, order: list | None = None) -> dict:
    """The whole assembly as one sequence: components in `order` (default: as listed), each with its setups,
    operations and tools, plus one consolidated tool list (a tool shared by several parts appears once)."""
    comps = {c["cid"]: c for c in asm["components"]}
    order = list(order or [c["cid"] for c in asm["components"]])
    bad = [c for c in order if c not in comps]
    if bad or len(set(order)) != len(order):
        raise ValueError(f"Unknown or repeated component in the order: {', '.join(bad) or 'duplicate'}")
    order += [c for c in comps if c not in order]
    seq, tools, warnings = [], {}, []
    for n, cid in enumerate(order, 1):
        c = comps[cid]
        a = analyses.get(cid)
        row = {"seq": n, "cid": cid, "name": c["name"], "qty": c["qty"], "status": c["status"],
               "setups": 0, "ops": 0, "features": 0, "tools": [], "specials": 0, "material": None}
        if a is not None:
            r = a.result
            row.update(status="planned", setups=len(r["setups"]), ops=len(r["plan"]["steps"]),
                       features=len(r["features"]), material=r["material"].get("subgroup"),
                       specials=sum(1 for t in r["plan"]["tools"] if t.get("status") == "special"))
            for t in r["plan"]["tools"]:
                k = _tool_key(t)
                e = tools.setdefault(k, {"key": k, "type": t.get("type"), "dia": t.get("dia"),
                                         "family": t.get("family"), "status": t.get("status"),
                                         "article": t.get("article"), "special": t.get("special"),
                                         "requirement": t.get("requirement"),
                                         "status_text": t.get("status_text"),
                                         "requirement_text": t.get("requirement_text"),
                                         "special_text": t.get("special_text"), "used_by": []})
                e["used_by"].append({"cid": cid, "name": c["name"], "tool_id": t["id"], "qty": c["qty"]})
                row["tools"].append(t["id"])
            if r["material"].get("status") != "resolved":
                warnings.append(f"{c['name']}: material not identified, tooling withheld.")
        elif c["status"] == "pending":
            warnings.append(f"{c['name']}: not analysed yet. Open it to plan it.")
        seq.append(row)
    tl = sorted(tools.values(), key=lambda t: (t["type"] or "", t["dia"] or 0))
    for n, t in enumerate(tl, 1):
        t["id"] = f"AT{n}"
    return {"order": order, "sequence": seq, "tools": tl, "warnings": warnings,
            "summary": {"components": len(order), "planned": sum(1 for s in seq if s["status"] == "planned"),
                        "purchased": sum(1 for s in seq if s["status"] == "purchased"),
                        "parts_total": sum(s["qty"] for s in seq),
                        "operations": sum(s["ops"] * s["qty"] for s in seq),
                        "distinct_tools": len(tl), "specials": sum(1 for t in tl if t["status"] == "special")}}
