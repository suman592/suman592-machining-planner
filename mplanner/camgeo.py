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

from .geometry import RayCaster, triangulation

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


def _above(T, z):
    """Triangles cut off at height z: the 2D outlines of what lies above."""
    import shapely
    above = T[:, :, 2] > z
    n = above.sum(1)
    polys = [shapely.polygons(T[n == 3][:, :, :2])] if (n == 3).any() else []
    for k in (1, 2):
        q, a = T[n == k], above[n == k]
        if not len(q):
            continue
        lone = a.argmax(1) if k == 1 else (~a).argmax(1)     # the corner on its own side of the level
        r = np.arange(len(q))
        A, B, C = q[r, lone], q[r, (lone + 1) % 3], q[r, (lone + 2) % 3]
        ab = A + (B - A) * ((z - A[:, 2]) / (B[:, 2] - A[:, 2]))[:, None]
        ac = A + (C - A) * ((z - A[:, 2]) / (C[:, 2] - A[:, 2]))[:, None]
        polys.append(shapely.polygons(np.stack([A, ab, ac] if k == 1 else [ab, B, C, ac], 1)[:, :, :2]))
    P = np.concatenate(polys) if polys else np.zeros(0, object)
    return P[shapely.area(P) > 1e-9] if len(P) else P


def mesh_silhouette(an, frame, z_lo, _cache=None):
    """Material above z_lo seen from the tool side, from the part mesh: the surfaces facing the tool, cut off at
    z_lo and projected. Pulled in by the mesh tolerance so that facets never over-clip an exact wall.

    It catches what one section misses: walls that lean out above the cutting level in tilted (3+2) frames.
    """
    import shapely
    import shapely.geometry

    from .geometry import MESH_DEFLECTION
    key = ("tri",) + _fkey(an.shape, frame)
    faces = _cache.get(key) if _cache is not None else None
    if faces is None:                                        # (triangles facing the tool, lowest z), highest first
        faces = []
        for f in an.faces:
            p, t = triangulation(f.face)
            if p is None or not len(t):
                continue
            T = frame.local(p)[t]
            nz = (T[:, 1, 0] - T[:, 0, 0]) * (T[:, 2, 1] - T[:, 0, 1]) - \
                 (T[:, 1, 1] - T[:, 0, 1]) * (T[:, 2, 0] - T[:, 0, 0])
            T = T[nz > 1e-9]
            if len(T):
                faces.append((T, float(T[:, :, 2].min())))
        faces.sort(key=lambda row: -row[1])
        faces = (faces, {0: shapely.Polygon()})              # {k: outline of the k highest faces}
        if _cache is not None:
            _cache[key] = faces
    faces, done = faces
    z = z_lo + 0.02
    k = sum(1 for _, lo in faces if lo > z)                  # these lie above the level entirely
    if k not in done:
        k0 = max(q for q in done if q < k)
        done[k] = shapely.union_all([done[k0], *(shapely.union_all(shapely.polygons(T[:, :, :2]), grid_size=1e-4)
                                                 for T, _ in faces[k0:k])]).simplify(0.001)
    P = [done[k]]
    for T, _ in faces[k:]:
        c = _above(T, z)
        if len(c):
            P.append(shapely.union_all(c, grid_size=1e-4))
    P = [g for g in P if not g.is_empty]
    if not P:
        return []
    g = shapely.union_all([p.simplify(0.001) for p in P]).buffer(0.002).buffer(-(MESH_DEFLECTION + 0.007), join_style="mitre")
    out = []
    for poly in getattr(g, "geoms", [g]):
        if poly.is_empty or poly.geom_type != "Polygon" or poly.area < 1e-3:
            continue
        poly = shapely.geometry.polygon.orient(poly.simplify(0.002), 1.0)
        out += [list(map(tuple, ring.coords))[:-1] for ring in (poly.exterior, *poly.interiors)]
    return out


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
    section at z_lo (walls at the cutting level stay exact) merged with the mesh outline of everything above z_lo.
    """
    regs = [_section_region(shape, frame, z_lo + 0.02, _cache)]
    if an is None:                                       # no mesh: fall back to sections every 2 mm
        k = int(math.floor(-z_lo / step - 1e-9))
        if k >= 0:
            regs.append(_above_grid(shape, frame, k, step, _cache))
    else:
        zq = math.floor(z_lo / 0.05) * 0.05           # lower → a little more material: on the safe side
        rk = ("rs",) + _fkey(shape, frame) + (round(zq, 2),)
        if _cache is not None and rk in _cache:
            regs.append(_cache[rk])
        else:
            rr = mesh_silhouette(an, frame, zq, _cache)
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
    clear: float | None = None                         # retract plane when the raw stock is higher than the part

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
        self.feed_len = self.rapid_len = 0.0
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
    cb = op.params.target_dia or d.get("counterbore_diameter") or op.tool.dia
    pts, w = _hole_points(an, frame, op.feature_ids[0], cb)
    path.warnings += w
    pts = _only_reachable(path, rc, frame, pts, cb / 2, an)
    depth, r, p = op.params.depth or d.get("counterbore_depth") or 0.0, op.tool.dia / 2, op.params
    floor_pts = []
    for fr in faces:
        if fr.kind == "plane" and fr.normal is not None and abs(float(np.dot(fr.normal, frame.R[2])) - 1) < 1e-4:
            for lp in face_polygons(fr.face):
                floor_pts += [frame.local(q) for q in lp]
    floors = _bore_ends(faces, frame, cb)
    for x, y, zt in pts:
        zb = next((lo for fx, fy, lo in floors if math.hypot(fx - x, fy - y) < 1e-3), zt - depth)
        path.add("rapid", [[x, y, clear], [x, y, max(zt + p.retract, 0.5)]])   # rapids stay above the part top
        path.add("plunge", [[x, y, zb]])
        fb = _forbidden(an, frame, zb, r, 0.0)
        ring = cb / 2 - r
        if ring > 0.02:                                      # cutter smaller than the spot face: open it up to size
            c = np.array([[x + ring * math.cos(a), y - ring * math.sin(a)] for a in np.linspace(0, 2 * math.pi, 49)])
            loop = np.vstack([[x, y], c, [x, y]])
            pieces = _clip_run(loop, fb) if fb else None
            if pieces is None:
                path.add("feed", [[*q, zb] for q in loop])
            else:
                path.warnings.append(f"{op.feature_ids[0]}: the circle out to Ø{cb:g} is limited by a neighbouring wall; "
                                     "check the remaining stock.")
                if len(pieces) and np.allclose(pieces[0][0], [x, y]):
                    path.add("feed", [[*q, zb] for q in pieces[0]] + [[*q, zb] for q in pieces[0][::-1]])
        if d.get("spot_face_open") and floor_pts:
            out = _open_exit(x, y, r, floor_pts, fb)
            if out is not None:
                path.add("feed", [[*out, zb]])
                path.add("rapid", [[*out, clear]])
                path.warnings.append(f"{op.feature_ids[0]}: open spot face – the cutter exits through the open side "
                                     f"after the plunge ({math.hypot(out[0] - x, out[1] - y):.2f} mm from the axis).")
                continue
        path.add("rapid", [[x, y, clear]])


def _open_exit(x, y, r, floor_pts, forbid):
    """End point of the exit through the open side of a spot face: towards the farthest floor point that the cutter
    reaches without touching a wall. None = it stays inside the bore (or no side is really open)."""
    c = np.array([x, y])
    far = sorted((np.asarray(q[:2], float) - c for q in floor_pts), key=lambda v: -float(v @ v))
    for v in far:
        dist = float(np.linalg.norm(v))
        if dist <= r + 0.05:
            return None
        e = c + v / dist * (dist + 0.5)
        if not forbid or _clip_run(np.array([c, e]), forbid) is None:
            return float(e[0]), float(e[1])
    return None


def _bore_ends(faces, frame, dia):
    """[(x, y, lowest z)] of the cylinders of this Ø that stand along the tool axis."""
    out = {}
    for fr in faces:
        if fr.kind != "cylinder" or fr.axis is None or fr.origin is None or abs(2 * fr.radius - dia) > 0.06:
            continue
        ax = np.asarray(fr.axis, float)
        if abs(ax @ frame.R[2]) < 0.9995:
            continue
        loc = [frame.local(np.asarray(fr.origin, float) + ax * t) for t in (fr.axial or (0.0, 0.0))]
        k = (round(float(loc[0][0]), 3), round(float(loc[0][1]), 3))
        lo = float(min(q[2] for q in loc))
        out[k] = min(out.get(k, lo), lo)
    return [(*k, v) for k, v in out.items()]


def _entry_z(faces, frame, x, y):
    """Top of the whole bore (all its steps) at x, y: hole depths are given from there."""
    z = [max(float(frame.local(np.asarray(fr.origin, float) + np.asarray(fr.axis, float) * t)[2])
             for t in (fr.axial or (0.0, 0.0)))
         for fr in faces if fr.kind == "cylinder" and fr.axis is not None and fr.origin is not None
         and abs(np.asarray(fr.axis, float) @ frame.R[2]) >= 0.9995
         and math.hypot(*(frame.local(np.asarray(fr.origin, float))[:2] - [x, y])) < 0.02]
    return max(z) if z else None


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
NO_PROTECT = {"stock_face", "stock_contour", "spot_face", "spot", "drill", "peck_drill", "ream", "chamfer", "helical_bore", "thread_mill", "engrave",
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
    new, changed, bad_entry, dropped, n_drop, n_helix = [], 0, 0, False, 0, 0
    for mv in path.moves:
        P = np.asarray(mv["p"], float)
        if dropped and new and mv["k"] != "feed":            # leave from where the tool really is
            P = np.vstack([new[-1]["p"][-1], P[1:]]) if len(P) > 1 else P
            mv = {"k": mv["k"], "p": P.tolist()}
        if mv["k"] == "plunge" and len(P) > 8:               # entry helix: keep it inside the free space
            Q = _fit_helix(P, _forbidden(an, frame, float(P[:, 2].min()), r, 0.0))
            if Q is not None:
                n_helix += 1
                dropped = True                               # the next cut re-enters at its own start
                if len(Q):
                    new.append({"k": "plunge", "p": Q.tolist()})
                continue
        elif mv["k"] == "plunge" and len(P) > 1 and P[-1][2] < P[0][2] - 1e-4:
            fb = _forbidden(an, frame, float(P[-1][2]), r, 0.0)
            if fb and inside(P[-1][:2], fb):                 # straight down into the finished part
                dropped, n_drop = True, n_drop + 1
                continue
        forced, dropped = dropped and mv["k"] == "feed", False
        if not forced and new and len(P) and np.linalg.norm(np.asarray(new[-1]["p"][-1], float) - P[0]) > 1e-6:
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
            if k > 0 or forced or np.linalg.norm(pc[0] - start) > 1e-6:
                last = new[-1]["p"][-1] if new else [pc[0][0], pc[0][1], clear]
                new.append({"k": "rapid", "p": [list(last), [last[0], last[1], clear], [pc[0][0], pc[0][1], clear],
                                                [pc[0][0], pc[0][1], 2.0]]})
                new.append({"k": "plunge", "p": [[pc[0][0], pc[0][1], 2.0], pc[0].tolist()]})
            new.append({"k": "feed", "p": pc.tolist()})
    if n_helix:
        path.moves = new
        path.warnings.append("Entry helix made smaller to stay clear of the finished walls.")
    if n_drop:
        path.moves = new
        if not any(m["k"] != "rapid" for m in new):
            path.moves = []
            path.warnings.append(f"The Ø{2 * r:g} cutter does not fit here without touching the finished part: no toolpath. "
                                 "Use a smaller cutter.")
            return path
        if not changed:
            path.warnings.append(f"Gouge protection: {n_drop} plunge(s) into the finished part were removed.")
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


def _fit_helix(P, forbid):
    """Entry helix scaled about its centre until it is clear of the forbidden region (None = fine as it is; empty =
    no room at all)."""
    E0, E1 = _edges(forbid)
    if not len(E0) or not _inside_nz(P[:, :2], E0, E1).any():
        return None
    turn = P[1:, :2]
    c = (turn.min(0) + turn.max(0)) / 2
    R = float(np.hypot(*(turn - c).T).max())
    if R < 1e-6 or _inside_nz(c, E0, E1)[0]:
        return np.zeros((0, 3))
    d = E1 - E0
    t = np.clip(((c - E0) * d).sum(1) / np.maximum((d * d).sum(1), 1e-12), 0, 1)
    free = float(np.hypot(*(E0 + d * t[:, None] - c).T).min()) - 0.02
    Q = P.copy()
    Q[:, :2] = c + (P[:, :2] - c) * max(0.0, min(1.0, free / R))
    return np.vstack([[Q[0][0], Q[0][1], P[0][2]], Q])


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


# ---------------- raw stock allowance ----------------
def _stock_face(path, frame, op, stock, clear):
    """Parallel passes over the raw stock above the part top, each entering and leaving outside the material."""
    import shapely
    r, p = op.tool.dia / 2, op.params
    top = stock.top_above(frame)
    if top < 0.02:
        path.warnings.append("No stock above the part top in this setup.")
        return
    q = frame.local(stock.mesh.pts)
    tri = q[stock.mesh.tris]
    tri = tri[tri[:, :, 2].max(1) > 0.01]                    # only what stands above the part top is faced
    P = shapely.polygons(tri[:, :, :2])
    P = P[shapely.area(P) > 1e-9]
    fp = shapely.union_all(P, grid_size=1e-4).buffer(0.05)
    x0, y0, x1, y1 = fp.bounds
    # passes run along the longer side
    lng = (x1 - x0) >= (y1 - y0)
    a0, a1, b0, b1 = (x0, x1, y0, y1) if lng else (y0, y1, x0, x1)
    ae = min(max(p.ae or 0.6 * op.tool.dia, 0.1 * op.tool.dia), 0.9 * op.tool.dia)
    n = max(1, math.ceil((b1 - b0) / ae - 1e-9))
    step = (b1 - b0) / n
    over = r + 2.0
    lines = []
    for i in range(n):
        b = b0 + (i + 1) * step - r                          # the cutter's leading edge sits on the pass limit
        band = shapely.box(a0 - 1, b - r, a1 + 1, b + r) if lng else shapely.box(b - r, a0 - 1, b + r, a1 + 1)
        hit = fp.intersection(band)
        if hit.is_empty:
            continue
        bx = hit.bounds
        s, e = (bx[0], bx[2]) if lng else (bx[1], bx[3])
        lines.append((b, s - over, e + over))
    at = (lambda a, b: (a, b)) if lng else (lambda a, b: (b, a))
    for z in _levels(top, 0.0, p.ap):
        for k, (b, s, e) in enumerate(lines):
            if k % 2:
                s, e = e, s
            if k == 0:
                path.add("rapid", [[*at(s, b), clear]])
                path.add("plunge", [[*at(s, b), z]])
            path.add("feed", [[*at(s, b), z], [*at(e, b), z]])
        last = path.moves[-1]["p"][-1]
        path.add("rapid", [[last[0], last[1], clear]])


def _stock_contour(path, frame, op, stock, part, clear):
    """Contour passes round the part outline from outside the stock inwards; the last one follows the outline."""
    import shapely
    import shapely.affinity

    from .geometry import MESH_DEFLECTION
    from .jobsetup import silhouette
    r, p = op.tool.dia / 2, op.params
    S = silhouette(part, frame.R)
    o2 = -(frame.origin @ frame.R.T)[:2]                     # silhouette is about the model origin: move to the frame
    S = shapely.affinity.translate(S, *o2)
    F = shapely.affinity.translate(silhouette(stock.mesh, frame.R), *o2)
    if S.geom_type != "Polygon":
        S = max(S.geoms, key=lambda g: g.area)
    S = shapely.Polygon(S.exterior).buffer(MESH_DEFLECTION)
    ae = min(max(p.ae or 0.3 * op.tool.dia, 0.05 * op.tool.dia), 0.9 * op.tool.dia)
    n = 1
    while n < 200 and F.difference(S.buffer(n * ae)).area > 0.01:      # passes until the outermost clears the stock
        n += 1
    lim = F.buffer(r + 1.0)                                  # follow the stock edge just outside it, never further
    rings = []
    for k in range(n - 1, -1, -1):
        g = S.buffer(r + k * ae)
        g = g.intersection(lim.union(S.buffer(r)))
        g = max(getattr(g, "geoms", [g]), key=lambda x: x.area)
        c = np.asarray(shapely.Polygon(g.exterior).simplify(0.004).exterior.coords)[:-1]
        if shapely.LinearRing(c).is_ccw:                     # climb: material on the left side of a clockwise path
            c = c[::-1]
        if not rings or shapely.LinearRing(c).hausdorff_distance(shapely.LinearRing(rings[-1])) > 0.02:
            rings.append(c)
    # start where the outer pass is clear of the stock
    d = shapely.distance(shapely.points(rings[0]), F)
    i0 = int(np.argmax(d))
    rings[0] = np.roll(rings[0], -i0, axis=0)
    if d[i0] < r + 0.2:                                      # the first ring is not clear anywhere: enter from outside
        a = rings[0][0]
        c = np.asarray(F.centroid.coords[0])
        u = (a - c) / max(np.linalg.norm(a - c), 1e-9)
        t = a
        while shapely.distance(shapely.Point(t), F) < r + 1.0:
            t = t + u * 0.5
        start = t
    else:
        start = rings[0][0]
    for i in range(1, len(rings)):                           # each ring starts nearest to where the last one ended
        j = int(np.argmin(np.hypot(*(rings[i] - rings[i - 1][0]).T)))
        rings[i] = np.roll(rings[i], -j, axis=0)
    zt = 0.0
    for z in _levels(zt, -(p.depth or 0.0), p.ap):
        path.add("rapid", [[*start, clear]])
        path.add("plunge", [[*start, z]])
        for c in rings:
            path.add("feed", [[*q, z] for q in c] + [[*c[0], z]])
        # leave the wall square to it before the retract
        a, b = rings[-1][0], rings[-1][1]
        t = (b - a) / max(np.linalg.norm(b - a), 1e-9)
        out = a + np.array([-t[1], t[0]]) * 1.0
        if S.exterior.distance(shapely.Point(out)) < r:
            out = a - np.array([-t[1], t[0]]) * 1.0
        path.add("feed", [[*out, z]])
        path.add("rapid", [[*out, clear]])


def generate(an, plan, job=None) -> dict[str, OpPath]:
    """Toolpaths for every operation of the plan (Operation.kind decides the strategy). job: jobsetup.Resolved, needed
    by the operations that remove raw stock."""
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
                if op.kind in ("stock_face", "stock_contour"):
                    if job is None:
                        path.warnings.append("No job setup: the stock is not known.")
                    elif op.kind == "stock_face":
                        _stock_face(path, frame, op, job.stock, clear)
                    else:
                        _stock_contour(path, frame, op, job.stock, job.part, clear)
                elif op.kind in ("spot", "drill", "peck_drill", "ream"):
                    fdims = next((x.dims for x in an.features if x.id == op.feature_ids[0]), {})
                    pts, w = _hole_points(an, frame, op.feature_ids[0], fdims.get("diameter"))
                    path.warnings += w
                    pts = _only_reachable(path, rc, frame, pts, (fdims.get("diameter") or op.tool.dia) / 2, an)
                    depth = p.depth or 0
                    g = {"spot": 81, "drill": 81, "peck_drill": 83, "ream": 85}[op.kind]
                    _, hf = _feature_faces(an, op.feature_ids[0])
                    faced = any(o.kind in ("spot_face", "helical_bore") and set(o.feature_ids) & set(op.feature_ids)
                                for o in sp.operations[:next((i for i, o in enumerate(sp.operations) if o.id == op.id), 0)])
                    rows = []
                    for x, y, zt in pts:                     # depth counts from the mouth of the whole hole
                        top = _entry_z(hf, frame, x, y)
                        top = zt if top is None else max(top, zt)
                        start = zt if faced else top         # an earlier spot face already opened it down to there
                        rows.append([x, y, start, (start if op.kind == "spot" else top) - depth])
                    path.cycle = {"g": g, "points": rows, "q": p.peck, "r": p.retract}
                    for x, y, zt, zb in rows:
                        path.add("rapid", [[x, y, clear], [x, y, zt + p.retract]])
                        path.add("plunge", [[x, y, zb]])
                        path.add("rapid", [[x, y, zt + p.retract], [x, y, clear]])
                elif op.kind == "spot_face":
                    _spot_face(path, an, frame, op, rc, clear)
                elif op.kind in ("helical_bore", "thread_mill"):
                    f = next((x for x in an.features if x.id == op.feature_ids[0]), None)
                    pts, w = _hole_points(an, frame, op.feature_ids[0], p.target_dia if op.kind == "helical_bore" else None)
                    path.warnings += w
                    d = f.dims if f else {}
                    pts = _only_reachable(path, rc, frame, pts, (d.get("diameter") or op.tool.dia) / 2, an)
                    if op.kind == "helical_bore":
                        R = (p.target_dia or d.get("counterbore_diameter") or d.get("diameter") or op.tool.dia) / 2
                        floors = _bore_ends(_feature_faces(an, op.feature_ids[0])[1], frame, 2 * R)
                        dep = d.get("counterbore_depth") or p.depth or 0
                    else:
                        m = re.search(r"M\s*(\d+(?:\.\d+)?)\s*[Xx×]\s*(\d+(?:\.\d+)?)", str(d.get("thread") or ""))
                        R = float(m.group(1)) / 2 if m else (d.get("diameter") or op.tool.dia) / 2
                        dep = d.get("length") or 0
                    for x, y, zt in pts:
                        rr = max(R - r, 0.0)
                        if op.kind == "helical_bore":
                            zf = next((lo for fx, fy, lo in floors if math.hypot(fx - x, fy - y) < 1e-3), None)
                            dep = zt - zf if zf is not None and zf < zt else dep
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
