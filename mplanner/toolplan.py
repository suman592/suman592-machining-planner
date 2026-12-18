"""Master-catalogue tool planning: every operation is sized from the feature geometry (sizing.Sizer).

Used by tooling.recommend when the CERATIZIT master catalogue is loaded. Each tool carries:
  requirement  what the geometry asks for (Ø limits, APMX contact length, reach, corner radius)
  article      the selected standard CERATIZIT article (item code + description), or None
  special      the exact Special to order when no standard article meets the requirement
  alternatives up to three other standard articles
Holes with steps are machined from the smallest Ø outward: pilot drill first, then each larger step by end-mill
plunge, helical hole milling or (when that is not possible or a special step drill pays off) a Special step drill.
"""
from __future__ import annotations

import math

import numpy as np

from .sizing import Sizer
from .tooling import CAT, CHART, CHECK, Plan, Step, _tol_band

VALIDATED = "Validated"
STEP_DRILL_QTY = 4          # identical stepped holes from which a special step drill is worth proposing


def _corners(b):
    return np.array([[x, y, z] for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])])


class Geo:
    """Depths and widths of a feature measured in its approach direction.

    With `local` (pipeline.local_depth_fn) the reach is measured from the highest part material around the
    feature in that direction (part height map); otherwise from the part's bounding box.
    """

    def __init__(self, part_bbox, local=None):
        self.pb = _corners(part_bbox) if part_bbox else None
        self.local = local

    def along(self, f):
        if f.dims.get("bbox") is None:
            return None
        if self.local is not None:
            try:
                r = self.local(f)
                if r:
                    return r
            except Exception:  # noqa: BLE001 - fall back to the bounding box
                pass
        if self.pb is None:
            return None
        v = np.asarray(f.approach, float)
        fb = _corners(f.dims["bbox"]) @ v
        top = float((self.pb @ v).max())
        return top, float(fb.min()), float(fb.max())

    def reach(self, f, default):
        a = self.along(f)
        return round(a[0] - a[1], 2) if a else default

    def height(self, f, default):
        a = self.along(f)
        return round(a[2] - a[1], 2) if a else default

    def width_min(self, f, default):
        b = f.dims.get("bbox")
        if not b:
            return default
        v = np.abs(np.asarray(f.approach, float))
        ext = np.array([b[3] - b[0], b[4] - b[1], b[5] - b[2]])
        keep = [ext[i] for i in range(3) if v[i] < 0.9]
        return float(min(keep)) if keep else default


class Registry:
    def __init__(self):
        self.tools, self.keys = [], {}

    def add(self, type_, sel, reason, alternative, confidence, reach_text=None, geometry=""):
        a = sel.get("article") or {}
        sp = sel.get("special") or {}
        key = (type_, a.get("art") or tuple(sorted((k, str(v)) for k, v in sp.items() if k != "reason")),
               round(sel.get("dia") or 0, 3))
        if key not in self.keys:
            tid = f"T{len(self.tools) + 1:02d}"
            req = sel.get("requirement") or {}
            reach = reach_text or (f"≥ {req.get('reach_min') or req.get('lu_min') or 0:.0f} mm")
            conf = confidence
            if sel.get("validated"):
                conf = f"{VALIDATED} per {', '.join(v['source'] for v in sel['validated'][:3])}"
            if sel["status"] == "special":
                conf = "Special – not in the standard catalogue"
            t = {"id": tid, "type": type_, "dia": sel.get("dia"), "geometry": geometry, "reach": reach,
                 "family": sel.get("family"), "reason": reason, "alternative": alternative, "confidence": conf,
                 "status": sel["status"], "article": sel.get("article"), "alternatives": sel.get("alternatives", []),
                 "requirement": req, "special": sel.get("special"), "note": sel.get("note", ""),
                 "validated": sel.get("validated"), "features": []}
            self.keys[key] = t
            self.tools.append(t)
        else:                                   # keep the largest requirement for a shared tool
            t = self.keys[key]
            for k in ("apmx_min", "reach_min", "lu_min"):
                nv = (sel.get("requirement") or {}).get(k)
                if nv and (t["requirement"].get(k) or 0) < nv:
                    t["requirement"][k] = nv
        return self.keys[key]

    def plain(self, type_, dia, family, reach, reason, alternative, confidence, geometry=""):
        """Tool outside the master catalogue (spot drill, reamer, thread mill, EDM …)."""
        return self.add(type_, {"status": "catalogue", "dia": dia, "family": family, "requirement": {},
                                "article": None}, reason, alternative, confidence, reach_text=reach, geometry=geometry)


def _desc(sel) -> str:
    a = sel.get("article")
    if a:
        return f"{a['art']} {a['desc']}"
    sp = sel.get("special") or {}
    return sp.get("type", "Special")


def step_drill_spec(steps, through, total_depth, entry_offset=0.0) -> dict:
    """Special step drill for a stepped hole: smallest Ø at the tip, steps outward to the entry."""
    st = sorted(steps, key=lambda s: s["dia"])
    out = {"type": "Special SC step drill", "point_deg": 140, "steps": [], "coolant": "internal"}
    for i, s in enumerate(st):
        out["steps"].append({"dia": round(s["dia"], 3), "length_from_entry": round(s["depth"], 2),
                             "shoulder": "point 140°" if i == 0 else ("180° flat" if s.get("flat", True)
                                                                      else "90° chamfer")})
    d1 = st[0]["dia"]
    out["lu_min"] = round(total_depth + 0.182 * d1 + (1.0 if through else 0.0), 1)
    if entry_offset > 0.5:
        out["reach_min"] = round(out["lu_min"] + entry_offset, 1)
        out["note"] = f"the hole entry is {entry_offset:.1f} mm below the surrounding material"
    out["shank"] = "h6 ≥ Ø" + f"{max(s['dia'] for s in st):g}"
    return out


def recommend(features, material, master: dict, part_bbox=None, machine: str = "standard", local=None) -> Plan:
    plan = Plan()
    S = Sizer(material, master)
    G = Geo(part_bbox, local)
    R = Registry()
    hrc = f"{material.hardness_hrc[0]}–{material.hardness_hrc[1]} HRC" if material.hardness_hrc else "hardness not given"
    t1 = S.drill_tiers(5)[0]
    m1 = S.mill_families("Peripheral")[0]
    plan.family_basis = (f"{material.designation} → {material.subgroup} ({material.name}), {hrc}; chart group {S.iso}. "
                         f"Drills: {', '.join(t1[:3])} first (SCD Tool Finder chart). End mills by operation from the "
                         f"SC Advisor matrix (side milling: {', '.join(m1[:3])}). Every tool is sized from the feature: "
                         "Ø, flute length for the contact, reach, corner radius; Special when no standard fits.")
    if material.hardness_hrc is None:
        plan.warnings.append("No hardness on the drawing: hardness gates (BlueLine ≥45 HRC, HCR ≥55 HRC) not applied.")
    radii = [f for f in features if f.kind == "concave_radius" and f.axis]

    def corner_r(floor):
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
        if f.id not in tool["features"]:
            tool["features"].append(f.id)
        plan.steps.append(Step(f.id, action, {k: v for k, v in tool.items() if k != "features"}, note))

    def special_note(sel):
        return f"SPECIAL: {_spec_text(sel['special'])}" if sel["status"] == "special" else ""

    for f in features:
        d = f.dims
        if f.kind == "hole":
            _hole(f, d, S, G, R, add, special_note, plan)
        elif f.kind == "taper":
            sel = S.drill(round(d["d_min"] - 0.2, 1), d["length"])
            add(f, "Pre-drill", R.add("SC drill", sel, "Leaves stock for the taper tool", "—", CAT), special_note(sel))
            add(f, "Taper", R.plain(f"Taper tool {d['included_deg']:.1f}° incl.", d["d_max"], "Special SC taper reamer",
                                    f"≥ {d['length'] + 1:.0f} mm", "No standard straight tool makes this taper",
                                    "Tapered end mill with helical interpolation", CHECK),
                f"SPECIAL: taper reamer {d['included_deg']:.1f}° incl., Ø{d['d_min']:.2f}→Ø{d['d_max']:.2f}, "
                f"length {d['length']:.1f}")
        elif f.kind == "slot":
            _slot(f, d, S, G, R, add, special_note)
        elif f.kind in ("floor", "inclined_floor"):
            rmin = corner_r(f)
            reach = G.reach(f, d.get("depth", 5) + 1)
            width = G.width_min(f, 20)
            if f.kind == "inclined_floor":
                sel = S.mill("3D Profile", min(12, width), 1.0, reach, corner=1.0, kind="bull",
                             purpose="inclined floor, 3+2")
                add(f, "3+2 finish", R.add("Corner-radius end mill", sel,
                                           f"Inclined floor {d.get('angle_deg', 0):.1f}°: tilt so the floor is flat "
                                           "to the spindle", "Ball-nose 3D finish", CHART), special_note(sel))
                continue
            depth = max(d.get("depth", 0.1), 0.1)
            dmax_r = max(min(0.8 * width, 20), 1)
            sel_r = S.mill("Ramping", dmax_r, min(depth, 0.75 * dmax_r), reach, purpose="pocket roughing")
            add(f, "Rough (ramp in)", R.add("Roughing end mill, ramp-capable", sel_r,
                                            f"Pocket ↓{depth:.2f}, opening {width:.1f}: largest Ø that enters "
                                            f"({_desc(sel_r)})", "Helical entry, trochoidal clearing", CHART),
                special_note(sel_r))
            # inner corners get their own corner-finish operation: size the finishing cutter from the opening,
            # unless the corner radius still allows the same Ø (then one cutter finishes walls and corners)
            fin_max = min(2 * rmin * 0.95, dmax_r) if rmin and 2 * rmin * 0.95 >= 3 else dmax_r
            sel_f = S.mill("Peripheral", max(fin_max, 0.5), min(depth, 4 * max(fin_max, 0.5)), reach,
                           purpose="walls and floor finishing")
            corner_txt = ""
            if rmin:
                corner_txt = (f"; Ø ≤ {2 * rmin:.2f} also finishes the corners R{rmin:.2f}" if fin_max < dmax_r else
                              f"; the corners R{rmin:.2f} are finished by their own corner operation")
            add(f, "Finish walls + floor", R.add("Finishing end mill", sel_f,
                                                 f"Walls {depth:.2f} high in one pass where the flute length allows"
                                                 + corner_txt, "Two step-downs with a shorter cutter", CHART),
                special_note(sel_f))
        elif f.kind == "undercut":
            add(f, "Undercut", R.plain("Undercut / T-slot cutter", None, "SC T-slot / undercut cutter – special",
                                       f"head width ≤ {d['height']:.2f}",
                                       f"Face hidden under material ({d['height']:.2f} high): T-slot or lollipop cutter",
                                       "Lollipop ball cutter with 3D contour", CHECK),
                f"SPECIAL: T-slot / undercut cutter, head height ≤ {d['height']:.2f} mm")
        elif f.kind == "concave_radius":
            r = d["radius"]
            if r > 25:
                continue
            h = G.height(f, 6)
            reach = G.reach(f, h)
            vertical = f.axis is not None and abs(float(np.dot(np.abs(f.axis), np.abs(f.approach)))) > 0.9
            if vertical:
                sel = S.mill("Peripheral", 2 * r * 0.95 if 2 * r >= 3 else 2 * r, h, reach,
                             prefer_dc=min(1.6 * r, 2 * r * 0.95), purpose=f"inner corner R{r:g}")
                why = f"Inner corner R{r:.2f}: Ø ≤ {2 * r:.2f}, flute length ≥ {h:.1f} for the corner height"
            else:
                sel = S.mill("Peripheral", max(12, 2 * r + 2), 2 * r, reach, corner=r, kind="bull",
                             purpose=f"floor fillet R{r:g}")
                if sel["status"] == "special":
                    sel = S.mill("3D Profile", 2 * r, 0.5, reach, kind="ball", prefer_dc=2 * r,
                                 purpose=f"floor fillet R{r:g}") if r <= 6 else sel
                why = f"Floor fillet R{r:.2f}: corner-radius cutter RE = {r:.2f}"
            action, note = "Corner finish", special_note(sel)
            if vertical and 2 * r < 3 and h / (2 * r) > 8:
                action = "Corner finish (EDM recommended)"
                note = (f"R{r:g} inner corner {h:.1f} deep is {h / (2 * r):.0f}× the cutter Ø: wire/sinker EDM, or ask "
                        f"the designer for R ≥ {max(1.5, h / 16):.1f}. " + note).strip()
            add(f, action, R.add("Finishing end mill" if vertical else "Corner-radius end mill", sel, why,
                                 "Wire / sinker EDM" if action != "Corner finish" else "Ball-nose 3D finish", CHART), note)
        elif f.kind == "angled_face" and f.dims.get("mill_mode") == "face":
            reach = G.reach(f, 2)
            sel = S.mill("Peripheral", 20, 1.0, reach, purpose="3+2 face milling")
            add(f, "3+2 face mill (tool normal to the face)",
                R.add("Facing end mill", sel, f"{f.dims.get('angle_deg', 0):.0f}° face machined flat with the tool axis "
                      "normal to it (3+2 tilt)", "Side-mill as a wall if a setup axis lies in the plane", CHART),
                special_note(sel))
        elif f.kind == "angled_face" and f.dims.get("mill_mode") == "chamfer":
            add(f, f"Chamfer {f.dims.get('angle_deg', 0):.0f}° bevel (small face, from the nearest setup)",
                R.plain("Chamfer mill 90° / ball nose", 6, "SC chamfer mill or ball-nose end mill – check catalogue",
                        "short", f"{f.dims.get('area', 0) / max(1, f.qty):.1f} mm² faces: too small for their own 3+2 "
                        "setup; a chamfer mill (or a ball nose in 3D) makes them from the closest setup",
                        "3+2 face mill along the face normal", CHECK))
        elif f.kind in ("convex_radius", "angled_face", "wall"):
            h = G.height(f, 10)
            reach = G.reach(f, h)
            dmax = 12 if h <= 30 else 20
            sel = S.mill("Peripheral", dmax, min(h, 4 * dmax), reach, purpose="profile / wall finishing")
            add(f, "Profile finish" if f.kind != "angled_face" else
                f"Profile finish ({f.dims.get('angle_deg', 0):.0f}° wall, side milling)",
                R.add("Finishing end mill", sel, f"Wall {h:.1f} high: one-pass finish needs APMX ≥ {min(h, 4 * dmax):.1f}",
                      "Step-down finishing", CHART), special_note(sel))
        elif f.kind == "face":
            sel = S.mill("Peripheral", 20, 1.0, G.reach(f, 2), purpose="face milling")
            add(f, "Face", R.add("Facing end mill", sel, "Face milling with the largest Ø", "Face mill (indexable)", CHART),
                special_note(sel))
        elif f.kind == "chamfer":
            add(f, "Chamfer", R.plain("Chamfer cutter 45°", 6, "SC chamfer / deburring cutter – check catalogue", "short",
                                      "Edge chamfers in one contour pass", "End mill tilted in 3+2", CAT))
        elif f.kind == "freeform":
            sel = S.mill("3D Profile", 6, 1.0, G.reach(f, 6), kind="ball", purpose="free-form finishing")
            add(f, "3D finish", R.add("Ball-nose end mill", sel, "Free-form blends: drop-cutter / Z-level finish",
                                      "Smaller ball nose for tighter curvature", CHART), special_note(sel))
        elif f.kind == "marking":
            add(f, "Engrave / laser mark", R.plain("Engraving cutter 60° (or laser)", 0.2, "SC engraving cutter", "short",
                                                    "Shallow text and marks; laser if the drawing allows", "Laser marking",
                                                    CAT))
    plan.tools = R.tools
    specials = [t for t in R.tools if t.get("status") == "special"]
    if specials:
        plan.warnings.append(f"{len(specials)} tool(s) are Specials – no standard article meets the feature "
                             "dimensions; the required dimensions are in each tool.")
    return plan


def _spec_text(sp: dict) -> str:
    if not sp:
        return ""
    if sp.get("steps"):
        st = " / ".join(f"Ø{s['dia']:g} to {s['length_from_entry']:g} ({s['shoulder']})" for s in sp["steps"])
        reach = f", reach ≥ {sp['reach_min']:g} mm ({sp['note']})" if sp.get("reach_min") else ""
        return f"{sp['type']}: {st}, LU ≥ {sp['lu_min']:g} mm{reach}, {sp['coolant']} coolant"
    if sp.get("type") == "Special SC drill":
        return (f"{sp['type']} Ø{sp['dc']:g}, LU ≥ {sp['lu_min']:g} mm ({sp['ld']}×D), point {sp['point_deg']}°, "
                f"{sp['coolant']} coolant – {sp['reason']}")
    parts = [f"{sp['type']} Ø{sp['dc']:g}", f"APMX ≥ {sp['apmx_min']:g}"]
    if sp.get("reach_min") and sp["reach_min"] > (sp.get("apmx_min") or 0) + 0.5:
        parts.append(f"reach ≥ {sp['reach_min']:g} (neck Ø ≤ {sp['dn_max']:g})" if sp.get("dn_max") else
                     f"reach ≥ {sp['reach_min']:g}")
    if sp.get("re"):
        parts.append(f"RE {sp['re']:g}")
    parts.append(f"Z{sp['z']}")
    return ", ".join(parts) + f" – {sp['reason']}"


def _hole_steps(d) -> list[dict]:
    """Steps of a hole from its own data: [{dia, depth (from entry), flat}] smallest first."""
    if d.get("steps"):
        return sorted(({"dia": s["dia"], "depth": s["depth"], "flat": s.get("flat", True)} for s in d["steps"]),
                      key=lambda s: s["dia"])
    st = [{"dia": d["diameter"], "depth": d["length"], "flat": False}]
    if "counterbore_diameter" in d:
        st.append({"dia": d["counterbore_diameter"], "depth": d.get("counterbore_depth", 0), "flat": True})
    return st


INCLINED_DEG = 5.0   # entry face more than this off square to the hole axis: inclined entry


def _hole(f, d, S, G, R, add, special_note, plan):
    dia, length, through = d["diameter"], d["length"], d.get("through", False)
    steps = _hole_steps(d)
    stepped = len(steps) > 1
    total = max(s["depth"] for s in steps) if stepped else length
    entry_off = max(G.reach(f, total) - total, 0.0) if d.get("bbox") else 0.0

    ep = d.get("entry_plane")
    inclined_entry = (ep["angle_deg"] > INCLINED_DEG) if ep else d.get("tilt_deg", 0) > 0.5
    mouth = max(steps[1:], key=lambda s: s["dia"]) if stepped else None
    # a shallow spot face (≤ ½ Ø) that is open or sits on an inclined face is milled first; a deep counterbore
    # keeps the pilot hole first
    spot_first = bool(mouth and mouth.get("flat", True) and mouth["depth"] <= 0.5 * mouth["dia"]
                      and (d.get("spot_face_open") or inclined_entry))
    if spot_first:
        # spot face before drilling: it makes the flat square to the hole axis that the drill then starts on
        D, L = mouth["dia"], mouth["depth"]
        plunge = S.mill("Plunge", D, L, L + entry_off, dc_min=D - 0.005, purpose=f"spot face Ø{D:g}")
        if not (plunge["status"] == "standard" and abs(plunge["dia"] - D) <= 0.005):
            plunge = S.mill("Helical Plunge", 0.8 * D, L, L + entry_off, dc_min=0.4 * D, purpose=f"spot face Ø{D:g}")
        why = ("the spot face breaks out to the side" if d.get("spot_face_open") else
               f"the hole meets its face at {ep['angle_deg']:.0f}°" if ep else "inclined entry")
        add(f, f"Spot face Ø{D:g} ↓{L:g} (mill first, normal to the hole)",
            R.add("End mill, centre-cutting", plunge, f"Spot face Ø{D:g} ↓{L:g} milled first along the hole axis: "
                  f"{why}, so the drill starts on a flat square face", "Counterbore after drilling", CHART),
            special_note(plunge))
        steps = [x for x in steps if x is not mouth]
        inclined_entry = False
    if inclined_entry and not stepped:
        sel = S.drill(dia, 1.0)
        fam = [r for r in S.drills if r["family"] == "WTX 180°" and abs(r["dc"] - dia) <= 0.005]
        if fam:
            sel = {**sel, "status": "standard", "family": "WTX 180°",
                   "article": {k: fam[0].get(k) for k in ("art", "desc", "family", "dc", "lu", "ld", "ik")}, "special": None}
        add(f, "Flat start", R.add("Flat-bottom / inclined-entry drill", sel,
                                   "Inclined entry: WTX 180° is made for inclined surfaces up to 45°",
                                   "Spotface with an end mill", CAT), special_note(sel) if not fam else "")
    else:
        add(f, "Spot", R.plain("Spot drill 90°", 6, "SC spot drill 90°", "short",
                               "Locates the drill and makes the entry chamfer (optional for WTX on flat faces)",
                               "WTX 140° point self-centres on flat faces", CAT))

    # 1) the smallest Ø first: pilot / main drill through its full depth
    ream = d.get("toleranced") and _tol_band(d.get("tolerance")) < 0.1 and dia <= 20
    pilot_depth = length if not stepped else max(s["depth"] for s in steps)
    if d.get("thread"):
        sel = S.drill(dia, pilot_depth, through)
        add(f, "Drill", R.add("SC drill (tap drill)", sel, f"Tap drill Ø{dia:g} for {d['thread']}", "—", CAT),
            special_note(sel))
        add(f, "Thread mill", R.plain(f"Thread mill {d['thread']}", None, "CERATIZIT SC thread mill – check catalogue",
                                      f"≥ {length + 1:.0f} mm", "Thread milling holds size and avoids tap breakage",
                                      "Tap for the material group", CHECK))
    elif ream:
        dr = S.drill(dia, pilot_depth, through, mode="dr")
        if dr["status"] == "standard":
            add(f, "Drill-ream", R.add("SC drill-reamer", dr, f"Ø{dia:g} {d.get('tolerance') or ''}: one tool drills and "
                                       "reams (H7 class)", "Drill + reamer", CAT))
        else:
            prep = S.nearest_drill_below(dia, dia - 0.3, pilot_depth, through) or round(dia - 0.10, 2)
            sel = S.drill(prep, pilot_depth, through)
            add(f, "Drill", R.add("SC drill (ream prep)", sel, f"Ream allowance {dia - prep:.2f} on Ø{dia:g}", "—", CAT),
                special_note(sel))
            up = _tol_band(d.get("tolerance"))
            size = math.floor((dia + up / 2) * 100 + 1e-6) / 100 if (d.get("tolerance") or "").startswith("+") else dia
            add(f, "Ream", R.plain("SC reamer", size, "CERATIZIT SC reamer (1/100 mm, material-specific)",
                                   f"≥ {length + 2:.0f} mm", f"Ø{dia:g} {d.get('tolerance') or ''}: ream to Ø{size:.2f}",
                                   "H7 reamer if the band allows", CHECK))
    else:
        sel = S.drill(dia, pilot_depth, through)
        add(f, "Drill" if not stepped else "Pilot drill (smallest Ø first)",
            R.add("SC drill to size", sel, f"Ø{dia:g}{' ' + d['tolerance'] if d.get('tolerance') else ''} through "
                  f"{pilot_depth:.1f}" + (" – the smallest step is drilled first, the larger steps follow" if stepped else ""),
                  "—", CAT), special_note(sel))
    if not stepped or len(steps) < 2:
        return

    # 2) the larger steps, inside → out
    prev = dia
    qty = getattr(f, "qty", 1) or 1
    needs_step_drill = False
    for s in sorted(steps[1:], key=lambda s: s["dia"]):
        D, L = s["dia"], s["depth"]
        reach = L + entry_off
        drilled = S.drill(D, L) if not s.get("flat", True) else None
        if drilled and drilled["status"] == "standard":
            add(f, f"Drill step Ø{D:g}", R.add("SC drill to size", drilled, f"Step Ø{D:g} ↓{L:g} with a drill point "
                                               "bottom", "—", CAT))
            prev = D
            continue
        plunge = S.mill("Plunge", D, L, reach, dc_min=D - 0.005, purpose=f"counterbore Ø{D:g} plunge")
        if plunge["status"] == "standard" and abs(plunge["dia"] - D) <= 0.005:
            add(f, f"Counterbore Ø{D:g} (plunge)", R.add("End mill, centre-cutting", plunge,
                                                       f"Flat-bottom step Ø{D:g} ↓{L:g}: plunge an end mill of the same Ø "
                                                       f"over the Ø{prev:g} pilot", "Helical hole milling", CHART))
            prev = D
            continue
        ring = (D - prev) / 2
        dmin = max(ring + 0.05, 0.4 * D)
        helix = S.mill("Helical Plunge", 0.8 * D, L, reach, dc_min=min(dmin, 0.8 * D), purpose=f"hole milling Ø{D:g}")
        if helix["status"] == "standard":
            add(f, f"Hole mill Ø{D:g} (helical)", R.add("End mill, centre-cutting", helix,
                                                       f"Step Ø{D:g} ↓{L:g}: helical interpolation; Ø between "
                                                       f"{min(dmin, 0.8 * D):.1f} and {0.8 * D:.1f} clears the "
                                                       f"{ring:.2f} ring over the Ø{prev:g} pilot", "Plunge with a "
                                                       f"Ø{D:g} end mill", CHART))
            prev = D
            continue
        needs_step_drill = True
        add(f, f"Step Ø{D:g}", R.add("End mill, centre-cutting", helix, f"Step Ø{D:g} ↓{L:g}: no standard plunge or "
                                     "hole-milling cutter fits", "Special step drill", CHART), special_note(helix))
        prev = D
    if needs_step_drill or (qty >= STEP_DRILL_QTY and max(x["dia"] for x in steps) <= 20):
        sp = step_drill_spec(steps, through, total, entry_off)
        tool = R.add("Special step drill", {"status": "special", "dia": steps[0]["dia"], "family": "Special step drill",
                                            "requirement": {"lu_min": sp["lu_min"]}, "special": sp, "article": None},
                     "One tool makes all steps in one cycle", "The drill + end-mill sequence above", "Special")
        why = ("required: the steps cannot be made with standard tools" if needs_step_drill else
               f"recommended for {qty} identical holes: replaces {len(steps)} operations")
        add(f, "Option: special step drill" if not needs_step_drill else "Special step drill", tool,
            f"SPECIAL ({why}): {_spec_text(sp)}")


def _slot(f, d, S, G, R, add, special_note):
    w, depth = d["width"], max(d.get("depth", 0), 0.1)
    reach = G.reach(f, depth)
    if w < 2.0 or depth / w > 6:
        add(f, "Wire EDM", R.plain("Wire EDM", 0.25, "Wire EDM", "start hole Ø0.8–1.0",
                                   f"Slot {w:.2f} wide × {depth:.1f} deep is too narrow/deep to mill",
                                   "Slitting saw if both ends are open", "Process standard"))
        return
    deep = depth > 1.5 * w
    if deep:
        sel = S.mill("Trochoidal", 0.7 * w, depth, reach, dc_min=0.4 * w, purpose="deep slot, trochoidal", passes=1)
        if sel["status"] == "standard":
            add(f, "Slot (trochoidal)", R.add("Dynamic milling end mill", sel,
                                              f"Slot {w:.2f} × ↓{depth:.1f}: trochoidal with Ø ≤ 0.7 × width uses the "
                                              f"full flute length (APMX ≥ {depth:.1f})", "Full slot in step-downs", CHART))
        else:
            rough = S.mill("Full Slot", 0.85 * w, min(depth, 0.5 * 0.85 * w), reach, dc_min=0.6 * w,
                           purpose="deep slot roughing in step-downs", passes=1)
            add(f, "Slot rough (step-down)", R.add("Slot end mill", rough,
                                                   f"Slot {w:.2f} × ↓{depth:.1f}: no trochoidal cutter has APMX ≥ "
                                                   f"{depth:.1f} at Ø ≤ {0.7 * w:.2f}; full slot in step-downs of "
                                                   f"≤ 0.5 × Ø", "Special trochoidal cutter: " + _spec_text(sel["special"]),
                                                   CHART), special_note(rough))
    else:
        exact = None if d.get("toleranced") else S.mill("Full Slot", w, min(depth, w), reach, dc_min=w - 0.005,
                                                        purpose="full slot at width")
        if exact and exact["status"] == "standard":
            add(f, "Slot mill (full width)", R.add("Slot end mill", exact,
                                                   f"Slot {w:.2f}: cutter Ø = width, ap ≤ {min(depth, w):.1f} per pass",
                                                   "Smaller cutter + side finish", CHART))
            return
        sel = S.mill("Full Slot", 0.85 * w, min(depth, 0.85 * w), reach, dc_min=0.6 * w, purpose="slot roughing")
        add(f, "Slot rough", R.add("Slot end mill", sel, f"Slot {w:.2f}: rough with Ø 0.6–0.85 × width",
                                   "Trochoidal", CHART), special_note(sel))
    fin = S.mill("Peripheral", w - 0.1, min(depth, 4 * (w - 0.1)), reach, dc_min=min(0.5 * w, w - 0.1),
                 purpose="slot wall finishing")
    add(f, "Slot finish walls", R.add("Finishing end mill", fin,
                                      f"Walls {depth:.1f} high finished to size"
                                      + (f" ({d.get('tolerance')})" if d.get("tolerance") else ""),
                                      "Same cutter as roughing with a spring pass", CHART), special_note(fin))
