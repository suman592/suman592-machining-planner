"""Hover text for every face: the measured dimension, what it is, and the matching drawing callout."""
from __future__ import annotations

import numpy as np

from .features import tilt_from_principal


def _axis_word(axis) -> str:
    a = np.abs(np.asarray(axis))
    names = "XYZ"
    t = tilt_from_principal(axis)
    if t < 0.5:
        return f"along {names[int(np.argmax(a))]}"
    return f"{t:.1f}° from {names[int(np.argmax(a))]}"


def _callout(value: float, callouts) -> str | None:
    for t in callouts.toleranced:
        if abs(value - t) < 0.006:
            tol = callouts.tolerance.get(f"{t:.2f}", "")
            return f"Drawing: {t:.2f} {tol}".strip()
    return None


def face_info(f, feature, callouts, part_bbox) -> dict:
    """Return {k, big, lines, call, dl} for one face; dl = dimension line [[x,y,z],[x,y,z]] or None."""
    k = feature.id if feature else None
    lines, call, dl = [], None, None
    if f.kind == "cylinder":
        r = f.radius
        lo, hi = f.axial if f.axial else (0.0, 0.0)
        ax, o = np.asarray(f.axis), np.asarray(f.origin)
        if f.concave and (f.span_deg or 0) >= 175:
            big = f"Ø {2 * r:.3f}"
            lines = [f"{'Hole' if f.span_deg >= 359 else f'Interrupted hole (arc {f.span_deg:.0f}°)'} · length {hi - lo:.2f}",
                     f"Axis {_axis_word(ax)}"]
            call = _callout(2 * r, callouts)
            perp = np.cross(ax, [1, 0, 0] if abs(ax[0]) < 0.9 else [0, 1, 0])
            perp /= np.linalg.norm(perp)
            e = o + ax * hi
            dl = [(e - perp * r).tolist(), (e + perp * r).tolist()]
        else:
            big = f"R {r:.3f}"
            lines = [f"{'Concave' if f.concave else 'Convex'} radius · arc {f.span_deg:.0f}° · length {hi - lo:.2f}",
                     f"Axis {_axis_word(ax)}"]
            call = _callout(r, callouts)
            c = np.asarray(f.centre)
            foot = o + ax * float((c - o) @ ax)
            dl = [foot.tolist(), c.tolist()]
    elif f.kind == "cone":
        inc = 2 * f.semi_angle_deg
        if inc < 15:
            big = f"{inc:.1f}° taper"
            lines = [f"Ø {2 * f.rmax:.2f} → Ø {2 * f.rmin:.2f}", f"Axis {_axis_word(f.axis)}"]
        elif 110 <= inc <= 125:
            big = f"{inc:.0f}° point"
            lines = ["Drill point at a blind hole bottom", f"Ø {2 * f.rmax:.2f}"]
        else:
            c = f.rmax - f.rmin
            big = f"{c:.2f} × {inc / 2:.0f}°"
            lines = [f"Chamfer / countersink {inc:.0f}° included", f"Ø {2 * f.rmin:.2f} → Ø {2 * f.rmax:.2f}"]
    elif f.kind == "plane":
        n = np.asarray(f.normal)
        tilt = tilt_from_principal(n)
        h = f.bbox[4] - f.bbox[1]
        if feature and feature.kind == "slot":
            w = feature.dims["width"]
            big = f"{w:.2f}"
            lines = [f"Slot wall · width {w:.2f}", f"Slot {feature.dims['length']:.1f} long, {feature.dims['depth']:.1f} deep"]
            call = _callout(w, callouts)
            c = np.asarray(f.centre)
            dl = [c.tolist(), (c + n * w).tolist()]
        elif feature and feature.kind == "undercut":
            big = f"{feature.dims['height']:.2f}"
            lines = ["Undercut: face hidden under material", f"Gap below it {feature.dims['height']:.2f}"]
            c = np.asarray(f.centre)
            dl = [c.tolist(), (c + n * feature.dims["height"]).tolist()]
        elif tilt < 0.5 and abs(n[1]) > 0.99:
            y = f.bbox[1]
            big = f"Y {y - part_bbox[1]:.2f}"
            lines = [f"Flat face {y - part_bbox[1]:.2f} above the lowest face", f"{part_bbox[4] - y:.2f} below the top"]
            if feature and feature.kind == "floor":
                big = f"↓ {feature.dims['depth']:.2f}"
                lines = [f"Floor {feature.dims['depth']:.2f} below the top face"]
            call = _callout(round(part_bbox[4] - y, 2), callouts)
        elif tilt < 0.5:
            ax = int(np.argmax(np.abs(n)))
            v = f.bbox[ax]
            big = f"{'XYZ'[ax]} {v - part_bbox[ax]:.2f}"
            lines = [f"Wall at {'XYZ'[ax]} {v - part_bbox[ax]:.2f} from the part edge", f"Height {h:.2f}"]
            c = np.asarray(f.centre)
            dl = [[c[0], f.bbox[1], c[2]], [c[0], f.bbox[4], c[2]]] if h > 0.5 else None
        else:
            big = f"{tilt:.1f}°"
            lines = [f"Inclined face, {tilt:.1f}° from the nearest axis plane"]
    else:
        big = "Free form"
        lines = ["Blend / engraved surface"]
    if feature:
        lines.append(f"{feature.id} · {feature.label}")
    return {"k": k, "big": big, "lines": lines, "call": call,
            "dl": [[round(v, 4) for v in p] for p in dl] if dl else None}
