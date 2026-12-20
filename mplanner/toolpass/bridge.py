"""From an analysed part to a tool-pass simulation job.

The skill's generator covers a closed, convex profile milled from a pre-drilled round hole with a square end mill on
the tool axis. Here that profile is cut from the solid itself (exact OpenCascade section across the tool axis, in the
feature's setup frame), checked for straight walls and convexity, and paired with the cutter and catalogue cutting
data of the CAM plan. Anything outside that scope is reported with the reason, never approximated."""
from __future__ import annotations

import math

import numpy as np
import shapely
import shapely.affinity
import shapely.ops
from shapely.geometry import LineString, Point, Polygon

from .engine import ToolpassError

ROUGH_KINDS = ("pocket_rough", "pocket_trochoidal", "slot", "slot_trochoidal", "helical_bore")
HELIX_ASSUMED = 35.0


def _verts_local(face, frame):
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    ex, pts = TopExp_Explorer(face, TopAbs_VERTEX), []
    while ex.More():
        p = BRep_Tool.Pnt_s(TopoDS.Vertex(ex.Current()))
        pts.append((p.X(), p.Y(), p.Z()))
        ex.Next()
    return frame.local(np.array(pts)) if pts else np.zeros((0, 3))


def section_lines(shape, frame, z_local: float, deflection: float = 0.002) -> list[LineString]:
    """Section curves of a shape (solid or face) with the plane at local depth z_local, in local XY."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.GCPnts import GCPnts_QuasiUniformDeflection
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    p = frame.model([0.0, 0.0, z_local])
    sec = BRepAlgoAPI_Section(shape, gp_Pln(gp_Pnt(*map(float, p)), gp_Dir(*map(float, frame.R[2]))), False)
    sec.ComputePCurveOn1(False)
    sec.Approximation(False)
    sec.Build()
    ex, lines = TopExp_Explorer(sec.Shape(), TopAbs_EDGE), []
    while ex.More():
        c = BRepAdaptor_Curve(TopoDS.Edge(ex.Current()))
        d = GCPnts_QuasiUniformDeflection(c, deflection)
        if d.IsDone() and d.NbPoints() >= 2:
            q = np.array([(d.Value(i).X(), d.Value(i).Y(), d.Value(i).Z()) for i in range(1, d.NbPoints() + 1)])
            xy = np.round(frame.local(q)[:, :2], 5)
            if len(xy) >= 2:
                lines.append(LineString(xy))
        ex.Next()
    return lines


def section(shape, frame, z_local: float, deflection: float = 0.002) -> list[Polygon]:
    """Closed regions of the plane at local depth z_local (material and empty regions alike), in local XY."""
    lines = section_lines(shape, frame, z_local, deflection)
    return list(shapely.ops.polygonize(shapely.unary_union(lines))) if lines else []


def _corner_r(P: Polygon) -> float:
    """Largest cutter radius that still forms every corner: opening the profile by r moves it < 6 µm (insensitive
    to how finely the section facets an arc, sensitive to a real corner radius)."""
    lo, hi = 0.0, math.sqrt(P.area / math.pi)
    for _ in range(22):
        r = (lo + hi) / 2
        O = P.buffer(-r, quad_segs=64)
        if not O.is_empty and O.buffer(r, quad_segs=64).hausdorff_distance(P) < 0.006:
            lo = r
        else:
            hi = r
    return lo


def _empty(shape, frame, pt_local) -> bool:
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_OUT
    c = BRepClass3d_SolidClassifier(shape, gp_Pnt(*map(float, frame.model(pt_local))), 1e-6)
    return c.State() == TopAbs_OUT


def profile_of(an, op):
    """Closed profile machined by a roughing operation, in its setup frame: (polygon centred on the start hole, info)."""
    from ..camgeo import Frame
    feats = {f.id: f for f in an.features}
    fs = [feats[i] for i in op.feature_ids if i in feats]
    label = op.id
    st = next((s for s in an.result.get("setups", []) if s.get("id") == op.setup_id), None)
    if not fs or not st or "frame" not in st:
        raise ToolpassError(f"{label}: no geometry in a milling setup.")
    fr = st["frame"]
    frame = Frame(R=np.array([fr["x"], fr["y"], fr["z"]], float), origin=np.array(fr["origin"], float))
    face_ids = sorted({i for f in fs for i in f.face_ids})
    pts = np.vstack([_verts_local(an.faces[i].face, frame) for i in face_ids])
    top, bot = float(pts[:, 2].max()), float(pts[:, 2].min())
    depth = top - bot
    fid = label
    if depth < 0.3:
        raise ToolpassError(f"{label}: {depth:.2f} mm deep is too shallow to simulate.")
    zaxis = np.asarray(fr["z"], float)
    floor = any(an.faces[i].kind == "plane" and an.faces[i].normal is not None and
                float(np.dot(an.faces[i].normal, zaxis)) > 0.99 for i in face_ids)
    walls = [an.faces[i] for i in face_ids if not (an.faces[i].kind == "plane" and an.faces[i].normal is not None
                                                    and abs(float(np.dot(an.faces[i].normal, zaxis))) > 0.99)]
    prof = []
    for q in (0.5, 0.15, 0.85):
        zc = bot + q * depth
        own = [ln for w in walls for ln in section_lines(w.face, frame, zc)]
        if not own:
            raise ToolpassError(f"{fid}: the walls are not straight (draft, steps or an undercut).")
        loops = [L for L in shapely.ops.polygonize(shapely.unary_union(own))
                 if _empty(an.shape, frame, [*L.representative_point().coords[0], zc])]
        if loops:                       # the feature's own walls close (a grouped feature gives one loop per instance)
            ref = prof[0] if prof else None
            pick = min(loops, key=lambda L: L.centroid.distance(ref.centroid)) if ref else \
                min(loops, key=lambda L: (round(L.centroid.x, 3), round(L.centroid.y, 3)))
            prof.append(pick)
            continue
        # walls closed by neighbouring faces (corner fillets recognised as their own features)
        probe = shapely.points([ln.interpolate(t, normalized=True).coords[0] for ln in own
                                for t in np.linspace(0.05, 0.95, 9)])
        hit = next((P for P in sorted(section(an.shape, frame, zc), key=lambda P: P.area)
                    if (shapely.distance(P.exterior, probe) < 2e-3).mean() >= 0.95
                    and _empty(an.shape, frame, [*P.representative_point().coords[0], zc])), None)
        if hit is None:
            if q == 0.5:
                raise ToolpassError(f"{fid} is open to the side (its walls do not close into one loop): the simulation "
                                    "covers closed profiles only.")
            raise ToolpassError(f"{fid}: the profile changes over the depth (draft, a step, a crossing feature or "
                                "an undercut); the simulation covers straight walls only.")
        prof.append(hit)
    P = prof[0]
    for Q in prof[1:]:
        if P.symmetric_difference(Q).area > max(0.02 * P.area, 0.02):
            raise ToolpassError(f"{fid}: the profile changes over the depth (draft, a step, a crossing feature or an "
                                "undercut); the simulation covers straight walls only.")
    if P.convex_hull.area - P.area > 0.01 * P.area:
        raise ToolpassError(f"{fid} is not convex: the generator's links assume a convex profile.")
    c, r_in = _inscribed(P)
    P = shapely.affinity.translate(P, -c[0], -c[1])
    n_inst = max(1, len([L for L in shapely.ops.polygonize(shapely.unary_union(
        [ln for w in walls for ln in section_lines(w.face, frame, bot + 0.5 * depth)]))]))
    kind = next((f.kind for f in fs if f.kind in ("hole", "bore")), None) or \
        next((f.kind for f in fs if f.kind == "slot"), "pocket")
    dims = next((f.dims for f in fs if f.kind == kind), {})
    return P, dict(instances=n_inst, frame=frame, setup=st["id"], top=top, bot=bot, depth=depth, through=not floor,
                   centre_local=c, r_in=r_in, corner_r=_corner_r(P), kind=kind, dims=dims,
                   features=[f.id for f in fs], toleranced=any(f.dims.get("toleranced") for f in fs))


def _inscribed(P: Polygon):
    ln = shapely.maximum_inscribed_circle(P, 1e-4)
    a = np.array(ln.coords[0])
    return a, float(ln.length)


def _rough_op(plan, key):
    """The roughing operation named by an operation id, or the one that machines a feature id."""
    allops = [o for s in plan.setups for o in s.operations]
    hit = next((o for o in allops if o.id == key), None)
    if hit:
        return (hit if hit.kind in ROUGH_KINDS else None), [hit]
    ops = [o for o in allops if key in o.feature_ids]
    return next((o for k in ROUGH_KINDS for o in ops if o.kind == k), None), ops


def simulatable(an, plan) -> list[dict]:
    """The plan's roughing operations the simulation covers, each with ok and (when not) the reason."""
    out = []
    for o in (o for s in plan.setups for o in s.operations if o.kind in ROUGH_KINDS):
        try:
            profile_of(an, o)
            out.append({"op": o.id, "features": o.feature_ids, "ok": True})
        except ToolpassError as e:
            out.append({"op": o.id, "features": o.feature_ids, "ok": False, "reason": str(e)})
    return out


def make_job(an, key: str, machine_id: str = "vmc_bt40_3ax", plan=None) -> tuple[dict, dict]:
    """The job dict for the engine and what was assumed. Raises ToolpassError with the reason when out of scope."""
    from ..camplan import build_plan
    from ..materials import library
    res = an.result
    mat = res.get("material") or {}
    if mat.get("status") != "resolved":
        raise ToolpassError("Material not identified: upload the drawing or choose the material first.")
    sub = (library()["subgroups"].get(mat.get("subgroup") or "") or {})
    if not sub.get("kc11"):
        raise ToolpassError(f"No cutting-force data (kc1.1) for material subgroup {mat.get('subgroup')}.")
    plan = plan or build_plan(res, machine_id)
    op, ops = _rough_op(plan, key)
    fid = key
    if op is None:
        how = ("made outside the milling machine (wire EDM)" if any(o.kind == "external" for o in ops)
               else "drilled / reamed" if ops else "not machined in a milling setup")
        raise ToolpassError(f"{fid} is {how}: there is no milling pass to simulate.")
    P, info = profile_of(an, op)
    fid = op.id
    t, p = op.tool, op.params
    if not t.flutes or not t.dia:
        raise ToolpassError(f"{op.id}: the cutter has no flute count in the catalogue data.")
    if not p.n or not p.fz:
        raise ToolpassError(f"{op.id}: no catalogue cutting data (Vc / fz) for this cutter in this material yet.")
    if t.corner_r and t.corner_r > 0.05:
        info.setdefault("assumed", []).append(f"Corner-radius cutter R{t.corner_r:g} simulated as a square end mill.")
    d, R = float(t.dia), float(t.dia) / 2
    if R > info["r_in"] - 0.15:
        raise ToolpassError(f"{fid}: the Ø{d:g} cutter leaves no room for a pre-drilled start hole in this profile.")
    pilot = next((o.tool.dia for o in ops if o.kind in ("drill", "peck_drill") and o.tool.dia > d + 0.2), None)
    hole_d = pilot or math.floor(10 * min(2 * info["r_in"] - 0.4, max(1.5 * d, d + 1.0))) / 10
    if hole_d <= d + 0.15:
        raise ToolpassError(f"{fid}: a start hole larger than the Ø{d:g} cutter does not fit in this profile.")
    through = 1.0 if info["through"] else 0.0
    zend = info["depth"] + through
    flute = float(t.flute_length or 2.5 * d)
    stick = float(max(t.stickout or 0, math.ceil(zend + 3), flute + 2))
    shank = d if d >= 3 else 3.0
    tool = {"label": f"Ø{d:g} Z{t.flutes}", "d": d, "z": int(t.flutes), "helix": HELIX_ASSUMED, "flute": flute,
            "shank": shank, "stickout": stick}
    if t.article:
        tool["article"] = t.article
    if flute < zend and shank >= d - 0.05:
        tool["wall_extra"] = 0.02
    assumed = info.setdefault("assumed", [])
    assumed += [f"Pre-drilled start hole Ø{hole_d:g} at the profile centre (the simulation starts from it)" +
                ("" if pilot else "; add this drill operation to the plan"),
                f"Helix {HELIX_ASSUMED:g}° and core ratio assumed (not in the catalogue data).",
                f"Stick-out {stick:g} mm" + (" (from the planned reach)" if t.stickout else " (depth + 3 mm)") +
                f", shank Ø{shank:g}."]
    if R > info["corner_r"] + 0.01:
        assumed.append(f"Cutter radius {R:g} is larger than the corner radius R{info['corner_r']:.2f}: the corners "
                       "keep R{:.2f} and need a smaller finishing cutter.".format(R))
    ap = p.ap or info["depth"]
    levels = max(1, math.ceil(zend / max(ap, 0.2) - 1e-6))
    ae = round(min(max(p.ae or 0.1 * d, 0.05 * d), 0.25 * d), 3)
    strategies = {"P": {"label": f"Planner data, ap {zend / levels:.1f}", "type": "dynamic", "levels": levels, "ae": ae,
                        "fz": float(p.fz), "prog": 1000,
                        "caption": f"Planner data: {levels} level(s), ae {ae:g}, fz {p.fz:g} (catalogue)"}}
    stock = max(Point(q).distance(Point(0, 0).buffer(hole_d / 2)) for q in P.exterior.coords)
    if stock <= 2 * R:
        pitch = round(min(0.15 * d, 1.5), 2)
        strategies["H"] = {"label": "Helical ramp", "type": "helical", "pitch": pitch, "fz": float(p.fz), "prog": 2000,
                           "caption": f"Helical ramp: {pitch:g} mm pitch, full contour each turn, fz {p.fz:g}"}
    tol = info["toleranced"]
    x0, y0, x1, y1 = P.bounds
    info["size"] = (round(x1 - x0, 2), round(y1 - y0, 2))
    job = {"title": f"{op.id}: {_describe(info)}, {_mat_name(mat)}",
           "page_title": f"{op.id} tool-pass simulation", "tool_no": int(t.t or 1),
           "material": {"name": _mat_name(mat), "kc11": float(sub["kc11"]), "mc": float(sub.get("mc", 0.25))},
           "profile": {"type": "path", "corner_r": round(info["corner_r"], 3), "points": np.round(np.array(P.exterior.coords[:-1]), 4).tolist()},
           "hole_d": hole_d, "depth": round(info["depth"], 3), "through": through, "rpm": int(p.n),
           "limits": {"stress": 1300, "rupture": 4000, "wall_um": 40 if tol else 70},
           "tools": {"T": tool}, "strategies": strategies, "recommended": ["P", "T"], "baseline": ["P", "T"],
           "note": f"Simulated in {_mat_name(mat)} from the catalogue starting data, no field trial yet "
                   "(confidence: Chart-fallback). Cut time excludes tool change."}
    return job, dict(info, op=op.id, tool=tool, catalogue_fz=float(p.fz), assumed=assumed,
                     article=t.article, corner_r_tool=t.corner_r)


def _mat_name(mat):
    from ..materials import library
    h = mat.get("hardness_hrc")
    name = (mat.get("designation") or "").split(" / ")[0] or \
        f"{mat.get('subgroup')} " + (library()["subgroups"].get(mat.get("subgroup") or "", {}).get("name", "")).split(" (")[0]
    return f"{name} {h[0]:g}–{h[-1]:g} HRC" if h else name


def _describe(info):
    d = info["dims"]
    k = info["kind"]
    if k in ("hole", "bore"):
        return f"Ø{d.get('diameter', 0):g} bore {info['depth']:.1f} deep" + (" through" if info["through"] else "")
    if k == "slot":
        return f"{d.get('width', 0):g} × {d.get('length', 0):g} closed slot, {info['depth']:.1f} deep"
    w, h = info.get("size", (0, 0))
    r = info.get("corner_r", 0)
    return (f"{max(w, h):g} × {min(w, h):g}" + (f" R{r:.1f}".rstrip("0").rstrip(".") if r >= 0.1 else "") +
            f" pocket, {info['depth']:.1f} deep" + (" through" if info["through"] else ""))
