"""Realistic cycle time from G-code, and chip load from the simulated engagement.

Time: every G1 chain is planned like a CNC look-ahead does it — corner speed from the junction deviation
(the GRBL method), then forward/backward passes limited by the machine's acceleration, then a trapezoidal
(or triangular) speed profile per segment. Rapids start and stop at rest. Canned cycles (G81/G83/G85) are
expanded into their moves. Tool changes add the machine's chip-to-chip time.

The figures are estimates for proposals: real controllers add jerk limits and servo lag, so short-segment 3D
paths run somewhat slower still.
"""
from __future__ import annotations

import math
import re

import numpy as np

WORD = re.compile(r"([A-Z])\s*(-?\d+\.?\d*)")
PECK_CLEAR = 0.5           # mm – G83 rapid-down stops this far above the last peck


# ---------------- motion planning ----------------
def junction_speed(u_prev, u_next, accel, jd):
    """Max speed (mm/s) through the corner between two unit directions (GRBL junction deviation)."""
    c = -float(np.dot(u_prev, u_next))
    if c > 0.999999:
        return 0.0                                  # full reversal
    if c < -0.999999:
        return math.inf                             # straight on
    s = math.sqrt(0.5 * (1.0 - c))
    return math.sqrt(accel * jd * s / (1.0 - s))


def _seg_time(L, v0, v1, vmax, a):
    if L <= 0:
        return 0.0
    da = max(vmax * vmax - v0 * v0, 0) / (2 * a)
    dd = max(vmax * vmax - v1 * v1, 0) / (2 * a)
    if da + dd <= L:
        return (vmax - v0) / a + (vmax - v1) / a + (L - da - dd) / vmax
    vp = math.sqrt(max((2 * a * L + v0 * v0 + v1 * v1) / 2, 0))
    return max(vp - v0, 0) / a + max(vp - v1, 0) / a


def chain_time(pts, speeds, accel, jd):
    """Time (s) to run a polyline with per-segment programmed speeds (mm/s), starting and ending at rest."""
    P = np.asarray(pts, float)
    if len(P) < 2:
        return 0.0
    d = np.diff(P, axis=0)
    L = np.linalg.norm(d, axis=1)
    keep = L > 1e-9
    d, L, speeds = d[keep], L[keep], np.asarray(speeds, float)[keep]
    n = len(L)
    if n == 0:
        return 0.0
    u = d / L[:, None]
    vj = np.zeros(n + 1)                            # speed at each vertex
    for i in range(1, n):
        vj[i] = min(junction_speed(u[i - 1], u[i], accel, jd), speeds[i - 1], speeds[i])
    for i in range(1, n + 1):                       # forward: can we accelerate to it?
        vj[i] = min(vj[i], math.sqrt(vj[i - 1] ** 2 + 2 * accel * L[i - 1]))
    for i in range(n - 1, -1, -1):                  # backward: can we brake from it?
        vj[i] = min(vj[i], math.sqrt(vj[i + 1] ** 2 + 2 * accel * L[i]))
    return float(sum(_seg_time(L[i], vj[i], vj[i + 1], speeds[i], accel) for i in range(n)))


# ---------------- G-code ----------------
def estimate(gcode: str, machine) -> dict:
    a = float(getattr(machine, "accel", None) or 2500.0)
    jd = float(getattr(machine, "junction_dev", None) or 0.02)
    tc = float(getattr(machine, "tool_change_s", None) or 6.0)
    vr = (machine.max_rapid or 20000) / 60.0
    pos = None
    modal, F = 0, None
    chain, chain_v = [], []
    out = {"feed_s": 0.0, "rapid_s": 0.0, "programmed_s": 0.0, "programmed_feed_s": 0.0, "tool_changes": 0,
           "tool_change_s": 0.0, "by_op": {}}
    cur_op = [None]
    cyc = None
    init_z = None

    def book(key, s):
        out[key] += s
        if cur_op[0]:
            out["by_op"][cur_op[0]] = out["by_op"].get(cur_op[0], 0.0) + s

    def flush():
        if len(chain) > 1:
            book("feed_s", chain_time(chain, chain_v, a, jd))
        chain.clear()
        chain_v.clear()

    def rapid(p0, p1):
        L = float(np.linalg.norm(np.subtract(p1, p0)))
        book("rapid_s", _seg_time(L, 0, 0, vr, a))
        out["programmed_s"] += L / vr

    def feed(p0, p1, f):
        if not chain:
            chain.append(list(p0))
        chain.append(list(p1))
        chain_v.append(f / 60.0)
        L = float(np.linalg.norm(np.subtract(p1, p0)))
        out["programmed_s"] += L / (f / 60.0)
        out["programmed_feed_s"] += L / (f / 60.0)

    for raw in gcode.splitlines():
        line = raw.strip().upper()
        m = re.match(r"\((OP\d+-\d+)", line)
        if m:
            flush()
            cur_op[0] = m.group(1)
            continue
        line = re.sub(r"\(.*?\)", "", line)
        if not line or line in ("%",):
            continue
        words = WORD.findall(line)
        g = [float(v) for k, v in words if k == "G"]
        vals = {k: float(v) for k, v in words if k != "G"}
        if "M" in vals and int(vals["M"]) == 6:
            flush()
            out["tool_changes"] += 1
            book("tool_change_s", tc)
            continue
        if 28 in g or 53 in g or 68.2 in g or 53.1 in g:     # home moves and tilted-plane set-up: not part of the cut
            continue
        if "F" in vals:
            F = vals["F"]
        for gv in g:
            if gv in (0, 1):
                modal = int(gv)
            elif gv in (81, 83, 85):
                cyc = {"g": int(gv)}
                init_z = pos[2] if pos else None
            elif gv == 80:
                cyc = None
        if pos is None and any(k in vals for k in "XYZ"):
            pos = [vals.get("X", 0.0), vals.get("Y", 0.0), vals.get("Z", 0.0)]
            continue
        if not any(k in vals for k in "XYZ") or pos is None:
            continue
        if cyc is not None:
            flush()
            for k in ("R", "Z", "Q"):
                if k in vals:
                    cyc[k] = vals[k]
            x, y = vals.get("X", pos[0]), vals.get("Y", pos[1])
            zi = init_z if init_z is not None else pos[2]
            r, zb, q = cyc.get("R", zi), cyc.get("Z", zi), cyc.get("Q")
            f = F or 100.0
            rapid(pos, [x, y, zi])
            rapid([x, y, zi], [x, y, r])
            if cyc["g"] == 83 and q:
                depth, top = r, r
                while depth > zb + 1e-9:
                    nxt = max(depth - q, zb)
                    start = top if depth == top else depth + PECK_CLEAR
                    if depth != top:
                        rapid([x, y, r], [x, y, start])
                    feed([x, y, start], [x, y, nxt], f)
                    flush()
                    rapid([x, y, nxt], [x, y, r])
                    depth = nxt
            else:
                feed([x, y, r], [x, y, zb], f)
                flush()
                if cyc["g"] == 85:
                    feed([x, y, zb], [x, y, r], f)
                    flush()
                else:
                    rapid([x, y, zb], [x, y, r])
            rapid([x, y, r], [x, y, zi])
            pos = [x, y, zi]
            continue
        new = [vals.get("X", pos[0]), vals.get("Y", pos[1]), vals.get("Z", pos[2])]
        if modal == 0:
            flush()
            rapid(pos, new)
        else:
            feed(pos, new, F or 100.0)
        pos = new
    flush()
    out["total_s"] = out["feed_s"] + out["rapid_s"] + out["tool_change_s"]
    for k in ("feed_s", "rapid_s", "programmed_s", "programmed_feed_s", "tool_change_s", "total_s"):
        out[k] = round(out[k], 2)
    out["by_op"] = {k: round(v, 1) for k, v in out["by_op"].items()}
    out["total_min"] = round(out["total_s"] / 60, 1)
    out["programmed_min"] = round(out["programmed_s"] / 60, 1)
    return out


# ---------------- chip load ----------------
def hm(fz: float, ae_d: float) -> float:
    """Mean chip thickness (mm) for feed per tooth fz at radial engagement ae/D (sin κ = 1)."""
    if ae_d <= 0 or not fz:
        return 0.0
    ae_d = min(ae_d, 1.0)
    phi = math.degrees(math.acos(1 - 2 * ae_d))
    return 114.59 * fz * ae_d / phi


def load_summary(eng, ae_plan: float, fz: float | None) -> dict:
    """Engagement statistics of one operation (eng: ae/D per cut step, equal step lengths)."""
    e = np.asarray(eng, float)
    if not len(e):
        return {}
    air = e < 0.02
    over = e > max(ae_plan * 1.5, ae_plan + 0.1)
    out = {"steps": int(len(e)), "air_pct": round(100 * float(air.mean()), 1),
           "overload_pct": round(100 * float(over.mean()), 1),
           "ae_d_p50": round(float(np.median(e[~air])) if (~air).any() else 0.0, 3),
           "ae_d_max": round(float(e.max()), 3), "ae_d_plan": round(ae_plan, 3)}
    if fz:
        h = np.array([hm(fz, x) for x in e[~air]]) if (~air).any() else np.zeros(0)
        out.update({"hm_plan_um": round(1000 * hm(fz, ae_plan), 1),
                    "hm_p10_um": round(1000 * float(np.percentile(h, 10)), 1) if len(h) else 0.0,
                    "hm_p90_um": round(1000 * float(np.percentile(h, 90)), 1) if len(h) else 0.0})
    return out
