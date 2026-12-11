"""Deterministic geometry engine: collision-aware 2.5D toolpaths from the B-rep.

Frame per setup: tool axis = +Z, origin at the lower-left corner of the part on its top face, so
every cutting move has Z <= 0 and rapids stay at Z >= +retract (never below the part top).

Tool-centre region for a floor (pocket, slot, shoulder):
    C = offset(floor, +r)  -  offset(material section just above the floor, r + stock)
The material section comes from cutting the real solid, so walls, islands and open sides are
exact; passes are inward offsets of C (Clipper). Holes come from their real cylinder faces.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np
import pyclipper
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
from OCP.GCPnts import GCPnts_QuasiUniformDeflection
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
from OCP.TopAbs import TopAbs_EDGE, TopAbs_REVERSED, TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.OCP.collections import HSequence_TopoDS_Shape as TopTools_HSequenceOfShape

SC = 1000.0          # clipper scale: 1 µm
DEFL = 0.01          # curve discretisation (mm)
MAX_LOOPS = 400
MAX_PTS = 60000


# ---------------- frame ----------------
@dataclass
class Frame:
    R: np.ndarray        # rows: local x, y, z axes in model coordinates
    origin: np.ndarray   # model coordinates of the local origin

    def local(self, p) -> np.ndarray:
        return (np.asarray(p, float) - self.origin) @ self.R.T

    def model(self, q) -> np.ndarray:
        return np.asarray(q, float) @ self.R + self.origin


def make_frame(approach, bbox) -> Frame:
    z = np.asarray(approach, float)
    z /= np.linalg.norm(z)
    ref = np.eye(3)[int(np.argmin(np.abs(z)))]
    x = ref - ref.dot(z) * z
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    R = np.vstack([x, y, z])
    xs = [bbox[0], bbox[3]]
    ys = [bbox[1], bbox[4]]
    zs = [bbox[2], bbox[5]]
    corners = np.array([[a, b, c] for a in xs for b in ys for c in zs]) @ R.T
    lo, hi = corners.min(0), corners.max(0)
    origin = np.array([lo[0], lo[1], hi[2]]) @ R
    return Frame(R, origin)


# ---------------- B-rep → polygons ----------------
def _edge_pts(edge, reverse=False):
    c = BRepAdaptor_Curve(edge)
    d = GCPnts_QuasiUniformDeflection(c, DEFL)
    pts = [c.Value(d.Parameter(i)) for i in range(1, d.NbPoints() + 1)] if d.IsDone() else \
        [c.Value(c.FirstParameter()), c.Value(c.LastParameter())]
    pts = [(p.X(), p.Y(), p.Z()) for p in pts]
    return pts[::-1] if reverse else pts


def _wire_pts(wire):
    out = []
    ex = BRepTools_WireExplorer(TopoDS.Wire(wire))
    while ex.More():
        e = ex.Current()
        out += _edge_pts(e, e.Orientation() == TopAbs_REVERSED)[(1 if out else 0):]
        ex.Next()
    return out


def face_polygons(face):
    """All wires of a planar face as 3D point loops (outer first)."""
    outer = BRepTools.OuterWire_s(TopoDS.Face(face))
    loops = [_wire_pts(outer)]
    ex = TopExp_Explorer(face, TopAbs_WIRE)
    while ex.More():
        w = ex.Current()
        if not w.IsSame(outer):
            loops.append(_wire_pts(w))
        ex.Next()
    return [lp for lp in loops if len(lp) >= 3]


def section_polygons(shape, frame: Frame, z_local: float):
    """Cross-section of the solid at local height z, as 2D loops in the local frame."""
    p = frame.model([0, 0, z_local])
    pln = gp_Pln(gp_Pnt(*p), gp_Dir(*frame.R[2]))
    sec = BRepAlgoAPI_Section(shape, pln, False)
    sec.ComputePCurveOn1(True)
    sec.Approximation(True)
    sec.Build()
    if not sec.IsDone():
        return []
    edges = TopTools_HSequenceOfShape()
    ex = TopExp_Explorer(sec.Shape(), TopAbs_EDGE)
    while ex.More():
        edges.Append(ex.Current())
        ex.Next()
    if edges.Length() == 0:
        return []
    wires = TopTools_HSequenceOfShape()
    ShapeAnalysis_FreeBounds.ConnectEdgesToWires_s(edges, 1e-3, False, wires)
    loops = []
    for i in range(1, wires.Length() + 1):
        pts = _wire_pts(wires.Value(i))
        if len(pts) >= 3:
            loops.append([tuple(frame.local(q)[:2]) for q in pts])
    return loops


# ---------------- clipper helpers ----------------
def _to(paths):
    return [[(int(round(x * SC)), int(round(y * SC))) for x, y in p] for p in paths if len(p) >= 3]


def _from(paths):
    return [[(x / SC, y / SC) for x, y in p] for p in paths]


def region(paths):
    """Normalise loops with even-odd nesting into a clean region (outer CCW, holes CW)."""
    if not _to(paths):
        return []
    pc = pyclipper.Pyclipper()
    pc.AddPaths(_to(paths), pyclipper.PT_SUBJECT, True)
    return _from(pc.Execute(pyclipper.CT_UNION, pyclipper.PFT_EVENODD, pyclipper.PFT_EVENODD))


def offset(paths, d):
    if not _to(paths):
        return []
    po = pyclipper.PyclipperOffset(2.0, 0.002 * SC)
    po.AddPaths(_to(paths), pyclipper.JT_ROUND, pyclipper.ET_CLOSEDPOLYGON)
    return _from(po.Execute(d * SC))


def difference(a, b):
    if not _to(a):
        return []
    if not _to(b):
        return a
    pc = pyclipper.Pyclipper()
    pc.AddPaths(_to(a), pyclipper.PT_SUBJECT, True)
    pc.AddPaths(_to(b), pyclipper.PT_CLIP, True)
    return _from(pc.Execute(pyclipper.CT_DIFFERENCE, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO))


def intersection(a, b):
    if not _to(a) or not _to(b):
        return []
    pc = pyclipper.Pyclipper()
    pc.AddPaths(_to(a), pyclipper.PT_SUBJECT, True)
    pc.AddPaths(_to(b), pyclipper.PT_CLIP, True)
    return _from(pc.Execute(pyclipper.CT_INTERSECTION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO))


def inside(pt, paths) -> bool:
    n = 0
    for p in _to(paths):
        if pyclipper.PointInPolygon((int(pt[0] * SC), int(pt[1] * SC)), p) != 0:
            n += 1
    return n % 2 == 1


def area(paths) -> float:
    return sum(abs(pyclipper.Area(p)) for p in _to(paths)) / SC ** 2


# ---------------- toolpath ----------------
@dataclass
class OpPath:
    op_id: str
    moves: list = field(default_factory=list)          # [{"k": rapid|feed|plunge, "p": [[x,y,z], ...]}]
    cycle: dict | None = None                          # drilling: {"g": 81|83|85, "points": [[x,y,ztop,zbot]], "q": }
    warnings: list = field(default_factory=list)
    feed_len: float = 0.0
    rapid_len: float = 0.0

    def add(self, k, pts):
        pts = [list(map(float, p)) for p in pts]
        if not pts:
            return
        if self.moves and self.moves[-1]["k"] == k:
            self.moves[-1]["p"] += pts
        else:
            last = self.moves[-1]["p"][-1] if self.moves else None
            self.moves.append({"k": k, "p": ([last] if last else []) + pts})

    def finish(self):
        for m in self.moves:
            a = np.asarray(m["p"])
            if len(a) > 1:
                L = float(np.linalg.norm(np.diff(a, axis=0), axis=1).sum())
                if m["k"] == "rapid":
                    self.rapid_len += L
                else:
                    self.feed_len += L
        return self

    def npts(self):
        return sum(len(m["p"]) for m in self.moves)


def _safe_to(path: OpPath, x, y, clear):
    path.add("rapid", [[x, y, clear]])


def _loop3d(loop, z, close=True):
    pts = [[x, y, z] for x, y in loop]
    if close and pts:
        pts.append(pts[0])
    return pts


def _helix(cx, cy, r, z0, z1, deg, start_ang=0.0):
    """Helical ramp from z0 down to z1 on radius r at ramp angle deg."""
    if r < 0.05:
        return [[cx, cy, z0], [cx, cy, z1]]
    pitch = 2 * math.pi * r * math.tan(math.radians(max(deg, 0.5)))
    turns = max((z0 - z1) / pitch, 0.25)
    n = max(int(turns * 36), 8)
    return [[cx + r * math.cos(start_ang + 2 * math.pi * turns * i / n),
             cy + r * math.sin(start_ang + 2 * math.pi * turns * i / n),
             z0 - (z0 - z1) * i / n] for i in range(n + 1)]


def _levels(z_top, z_bot, ap):
    if ap is None or ap <= 0:
        return [z_bot]
    n = max(1, math.ceil((z_top - z_bot) / ap - 1e-6))
    return [z_top - (z_top - z_bot) * (i + 1) / n for i in range(n)]


def _feature_faces(an, fid):
    f = next((x for x in an.features if x.id == fid), None)
    return f, ([an.faces[i] for i in f.face_ids] if f else [])


def _floor_context(an, frame, fid, stock_xy, r):
    f, faces = _feature_faces(an, fid)
    planes = [fr for fr in faces if fr.kind == "plane"]
    if not planes:
        return None
    loops3, zf = [], []
    for fr in planes:
        for lp in face_polygons(fr.face):
            loc = [frame.local(p) for p in lp]
            zf += [q[2] for q in loc]
            loops3.append([(q[0], q[1]) for q in loc])
    if not zf:
        return None
    zfloor = float(np.median(zf))
    floor = region(loops3)
    mat = region(section_polygons(an.shape, frame, zfloor + 0.05))
    dom = difference(offset(floor, r), offset(mat, r + stock_xy)) if mat else offset(floor, r)
    depth = (f.dims.get("depth") if f else None) or 0.0
    return {"floor": floor, "mat": mat, "dom": dom, "zfloor": zfloor, "ztop": min(0.0, zfloor + depth),
            "dims": f.dims if f else {}}


def _clearing(path, dom, levels, ae, ramp, r, clear, floor, entry_note):
    """Inward offset loops of the tool-centre domain at each level; helical or open-side entry."""
    loops = []
    k = 0
    while k < MAX_LOOPS:
        lp = offset(dom, -k * ae) if k else dom
        if not lp or area(lp) < 1e-4:
            break
        loops.append(lp)
        k += 1
    if not loops:
        path.warnings.append("No room for the tool in this area (tool larger than the opening).")
        return
    order = [p for ring in reversed(loops) for p in ring]      # inside → out
    start = order[0][0]
    outside = next(((x, y) for ring in loops[0] for (x, y) in ring if not inside((x, y), floor)), None)
    for zi, z in enumerate(levels):
        zprev = levels[zi - 1] if zi else 0.0
        if outside:
            _safe_to(path, outside[0], outside[1], clear)
            path.add("rapid", [[outside[0], outside[1], 2.0]])
            path.add("plunge", [[outside[0], outside[1], z]])
            entry_note.add("open side")
        else:
            cx = float(np.mean([q[0] for q in order[0]]))
            cy = float(np.mean([q[1] for q in order[0]]))
            if not inside((cx, cy), dom):
                cx, cy = start
            rh = 0.5 * r  # helix Ø 1.5×D
            _safe_to(path, cx + rh, cy, clear)
            path.add("rapid", [[cx + rh, cy, 2.0]])
            path.add("plunge", [[cx + rh, cy, max(zprev, 0.0) if zi == 0 else zprev + 0.2]])
            path.add("plunge", _helix(cx, cy, rh, path.moves[-1]["p"][-1][2], z, ramp))
            entry_note.add("helix")
        for p in order:
            path.add("feed", _loop3d(p, z))
        path.add("feed", [[path.moves[-1]["p"][-1][0], path.moves[-1]["p"][-1][1], z + 0.5]])
        path.add("rapid", [[path.moves[-1]["p"][-1][0], path.moves[-1]["p"][-1][1], clear]])


def _slot_walls(path, an, frame, fid, op, levels_ap, clear):
    """Narrow slot recognised by its two side walls: cut along the centre line between them."""
    f, faces = _feature_faces(an, fid)
    walls = [fr for fr in faces if fr.kind == "plane" and fr.normal is not None
             and abs(np.dot(fr.normal, frame.R[2])) < 0.1]
    if len(walls) < 2:
        path.warnings.append(f"{fid}: slot walls not found – path not generated.")
        return
    pts = np.array([frame.local(q) for fr in walls for lp in face_polygons(fr.face) for q in lp])
    xy = pts[:, :2]
    c = xy.mean(0)
    n = np.asarray(walls[0].normal, float) @ frame.R.T          # wall normal in the setup frame
    v = n[:2] / (np.linalg.norm(n[:2]) or 1.0)
    u = np.array([-v[1], v[0]])
    across = (xy - c) @ v
    c = c + v * (across.min() + across.max()) / 2                # midway between the two walls
    s_ = (xy - c) @ u
    width = float(np.ptp((xy - c) @ v))
    if op.tool.dia > width + 1e-3:
        path.warnings.append(f"{fid}: tool Ø{op.tool.dia} is wider than the slot ({width:.2f} mm).")
    zb = float(pts[:, 2].min()) + op.params.stock_z
    zt = min(float(pts[:, 2].max()), 0.0)
    a = c + u * s_.min()
    b = c + u * s_.max()
    for z in _levels(zt, zb, levels_ap):
        path.add("rapid", [[a[0], a[1], clear], [a[0], a[1], 2.0]])
        path.add("plunge", [[a[0], a[1], z]])
        path.add("feed", [[b[0], b[1], z]])
        path.add("rapid", [[b[0], b[1], clear]])


def _strip_axis(dom):
    pts = np.array([q for ring in dom for q in ring])
    best = None
    for ang in np.linspace(0, math.pi, 180, endpoint=False):
        u = np.array([math.cos(ang), math.sin(ang)])
        v = np.array([-u[1], u[0]])
        a, b = pts @ u, pts @ v
        w = b.max() - b.min()
        if best is None or w < best[0]:
            best = (w, u, v, a.min(), a.max(), (b.max() + b.min()) / 2)
    return best


def _trochoid(path, dom, levels, ae, clear, floor):
    core = intersection(dom, floor) or dom          # width from the slot itself, not the run-out
    w, u, v, _, _, bc = _strip_axis(core)
    pts_all = np.array([q for ring in dom for q in ring])
    proj = pts_all @ u
    inband = pts_all[np.abs(pts_all @ v - bc) <= max(w / 2, 0.01) + 1e-6]
    a0, a1 = ((inband @ u).min(), (inband @ u).max()) if len(inband) else (proj.min(), proj.max())
    rt = max(w / 2, 0.0)
    if rt < 0.05:  # no room for loops: straight slotting along the centre
        rt = 0.0
    for z in levels:
        pts = []
        L = a1 - a0 - 2 * rt
        n_loop = max(1, int(L / max(ae, 0.01)))
        steps = 24
        for i in range(n_loop * steps + 1):
            th = 2 * math.pi * i / steps
            s = a0 + rt + L * i / (n_loop * steps)
            c = rt * math.cos(th), rt * math.sin(th)
            q = u * (s + c[0]) + v * (bc + c[1])
            pts.append([q[0], q[1], z])
        _safe_to(path, pts[0][0], pts[0][1], clear)
        path.add("rapid", [[pts[0][0], pts[0][1], 2.0]])
        path.add("plunge", [[pts[0][0], pts[0][1], z]])
        path.add("feed", pts)
        path.add("rapid", [[pts[-1][0], pts[-1][1], clear]])


def _contour(path, an, frame, fids, r, ap, clear, z_mode="faces"):
    """Finish contour around the given faces: offset of the material section by r, kept near the faces."""
    boxes, zs = [], []
    for fid in fids:
        _, faces = _feature_faces(an, fid)
        for fr in faces:
            b = fr.bbox
            corners = np.array([[x, y, z] for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])])
            loc = frame.local(corners)
            boxes.append((loc[:, 0].min() - r - 0.5, loc[:, 1].min() - r - 0.5, loc[:, 0].max() + r + 0.5,
                          loc[:, 1].max() + r + 0.5))
            zs += [loc[:, 2].min(), loc[:, 2].max()]
    if not boxes:
        return
    zlo, zhi = min(zs), min(max(zs), 0.0)
    if zhi - zlo < 0.01:
        zhi = zlo + 0.01
    zmid = (zlo + zhi) / 2
    mat = region(section_polygons(an.shape, frame, zmid))
    rings = offset(mat, r)
    runs = []
    for ring in rings:
        cur = []
        for q in ring + ring[:1]:
            if any(bx[0] <= q[0] <= bx[2] and bx[1] <= q[1] <= bx[3] for bx in boxes):
                cur.append(q)
            elif cur:
                runs.append(cur)
                cur = []
        if cur:
            runs.append(cur)
    runs = [rn for rn in runs if len(rn) >= 2]
    if not runs:
        path.warnings.append("No contour found near these faces at their mid-height.")
        return
    for z in _levels(zhi, zlo, ap) if z_mode == "faces" else [zlo]:
        for rn in runs:
            _safe_to(path, rn[0][0], rn[0][1], clear)
            path.add("rapid", [[rn[0][0], rn[0][1], 2.0]])
            path.add("plunge", [[rn[0][0], rn[0][1], z]])
            path.add("feed", [[x, y, z] for x, y in rn])
            path.add("rapid", [[rn[-1][0], rn[-1][1], clear]])


def _hole_points(an, frame, fid, dia_hint=None):
    f, faces = _feature_faces(an, fid)
    warn = []
    cyl = [fr for fr in faces if fr.kind == "cylinder" and fr.axis is not None and fr.origin is not None]
    if dia_hint:
        best = min(cyl, key=lambda fr: abs(2 * fr.radius - dia_hint), default=None)
        if best is not None:
            cyl = [fr for fr in cyl if abs(2 * fr.radius - 2 * best.radius) < 1e-3]
    seen = []
    for fr in cyl:
        ax = np.asarray(fr.axis, float)
        if abs(ax.dot(frame.R[2])) < 0.9995:
            warn.append(f"{fid}: hole axis not parallel to this setup's tool axis – skipped.")
            continue
        o = np.asarray(fr.origin, float)
        ends = [o + ax * t for t in (fr.axial or (0.0, 0.0))]
        loc = [frame.local(e) for e in ends]
        x, y = float(loc[0][0]), float(loc[0][1])
        ztop = float(max(q[2] for q in loc))
        if any(abs(x - s[0]) < 1e-3 and abs(y - s[1]) < 1e-3 for s in seen):
            for s in seen:
                if abs(x - s[0]) < 1e-3 and abs(y - s[1]) < 1e-3:
                    s[2] = max(s[2], ztop)
            continue
        seen.append([x, y, ztop])
    return seen, warn


def generate(an, plan) -> dict[str, OpPath]:
    """Toolpaths for every operation of the plan (Operation.kind decides the strategy)."""
    out = {}
    for sp in plan.setups:
        frame = make_frame(sp.approach, an.result["bbox"])
        for op in sp.operations:
            path = OpPath(op.id)
            r = op.tool.dia / 2
            p = op.params
            clear = p.clearance
            try:
                if op.kind in ("spot", "drill", "peck_drill", "ream"):
                    fdims = next((x.dims for x in an.features if x.id == op.feature_ids[0]), {})
                    pts, w = _hole_points(an, frame, op.feature_ids[0], fdims.get("diameter"))
                    path.warnings += w
                    depth = p.depth or 0
                    g = {"spot": 81, "drill": 81, "peck_drill": 83, "ream": 85}[op.kind]
                    path.cycle = {"g": g, "points": [[x, y, zt, zt - depth] for x, y, zt in pts], "q": p.peck,
                                  "r": p.retract}
                    for x, y, zt in pts:
                        path.add("rapid", [[x, y, clear], [x, y, zt + p.retract]])
                        path.add("plunge", [[x, y, zt - depth]])
                        path.add("rapid", [[x, y, zt + p.retract], [x, y, clear]])
                elif op.kind in ("helical_bore", "thread_mill"):
                    f = next((x for x in an.features if x.id == op.feature_ids[0]), None)
                    pts, w = _hole_points(an, frame, op.feature_ids[0])
                    path.warnings += w
                    d = f.dims if f else {}
                    if op.kind == "helical_bore":
                        R = (d.get("counterbore_diameter") or d.get("diameter") or op.tool.dia) / 2
                        dep = d.get("counterbore_depth") or p.depth or 0
                    else:
                        m = re.search(r"M\s*(\d+(?:\.\d+)?)\s*[Xx×]\s*(\d+(?:\.\d+)?)", str(d.get("thread") or ""))
                        R = float(m.group(1)) / 2 if m else (d.get("diameter") or op.tool.dia) / 2
                        dep = d.get("length") or 0
                    for x, y, zt in pts:
                        rr = max(R - r, 0.0)
                        path.add("rapid", [[x, y, clear], [x + rr, y, 2.0]])
                        path.add("plunge", [[x + rr, y, zt]])
                        path.add("feed", _helix(x, y, rr, zt, zt - dep, p.ramp_deg or 2.0))
                        path.add("feed", _helix(x, y, rr, zt - dep, zt - dep, 0.5)[:37])
                        path.add("feed", [[x, y, zt - dep]])
                        path.add("rapid", [[x, y, clear]])
                elif op.kind in ("pocket_rough", "slot", "pocket_finish", "pocket_trochoidal", "slot_trochoidal"):
                    kinds = {x.id: x.kind for x in an.features}
                    fid = next((i for i in op.feature_ids if kinds.get(i) in ("floor", "slot", "inclined_floor")),
                               op.feature_ids[0])
                    stock = p.stock_xy if op.kind != "pocket_finish" else 0.0
                    ctx = None if kinds.get(fid) == "slot" else _floor_context(an, frame, fid, stock, r)
                    if kinds.get(fid) == "slot":
                        _slot_walls(path, an, frame, fid, op, p.ap, clear)
                    elif not ctx:
                        path.warnings.append(f"{fid}: no planar floor found – path not generated.")
                    else:
                        zb = ctx["zfloor"] + (p.stock_z if op.kind != "pocket_finish" else 0.0)
                        levels = _levels(ctx["ztop"], zb, p.ap)
                        note = set()
                        if op.kind in ("slot_trochoidal",):
                            _trochoid(path, ctx["dom"], levels, p.ae or 0.1 * op.tool.dia, clear, ctx["floor"])
                        elif op.kind == "pocket_finish":
                            _clearing(path, ctx["dom"], [zb], max(0.6 * op.tool.dia, 0.05), p.ramp_deg or 2.0, r, clear,
                                      ctx["floor"], note)
                        else:
                            ae = p.ae if op.kind != "slot" else 0.5 * op.tool.dia
                            _clearing(path, ctx["dom"], levels, max(ae or 0.35 * op.tool.dia, 0.02), p.ramp_deg or 2.0,
                                      r, clear, ctx["floor"], note)
                        if note:
                            path.warnings.append("Entry: " + ", ".join(sorted(note)))
                elif op.kind in ("contour_finish", "corner_rest", "chamfer"):
                    _contour(path, an, frame, op.feature_ids, r, p.ap, clear,
                             "faces" if op.kind != "chamfer" else "top")
                elif op.kind == "ball_finish":
                    path.warnings.append("3D finishing paths are shown as a contour approximation; "
                                         "generate the scallop/Z-level path in your CAM system.")
                    _contour(path, an, frame, op.feature_ids, r, p.ap or 0.5, clear)
                else:
                    path.warnings.append("No toolpath generated for this operation type.")
            except Exception as e:  # noqa: BLE001 - one bad feature must not stop the program
                path.warnings.append(f"Toolpath failed: {e}")
                path.moves, path.cycle = [], None
            if path.npts() > MAX_PTS:
                path.warnings.append("Toolpath simplified for display (very many points).")
            out[op.id] = path.finish()
    return out
