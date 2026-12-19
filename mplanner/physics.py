"""Cutting physics: chip thickness, Kienzle force, power, torque and tool deflection, checked against the
machine's spindle curve, with automatic derating.

The catalogue Vc / fz stay the starting point (with their confidence tag). This layer never invents cutting
data: it only measures the planned cut and, when the spindle, the torque or the tool's stiffness cannot carry
it, lowers ap first (more axial passes), then ae (SciPy solves the step-over), and says so.

Units: mm, N, m/min, rpm, kW, Nm. kc1.1 in N/mm² at h = 1 mm (Kienzle).
"""
from __future__ import annotations

import math

from scipy.optimize import brentq

E_CARBIDE = 600_000.0          # N/mm²
CORE = 0.8                     # effective bending diameter of a fluted tool, × Dc
ETA = 0.8                      # spindle efficiency (power at the motor = cutting power / η)
LOAD_LIMIT = 0.70              # use at most 70 % of the available power and torque
DEFLECTION = {"rough": 0.05, "semi": 0.025, "finish": 0.01}  # mm at the tool tip (roughing leaves stock on the wall)
HM_MIN = {"M": 0.008, "S": 0.008}                            # below this the edge rubs (work hardening)
HM_MIN_DEFAULT = 0.005


def engagement_angle(ae_d: float) -> float:
    """Engagement angle φs in degrees for radial engagement ae/D (180° at a full slot)."""
    ae_d = min(max(ae_d, 1e-9), 1.0)
    return math.degrees(math.acos(1 - 2 * ae_d))


def hm(fz: float, ae_d: float, kappa_deg: float = 90.0) -> float:
    """Mean chip thickness (mm) with radial chip thinning."""
    if not fz or ae_d <= 0:
        return 0.0
    ae_d = min(ae_d, 1.0)
    return 114.59 * fz * ae_d * math.sin(math.radians(kappa_deg)) / engagement_angle(ae_d)


def milling(kc11: float, mc: float, dia: float, z: int, vc: float, fz: float, ap: float, ae: float,
            kappa_deg: float = 90.0) -> dict:
    """Mean tangential force, cutting power and torque of a milling pass."""
    ae_d = min(ae / dia, 1.0)
    h = hm(fz, ae_d, kappa_deg)
    kc = kc11 * h ** -mc if h > 0 else 0.0
    zi = z * engagement_angle(ae_d) / 360
    fc = kc * ap * h * zi
    n = vc * 1000 / (math.pi * dia)
    pc = fc * vc / 60000
    return {"hm": h, "kc": kc, "teeth_in_cut": zi, "fc": fc, "n": n, "pc_kw": pc,
            "torque_nm": 9550 * pc / n if n else 0.0, "q_cm3": ap * ae * fz * z * n / 1000}


def drilling(kc11: float, mc: float, dia: float, vc: float, f_rev: float, point_deg: float = 140.0) -> dict:
    """Power, torque and thrust of a solid drill (both lips cutting)."""
    kappa = math.radians(point_deg / 2)
    h = f_rev / 2 * math.sin(kappa)
    kc = kc11 * h ** -mc if h > 0 else 0.0
    pc = f_rev * vc * dia * kc / 240_000
    n = vc * 1000 / (math.pi * dia)
    thrust = 0.5 * kc * dia / 2 * f_rev * math.sin(kappa)
    return {"hm": h, "kc": kc, "n": n, "pc_kw": pc, "torque_nm": 9550 * pc / n if n else 0.0, "thrust_n": thrust}


def deflection(force: float, stickout: float, dia: float) -> float:
    """Tool-tip deflection (mm) of a carbide tool as a cantilever under the cutting force."""
    i = math.pi * (CORE * dia) ** 4 / 64
    return force * stickout ** 3 / (3 * E_CARBIDE * i)


def available(machine: dict, n: float) -> dict:
    """Power and torque the spindle can give at n rpm: constant torque below the base speed, constant power above."""
    p, m = machine.get("power_kw"), machine.get("torque_nm")
    if not p or not m:
        return {"power_kw": float("inf"), "torque_nm": float("inf")}
    pw = min(p, m * 2 * math.pi * n / 60000)
    return {"power_kw": pw, "torque_nm": min(m, 9550 * pw / n) if n else m}


def _ratios(r: dict, machine: dict, stickout: float | None, dia: float, regime: str) -> dict:
    eff = machine.get("eff", ETA)
    av = available(machine, r["n"])
    out = {"power": r["pc_kw"] / eff / (LOAD_LIMIT * av["power_kw"]),
           "torque": r["torque_nm"] / eff / (LOAD_LIMIT * av["torque_nm"])}
    if stickout:
        out["deflection"] = deflection(r["fc"], stickout, dia) / DEFLECTION.get(regime, 0.025)
    return out


def check_milling(cut: dict, machine: dict, stickout: float | None, regime: str = "semi", iso: str | None = None,
                  ap_min: float | None = None, ae_adjustable: bool = False) -> dict:
    """Measure a milling pass against the machine and the tool; derate ap (then ae) if a limit is exceeded."""
    dia = cut["dia"]
    ap, ae = cut["ap"], cut["ae"]
    ap_min = ap_min if ap_min is not None else min(ap, max(0.2, 0.1 * dia))
    notes, warnings = [], []
    r0 = milling(**cut)
    ratios = _ratios(r0, machine, stickout, dia, regime)
    worst = max(ratios.values())
    status = "ok"
    if worst > 1.0:
        status = "derated"
        why = max(ratios, key=ratios.get)
        new_ap = max(ap_min, ap / worst * 0.999)     # force, power, torque and deflection are linear in ap
        if new_ap < ap - 1e-9:
            notes.append(f"ap {ap:g} → {new_ap:.2f} mm ({why} at {100 * ratios[why]:.0f} % of its limit)")
            ap = new_ap
        r1 = milling(**{**cut, "ap": ap})
        rest = max(_ratios(r1, machine, stickout, dia, regime).values())
        if rest > 1.0 + 1e-6 and ae_adjustable:
            def excess(x):
                return max(_ratios(milling(**{**cut, "ap": ap, "ae": x}), machine, stickout, dia, regime)
                           .values()) - 1.0
            lo = 0.02 * dia
            if excess(lo) < 0:
                new_ae = brentq(excess, lo, ae, xtol=1e-4) * 0.999
                notes.append(f"ae {ae:g} → {new_ae:.2f} mm (ap already at its minimum {ap:.2f} mm)")
                ae = new_ae
            else:
                warnings.append("Even the lightest cut exceeds the machine: choose a smaller tool or a bigger spindle.")
        elif rest > 1.0 + 1e-6:
            warnings.append(f"At the minimum ap {ap:.2f} mm the cut still exceeds the limit: lower fz or use a "
                            "smaller tool.")
    r = milling(**{**cut, "ap": ap, "ae": ae})
    h_min = HM_MIN.get(iso or "", HM_MIN_DEFAULT)
    if 0 < r["hm"] < h_min:
        warnings.append(f"Chip {1000 * r['hm']:.1f} µm thinner than about {1000 * h_min:.0f} µm: the edge is rubbing, "
                        "not cutting (raise fz or ae).")
    av = available(machine, r["n"])
    return {"status": status, "ap": math.floor(ap * 1000) / 1000, "ae": math.floor(ae * 1000) / 1000, "notes": notes, "warnings": warnings,
            **_summary(r, av, machine, stickout, dia, regime)}


def check_drilling(cut: dict, machine: dict, regime: str = "semi") -> dict:
    """Measure a drilling cycle; lower the feed per rev if the spindle cannot carry it."""
    notes, warnings = [], []
    r = drilling(**cut)
    ratios = _ratios({**r, "fc": 0.0}, machine, None, cut["dia"], regime)
    status = "ok"
    if max(ratios.values()) > 1.0:
        status = "derated"
        f0 = cut["f_rev"]

        def excess(f):
            return max(_ratios({**drilling(**{**cut, "f_rev": f}), "fc": 0.0}, machine, None, cut["dia"], regime)
                       .values()) - 1.0
        lo = 0.2 * f0
        if excess(lo) < 0:
            f = brentq(excess, lo, f0, xtol=1e-5) * 0.999
            notes.append(f"f {f0:g} → {f:.3f} mm/rev (spindle at {100 * max(ratios.values()):.0f} % of its limit)")
            cut = {**cut, "f_rev": f}
            r = drilling(**cut)
        else:
            warnings.append("The spindle cannot drill this Ø at this Vc: lower Vc or use a bigger machine.")
    av = available(machine, r["n"])
    out = {"status": status, "f_rev": round(cut["f_rev"], 4), "notes": notes, "warnings": warnings,
           **_summary({**r, "fc": 0.0}, av, machine, None, cut["dia"], regime)}
    out["thrust_n"] = round(r["thrust_n"], 1)
    return out


def _summary(r, av, machine, stickout, dia, regime) -> dict:
    eff = machine.get("eff", ETA)
    out = {"hm_um": round(1000 * r["hm"], 2), "kc": round(r["kc"]), "fc_n": round(r["fc"], 1), "n": round(r["n"]),
           "pc_kw": round(r["pc_kw"], 3), "spindle_kw": round(r["pc_kw"] / eff, 3), "torque_nm": round(r["torque_nm"], 2),
           "power_avail_kw": round(av["power_kw"], 2) if math.isfinite(av["power_kw"]) else None,
           "torque_avail_nm": round(av["torque_nm"], 1) if math.isfinite(av["torque_nm"]) else None}
    if out["power_avail_kw"]:
        out["power_pct"] = round(100 * out["spindle_kw"] / av["power_kw"], 1)
        out["torque_pct"] = round(100 * r["torque_nm"] / eff / av["torque_nm"], 1)
    if "q_cm3" in r:
        out["q_cm3_min"] = round(r["q_cm3"], 2)
    if stickout:
        out["deflection_mm"] = round(deflection(r["fc"], stickout, dia), 4)
        out["deflection_limit_mm"] = DEFLECTION.get(regime, 0.025)
        out["stickout"] = round(stickout, 1)
    return out
