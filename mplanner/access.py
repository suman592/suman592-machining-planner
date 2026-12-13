"""Hole access: what to do with holes the tool cannot reach from their planned setup.

camgeo gives no toolpath for a hole position with part material above its entry along the tool axis (an
overhang). Here:

* a through hole blocked from its side is moved to a setup on the opposite side (an existing one, or a new
  one) and its toolpath is regenerated there;
* a blind hole, a hole blocked from both sides, or a hole with only some positions blocked goes on an access
  review list with the options an engineer would weigh. Nothing is guessed.
"""
from __future__ import annotations

import numpy as np

from . import camgeo
from .camplan import DRILLING, SetupPlan

HOLE_KINDS = DRILLING | {"helical_bore", "thread_mill"}
OPTIONS = [
    "Machine the hole before the overhanging material is removed (change the operation sequence).",
    "Use a right-angle / angled head, or a 5-axis tilt that reaches past the overhang.",
    "Use a special long-reach or back-boring tool – check with CERATIZIT special tools.",
    "Ask the designer whether the hole can be made through, moved or produced another way (e.g. EDM).",
]


def _blocked(pa) -> tuple[bool, bool]:
    """(fully blocked, partly blocked)."""
    if pa is None or not any("not reachable" in w for w in pa.warnings):
        return False, False
    has = bool(pa.moves or pa.cycle)
    return (not has), has


def _count_blocked(pa) -> int:
    for w in pa.warnings:
        if "not reachable" in w:
            try:
                return int(w.split()[0])
            except ValueError:
                return 1
    return 0


def _opposite_setup(plan, s) -> SetupPlan:
    want = -np.asarray(s.approach, float)
    for t in plan.setups:
        if np.allclose(t.approach, want, atol=1e-6):
            return t
    nums = [int("".join(c for c in t.id if c.isdigit()) or 0) for t in plan.setups]
    k = len(plan.setups)
    new = SetupPlan(id=f"OP{(max(nums) if nums else 0) + 10}", name=f"Opposite side of {s.id} (holes blocked there)",
                    approach=[float(v) + 0.0 for v in want], tilt_deg=s.tilt_deg,
                    wcs=f"G{54 + k}" if k < 6 else f"G54.1 P{k - 5}")
    plan.setups.append(new)
    return new


def resolve(an, plan, paths) -> list[dict]:
    """Move blocked through holes to the opposite side; return the access review list. Mutates plan and paths."""
    feats = {f.id: f for f in an.features}
    items = []
    for s in list(plan.setups):
        for o in list(s.operations):
            if o.kind not in HOLE_KINDS:
                continue
            pa = paths.get(o.id)
            full, part = _blocked(pa)
            if not (full or part):
                continue
            f = feats.get(o.feature_ids[0]) if o.feature_ids else None
            through = bool(f and f.dims.get("through"))
            n_blocked = _count_blocked(pa)
            if full and through:
                target = _opposite_setup(plan, s)
                s.operations.remove(o)
                o.setup_id = target.id
                o.notes.append(f"moved from {s.id}: the hole entry is under an overhang from that side")
                target.operations.append(o)
                sub = plan.model_copy(update={"setups": [target.model_copy(update={"operations": [o]})]})
                paths.update(camgeo.generate(an, sub))
                again_full, _ = _blocked(paths.get(o.id))
                if not again_full:
                    continue
                reason = "through hole, blocked from both sides"
                s_ref = target
            else:
                reason = ("blind hole under an overhang" if not through else
                          "through hole, some positions blocked from this side")
                if part and not through:
                    reason = "blind hole, some positions under an overhang"
                s_ref = s
            items.append({"op": o.id, "setup": s_ref.id, "feature": o.feature_ids[0] if o.feature_ids else None,
                          "kind": o.kind, "dia": o.tool.dia, "reason": reason,
                          "positions_blocked": max(n_blocked, 1), "options": OPTIONS})
    # drop setups that ended up empty
    plan.setups[:] = [t for t in plan.setups if t.operations]
    return items
