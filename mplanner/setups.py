"""Group features into machining setups by approach direction."""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

import numpy as np

from .features import tilt_from_principal

NAMES = {(0, 1, 0): "Top (+Y)", (0, -1, 0): "Bottom (−Y)", (1, 0, 0): "Side +X", (-1, 0, 0): "Side −X",
         (0, 0, 1): "End +Z", (0, 0, -1): "End −Z"}
SKIP = {"face", "wall", "marking"}


@dataclass
class Setup:
    id: str
    name: str
    approach: tuple
    tilt_deg: float
    feature_ids: list = field(default_factory=list)
    kind: str = "milling"  # milling | edm | bench

    def to_dict(self):
        d = asdict(self)
        d["approach"] = [round(v, 4) for v in self.approach]
        return d


def _name(a, tilt):
    key = tuple(int(round(v)) for v in a)
    if tilt < 0.5 and key in NAMES:
        return NAMES[key]
    base = max(NAMES, key=lambda k: float(np.dot(k, a)))
    return f"3+2 from {NAMES[base]}, tilted {tilt:.0f}°"


DRIVERS = {"hole", "slot", "floor", "inclined_floor", "taper", "undercut"}
SAME_DEG = 2.0          # tool axes closer than this are one setup
WALL_TOL = 0.035        # |axis · normal| below this: the plane contains the axis (a wall in that setup)
WALL_MAX_H = 25.0       # tallest wall (along the tool axis) side-milled instead of face-milled in a 3+2 setup
SMALL_FACE = 15.0       # mm² per face: a bevel this small never gets its own setup (chamfer / ball from a setup)


def _extent_along(f, a) -> float:
    bb = f.dims.get("bbox")
    if not bb:
        return 0.0
    c = np.array([[bb[i], bb[j], bb[k]] for i in (0, 3) for j in (1, 4) for k in (2, 5)]) @ a
    return float(c.max() - c.min())


def angle_deg(a, b) -> float:
    """Angle between two unit vectors; the cosine is clamped to [-1, 1] against rounding."""
    return math.degrees(math.acos(max(-1.0, min(1.0, float(a @ b)))))


def _place_plane(f, a, clusters):
    """Decide how a flat angled face is machined: on its own normal (face milling, 3+2), or as a wall side-milled
    from a setup whose tool axis lies in its plane. Returns the cluster it joins, or None for a new one."""
    for c in clusters:
        if angle_deg(a, c["a"]) < SAME_DEG:
            f.dims["mill_mode"] = "face"
            return c
    walls = [c for c in clusters if c.get("driver") and abs(float(a @ c["a"])) < WALL_TOL
             and _extent_along(f, c["a"]) <= WALL_MAX_H]
    if walls:
        c = max(walls, key=lambda c: (c["tilt"] < 0.5, c["score"]))
        f.dims["mill_mode"] = "wall"
        f.dims["wall_height"] = round(_extent_along(f, c["a"]), 2)
        return c
    per_face = (f.dims.get("area") or 0.0) / max(1, f.qty)
    if clusters and per_face < SMALL_FACE:
        c = max(clusters, key=lambda c: float(a @ c["a"]))
        f.dims["mill_mode"] = "chamfer"
        return c
    f.dims["mill_mode"] = "face"
    return None


def plan_setups(features, edm_ids=frozenset()) -> list[Setup]:
    clusters = []
    ordered = sorted(features, key=lambda f: (f.kind not in DRIVERS, -(f.dims.get("area") or 0.0)))
    for f in ordered:
        if f.kind in SKIP or f.id in edm_ids:
            continue
        a = np.asarray(f.approach, float)
        a = a / np.linalg.norm(a)
        if f.kind == "angled_face":
            c = _place_plane(f, a, clusters)
            if c is not None:
                c["ids"].append(f.id)
            else:
                clusters.append({"a": a, "ids": [f.id], "score": 1, "tilt": tilt_from_principal(a), "driver": True})
            continue
        if f.kind not in DRIVERS and tilt_from_principal(a) > 0.5:
            # minor features ride along with the closest existing setup (or the nearest principal direction)
            if clusters:
                c = max(clusters, key=lambda c: float(a @ c["a"]))
                c["ids"].append(f.id)
                continue
            p = max((np.array(v, float) for v in NAMES), key=lambda v: float(a @ v))
            a = p
        for c in clusters:
            if angle_deg(a, c["a"]) < SAME_DEG:
                c["ids"].append(f.id)
                c["score"] += 3 if f.kind == "hole" and f.dims.get("toleranced") else 1
                c["driver"] = c.get("driver") or f.kind in DRIVERS
                break
        else:
            clusters.append({"a": a, "ids": [f.id], "score": 3 if f.kind == "hole" and f.dims.get("toleranced") else 1,
                             "tilt": tilt_from_principal(a), "driver": f.kind in DRIVERS})
    for c in clusters:
        c["tilt"] = tilt_from_principal(c["a"])
    clusters.sort(key=lambda c: (c["tilt"] > 0.5, -c["score"], -c["a"][1]))
    out = []
    for i, c in enumerate(clusters):
        out.append(Setup(id=f"OP{10 * (i + 1)}", name=_name(c["a"], c["tilt"]), approach=tuple(float(v) for v in c["a"]),
                         tilt_deg=round(c["tilt"], 2), feature_ids=c["ids"]))
    n = len(out)
    if edm_ids:
        out.append(Setup(id=f"OP{10 * (n + 1)}", name="Wire EDM", approach=(0.0, 1.0, 0.0), tilt_deg=0.0,
                         feature_ids=sorted(edm_ids), kind="edm"))
    return out
