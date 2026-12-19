"""Machinability assessment: can this part be made, and what needs a decision before CAM?

status: "Ready" · "Ready with warnings" (a major issue not yet accepted) · "Blocked" (a critical issue).
Every issue: code, severity (critical / major / minor), title, detail, face_ids, feature_ids, fix.
Critical issues cannot be waived; a major issue can be accepted with a reason (kept in result["assessment_accepted"]).
"""
from __future__ import annotations

import bisect
import re

SIZES = [3, 6, 10, 18, 30, 50, 80, 120, 180, 250, 315, 400, 500]
IT = {   # ISO 286-1 standard tolerance grades, µm, by nominal size range (over … up to and including)
    5: [4, 5, 6, 8, 9, 11, 13, 15, 18, 20, 23, 25, 27],
    6: [6, 8, 9, 11, 13, 16, 19, 22, 25, 29, 32, 36, 40],
    7: [10, 12, 15, 18, 21, 25, 30, 35, 40, 46, 52, 57, 63],
    8: [14, 18, 22, 27, 33, 39, 46, 54, 63, 72, 81, 89, 97],
    9: [25, 30, 36, 43, 52, 62, 74, 87, 100, 115, 130, 140, 155],
    10: [40, 48, 58, 70, 84, 100, 120, 140, 160, 185, 210, 230, 250],
    11: [60, 75, 90, 110, 130, 160, 190, 220, 250, 290, 320, 360, 400],
    12: [100, 120, 150, 180, 210, 250, 300, 350, 400, 460, 520, 570, 630],
}
MAX_HRC = 65.0
HARDENED = re.compile(r"\b(H\d{3,4}|hardened|Q\s*\+\s*T|QT|tempered|aged|nitrided|case)\b", re.I)
THIN = 0.5            # mm
MICRO = 0.3           # mm, internal radius
MICRO_TOOL = 0.5      # mm, tool Ø
DEEP_LD = 10.0        # l/d above which a standard drill does not reach
SEV_ORDER = {"critical": 0, "major": 1, "minor": 2}


def it_grade(size: float, band_mm: float) -> int:
    """Finest ISO tolerance grade that the band still fits (band ≤ IT value)."""
    k = min(bisect.bisect_left(SIZES, max(size, 1e-6)), len(SIZES) - 1)
    um = band_mm * 1000
    for g in sorted(IT):
        if um <= IT[g][k] + 1e-6:
            return g
    return 13


def tol_band(text: str | None) -> float | None:
    """Width of a tolerance written as ±a, +a/-b, +a/0, -a/-b."""
    if not text:
        return None
    t = str(text).replace("−", "-").replace(" ", "")
    m = re.fullmatch(r"±(\d*\.?\d+)", t)
    if m:
        return 2 * float(m.group(1))
    m = re.fullmatch(r"([+-]?\d*\.?\d+)/([+-]?\d*\.?\d+)", t)
    if m:
        return abs(float(m.group(1)) - float(m.group(2)))
    return None


def _issue(code, severity, title, detail, fix, feature_ids=(), face_ids=()):
    return {"code": code, "severity": severity, "title": title, "detail": detail, "fix": fix,
            "feature_ids": list(feature_ids), "face_ids": sorted(set(face_ids))}


def _feat_faces(feats, ids):
    by = {f["id"]: f for f in feats}
    return [i for fid in ids for i in by.get(fid, {}).get("face_ids", [])]


def issues(result: dict, machine=None) -> list[dict]:
    out = []
    mat = result.get("material") or {}
    feats = result.get("features") or []
    plan = result.get("plan") or {}
    geo = result.get("geometry_check") or {}

    # --- the model itself
    if geo and (not geo.get("solid", True) or not geo.get("valid", True)):
        out.append(_issue("not_solid", "critical", "The model is not a closed, valid solid",
                          "Open shells or broken faces give wrong features, stock and toolpaths.",
                          "Export a closed solid (STEP AP214/242) from CAD, or heal the model and upload it again."))
    thin = [w for w in geo.get("thin_walls", []) if w["thickness"] < THIN]
    if thin:
        tmin = min(w["thickness"] for w in thin)
        out.append(_issue("thin_wall", "major", f"Thin wall {tmin:.2f} mm",
                          f"{len(thin)} face(s) back onto material thinner than {THIN} mm: the wall deflects and "
                          "chatters under the cutter.",
                          "Finish thin walls last with light radial steps (ae ≤ 0.1 mm), support the wall, or leave "
                          "the opposite side stock until the wall is finished.",
                          face_ids=[w["face"] for w in thin]))

    # --- material
    if mat.get("status") != "resolved":
        out.append(_issue("material_unknown", "critical", "Material not identified",
                          "No material on the drawing and none chosen: tooling and cutting data are withheld.",
                          "Upload the drawing PDF or choose the material and hardness."))
    else:
        hrc = mat.get("hardness_hrc")
        if hrc and max(hrc) > MAX_HRC:
            out.append(_issue("too_hard", "critical", f"Hardness {max(hrc):g} HRC",
                              f"Above {MAX_HRC:g} HRC solid carbide milling and drilling are not viable.",
                              "Machine soft and harden afterwards, or plan grinding / EDM for the hard state."))
        cond = f"{mat.get('condition') or ''} {mat.get('designation') or ''}"
        if not hrc and (mat.get("iso") == "H" or HARDENED.search(cond)):
            out.append(_issue("hardness_missing", "minor", "Heat-treated grade without a hardness",
                              "The condition says hardened or aged, but no hardness is known: cutting data assume "
                              "the subgroup's reference hardness.",
                              "Enter the hardness from the drawing or the material certificate."))

    # --- machine
    if machine is not None:
        size = sorted(result.get("size") or [0, 0, 0])
        travel = sorted(machine.travel)
        if any(s > t for s, t in zip(size, travel)):
            out.append(_issue("too_big", "critical", f"Part too big for {machine.name}",
                              f"Part {' × '.join(f'{v:g}' for v in result.get('size', []))} mm against travel "
                              f"{' × '.join(f'{v:g}' for v in machine.travel)} mm.",
                              "Choose a larger machine."))
        if machine.axes < 5:
            tilted = [s for s in result.get("setups", []) if s.get("tilt_deg", 0) > 0.5 and s.get("kind") != "edm"]
            if tilted:
                fids = [f for s in tilted for f in s.get("feature_ids", [])]
                out.append(_issue("tilt_on_3axis", "major",
                                  f"{len(tilted)} tilted setup(s) on a {machine.axes}-axis machine",
                                  "Setups " + ", ".join(f"{s['id']} ({s['tilt_deg']:g}°)" for s in tilted) +
                                  " need the part tilted to the tool.",
                                  "Use a 5-axis machine, or angle fixtures / a sine vice for each tilted setup.",
                                  fids, _feat_faces(feats, fids)))

    # --- features
    reached = {f for s in result.get("setups", []) for f in s.get("feature_ids", [])}
    if result.get("setups") and reached:
        stepped = {st["feature_id"] for st in plan.get("steps", [])}
        lost = [f["id"] for f in feats if f["id"] not in reached and f["id"] not in stepped
                and f.get("kind") not in ("marking", "wall", "face")]   # walls / faces go with the profile pass
        if lost:
            out.append(_issue("unreachable", "major", f"{len(lost)} feature(s) not reached from any setup",
                              "No tool direction reaches these faces.",
                              "Check for undercuts or hidden faces; plan a special tool, EDM or another setup.",
                              lost, _feat_faces(feats, lost)))
    deep = [f for f in feats if f.get("kind") == "hole" and (f["dims"].get("l_over_d") or 0) > DEEP_LD]
    if deep:
        worst = max(f["dims"]["l_over_d"] for f in deep)
        out.append(_issue("deep_hole", "major", f"Deep hole l/d {worst:.0f}",
                          f"Beyond {DEEP_LD:g}×D standard drills do not reach.",
                          "Pilot 2×D, then a long-series drill (special LU) or a gun drill, with internal coolant.",
                          [f["id"] for f in deep], [i for f in deep for i in f["face_ids"]]))
    micro = [f for f in feats if f.get("kind") == "concave_radius" and 0 < (f["dims"].get("radius") or 9) < MICRO]
    if micro:
        out.append(_issue("micro_radius", "major", f"Internal radius below {MICRO} mm",
                          "Smallest " + f"R{min(f['dims']['radius'] for f in micro):g}" +
                          ": needs a micro end mill or EDM.",
                          "Ask whether a larger radius is allowed, or plan micro milling / EDM.",
                          [f["id"] for f in micro], [i for f in micro for i in f["face_ids"]]))
    tight = []
    for f in feats:
        band = tol_band(f["dims"].get("tolerance"))
        size = f["dims"].get("diameter") or f["dims"].get("width") or f["dims"].get("depth")
        if band and size:
            g = it_grade(size, band)
            if g <= 6:
                tight.append((f, g, band, size))
    if tight:
        fin = min(t[1] for t in tight)
        out.append(_issue("tight_tolerance", "major", f"Tolerance IT{fin} or finer",
                          "; ".join(f"{f['id']}: {s:g} mm, band {b * 1000:.0f} µm → IT{g}" for f, g, b, s in tight[:6]),
                          "Ream, fine-bore or grind these features and measure in process; IT5 or finer needs "
                          "grinding or honing.",
                          [t[0]["id"] for t in tight], [i for t in tight for i in t[0]["face_ids"]]))

    # --- plan
    edm = sorted({s["feature_id"] for s in plan.get("steps", []) if (s.get("tool") or {}).get("id") == "EDM"
                  or "wire edm" in s.get("action", "").lower()})
    if edm:
        out.append(_issue("edm", "major", f"{len(edm)} feature(s) need wire EDM",
                          "No cutter fits: these are made outside the milling machine.",
                          "Plan the EDM operation and its start holes, or ask for a larger radius / gap.",
                          edm, _feat_faces(feats, edm)))
    tools = plan.get("tools", [])
    specials = [t for t in tools if t.get("special") or t.get("status") == "special"]
    if specials:
        out.append(_issue("specials", "minor", f"{len(specials)} Special tool(s)",
                          "No standard article meets the dimensions: quote and lead time needed.",
                          "Request the Specials quote early, or relax the dimension (reach, radius) if the "
                          "drawing allows."))
    tiny = [t for t in tools if 0 < (t.get("dia") or 9) < MICRO_TOOL]
    if tiny:
        out.append(_issue("micro_tool", "major", f"Micro tool Ø{min(t['dia'] for t in tiny):g}",
                          f"{len(tiny)} tool(s) below Ø{MICRO_TOOL} mm need a high-speed spindle (≥ 20 000 rpm), "
                          "tight runout and light cuts.",
                          "Use a high-speed machine or a speeder; check runout ≤ 3 µm."))
    return out


def assess(result: dict, machine=None) -> dict:
    acc = result.get("assessment_accepted") or {}
    found = issues(result, machine)
    for i in found:
        if i["code"] in acc and i["severity"] != "critical":
            i["accepted"] = acc[i["code"]]
    found.sort(key=lambda i: (SEV_ORDER[i["severity"]], i["code"]))
    if any(i["severity"] == "critical" for i in found):
        status = "Blocked"
    elif any(i["severity"] == "major" and not i.get("accepted") for i in found):
        status = "Ready with warnings"
    else:
        status = "Ready"
    return {"status": status, "machine": getattr(machine, "id", None), "issues": found,
            "counts": {s: sum(1 for i in found if i["severity"] == s) for s in SEV_ORDER}}


def accept(result: dict, code: str, reason: str, by: str = "") -> dict:
    """Accept a major or minor issue with a reason. Critical issues stay blocking."""
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("Give a reason for accepting the issue.")
    sev = {i["code"]: i["severity"] for i in issues(result)}
    if code not in sev and code != "tilt_on_3axis" and code != "too_big":
        raise ValueError(f"No issue {code} on this part.")
    if sev.get(code) == "critical" or code == "too_big":
        raise ValueError("A critical issue cannot be accepted: fix the cause first.")
    result.setdefault("assessment_accepted", {})[code] = {"reason": reason[:300], "by": by}
    return result["assessment_accepted"][code]
