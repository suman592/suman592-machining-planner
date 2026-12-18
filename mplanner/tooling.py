"""CERATIZIT tooling engine: feature x material x hardness -> machining steps with tools.

Selection logic follows the CT-SCM selection model (family chart, hardness gate, SilverLine
series by application) and the WTX drill line. Every tool carries reason, alternative and a
confidence tag. Article numbers are never invented: family / series level only.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

from .materials import Material

STD_MILL = [1, 1.5, 2, 3, 4, 5, 6, 8, 10, 12, 16, 20]
CHART = "Chart-fallback (no field data for this material yet)"
CAT = "Catalogue positioning"
CHECK = "Check catalogue / special"


@dataclass
class Step:
    feature_id: str
    action: str
    tool: dict
    note: str = ""

    def to_dict(self):
        return asdict(self)


@dataclass
class Plan:
    steps: list = field(default_factory=list)
    tools: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    family_basis: str = ""

    def to_dict(self):
        return {"steps": [s.to_dict() for s in self.steps], "tools": self.tools, "warnings": self.warnings,
                "family_basis": self.family_basis}


def _std_below(x):
    c = [d for d in STD_MILL if d <= x + 1e-9]
    return c[-1] if c else None


def mill_family(mat: Material):
    """(group label, first family, second family) after the hardness gate."""
    lo = mat.hardness_hrc[0] if mat.hardness_hrc else None
    iso = mat.iso
    if iso in ("P", "M", "K") and lo is not None and lo >= 45:
        iso = "H"
    if iso == "H":
        if lo is not None and lo >= 50:
            return "H", "HCR", "CCR H / BlueLine"
        return "H", "BlueLine", "CCR H"
    return {"P": ("P", "SilverLine", "S-Cut / PCR UNI"), "M": ("M", "SilverLine", "S-Cut / CCR VA"),
            "K": ("K", "SilverLine", "S-Cut / CCR UNI"), "N": ("N", "PCR ALU / Aluline", "CCR ALU"),
            "S": ("S", "ISO S (MonsterMill ISO-S)", "CCR TI"), "O": ("O", "FRP CR", "—")}[iso]


def drill_family(mat: Material):
    lo = mat.hardness_hrc[0] if mat.hardness_hrc else 0
    if mat.iso == "S":
        return "WTX-Ti", "WTX-UNI", CAT
    if mat.iso == "N":
        return "WTX (aluminium type) – check catalogue", "WTX-UNI", CHECK
    if lo > 54:
        return "Hard-material SC drill (beyond WTX-UNI 54 HRC rating) – check catalogue", "—", CHECK
    return "WTX-UNI", "WTX-VA" if mat.iso == "M" else "WTX-Speed", CAT


def _series(app, grp, fam):
    if fam != "SilverLine":
        return fam, f"{fam} – series per catalogue"
    s = {"rough": ("SilverLine 50974/50975 VHVP", "50979 NR"),
         "profile_rough": ("SilverLine 50979 NR", "50974/50975 VHVP"),
         "finish": ("SilverLine 50991", "50999/50949"),
         "slot": ("SilverLine 50972–50975 VHVP", "50976/50977" if grp in "PMK" else "50979 NR"),
         "slot_deep": ("SilverLine 50976/50977", "50972–50975 VHVP"),
         "ramp": ("SilverLine 50972–50975 VHVP", "Micro"),
         "corner": ("SilverLine 50970/50971 corner radius", "50997/50998"),
         "face": ("SilverLine 50989 Torus", "50972–50975 VHVP"),
         "chamfer": ("SilverLine 50989 Torus, 45° lead", "N-line chamfer tool tilted in CAM"),
         "ball": ("SilverLine 50990", "50953")}[app]
    return s


class _Registry:
    def __init__(self):
        self.tools, self.keys = [], {}

    def get(self, type_, dia, family, reach, reason, alternative, confidence, geometry=""):
        key = (type_, round(dia or 0, 3), family)
        if key in self.keys and _reach_mm(reach) > _reach_mm(self.keys[key]["reach"]):
            self.keys[key]["reach"] = reach
        if key not in self.keys:
            tid = f"T{len(self.tools) + 1:02d}" if family != "Wire EDM" else "EDM"
            t = {"id": tid, "type": type_, "dia": dia, "geometry": geometry, "reach": reach, "family": family,
                 "reason": reason, "alternative": alternative, "confidence": confidence, "features": []}
            self.keys[key] = t
            self.tools.append(t)
        return self.keys[key]


def _reach_mm(r) -> float:
    import re
    if not r:
        return 0.0
    m = re.search(r"(\d+(?:\.\d+)?)", r)
    v = float(m.group(1)) if m else 0.0
    return v * 100 if "×D" in r else v


def _reach_class(ld):
    for k in (3, 5, 8):
        if ld <= k:
            return f"{k}×D"
    return "Deep (>8×D)"


def _tol_band(tol: str | None) -> float:
    if not tol:
        return 1.0
    nums = [float(x) for x in tol.replace("±", "").replace("+", "").split("/") if x.strip() and x.strip() != "0"]
    if not nums:
        return 1.0
    return 2 * nums[0] if tol.startswith("±") else nums[0]


def recommend(features, material: Material, machine: str = "standard", part_bbox=None, local=None) -> Plan:
    plan = Plan()
    if material is None or material.status != "resolved":
        plan.warnings.append("Material not identified: upload the drawing or pick a material before tooling is proposed.")
        return plan
    from . import catalog
    if catalog.MASTER:                       # CERATIZIT master catalogue loaded: size every tool from the geometry
        from .toolplan import recommend as recommend_master
        return recommend_master(features, material, catalog.MASTER, part_bbox, machine, local)
    grp, fam1, fam2 = mill_family(material)
    dfam, dalt, dconf = drill_family(material)
    hrc = f"{material.hardness_hrc[0]}–{material.hardness_hrc[1]} HRC" if material.hardness_hrc else "hardness not given"
    plan.family_basis = (f"{material.designation} → {material.subgroup} ({material.name}), {hrc}. "
                         f"End mills: {fam1} first, {fam2} second. Drills: {dfam}.")
    if material.hardness_hrc is None:
        plan.warnings.append("No hardness on the drawing: hardness gates (BlueLine ≥45 HRC) not applied.")
    R = _Registry()
    conf = CHART
    radii = [f for f in features if f.kind == "concave_radius" and f.axis]

    def corner_r(floor):
        """Smallest concave corner radius on walls standing on this floor (same axis, overlapping box)."""
        k = tuple(round(abs(v), 1) for v in floor.approach)
        fb = floor.dims.get("bbox")
        best = None
        for r in radii:
            if tuple(round(abs(v), 1) for v in r.axis) != k:
                continue
            rb = r.dims.get("bbox")
            if fb and rb and any(rb[j] > fb[j + 3] + 0.5 or rb[j + 3] < fb[j] - 0.5 for j in range(3)):
                continue
            best = r.dims["radius"] if best is None else min(best, r.dims["radius"])
        return best

    def add(f, action, tool, note=""):
        tool["features"].append(f.id) if f.id not in tool["features"] else None
        plan.steps.append(Step(f.id, action, {k: v for k, v in tool.items() if k != "features"}, note))

    for f in features:
        d = f.dims
        if f.kind == "hole":
            dia, ld = d["diameter"], d.get("l_over_d", 1)
            ep = d.get("entry_plane")
            inclined = (ep["angle_deg"] > 5.0) if ep else d.get("tilt_deg", 0) > 0.5
            if "counterbore_diameter" in d:
                cb = d["counterbore_diameter"]
                em = _std_below(cb * 0.7) or 1
                fam, alt = _series("ramp", grp, fam1)
                first = (d.get("spot_face_open") or inclined) and d["counterbore_depth"] <= 0.5 * cb
                add(f, f"Spot face Ø{cb:g} ↓{d['counterbore_depth']:g} (mill first, normal to the hole)" if first
                    else "Interpolate counterbore", R.get("End mill, centre-cutting", em, fam,
                                                           f"≥ {d['counterbore_depth'] + 1:.0f} mm",
                    f"Helical interpolation of Ø{cb:.2f} ↓{d['counterbore_depth']:.2f}" +
                    (" along the hole axis, before drilling, so the drill starts on a square flat" if first else ""),
                    alt, conf))
            elif inclined:
                add(f, "Flat start", R.get("Flat-bottom / inclined-entry drill", round(dia - 0.1, 2) if d.get("toleranced") else dia,
                    "WTX-180", "short", "Inclined entry: WTX-180 is made for inclined surfaces up to 45° and flat-bottomed holes",
                    "Spotface with an end mill", CHECK))
            if not (inclined and "counterbore_diameter" not in d):
                add(f, "Spot", R.get("Spot drill 90°", 6, "SC spot drill 90°", "short", "Locates the drill and makes the entry chamfer",
                    "WTX-180 start", CAT))
            ream = d.get("toleranced") and _tol_band(d.get("tolerance")) < 0.1 and dia <= 20
            if d.get("thread"):
                add(f, "Drill", R.get("SC drill (tap drill)", dia, dfam, _reach_class(ld), f"Tap drill for {d['thread']}", dalt, dconf))
                add(f, "Thread mill", R.get(f"Thread mill {d['thread']}", None, "CERATIZIT SC thread mill – check catalogue", f"≥ {d['length'] + 1:.0f} mm",
                    "Thread milling avoids tap breakage in hard or tough materials and holds size", "Tap for the material group", CHECK))
            elif ream:
                prep = round(dia - 0.10, 2)
                fam = dfam if ld <= 8 else "WTX-Deep UNI"
                add(f, "Drill", R.get("SC drill (ream prep)", prep, fam, _reach_class(ld), f"Ream allowance 0.10 on Ø{dia:.2f}", dalt, dconf))
                up = _tol_band(d.get("tolerance"))
                size = math.floor((dia + up / 2) * 100 + 1e-6) / 100 if d.get("tolerance", "").startswith("+") else dia
                add(f, "Ream", R.get("SC reamer", size, "CERATIZIT SC reamer (1/100 mm size, material-specific type)", f"≥ {d['length'] + 2:.0f} mm",
                    f"Ø{dia:.2f} {d.get('tolerance') or ''}: ream to Ø{size:.2f} to sit mid-tolerance", "H7 reamer if the band allows", CHECK))
            else:
                fam = dfam if ld <= 8 else "WTX-Deep UNI"
                add(f, "Drill", R.get("SC drill to size", dia, fam, _reach_class(ld),
                    f"Ø{dia:.2f}{' ' + d['tolerance'] if d.get('tolerance') else ''}: a carbide drill holds this without reaming", dalt, dconf))
        elif f.kind == "taper":
            add(f, "Pre-drill", R.get("SC drill", round(d["d_min"] - 0.2, 1), dfam, "3×D", "Leaves stock for the taper tool", dalt, dconf))
            add(f, "Taper", R.get(f"Taper tool {d['included_deg']:.1f}° incl.", d["d_max"], "Special SC taper reamer", f"≥ {d['length'] + 1:.0f} mm",
                "No standard straight tool makes this taper", "Tapered end mill with helical interpolation", CHECK))
        elif f.kind == "slot":
            w, depth = d["width"], max(d.get("depth", 0), 0.1)
            if w < 2.0 or depth / w > 6:
                add(f, "Wire EDM", R.get("Wire EDM", 0.25, "Wire EDM", "start hole Ø0.8–1.0",
                    f"Slot {w:.2f} wide × {depth:.1f} deep is too narrow/deep to mill", "Slitting saw if both ends are open", "Process standard"))
            else:
                em = _std_below(w * 0.9) or 1
                app = "slot_deep" if depth > 1.5 * em else "slot"
                fam, alt = _series(app, grp, fam1) if em >= 3 else ("Micro", "—")
                add(f, "Slot mill", R.get("Slot end mill", em, fam, f"≥ {depth + 1:.0f} mm", f"Slot {w:.2f}: cutter Ø{em} then a finishing pass", alt, conf))
        elif f.kind in ("floor", "inclined_floor"):
            rmin = corner_r(f)
            em = _std_below(min(2 * rmin, 20)) if rmin else 10
            em = em or 1
            if f.kind == "inclined_floor":
                fam, alt = _series("corner", grp, fam1)
                add(f, "3+2 finish", R.get("Corner-radius end mill", em, fam, "≥ 6", f"Inclined floor {d['angle_deg']:.1f}°: tilt so the floor is flat to the spindle", alt, conf))
                continue
            fam, alt = _series("rough", grp, fam1)
            add(f, "Rough (ramp in)", R.get("Roughing end mill, ramp-capable", em, fam, f"≥ {d['depth'] + 2:.0f} mm",
                f"Pocket ↓{d['depth']:.2f}; Ø{em} fits the smallest corner R{rmin or 0:.2f}" if rmin else f"Pocket ↓{d['depth']:.2f}", alt, conf))
            fem = _std_below(em * 0.75) or em
            fam, alt = _series("finish", grp, fam1)
            add(f, "Finish walls + floor", R.get("Finishing end mill", fem, fam, f"≥ {d['depth'] + 2:.0f} mm", "Wall and floor finishing", alt, conf))
        elif f.kind == "undercut":
            add(f, "Undercut", R.get("Undercut / T-slot cutter", None, "SC T-slot / undercut cutter – check catalogue or special",
                f"head width ≤ {d['height']:.2f}", f"Face hidden under material ({d['height']:.2f} high): needs a T-slot or lollipop cutter",
                "Lollipop ball cutter with 3D contour", CHECK))
        elif f.kind == "concave_radius":
            r = d["radius"]
            em = _std_below(2 * r) or 1
            if r > 25:
                continue
            fam, alt = _series("finish", grp, fam1) if em >= 3 else ("Micro", "—")
            add(f, "Corner finish", R.get("Finishing end mill", em, fam, "≥ 6", f"Concave R{r:.2f} needs Ø ≤ {2 * r:.2f}", alt, conf))
        elif f.kind == "angled_face" and d.get("mill_mode") == "chamfer":
            add(f, f"Chamfer {d.get('angle_deg', 0):.0f}° bevel (small face, from the nearest setup)",
                R.get("Chamfer mill 90° / ball nose", 6, "SC chamfer mill – check catalogue", "short",
                      "Small bevel: chamfer mill from the closest setup instead of its own 3+2 setup",
                      "3+2 face mill along the face normal", CHECK))
        elif f.kind == "angled_face" and d.get("mill_mode") == "face":
            fam, alt = _series("face", grp, fam1)
            add(f, "3+2 face mill (tool normal to the face)", R.get("Facing end mill, torus", 10, fam, "short",
                f"{d.get('angle_deg', 0):.0f}° face milled flat with the tool axis normal to it", alt, conf))
        elif f.kind in ("convex_radius", "angled_face", "wall"):
            fam, alt = _series("finish", grp, fam1)
            add(f, "Profile finish" if f.kind != "angled_face" else
                f"Profile finish ({d.get('angle_deg', 0):.0f}° wall, side milling)",
                R.get("Finishing end mill", 6, fam, "≥ 16", "Outer profile / walls", alt, conf))
        elif f.kind == "face":
            fam, alt = _series("face", grp, fam1)
            add(f, "Face", R.get("Facing end mill, torus", 10, fam, "short", "Face milling", alt, conf))
        elif f.kind == "chamfer":
            fam, alt = _series("chamfer", grp, fam1)
            add(f, "Chamfer", R.get("Chamfer cutter 45°", 6, fam, "short", "Edge chamfers in one contour pass", alt, conf))
        elif f.kind == "freeform":
            fam, alt = _series("ball", grp, fam1)
            add(f, "3D finish", R.get("Ball-nose end mill", 3, fam, "≥ 6", "Free-form blends", alt, conf))
        elif f.kind == "marking":
            add(f, "Engrave / laser mark", R.get("Engraving cutter 60° (or laser)", 0.2, "SC engraving cutter", "short",
                "Shallow text and marks; laser if the drawing allows", "Laser marking", CAT))
    plan.tools = R.tools
    return plan
