"""Feature-wise tool sizing from the CERATIZIT master catalogue.

For each operation the engine first states the requirement the geometry sets, then finds the best standard
article, or specifies a Special:

drill    Ø = hole Ø (exact, ±0.005), usable length LU ≥ full-Ø depth + point length (+1 mm break-through),
         family by material tier (SCD Tool Finder chart), internal coolant preferred beyond 3×D.
end mill Ø ≤ the opening the feature allows (slot width, 2 × corner radius, pocket width), flute length
         APMX ≥ the axial contact length of the cut (wall height for a one-pass finish, ap per level for
         roughing, slot depth per pass), reach (neck LH / APMX) ≥ the depth from the part top, corner radius
         RE = the floor fillet; family by ISO group × operation (SC Advisor matrix).

Nothing is invented: when no catalogue article meets the requirement the result is status "special" with the
exact dimensions to order, plus the nearest standard article and what it misses.
"""
from __future__ import annotations

import math

from .master import APP_MODES, DEEP_FAMILY, DRILL_TIERS, SPECIALIST

PILOTS = {"WTX Micro Pilot", "WTX AL Pilot"}
TOL = 0.005
POINT_FAC = 0.5 / math.tan(math.radians(70))          # point length of a 140° drill per mm of Ø


def iso_key(material) -> str:
    """ISO group for the selection charts, with the hardness gate (H1 < 55 HRC ≤ H2)."""
    iso = getattr(material, "iso", None) or "P"
    hrc = getattr(material, "hardness_hrc", None)
    lo = hrc[0] if hrc else None
    if iso in ("P", "M", "K", "H") and lo is not None and lo >= 45:
        return "H2" if lo >= 55 else "H1"
    if iso == "H":
        return "H1"
    return iso


def _r(x, n=2):
    return None if x is None else round(float(x), n)


class Sizer:
    def __init__(self, material, master: dict):
        self.m = master
        self.iso = iso_key(material)
        self.drills = master.get("drills", [])
        self.mills = master.get("endmills", [])
        self.matrix = (master.get("advisor") or {}).get("matrix", {})
        self.params = (master.get("advisor") or {}).get("params", [])

    # ---------------- drills ----------------
    def drill_tiers(self, dia: float) -> list[list[str]]:
        key = self.iso[0] if self.iso in ("H1", "H2") else ("P" if self.iso == "O" else self.iso)
        tiers = [list(t) for t in (self.m.get("drill_tiers") or DRILL_TIERS).get(key, DRILL_TIERS["P"])]
        if dia < 3:                                          # micro sizes are not on the chart
            tiers[0] += ["WTX Micro"]
            tiers[2] += ["Mini Drill"]
        tiers[0] += [DEEP_FAMILY.get(key, "WTX Deep UNI")]   # deep-hole line for its group
        return tiers

    def drill(self, dia: float, depth: float, through: bool = False, mode: str | None = None) -> dict:
        tip = POINT_FAC * dia
        need = depth + tip + (1.0 if through else 0.0)
        req = {"dc": _r(dia, 3), "lu_min": _r(need, 1), "depth": _r(depth, 2), "ld": _r(need / dia, 1),
               "ik": "preferred" if depth > 3 * dia else "optional"}
        tiers = self.drill_tiers(dia)
        if mode in APP_MODES:
            tiers = [APP_MODES[mode][1], [], []]
        fam_tier = {}
        for i, fams in enumerate(tiers):
            for f in fams:
                fam_tier.setdefault(f, i + 1)
        allow_special = mode == "dr"
        rows = [r for r in self.drills if r["family"] in fam_tier and abs((r["dc"] or 0) - dia) <= TOL
                and (allow_special or r["family"] not in SPECIALIST) and r["family"] not in PILOTS]
        fit = [r for r in rows if (r.get("lu") or 0) + 1e-6 >= need]
        want_ik = depth > 3 * dia
        order = {f: i2 for fams in tiers for i2, f in enumerate(fams)}

        def key(r):
            return (fam_tier[r["family"]], (r.get("lu") or 0), bool(r.get("ik")) != want_ik,
                    order.get(r["family"], 99), r["art"])

        if fit:
            fit.sort(key=key)
            best = fit[0]
            return {"status": "standard", "dia": best["dc"], "family": best["family"], "tier": fam_tier[best["family"]],
                    "article": _drill_row(best), "alternatives": _distinct([_drill_row(r) for r in fit[1:]], 3),
                    "requirement": req, "special": None,
                    "note": f"LU {best['lu']:g} ≥ {need:.1f} mm needed ({depth:.1f} deep + point"
                            f"{' + break-through' if through else ''})"}
        # no standard fit: specify the special, show the nearest standards
        near = sorted((r for r in self.drills if r["family"] in fam_tier and r["family"] not in SPECIALIST | PILOTS
                       and (r.get("lu") or 0) + 1e-6 >= need), key=lambda r: (abs(r["dc"] - dia), fam_tier[r["family"]]))
        longest = max(rows, key=lambda r: r.get("lu") or 0) if rows else None
        why = (f"Ø{dia:g} exists ({longest['family']}, LU {longest['lu']:g}) but no standard length reaches "
               f"{need:.1f} mm" if longest else f"no standard Ø{dia:g} in {', '.join(tiers[0][:3])}")
        sp = {"type": "Special SC drill", "dc": _r(dia, 3), "lu_min": _r(need, 1), "ld": math.ceil(need / dia),
              "point_deg": 140, "coolant": "internal" if want_ik else "internal or external",
              "base_family": (tiers[0] or ["WTX UNI"])[0], "reason": why}
        return {"status": "special", "dia": dia, "family": sp["base_family"] + " (special)", "tier": None,
                "article": None, "alternatives": _distinct([_drill_row(r) for r in near], 3), "requirement": req,
                "special": sp, "note": why}

    def nearest_drill_below(self, dia: float, lo: float, depth: float, through=False):
        """Largest standard drill Ø in (lo, dia) that reaches the depth (ream / finish preparation)."""
        tiers = self.drill_tiers(dia)
        fams = {f for t in tiers for f in t} - SPECIALIST - PILOTS
        need = depth + POINT_FAC * dia + (1.0 if through else 0.0)
        c = [r["dc"] for r in self.drills if r["family"] in fams and lo - TOL <= r["dc"] < dia - TOL
             and (r.get("lu") or 0) >= need]
        return max(c) if c else None

    # ---------------- end mills ----------------
    MICRO = {"P": ["Micro"], "M": ["Micro"], "K": ["Micro"], "N": ["Aluline"], "S": ["MCR", "Micro"],
             "H1": ["Blueline"], "H2": ["Blueline", "HCR"], "O": []}

    def mill_families(self, op: str, dc_max: float | None = None) -> list[list[str]]:
        tiers = self._mill_families(op)
        if dc_max is not None and dc_max < 3:            # the main lines start at Ø3: add the micro lines
            for f in self.MICRO.get(self.iso, ["Micro"]):
                if f not in tiers[0] + tiers[1]:
                    tiers[1].append(f)
        return tiers

    def _mill_families(self, op: str) -> list[list[str]]:
        cell = (self.matrix.get(self.iso) or {}).get(op) or (self.matrix.get(self.iso) or {}).get("Peripheral")
        if not cell:
            fb = {"P": ["Silverline", "S-Cut"], "M": ["Silverline", "S-Cut", "CCR VA"], "K": ["Silverline", "S-Cut"],
                  "N": ["PCR ALU", "Aluline", "CCR ALU"], "S": ["ISO S", "TCR"], "H1": ["Blueline", "CCR H"],
                  "H2": ["HCR", "CCR H"], "O": ["FRP CR"]}.get(self.iso, ["Silverline"])
            return [fb[:1], fb[1:]]
        first = list(cell["first"])
        second = [f for f in cell["second"] if f not in first]
        return [first, second]

    def mill(self, op: str, dc_max: float, contact: float, reach: float, corner: float = 0.0, kind: str = "flat",
             dc_min: float = 0.0, prefer_dc: float | None = None, purpose: str = "", passes: int = 3) -> dict:
        """Best end mill for one operation; when no cutter makes the contact in one axial pass, 2 or 3 step-downs
        are tried (APMX ≥ contact / n, reach unchanged) before a Special is specified."""
        first = None
        for n in range(1, max(passes, 1) + 1):
            r = self._mill(op, dc_max, contact / n, reach, corner, kind, dc_min, prefer_dc, purpose)
            if n == 1:
                first = r
            if r["status"] == "standard":
                if n > 1:
                    r["requirement"]["passes"] = n
                    r["requirement"]["contact_total"] = round(contact, 2)
                    r["note"] = f"{n} axial passes of {contact / n:.1f} · " + r["note"]
                return r
            if contact / (n + 1) < 0.5:
                break
        return first

    def _mill(self, op, dc_max, contact, reach, corner=0.0, kind="flat", dc_min=0.0, prefer_dc=None, purpose=""):
        """Best end mill for one operation (see module doc); kind = flat | bull | ball."""
        dc_max = max(dc_max, 0.1)
        req = {"op": op, "dc_max": _r(dc_max, 2), "dc_min": _r(dc_min, 2) if dc_min else None,
               "apmx_min": _r(contact, 2), "reach_min": _r(reach, 2), "kind": kind,
               "re": _r(corner, 2) if kind != "flat" else 0.0, "purpose": purpose}
        tiers = self.mill_families(op, dc_max)
        fam_tier = {}
        for i, fams in enumerate(tiers):
            for f in fams:
                fam_tier.setdefault(f, i + 1)

        def shape_ok(r):
            if kind == "ball":
                return r["kind"] == "ball"
            if kind == "bull":
                return r["kind"] == "bull" and abs((r.get("re") or 0) - corner) <= 0.05
            # flat: a sharp floor/wall corner needs a sharp or tiny-chamfer edge; small radius only if allowed
            if r["kind"] == "flat":
                return r.get("edge") != "chamfer" or (r.get("chw") or 0.1) <= 0.1 or corner >= 0.1
            return r["kind"] == "bull" and (r.get("re") or 0) <= corner + 1e-6 and corner > 0

        def reach_of(r):
            return max(r.get("apmx") or 0, r.get("lh") or 0)

        cand = [r for r in self.mills if r["family"] in fam_tier and shape_ok(r)
                and dc_min - TOL <= (r["dc"] or 0) <= dc_max + TOL]
        fit = [r for r in cand if (r.get("apmx") or 0) + 1e-6 >= contact and reach_of(r) + 1e-6 >= reach]
        if fit:
            best_dc = max(r["dc"] for r in fit) if prefer_dc is None else min(
                (r["dc"] for r in fit), key=lambda d: abs(d - prefer_dc))
            # tier first, but never a much smaller cutter than the geometry allows
            fit = [r for r in fit if r["dc"] >= 0.75 * best_dc - TOL] if prefer_dc is None else \
                [r for r in fit if abs(r["dc"] - best_dc) <= 0.25 * best_dc + TOL]
            fit.sort(key=lambda r: (fam_tier[r["family"]], bool(r.get("uncertain")),
                                    -r["dc"] if prefer_dc is None else abs(r["dc"] - prefer_dc),
                                    reach_of(r), r.get("apmx") or 0, r.get("oal") or 999, r["art"]))
            best = fit[0]
            note = (f"APMX {best['apmx']:g} ≥ {contact:.1f} contact"
                    + (f", reach {reach_of(best):g} ≥ {reach:.1f}" if reach > (best.get("apmx") or 0) else ""))
            if best.get("uncertain"):
                note += " · confirm dimensions in the catalogue"
            return {"status": "standard", "dia": best["dc"], "family": best["family"],
                    "tier": fam_tier[best["family"]], "article": _mill_row(best),
                    "alternatives": _distinct([_mill_row(r) for r in fit[1:]], 3),
                    "requirement": req, "special": None, "note": note,
                    "validated": self.validated(op, best["family"])}
        # special: the cutter the geometry asks for
        dc = prefer_dc or _floor_to(dc_max, 0.5 if dc_max >= 3 else 0.1)
        dc = max(dc, dc_min or 0) or dc_max
        closest = sorted(cand, key=lambda r: (-(min((r.get("apmx") or 0) / max(contact, 1e-6), 1)
                                                + min(reach_of(r) / max(reach, 1e-6), 1)), -r["dc"]))[:3]
        gap = ""
        if closest:
            c0 = closest[0]
            gap = (f"nearest standard Ø{c0['dc']:g} {c0['family']}: APMX {c0['apmx']:g}"
                   + (f", reach {reach_of(c0):g}" if c0.get("lh") else "") + f" (needs {contact:.1f} / {reach:.1f})")
        elif not any(r["family"] in fam_tier for r in self.mills if abs((r["dc"] or 0) - dc) <= TOL):
            gap = f"no Ø{dc:g} {kind} cutter with RE {corner:g} in {', '.join(tiers[0][:2])}"
        neck = reach > contact + 0.5
        sp = {"type": f"Special SC {'ball-nose' if kind == 'ball' else 'corner-radius' if kind == 'bull' else ''} end mill"
                      .replace("  ", " "),
              "dc": _r(dc, 2), "apmx_min": _r(contact, 1), "reach_min": _r(reach, 1),
              "dn_max": _r(dc - 0.2 if dc > 3 else dc * 0.95, 2) if neck else None,
              "re": _r(corner if kind != "flat" else 0.0, 2), "z": 3 if self.iso == "N" else (2 if kind == "ball" and dc < 6 else 4),
              "base_family": (tiers[0] or ["Silverline"])[0], "reason": gap or "no standard article meets all dimensions"}
        return {"status": "special", "dia": sp["dc"], "family": sp["base_family"] + " (special)", "tier": None,
                "article": None, "alternatives": [_mill_row(r) for r in closest], "requirement": req, "special": sp,
                "note": sp["reason"], "validated": None}

    def validated(self, op: str, family: str) -> list[dict]:
        """SC Advisor field-validated parameter rows for this ISO group, operation and family."""
        iso = self.iso[0] if self.iso in ("H1", "H2") else self.iso
        out = []
        for p in self.params:
            if p.get("portfolio") == family and (p.get("iso") or "")[:1] == iso[:1] and \
                    op.lower().split()[0] in str(p.get("application") or "").lower():
                out.append({k: p.get(k) for k in ("source", "confidence", "dc", "vc", "fz", "ap", "ae", "material")})
        return out[:4]


# ---------------- rows ----------------
def _drill_row(r):
    return {k: r.get(k) for k in ("art", "desc", "family", "dc", "lu", "lc", "ld", "oal", "shank", "ik", "coolant")}


def _mill_row(r):
    return {k: r.get(k) for k in ("art", "desc", "family", "dc", "apmx", "lh", "dn", "lpr", "oal", "shank", "z",
                                  "kind", "re", "edge", "uncertain")}


def _distinct(rows, n):
    out, seen = [], set()
    for r in rows:
        k = (r.get("family"), r.get("lu") or r.get("apmx"), r.get("lh"))
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
        if len(out) >= n:
            break
    return out


def _floor_to(x, step):
    return math.floor(x / step + 1e-9) * step
