"""Machining feature recognition on the B-rep face table.

Every feature carries real dimensions taken from the geometry and the ids of
the faces it is made of, so the viewer can highlight exactly those faces.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field

import numpy as np

from .drawing import Callouts
from .geometry import adjacency, FaceRec, RayCaster, bounding_box, face_table

PRINCIPAL = [np.array(v, float) for v in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))]
TAP_DRILL = {"M2": 1.6, "M2.5": 2.05, "M3": 2.5, "M4": 3.3, "M5": 4.2, "M6": 5.0, "M8": 6.8, "M10": 8.5,
             "M12": 10.2, "M14": 12.0, "M16": 14.0, "M20": 17.5}
SLOT_MAX_WIDTH = 6.0
PREFIX = {"hole": "H", "taper": "TP", "slot": "S", "floor": "FL", "inclined_floor": "IF", "undercut": "UC",
          "chamfer": "CH", "concave_radius": "RC", "convex_radius": "RV", "angled_face": "AF", "face": "FC",
          "wall": "WL", "freeform": "FF", "marking": "MK"}
MARK_DEPTH = 0.25  # engraving / laser-etch depth limit (mm)


@dataclass
class Feature:
    id: str
    kind: str
    label: str
    dims: dict
    face_ids: list
    qty: int = 1
    approach: tuple = (0.0, 1.0, 0.0)
    axis: tuple | None = None
    notes: list = field(default_factory=list)

    def to_dict(self):
        d = asdict(self)
        d["approach"] = [round(v, 4) for v in self.approach]
        d["axis"] = [round(v, 4) for v in self.axis] if self.axis else None
        return d


def _unit(v):
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def _canon(v):
    """Direction with a sign convention, so +a and -a give the same key."""
    v = _unit(v)
    for c in v:
        if abs(c) > 1e-6:
            return v if c > 0 else -v
    return v


def tilt_from_principal(v) -> float:
    v = _unit(v)
    return float(min(math.degrees(math.acos(min(1.0, abs(float(v @ p))))) for p in PRINCIPAL[::2]))


def nearest_principal(v):
    v = _unit(v)
    return max(PRINCIPAL, key=lambda p: float(v @ p))


# ------------------------------------------------------------------ holes / tapers
def _hole_chains(faces):
    revolved = [f for f in faces if f.kind in ("cylinder", "cone") and f.concave and (
        f.kind == "cone" or (f.span_deg or 0) >= 175)]
    groups = []
    for f in revolved:
        a = _canon(f.axis)
        o = np.array(f.origin)
        for g in groups:
            if abs(float(a @ g["axis"])) > 0.9999:
                d = o - g["origin"]
                if np.linalg.norm(d - (d @ g["axis"]) * g["axis"]) < 0.02:
                    g["faces"].append(f)
                    break
        else:
            groups.append({"axis": a, "origin": o, "faces": [f]})
    return groups


def _seg_t(f, axis, origin):
    """Axial extent of face f measured along the chain axis from the chain origin."""
    off = float((np.array(f.origin) - origin) @ axis)
    sgn = 1.0 if float(np.array(f.axis) @ axis) > 0 else -1.0
    a, b = f.axial
    lo, hi = sorted((off + sgn * a, off + sgn * b))
    return lo, hi


def _classify_chain(g, rc: RayCaster, callouts: Callouts):
    axis, origin = g["axis"], g["origin"]
    cones = [f for f in g["faces"] if f.kind == "cone"]
    cyls = [f for f in g["faces"] if f.kind == "cylinder"]
    if any(c.semi_angle_deg < 10 for c in cones) and not cyls:
        taper = max((c for c in cones if c.semi_angle_deg < 10), key=lambda c: c.area)
        lo, hi = _seg_t(taper, axis, origin)
        dims = {"included_deg": round(2 * taper.semi_angle_deg, 2), "d_max": round(2 * taper.rmax, 3),
                "d_min": round(2 * taper.rmin, 3), "length": round(hi - lo, 3)}
        return "taper", dims, axis
    if not cyls:
        return None
    segs = sorted(((*_seg_t(f, axis, origin), f) for f in cyls), key=lambda s: s[0])
    t0, t1 = min(s[0] for s in segs), max(s[1] for s in segs)
    dia_main = min(2 * s[2].radius for s in segs)

    # a cone running to a point at the end of the bore is a drill point: that end is closed, however long the tip is
    tips = [tt for c in cones if c.rmin is not None and c.rmin < 0.05 * dia_main and c.semi_angle_deg > 40
            for tt in _seg_t(c, axis, origin)]

    def open_end(t, direction):
        if any(abs(tt - t) < 0.05 for tt in tips):
            return False
        p = origin + axis * t - direction * 0.2  # just inside the hole
        h = rc.hit(p, direction)
        return h is None or h[0] > 0.6

    open_lo, open_hi = open_end(t0, -axis), open_end(t1, axis)
    through = open_lo and open_hi
    big = [s for s in segs if 2 * s[2].radius > dia_main + 0.05]
    dims = {"diameter": round(dia_main, 3), "through": bool(through), "length": round(t1 - t0, 3)}
    # entry: the open end carrying the counterbore, else the open end whose outward direction points most "up"
    if big:
        b_lo, b_hi = min(s[0] for s in big), max(s[1] for s in big)
        at_hi = abs(b_hi - t1) < abs(b_lo - t0)
        entry_dir = axis if at_hi else -axis
        dims["counterbore_diameter"] = round(max(2 * s[2].radius for s in big), 3)
        # depth measured from the entry face: include any entry chamfer cone length
        span_hi, span_lo = t1, t0
        for c in cones:
            clo, chi = _seg_t(c, axis, origin)
            span_hi, span_lo = max(span_hi, chi), min(span_lo, clo)
        cb_depth = (span_hi - b_lo) if at_hi else (b_hi - span_lo)
        floor = _cbore_floor_depth(g, axis, origin, at_hi, b_lo, b_hi, span_hi, span_lo)
        dims["counterbore_depth"] = round(floor if floor else cb_depth, 3)
        dims["counterbore_partial"] = any((s[2].span_deg or 360) < 359 for s in big)
    else:
        cands = []
        if open_hi:
            cands.append(axis)
        if open_lo:
            cands.append(-axis)
        entry_dir = max(cands, key=lambda v: float(v @ np.array([0.2, 1.0, 0.1]))) if cands else axis
    dims["tilt_deg"] = round(tilt_from_principal(axis), 2)
    dims["l_over_d"] = round(dims["length"] / dia_main, 2)
    steps = _hole_steps(segs, cones, axis, origin, entry_dir, t0, t1, through)
    if len(steps) > 1:
        dims["steps"] = steps
        dims["reverse_step"] = any(steps[i]["depth"] > steps[i - 1]["depth"] + 0.05 and
                                   steps[i]["dia"] > steps[i - 1]["dia"] for i in range(1, len(steps)))
    dims["interrupted"] = any((s[2].span_deg or 360) < 359 for s in segs if abs(2 * s[2].radius - dia_main) < 0.01)
    dims["toleranced"] = any(abs(dia_main - t) < 0.006 for t in callouts.toleranced)
    if dims["toleranced"]:
        dims["tolerance"] = callouts.tolerance.get(f"{min(callouts.toleranced, key=lambda t: abs(t - dia_main)):.2f}")
    thread = None
    if not dims["toleranced"]:
        for m in sorted(callouts.threads):
            if m in TAP_DRILL and abs(TAP_DRILL[m] - dia_main) < 0.06:
                thread = m
    dims["thread"] = thread
    for c in cones:
        inc = 2 * c.semi_angle_deg
        if 110 <= inc <= 125:
            dims["drill_point_deg"] = round(inc, 1)
        elif 80 <= inc <= 100:
            dims.setdefault("chamfers", []).append(round(c.rmax - c.rmin, 3))
    return "hole", dims, entry_dir


def _hole_steps(segs, cones, axis, origin, entry_dir, t0, t1, through):
    """Concentric steps measured from the entry: [{dia, depth, flat, bottom}], smallest Ø first.

    depth = distance from the entry face to the bottom of that Ø; flat = a flat (180°) shoulder at the bottom
    rather than a cone; bottom of the smallest Ø = "through" or "point".
    """
    at_hi = float(np.asarray(entry_dir) @ axis) > 0
    t_entry = t1 if at_hi else t0
    by = {}
    for lo, hi, f in segs:
        d = round(2 * f.radius, 3)
        key = next((k for k in by if abs(k - d) < 0.05), d)
        far = (t_entry - lo) if at_hi else (hi - t_entry)
        near = (t_entry - hi) if at_hi else (lo - t_entry)
        cur = by.get(key)
        by[key] = (max(far, cur[0]) if cur else far, min(near, cur[1]) if cur else near)
    out = []
    for d in sorted(by):
        far, _near = by[d]
        bottom_t = t_entry - far if at_hi else t_entry + far
        cone_at = any(min(abs(c_lo - bottom_t), abs(c_hi - bottom_t)) < 0.05
                      for c_lo, c_hi in (_seg_t(c, axis, origin) for c in cones))
        out.append({"dia": d, "depth": round(far, 3), "flat": not cone_at})
    if out:
        out[0]["bottom"] = "through" if through else "point"
        out[0]["flat"] = False
    return out


def _attach_hole_planes(g, dims, entry, ids, faces, adj, used):
    """Planes that belong to a hole: counterbore / spot-face floors and the entry plane around the mouth.

    A floor is a plane square to the axis that touches the counterbore wall (shared edge) or whose centre lies
    inside the counterbore. A spot face that breaks out to the side (open) has a floor that reaches outside the
    counterbore circle; it still belongs to the hole, and machining it must start before the drill. The entry
    plane is the plane the hole opens onto: its angle to the axis tells whether the drill meets a square face.
    """
    axis, origin = g["axis"], g["origin"]
    by = {f.id: f for f in faces}
    chain = {f.id for f in g["faces"]}
    cyls = [f for f in g["faces"] if f.kind == "cylinder"]
    r_main = dims["diameter"] / 2
    r_cb = dims.get("counterbore_diameter", 0) / 2
    big = {f.id for f in cyls if f.radius > r_main + 0.025}
    ends = [_seg_t(x, axis, origin) for x in g["faces"]]
    at_hi = float(entry @ axis) > 0
    t_end = max(e[1] for e in ends) if at_hi else min(e[0] for e in ends)
    floor_open = False
    if r_cb:
        for f in faces:
            if f.kind != "plane" or f.id in chain or abs(abs(float(np.array(f.normal) @ axis)) - 1) > 1e-6:
                continue
            d = np.array(f.centre) - origin
            radial = np.linalg.norm(d - (d @ axis) * axis)
            touches = bool(adj.get(f.id, set()) & big)
            inside = radial < r_cb + 1e-3 and f.area < math.pi * (r_cb + 1e-3) ** 2
            if not (touches or inside) or f.id in used or abs(t_end - float(d @ axis)) < 0.05:
                continue   # the plane at the mouth itself is the entry face, not a floor
            ids.append(f.id)
            dims["counterbore_depth"] = round(abs(t_end - float(d @ axis)), 3)
            # does the floor reach outside the counterbore circle? (its bbox corners, projected on the plane)
            pts = np.array([[f.bbox[i], f.bbox[j], f.bbox[k]] for i in (0, 3) for j in (1, 4) for k in (2, 5)])
            rel = pts - origin
            rr = np.linalg.norm(rel - np.outer(rel @ axis, axis), axis=1)
            if f.area > math.pi * r_cb ** 2 + 0.05 or (touches and not inside and rr.min() > r_cb + 0.05):
                floor_open = True
        dims["spot_face_open"] = bool(dims.get("counterbore_partial") or floor_open)
    # entry plane: the largest plane touching the mouth wall (counterbore if any, else the hole), not a floor
    mouth = [f for f in cyls if (f.id in big) == bool(big)]
    cands = [by[i] for f in mouth for i in adj.get(f.id, ()) if by[i].kind == "plane" and i not in ids and i not in chain
             and float(np.array(by[i].normal) @ entry) > 0.05]
    if cands:
        # the face the hole opens onto passes through the mouth centre (an open spot face also touches others)
        mouth_pt = origin + axis * t_end
        ep = min(cands, key=lambda f: (round(abs(float((mouth_pt - np.array(f.centre)) @ np.array(f.normal))), 2),
                                       -f.area))
        ang = math.degrees(math.acos(min(1.0, abs(float(np.array(ep.normal) @ axis)))))
        dims["entry_plane"] = {"face": ep.id, "normal": [round(float(v), 4) for v in ep.normal],
                               "angle_deg": round(ang, 2)}


def _cbore_floor_depth(g, axis, origin, at_hi, b_lo, b_hi, span_hi, span_lo):
    return None  # floor planes are located by the caller; the axial span is exact for flat-bottom counterbores


# ------------------------------------------------------------------ main
def analyze_features(shape, callouts: Callouts | None = None, faces: list[FaceRec] | None = None) -> list[Feature]:
    callouts = callouts or Callouts()
    faces = faces if faces is not None else face_table(shape)
    rc = RayCaster(shape)
    bb = bounding_box(shape)
    adj = adjacency(shape)
    used = set()
    raw = []  # (kind, dims, face_ids, approach, axis)

    # holes and tapers
    for g in _hole_chains(faces):
        res = _classify_chain(g, rc, callouts)
        if not res:
            continue
        kind, dims, entry = res
        ids = [f.id for f in g["faces"]]
        if kind == "hole":
            _attach_hole_planes(g, dims, entry, ids, faces, adj, used)
        used.update(ids)
        raw.append((kind, dims, ids, tuple(entry), tuple(g["axis"])))

    planes = [f for f in faces if f.kind == "plane" and f.id not in used]

    # slots: opposed planes facing each other across a narrow gap (paired by ray)
    slot_groups = {}
    slot_faces = set()
    by_id = {f.id: f for f in faces}
    for f in planes:
        h = rc.hit(f.centre, f.normal)
        if not h or h[0] > SLOT_MAX_WIDTH:
            continue
        o = by_id[h[1]]
        if o.kind != "plane" or float(np.array(o.normal) @ np.array(f.normal)) > -0.999:
            continue
        n = _canon(f.normal)
        offs = sorted((round(float(np.array(f.centre) @ n), 2), round(float(np.array(o.centre) @ n), 2)))
        key = (tuple(np.round(n, 3)), offs[0], offs[1])
        grp = slot_groups.setdefault(key, {"width": h[0], "faces": set(), "normal": n})
        grp["faces"].update((f.id, o.id))
        slot_faces.update((f.id, o.id))
    for key, grp in slot_groups.items():
        fs = [by_id[i] for i in grp["faces"]]
        pts = np.array([p for x in fs for p in (x.bbox[:3], x.bbox[3:])])
        ext = pts.max(0) - pts.min(0)
        n = grp["normal"]
        in_plane = sorted([float(e) for e, c in zip(ext, np.abs(n)) if c < 0.9] or [0.0], reverse=True)
        appr = _slot_approach(fs, n, rc)
        if appr is None:  # enclosed gap: the face hidden under material is an undercut
            for x in fs:
                raw.append(("undercut", {"height": round(grp["width"], 3), "facing": [round(v, 3) for v in x.normal]},
                            [x.id], tuple(-np.array(x.normal)), None))
            continue
        dims = {"width": round(grp["width"], 3), "length": round(in_plane[0], 2),
                "depth": round(in_plane[1] if len(in_plane) > 1 else 0.0, 2),
                "plane_angle_deg": round(90 - math.degrees(math.acos(min(1, abs(float(n[1]))))), 2),
                "tilt_deg": round(tilt_from_principal(n), 2),
                "toleranced": any(abs(grp["width"] - t) < 0.006 for t in callouts.toleranced)}
        raw.append(("slot", dims, sorted(grp["faces"]), tuple(appr), tuple(n)))
    used |= slot_faces

    # planar faces: faces, floors, inclined floors, undercuts, chamfers, walls
    top = {tuple(p): max(float(np.array(c) @ p) for c in (bb[:3], bb[3:], (bb[0], bb[1], bb[5]), (bb[3], bb[4], bb[2]),
                                                          (bb[0], bb[4], bb[2]), (bb[3], bb[1], bb[5]),
                                                          (bb[0], bb[4], bb[5]), (bb[3], bb[1], bb[2]))) for p in PRINCIPAL}
    for f in planes:
        if f.id in used:
            continue
        n = np.array(f.normal)
        tilt = tilt_from_principal(n)
        accessible = _accessible(f, rc)
        if not accessible:
            down = rc.hit(f.centre, n)
            if not down or down[0] > 10.0:  # hidden across a wide gap: not a cutter undercut, flag for review
                raw.append(("wall", {"facing": [round(v, 3) for v in n], "hidden": True}, [f.id], tuple(n), None))
                continue
            raw.append(("undercut", {"height": round(down[0], 3) if down else 0.0,
                                     "facing": [round(v, 3) for v in n]}, [f.id], tuple(-n), None))
            continue
        if tilt < 0.5:
            p = nearest_principal(n)
            lvl = float(np.array(f.centre) @ p)
            depth = top[tuple(p)] - lvl
            if depth < 0.02:
                raw.append(("face", {"facing": [round(v) for v in p]}, [f.id], tuple(p), None))
            elif _faces_up_open(f, rc):
                raw.append(("floor", {"depth": round(depth, 3), "facing": [round(v) for v in p]}, [f.id], tuple(p), None))
            else:
                raw.append(("wall", {"facing": [round(v) for v in p]}, [f.id], tuple(p), None))
        elif abs(tilt - 45) < 1.0 and min(e for e in np.array(f.bbox[3:]) - np.array(f.bbox[:3]) if e > 1e-6) < 2.5 \
                and f.area < 40:
            raw.append(("chamfer", {"angle_deg": 45.0}, [f.id], tuple(n), None))
        elif tilt <= 30 and _faces_up_open(f, rc):
            raw.append(("inclined_floor", {"angle_deg": round(tilt, 2), "normal": [round(float(v), 4) for v in n],
                                           "area": round(f.area, 2)}, [f.id], tuple(n), None))
        else:
            raw.append(("angled_face", {"angle_deg": round(tilt, 2), "normal": [round(float(v), 4) for v in n],
                                        "area": round(f.area, 2)}, [f.id], tuple(n), None))

    # non-hole revolved faces
    for f in faces:
        if f.id in used or f.kind not in ("cylinder", "cone", "torus"):
            continue
        if f.kind == "cone":
            raw.append(("chamfer", {"size": round(f.rmax - f.rmin, 3), "included_deg": round(2 * f.semi_angle_deg, 1)},
                        [f.id], tuple(f.axis), tuple(f.axis)))
        elif f.kind == "cylinder":
            kind = "concave_radius" if f.concave else "convex_radius"
            raw.append((kind, {"radius": round(f.radius, 3), "tilt_deg": round(tilt_from_principal(f.axis), 2)},
                        [f.id], tuple(_canon(f.axis)), tuple(_canon(f.axis))))
        else:
            raw.append(("concave_radius" if f.concave else "convex_radius", {"radius": round(f.radius, 3), "torus": True},
                        [f.id], tuple(f.axis), tuple(f.axis)))
    for f in faces:
        if f.kind == "free" and f.id not in used:
            raw.append(("freeform", {}, [f.id], (0.0, 1.0, 0.0), None))

    return _group(_markings(raw, by_id), {f.id: f.bbox for f in faces})


def _markings(raw, by_id):
    """Fold shallow engraving / laser-etch geometry into one 'marking' feature."""
    keep, marks, depth = [], [], 0.0
    for kind, dims, ids, appr, axis in raw:
        area = sum(by_id[i].area for i in ids)
        ext = max(max(by_id[i].bbox[3] - by_id[i].bbox[0], by_id[i].bbox[4] - by_id[i].bbox[1],
                      by_id[i].bbox[5] - by_id[i].bbox[2]) for i in ids)
        mark = ((kind == "slot" and (dims["depth"] <= MARK_DEPTH or dims["width"] < 0.45))
                or (kind == "floor" and dims["depth"] < MARK_DEPTH)
                or (kind == "undercut" and area < 3.0)
                or (kind == "freeform" and ext < 3.0))
        if mark:
            marks.extend(ids)
            depth = max(depth, dims.get("depth", 0.0) if kind == "floor" else 0.0)
        else:
            keep.append((kind, dims, ids, appr, axis))
    if marks:
        keep.append(("marking", {"faces": len(marks), "depth": round(depth, 3)}, sorted(set(marks)), (0.0, 1.0, 0.0), None))
    return keep


def _accessible(f: FaceRec, rc: RayCaster) -> bool:
    """A planar face can be reached if, from just off its surface, a straight line along at least one
    principal direction it does not face away from leaves the part."""
    n = np.array(f.normal)
    p = np.array(f.centre) + n * 0.05
    for d in PRINCIPAL:
        if float(n @ d) < -0.01:
            continue
        if rc.hit(p, d, eps=0.0) is None:
            return True
    return False


def _faces_up_open(f: FaceRec, rc: RayCaster) -> bool:
    return rc.hit(f.centre, f.normal) is None


def _slot_approach(fs, n, rc):
    """The open direction along which a slot is entered: a principal direction, perpendicular to the slot
    normal, that leaves the part from just off BOTH walls. None means the gap is enclosed (an undercut)."""
    best = None
    for p in PRINCIPAL:
        d = p - float(p @ n) * n
        if np.linalg.norm(d) < 0.3:
            continue
        d = d / np.linalg.norm(d)
        ok = all(rc.hit(np.array(x.centre) + np.array(x.normal) * 0.05, d, eps=0.0) is None for x in fs)
        if ok and (best is None or d[1] > best[1]):
            best = d
    return best


def _gkey(kind, dims, approach):
    keep = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in dims.items()
            if k not in ("facing", "bbox", "entry_plane", "area")}
    if kind in ("hole", "taper"):
        ep = dims.get("entry_plane")
        # same size, same tool axis (signed: a mirrored hole needs another setup), same entry angle
        return (kind, tuple(sorted((k, str(v)) for k, v in keep.items())), tuple(np.round(approach, 2) + 0.0),
                round(ep["angle_deg"], 0) if ep else None)
    if kind in ("concave_radius", "convex_radius", "chamfer"):
        return (kind, tuple(sorted((k, str(v)) for k, v in keep.items())))
    if kind == "undercut":
        return (kind, round(dims["height"], 2))
    if kind in ("face", "wall", "floor"):
        return (kind, tuple(dims.get("facing", [])), round(dims.get("depth", 0), 2))
    if kind in ("inclined_floor", "angled_face"):
        # one feature per plane orientation: faces at the same angle but facing different ways need different
        # tool axes, so they are never grouped together
        return (kind, round(dims["angle_deg"], 1), tuple(round(float(v), 2) for v in dims.get("normal", approach)))
    if kind in ("freeform", "marking"):
        return (kind,)
    return None  # slots stay individual


def _label(kind, dims, qty):
    q = f"{qty}× " if qty > 1 else ""
    if kind == "hole":
        if dims.get("thread"):
            base = f"{dims['thread']} thread (tap drill Ø{dims['diameter']:.2f})"
        else:
            base = f"Ø{dims['diameter']:.2f} {'through' if dims['through'] else 'blind'} hole"
        if "counterbore_diameter" in dims:
            base += f" + Ø{dims['counterbore_diameter']:.2f} ↓{dims['counterbore_depth']:.2f}"
        if dims["tilt_deg"] > 0.5:
            base += f", {dims['tilt_deg']:.0f}° oblique"
        return q + base
    if kind == "taper":
        return q + f"Taper {dims['included_deg']:.1f}° incl., Ø{dims['d_max']:.2f}"
    if kind == "slot":
        return f"Slot {dims['width']:.2f} wide × {dims['length']:.1f} long"
    if kind == "floor":
        return q + f"Floor ↓{dims['depth']:.2f}"
    if kind == "inclined_floor":
        return q + f"Inclined floor {dims['angle_deg']:.1f}°"
    if kind == "undercut":
        return q + f"Undercut, {dims['height']:.2f} high"
    if kind == "chamfer":
        return q + (f"Chamfer {dims['size']:.2f}" if "size" in dims else "Chamfer 45°")
    if kind in ("concave_radius", "convex_radius"):
        return q + f"{'Concave' if kind == 'concave_radius' else 'Convex'} R{dims['radius']:.2f}"
    if kind == "angled_face":
        return q + f"Angled face {dims['angle_deg']:.1f}°"
    if kind == "face":
        return q + "Outer face"
    if kind == "wall":
        return q + "Wall"
    if kind == "marking":
        return "Engraving / laser marking"
    return q + "Free-form surface"


def _group(raw, bbs=None) -> list[Feature]:
    grouped = defaultdict(list)
    singles = []
    for item in raw:
        k = _gkey(item[0], item[1], item[3])
        if k is None:
            singles.append([item])
        else:
            grouped[k].append(item)
    out, counters = [], defaultdict(int)
    order = ["hole", "taper", "slot", "floor", "inclined_floor", "undercut", "concave_radius", "convex_radius",
             "chamfer", "angled_face", "face", "wall", "freeform", "marking"]
    blocks = list(grouped.values()) + singles
    blocks.sort(key=lambda b: (order.index(b[0][0]), -max(len(x[2]) for x in b)))
    for b in blocks:
        kind, dims = b[0][0], dict(b[0][1])
        counters[kind] += 1
        fid = f"{PREFIX[kind]}{counters[kind]}"
        qty = 1 if kind == "marking" else len(b)
        face_ids = sorted({i for x in b for i in x[2]})
        if "area" in dims:
            dims["area"] = round(sum(x[1].get("area", 0.0) for x in b), 2)
        if bbs is not None:
            pts = [bbs[i] for i in face_ids]
            dims["bbox"] = [round(min(p[j] for p in pts), 3) for j in range(3)] + [round(max(p[j] for p in pts), 3) for j in range(3, 6)]
        out.append(Feature(id=fid, kind=kind, label=_label(kind, dims, qty), dims=dims, face_ids=face_ids, qty=qty,
                           approach=tuple(float(v) for v in b[0][3]),
                           axis=tuple(float(v) for v in b[0][4]) if b[0][4] is not None else None))
    return out
