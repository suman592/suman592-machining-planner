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

from .geometry import RayCaster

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


def union(*regions):
    """Union of normalised regions (outer CCW / holes CW, as region() returns them)."""
    subj = [q for rg in regions for q in _to(rg)]
    if not subj:
        return []
    pc = pyclipper.Pyclipper()
    pc.AddPaths(subj, pyclipper.PT_SUBJECT, True)
    return _from(pc.Execute(pyclipper.CT_UNION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO))


def _raster_region(mask, g):
    """Region covering the true cells of a boolean grid (row runs → rectangles → union)."""
    rects = []
    for j in range(mask.shape[0]):
        row = mask[j]
        if not row.any():
            continue
        d = np.diff(np.r_[0, row.astype(np.int8), 0])
        for a, b in zip(np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]):
            x0, x1 = g.x0 + a * g.cell, g.x0 + b * g.cell
            y0, y1 = g.y0 + j * g.cell, g.y0 + (j + 1) * g.cell
            rects.append([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
    return union(rects) if rects else []


def raster_silhouette(an, frame, z_lo, _cache=None):
    """Material above z_lo from the part height map, shrunk by one cell (so it never over-clips exact walls).

    It catches what sampled sections miss: thin wedges of sloping faces in tilted (3+2) frames.
    """
    from .stocksim import _min3, part_heightfield

    key = ("hf",) + _fkey(an.shape, frame)
    if _cache is not None and key in _cache:
        g, H = _cache[key]
    else:
        g, H = part_heightfield(an, frame)
        if _cache is not None:
            _cache[key] = (g, H)
    m = H > z_lo + 0.02
    m = _min3(m.astype(np.int8)) > 0                 # erode one cell
    return _raster_region(m, g)


def _fkey(shape, frame):
    return (id(shape), tuple(np.round(frame.R.ravel(), 6)), tuple(np.round(frame.origin, 4)))


def _section_region(shape, frame, z, _cache):
    key = ("sec",) + _fkey(shape, frame) + (round(z, 3),)
    if _cache is not None and key in _cache:
        return _cache[key]
    rg = region(section_polygons(shape, frame, z))
    if _cache is not None:
        _cache[key] = rg
    return rg


def _above_grid(shape, frame, k, step, _cache):
    """Union of sections at the grid levels −k·step, −(k−1)·step, … −0.02 (cached, built cumulatively)."""
    key = ("cum",) + _fkey(shape, frame) + (k, step)
    if _cache is not None and key in _cache:
        return _cache[key]
    if k <= 0:
        rg = _section_region(shape, frame, -0.02, _cache)
    else:
        rg = union(_section_region(shape, frame, -k * step, _cache), _above_grid(shape, frame, k - 1, step, _cache))
    if _cache is not None:
        _cache[key] = rg
    return rg


def silhouette(shape, frame: Frame, z_lo: float, z_hi: float = 0.0, step: float = 2.0, _cache=None, an=None):
    """Material anywhere between z_lo and the part top seen from the tool side.

    A tool whose tip is at z_lo collides with any of it, because the shank is straight above the tip. The exact
    section at z_lo (walls at the cutting level stay exact) merged with the part height map, which covers
    everything above z_lo to one cell (and the thin wedges of sloping faces in tilted frames).
    """
    regs = [_section_region(shape, frame, z_lo + 0.02, _cache)]
    if an is None:                                       # no height map: fall back to sections every 2 mm
        k = int(math.floor(-z_lo / step - 1e-9))
        if k >= 0:
            regs.append(_above_grid(shape, frame, k, step, _cache))
    else:
        zq = math.floor(z_lo / 0.05) * 0.05           # lower → a little more material: on the safe side
        rk = ("rs",) + _fkey(shape, frame) + (round(zq, 2),)
        if _cache is not None and rk in _cache:
            regs.append(_cache[rk])
        else:
            rr = raster_silhouette(an, frame, zq, _cache)
            if _cache is not None:
                _cache[rk] = rr
            regs.append(rr)
    return union(*regs)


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
    mat = silhouette(an.shape, frame, zfloor + 0.03, 0.0, _cache=_SEC, an=an)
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
    """Finish contour (waterline) around the given faces.

    At every level the tool centre runs on the offset (by r) of all material from that level up to the part
    top, kept near the faces. Taking the material above each level, not one mid-height section, keeps the tool
    off chamfers and inclined faces, which grow wider further down.
    """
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
    levels = _levels(zhi, zlo, ap) if z_mode == "faces" else [zlo]
    found = False
    for z in levels:
        mat = silhouette(an.shape, frame, z + 0.01, 0.0, step=min(2.0, ap or 2.0), _cache=_SEC, an=an)
        runs = []
        for ring in offset(mat, r):
            cur = []
            for q in ring + ring[:1]:
                if any(bx[0] <= q[0] <= bx[2] and bx[1] <= q[1] <= bx[3] for bx in boxes):
                    cur.append(q)
                elif cur:
                    runs.append(cur)
                    cur = []
            if cur:
                runs.append(cur)
        for rn in (rn for rn in runs if len(rn) >= 2):
            found = True
            _safe_to(path, rn[0][0], rn[0][1], clear)
            path.add("rapid", [[rn[0][0], rn[0][1], 2.0]])
            path.add("plunge", [[rn[0][0], rn[0][1], z]])
            path.add("feed", [[x, y, z] for x, y in rn])
            path.add("rapid", [[rn[-1][0], rn[-1][1], clear]])
    if not found:
        path.warnings.append("No contour found near these faces.")


def _faces_region(an, frame, fids, r):
    """Local-XY box (expanded by r) and lowest local z of the given features' faces."""
    pts = []
    for fid in fids:
        _, faces = _feature_faces(an, fid)
        for fr in faces:
            b = fr.bbox
            pts += [[x, y, z] for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])]
    if not pts:
        return None
    L = frame.local(np.asarray(pts))
    return (float(L[:, 0].min() - r), float(L[:, 1].min() - r), float(L[:, 0].max() + r),
            float(L[:, 1].max() + r)), float(L[:, 2].min())


def _spot_face(path, an, frame, op, rc, clear):
    """Plunge the spot-face / counterbore cutter along the hole axis to the floor; where the spot face breaks out
    to the side, feed out through the open side so the floor beyond the cutter circle is cleaned up too."""
    f, faces = _feature_faces(an, op.feature_ids[0])
    d = f.dims if f else {}
    cb = d.get("counterbore_diameter") or op.tool.dia
    pts, w = _hole_points(an, frame, op.feature_ids[0], cb)
    path.warnings += w
    pts = _only_reachable(path, rc, frame, pts, cb / 2, an)
    depth, r, p = op.params.depth or d.get("counterbore_depth") or 0.0, op.tool.dia / 2, op.params
    floor_pts = []
    for fr in faces:
        if fr.kind == "plane" and fr.normal is not None and abs(float(np.dot(fr.normal, frame.R[2])) - 1) < 1e-4:
            for lp in face_polygons(fr.face):
                floor_pts += [frame.local(q) for q in lp]
    for x, y, zt in pts:
        zb = zt - depth
        path.add("rapid", [[x, y, clear], [x, y, zt + p.retract]])
        path.add("plunge", [[x, y, zb]])
        if d.get("spot_face_open") and floor_pts:
            far = max(floor_pts, key=lambda q: (q[0] - x) ** 2 + (q[1] - y) ** 2)
            v = np.array([far[0] - x, far[1] - y])
            dist = float(np.linalg.norm(v))
            if dist > r + 0.05:
                u = v / dist
                ex, ey = x + u[0] * (dist + 0.5), y + u[1] * (dist + 0.5)
                path.add("feed", [[ex, ey, zb]])
                path.add("rapid", [[ex, ey, clear]])
                path.warnings.append(f"{op.feature_ids[0]}: open spot face – the cutter exits through the open side "
                                     f"after the plunge ({dist:.2f} mm from the axis).")
                continue
        path.add("rapid", [[x, y, zt + p.retract], [x, y, clear]])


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



# ---------------- gouge protection (check surface) ----------------
NO_PROTECT = {"spot_face", "spot", "drill", "peck_drill", "ream", "chamfer", "helical_bore", "thread_mill", "engrave",
              "special", "external"}


def _forbidden(an, frame, z, r, allow):
    """Tool-centre positions at height z that would cut the finished part (material above z, offset)."""
    zk = round(z, 2)
    mat = silhouette(an.shape, frame, zk + 0.01, 0.0, _cache=_SEC, an=an)
    return offset(mat, r + allow - 0.01) if mat else []


def _edges(forbid):
    E0, E1 = [], []
    for ring in forbid:
        r = np.asarray(ring, float)
        if len(r) < 3:
            continue
        E0.append(r)
        E1.append(np.roll(r, -1, axis=0))
    return (np.vstack(E0), np.vstack(E1)) if E0 else (np.zeros((0, 2)), np.zeros((0, 2)))


def _inside_nz(pts, E0, E1):
    """Non-zero winding test of points against all rings (vectorised)."""
    pts = np.atleast_2d(pts)
    rows = max(1, 1_500_000 // max(len(E0), 1))
    if len(pts) > rows:
        return np.concatenate([_inside_nz(pts[c:c + rows], E0, E1) for c in range(0, len(pts), rows)])
    x, y = pts[:, 0:1], pts[:, 1:2]
    ay, by = E0[:, 1][None, :], E1[:, 1][None, :]
    ax, bx = E0[:, 0][None, :], E1[:, 0][None, :]
    cross = (bx - ax) * (y - ay) - (x - ax) * (by - ay)
    up = (ay <= y) & (by > y) & (cross > 0)
    down = (ay > y) & (by <= y) & (cross < 0)
    return (up.sum(1) - down.sum(1)) != 0


def _clip_run(P, forbid):
    """Pieces of a 2D polyline outside the forbidden region, in path order (None if nothing is removed).

    Exact segment/edge intersections plus a winding-number test of every sub-interval: robust for horizontal
    segments, closed rings and very short segments, where polygon clippers' open-path modes are not.
    """
    P = np.asarray(P, float)
    E0, E1 = _edges(forbid)
    if not len(E0) or len(P) < 2:
        return None
    A, B = P[:-1], P[1:]
    D = B - A
    F = E1 - E0
    rows = max(1, 1_500_000 // len(E0))          # bound the segment × edge matrices (memory)
    t_list, h_list = [], []
    for c in range(0, len(A), rows):
        Ac, Dc = A[c:c + rows], D[c:c + rows]
        den = Dc[:, None, 0] * F[None, :, 1] - Dc[:, None, 1] * F[None, :, 0]
        W = E0[None, :, :] - Ac[:, None, :]
        with np.errstate(divide="ignore", invalid="ignore"):
            tc = (W[..., 0] * F[None, :, 1] - W[..., 1] * F[None, :, 0]) / den
            uc = (W[..., 0] * Dc[:, None, 1] - W[..., 1] * Dc[:, None, 0]) / den
        hc = (np.abs(den) > 1e-15) & (tc > 1e-9) & (tc < 1 - 1e-9) & (uc >= -1e-12) & (uc <= 1 + 1e-12)
        h_list.append(hc.any(1))
        t_list += [tc[i][hc[i]] for i in range(len(Ac))]
    any_hit = np.concatenate(h_list)
    if not any_hit.any() and not _inside_nz(P, E0, E1).any():
        return None
    pieces, cur = [], []
    for k in range(len(A)):
        ts = np.unique(np.r_[0.0, t_list[k], 1.0])
        mids = A[k] + D[k] * ((ts[:-1] + ts[1:]) / 2)[:, None]
        out = ~_inside_nz(mids, E0, E1)
        for j in range(len(ts) - 1):
            p0, p1 = A[k] + D[k] * ts[j], A[k] + D[k] * ts[j + 1]
            if out[j]:
                if cur and np.linalg.norm(cur[-1] - p0) < 1e-9:
                    cur.append(p1)
                else:
                    if len(cur) > 1:
                        pieces.append(np.asarray(cur))
                    cur = [p0, p1]
            elif len(cur) > 1:
                pieces.append(np.asarray(cur))
                cur = []
            else:
                cur = []
    if len(cur) > 1:
        pieces.append(np.asarray(cur))
    if len(pieces) == 1 and len(pieces[0]) == len(P) and np.allclose(pieces[0], P):
        return None
    return pieces


def protect(path: OpPath, an, frame, r: float, allow: float, clear: float = None):
    """Clip every constant-height cut of the path against the finished part.

    Cut portions that would enter the part are dropped; the remaining pieces are joined by retract, rapid and
    re-entry. Cuts into the stock allowance (allow) are not clipped – that is not a gouge – but reported.
    Moves that change height (plunges, helices, ramps) are only checked and reported.
    """
    thin = 0
    clear = clear if clear is not None else 5.0
    new, changed, bad_entry = [], 0, 0
    for mv in path.moves:
        P = np.asarray(mv["p"], float)
        if new and len(P) and np.linalg.norm(np.asarray(new[-1]["p"][-1], float) - P[0]) > 1e-6:
            # the previous cut was clipped: leave from where it really ended, straight up first
            last = list(new[-1]["p"][-1])
            nxt = P[1] if len(P) > 1 else P[0]
            new.append({"k": "rapid", "p": [last, [last[0], last[1], clear], [float(nxt[0]), float(nxt[1]), clear]]})
            if mv["k"] == "rapid":
                mv = {"k": "rapid", "p": [[float(nxt[0]), float(nxt[1]), clear]] + [list(map(float, q)) for q in P[1:]]}
            else:
                mv = {"k": mv["k"], "p": [[float(nxt[0]), float(nxt[1]), clear]] + [list(map(float, q)) for q in P[1:]]}
                if mv["k"] == "feed":
                    new.append({"k": "rapid", "p": [mv["p"][0], [mv["p"][0][0], mv["p"][0][1], 2.0]]})
                    mv = {"k": "plunge", "p": [[mv["p"][0][0], mv["p"][0][1], 2.0]] + mv["p"][1:2]} if len(P) > 1 else mv
            P = np.asarray(mv["p"], float)
        if mv["k"] != "feed" or len(P) < 2:
            new.append(mv)
            continue
        # split the feed polyline into constant-z runs
        runs, cur = [], [P[0]]
        for a, b in zip(P[:-1], P[1:]):
            if abs(b[2] - a[2]) > 1e-4:
                runs.append(("flat", np.asarray(cur)))
                runs.append(("slope", np.asarray([a, b])))
                cur = [b]
            else:
                cur.append(b)
        runs.append(("flat", np.asarray(cur)))
        out_pts, pieces_out = [], []

        def flush():
            if out_pts:
                pieces_out.append(np.asarray(out_pts))
                out_pts.clear()

        for kind, R in runs:
            if len(R) < 2:
                if len(R) == 1 and not out_pts:
                    out_pts.append(R[0])
                continue
            if kind == "slope":
                fb = _forbidden(an, frame, min(R[0][2], R[1][2]), r, 0.0)
                if fb and (inside(R[0][:2], fb) or inside(R[1][:2], fb)):
                    bad_entry += 1
                if not out_pts or np.linalg.norm(out_pts[-1] - R[0]) > 1e-6:
                    out_pts.append(R[0])
                out_pts.append(R[1])
                continue
            z = float(R[0][2])
            fb = _forbidden(an, frame, z, r, 0.0)
            pieces = _clip_run(R[:, :2], fb) if fb else None
            if allow > 0.02:
                soft = _forbidden(an, frame, z, r, allow - 0.02)
                if soft and _clip_run(R[:, :2], soft) is not None:
                    thin += 1
            if pieces is None:
                pieces = [R[:, :2]]                          # untouched
            else:
                changed += 1
            for k, q in enumerate(pieces):
                q3 = np.c_[q, np.full(len(q), z)]
                if k > 0 or (out_pts and np.linalg.norm(np.asarray(out_pts[-1])[:2] - q3[0][:2]) > 1e-3):
                    flush()
                for pt in q3:
                    if not out_pts or np.linalg.norm(out_pts[-1] - pt) > 1e-9:
                        out_pts.append(pt)
        flush()
        if not pieces_out:
            continue
        start = np.asarray(P[0])
        for k, pc in enumerate(pieces_out):
            if k > 0 or np.linalg.norm(pc[0] - start) > 1e-6:
                last = new[-1]["p"][-1] if new else [pc[0][0], pc[0][1], clear]
                new.append({"k": "rapid", "p": [list(last), [last[0], last[1], clear], [pc[0][0], pc[0][1], clear],
                                                [pc[0][0], pc[0][1], 2.0]]})
                new.append({"k": "plunge", "p": [[pc[0][0], pc[0][1], 2.0], pc[0].tolist()]})
            new.append({"k": "feed", "p": pc.tolist()})
    if changed:
        path.moves = new
        path.warnings.append(f"Gouge protection: {changed} cut section(s) would have entered the finished part and were "
                             "removed; re-entries are straight plunges – check them, or ramp in your CAM system.")
    if bad_entry:
        path.warnings.append(f"{bad_entry} entry/ramp move(s) touch the finished part – check the entry.")
    if thin:
        path.warnings.append(f"{thin} cut section(s) leave less than the planned {allow:.2f} mm stock (no gouge); "
                             "the finishing pass will take less material there.")
    return path


def _only_reachable(path, rc, frame, pts, radius=0.0, an=None):
    ok = [q for q in pts if _reachable(rc, frame, *q, radius=radius, an=an)]
    if len(ok) < len(pts):
        path.warnings.append(f"{len(pts) - len(ok)} hole position(s) not reachable from this setup: part material lies "
                             "above the entry along the tool axis (overhang). Plan another access (other side, "
                             "angled head, special tool) – no toolpath generated for them.")
    return ok


def _reachable(rc, frame, x, y, zt, radius=0.0, an=None):
    """True if no part material lies above the entry along the tool axis.

    The centre is checked with an exact ray; the rest of the entry circle (to 0.9 × radius) on the part height map.
    """
    if rc.hit(frame.model([x, y, zt + 0.05]), frame.R[2]) is not None:
        return False
    if an is None or radius <= 0.05:
        return True
    from .stocksim import part_heightfield

    key = ("hf",) + _fkey(an.shape, frame)
    if key not in _SEC:
        _SEC[key] = part_heightfield(an, frame)
    g, H = _SEC[key]
    rr = 0.9 * radius
    i0, i1 = max(0, int((x - rr - g.x0) / g.cell)), min(g.nx, int((x + rr - g.x0) / g.cell) + 1)
    j0, j1 = max(0, int((y - rr - g.y0) / g.cell)), min(g.ny, int((y + rr - g.y0) / g.cell) + 1)
    if i1 <= i0 or j1 <= j0:
        return True
    X, Y = g.centres(i0, i1, j0, j1)
    m = np.hypot(X - x, Y - y) <= rr
    return not bool((H[j0:j1, i0:i1][m] > zt + 0.2).any())


_SEC: dict = {}


def generate(an, plan) -> dict[str, OpPath]:
    """Toolpaths for every operation of the plan (Operation.kind decides the strategy)."""
    _SEC.clear()
    out = {}
    rc = RayCaster(an.shape)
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
                    pts = _only_reachable(path, rc, frame, pts, (fdims.get("diameter") or op.tool.dia) / 2, an)
                    depth = p.depth or 0
                    g = {"spot": 81, "drill": 81, "peck_drill": 83, "ream": 85}[op.kind]
                    path.cycle = {"g": g, "points": [[x, y, zt, zt - depth] for x, y, zt in pts], "q": p.peck,
                                  "r": p.retract}
                    for x, y, zt in pts:
                        path.add("rapid", [[x, y, clear], [x, y, zt + p.retract]])
                        path.add("plunge", [[x, y, zt - depth]])
                        path.add("rapid", [[x, y, zt + p.retract], [x, y, clear]])
                elif op.kind == "spot_face":
                    _spot_face(path, an, frame, op, rc, clear)
                elif op.kind in ("helical_bore", "thread_mill"):
                    f = next((x for x in an.features if x.id == op.feature_ids[0]), None)
                    pts, w = _hole_points(an, frame, op.feature_ids[0])
                    path.warnings += w
                    d = f.dims if f else {}
                    pts = _only_reachable(path, rc, frame, pts, (d.get("diameter") or op.tool.dia) / 2, an)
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
                elif op.kind in ("pocket_rough", "slot", "pocket_finish", "pocket_trochoidal", "slot_trochoidal", "face"):
                    kinds = {x.id: x.kind for x in an.features}
                    fid = next((i for i in op.feature_ids if kinds.get(i) in ("floor", "slot", "inclined_floor")),
                               op.feature_ids[0])
                    fin = op.kind in ("pocket_finish", "face")
                    stock = p.stock_xy if not fin else 0.0
                    ctx = None if kinds.get(fid) == "slot" else _floor_context(an, frame, fid, stock, r)
                    if kinds.get(fid) == "slot":
                        _slot_walls(path, an, frame, fid, op, p.ap, clear)
                    elif not ctx:
                        path.warnings.append(f"{fid}: no planar floor found – path not generated.")
                    else:
                        zb = ctx["zfloor"] + (p.stock_z if not fin else 0.0)
                        levels = _levels(ctx["ztop"], zb, p.ap)
                        note = set()
                        if op.kind in ("slot_trochoidal",):
                            _trochoid(path, ctx["dom"], levels, p.ae or 0.1 * op.tool.dia, clear, ctx["floor"])
                        elif fin:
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
                    from . import ocl3d

                    reg = _faces_region(an, frame, op.feature_ids, r) if ocl3d.available() else None
                    if not (reg and ocl3d.ball_finish(path, an, frame, op, reg[0], reg[1], clear, _cache=_SEC)):
                        path.warnings.append("3D finishing paths are shown as a contour approximation; "
                                             "generate the scallop/Z-level path in your CAM system.")
                        _contour(path, an, frame, op.feature_ids, r, p.ap or 0.5, clear)
                else:
                    path.warnings.append("No toolpath generated for this operation type.")
                if path.cycle is not None and not path.cycle["points"]:
                    path.cycle = None
                exact_3d = any("OpenCAMLib" in w for w in path.warnings)   # checked against the mesh already
                if op.kind not in NO_PROTECT and path.moves and not exact_3d:
                    finish = op.kind in ("pocket_finish", "contour_finish", "corner_rest", "ball_finish", "face")
                    protect(path, an, frame, r, 0.0 if finish else (p.stock_xy or 0.0), clear)
            except Exception as e:  # noqa: BLE001 - one bad feature must not stop the program
                path.warnings.append(f"Toolpath failed: {e}")
                path.moves, path.cycle = [], None
            if path.npts() > MAX_PTS:
                path.warnings.append("Toolpath simplified for display (very many points).")
            out[op.id] = path.finish()
    return out
