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


def plan_setups(features, edm_ids=frozenset()) -> list[Setup]:
    clusters = []
    ordered = sorted(features, key=lambda f: f.kind not in DRIVERS)
    for f in ordered:
        if f.kind in SKIP or f.id in edm_ids:
            continue
        a = np.asarray(f.approach, float)
        a = a / np.linalg.norm(a)
        if f.kind not in DRIVERS and tilt_from_principal(a) > 0.5:
            # minor features ride along with the closest existing setup (or the nearest principal direction)
            if clusters:
                c = max(clusters, key=lambda c: float(a @ c["a"]))
                c["ids"].append(f.id)
                continue
            p = max((np.array(v, float) for v in NAMES), key=lambda v: float(a @ v))
            a = p
        for c in clusters:
            if math.degrees(math.acos(min(1.0, float(a @ c["a"])))) < 2.0:
                c["ids"].append(f.id)
                c["score"] += 3 if f.kind == "hole" and f.dims.get("toleranced") else 1
                break
        else:
            clusters.append({"a": a, "ids": [f.id], "score": 3 if f.kind == "hole" and f.dims.get("toleranced") else 1})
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
