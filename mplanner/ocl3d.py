"""3D finishing with OpenCAMLib (LGPL-2.1, used as an unmodified, separately installed library).

Drop-cutter raster (zig-zag parallel finishing) over a freeform feature: every cutter location is computed
against the whole part mesh, so the tool cannot gouge any face, not only the feature it finishes.

OpenCAMLib ships wheels up to Python 3.11; without it the caller falls back to the 2.5D contour approximation.
"""
from __future__ import annotations

import math

import numpy as np

from .geometry import triangulation

try:  # pragma: no cover - availability depends on the Python version
    from opencamlib import ocl as _ocl
except Exception:  # noqa: BLE001
    _ocl = None

LAST_STEP: dict = {}         # op_id → stepover used (for reports and tests)
STEEP_DEG = 50.0             # surfaces steeper than this get a Z-level pass
STEEP_SHARE = 0.15           # … when at least this share of the feature's area is steep


def available() -> bool:
    return _ocl is not None


def scallop(dia: float, stepover: float) -> float:
    """Scallop height of a ball nose (mm) on a flat surface for a given stepover."""
    r = dia / 2
    return r - math.sqrt(max(r * r - (stepover / 2) ** 2, 0.0))


def part_surface(an, frame, _cache=None):
    """OpenCAMLib triangle surface of the whole part in the setup frame (cached per frame)."""
    key = ("ocl",) + (id(an.shape), tuple(np.round(frame.R.ravel(), 6)), tuple(np.round(frame.origin, 4)))
    if _cache is not None and key in _cache:
        return _cache[key]
    s = _ocl.STLSurf()
    for f in an.faces:
        pts, tris = triangulation(f.face)
        if pts is None:
            continue
        P = frame.local(pts)
        for a, b, c in tris:
            s.addTriangle(_ocl.Triangle(_ocl.Point(*P[a]), _ocl.Point(*P[b]), _ocl.Point(*P[c])))
    if _cache is not None:
        _cache[key] = s
    return s


def cutter(tool):
    d = float(tool.dia)
    L = float(tool.flute_length or 3 * d) + 20.0
    t = (tool.type or "").lower()
    if "ball" in t:
        return _ocl.BallCutter(d, L)
    if (tool.corner_r or 0) > 0:
        return _ocl.BullCutter(d, float(tool.corner_r), L)
    return _ocl.CylCutter(d, L)


def raster(an, frame, region, tool, stepover, z_floor, angle_deg=0.0, sampling=None, _cache=None):
    """Zig-zag drop-cutter passes over a local-XY box region = (x0, y0, x1, y1).

    Returns polylines (lists of local [x, y, z] tool-tip points). Locations where the tool would drop
    below z_floor (off the part) split the passes.
    """
    surf = part_surface(an, frame, _cache)
    cut = cutter(tool)
    x0, y0, x1, y1 = region
    a = math.radians(angle_deg)
    u, v = np.array([math.cos(a), math.sin(a)]), np.array([-math.sin(a), math.cos(a)])
    corners = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
    su, sv = corners @ u, corners @ v
    n = max(1, int(math.ceil((sv.max() - sv.min()) / stepover)))
    zf = z_floor - 1.0          # the adaptive drop-cutter starts from the path's own z: put it below the part
    path = _ocl.Path()
    prev = None
    for i in range(n + 1):
        off = sv.min() + i * (sv.max() - sv.min()) / n
        p0, p1 = su.min() * u + off * v, su.max() * u + off * v
        if i % 2:
            p0, p1 = p1, p0
        if prev is not None:
            path.append(_ocl.Line(_ocl.Point(prev[0], prev[1], zf), _ocl.Point(p0[0], p0[1], zf)))
        path.append(_ocl.Line(_ocl.Point(p0[0], p0[1], zf), _ocl.Point(p1[0], p1[1], zf)))
        prev = p1
    apdc = _ocl.AdaptivePathDropCutter()
    apdc.setSTL(surf)
    apdc.setCutter(cut)
    apdc.setSampling(sampling or max(min(stepover, tool.dia / 8), 0.05))
    apdc.setMinSampling(0.01)
    apdc.setZ(zf)
    apdc.setPath(path)
    apdc.run()
    out, cur = [], []
    for p in apdc.getCLPoints():
        inside = x0 - 1e-6 <= p.x <= x1 + 1e-6 and y0 - 1e-6 <= p.y <= y1 + 1e-6
        if p.z < z_floor - 0.01 or not inside:
            if len(cur) > 1:
                out.append(cur)
            cur = []
            continue
        cur.append([p.x, p.y, p.z])
    if len(cur) > 1:
        out.append(cur)
    return out


def steep_share(an, frame, fids) -> float:
    """Share of the features' surface area steeper than STEEP_DEG in the setup frame."""
    from .camgeo import _feature_faces

    tot = steep = 0.0
    c = math.cos(math.radians(STEEP_DEG))
    for fid in fids:
        _, faces = _feature_faces(an, fid)
        for fr in faces:
            pts, tris = triangulation(fr.face)
            if pts is None or not len(tris):
                continue
            P = frame.local(pts)
            n = np.cross(P[tris[:, 1]] - P[tris[:, 0]], P[tris[:, 2]] - P[tris[:, 0]])
            a = np.linalg.norm(n, axis=1)
            ok = a > 1e-12
            nz = np.abs(n[ok, 2]) / a[ok]
            tot += float(a[ok].sum())
            steep += float(a[ok][nz < c].sum())
    return steep / tot if tot > 0 else 0.0


def waterline(an, frame, region, tool, z_levels, sampling=None, _cache=None):
    """Constant-Z loops (tool tip) around the part at each level, kept inside the region box."""
    surf = part_surface(an, frame, _cache)
    cut = cutter(tool)
    x0, y0, x1, y1 = region
    out = []
    for z in z_levels:
        w = _ocl.Waterline()
        w.setSTL(surf)
        w.setCutter(cut)
        w.setZ(float(z))
        w.setSampling(sampling or max(min(tool.dia / 10, 0.25), 0.03))
        w.run()
        for loop in w.getLoops():
            cur = []
            for p in list(loop) + list(loop[:1]):
                if x0 <= p.x <= x1 and y0 <= p.y <= y1:
                    cur.append([p.x, p.y, float(z)])
                elif cur:
                    if len(cur) > 1:
                        out.append(cur)
                    cur = []
            if len(cur) > 1:
                out.append(cur)
    return out


def ball_finish(path, an, frame, op, region, z_lo, clear, _cache=None):
    """Fill an OpPath with a gouge-free 3D raster over the region; returns False if nothing could be made."""
    st = float(op.params.ae or 0.1 * op.tool.dia)
    LAST_STEP[op.id] = st
    runs = raster(an, frame, region, op.tool, st, z_lo - 0.5, _cache=_cache)
    if not runs:
        return False
    for rn in runs:
        x, y, z = rn[0]
        path.add("rapid", [[x, y, clear], [x, y, max(z + 2.0, 2.0)]])
        path.add("plunge", [[x, y, z]])
        path.add("feed", rn)
        path.add("rapid", [[rn[-1][0], rn[-1][1], clear]])
    share = steep_share(an, frame, op.feature_ids)
    msg = (f"3D finish: OpenCAMLib drop-cutter raster against the whole part, stepover {st:.3f} mm "
           f"(scallop ≈ {1000 * scallop(op.tool.dia, st):.1f} µm on flat areas)")
    if share >= STEEP_SHARE:
        top = min(0.0, max(p[2] for rn in runs for p in rn))
        n = max(1, int(math.ceil((top - z_lo) / st)))
        levels = [top - (top - z_lo) * k / n for k in range(1, n + 1)]
        loops = waterline(an, frame, region, op.tool, levels, _cache=_cache)
        for lp in loops:
            x, y, z = lp[0]
            path.add("rapid", [[x, y, clear], [x, y, 2.0]])
            path.add("plunge", [[x, y, z]])
            path.add("feed", lp)
            path.add("rapid", [[lp[-1][0], lp[-1][1], clear]])
        msg += (f"; plus a Z-level pass on the steep walls ({100 * share:.0f}% of the surface is steeper than "
                f"{STEEP_DEG:.0f}°), {len(levels)} levels at {(top - z_lo) / n:.3f} mm stepdown (same scallop).")
    else:
        msg += "; no steep walls, so no constant-Z pass is needed."
    path.warnings.append(msg)
    return True
