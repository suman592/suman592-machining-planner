"""Dynamic (trochoidal) milling layer.

For each slot, cavity (pocket) and deep open shoulder, look at the topography around the
floor (which sides are walled, width, depth) and, where a trochoidal / dynamic tool path pays
off, propose it as an alternative to the conventional roughing step: CCR end-mill family by
material, cutter Ø, cutting-length class, axial levels, radial engagement and chip thinning.

Sources: CERATIZIT "Trochoidal milling" know-how page (deep slots and high flanks, CircularLine
CCR end mills, CCR-UNI 6 flutes with chip breaker, CCR-AL 4 flutes up to 4×D in aluminium /
3×D in steel, cut over the full flute length, small engagement angle) and the CERATIZIT OCM
milling test (Ø10 VHM end mill in 1.4104). Rules such as "cutter ≤ 70 % of slot width" and the
ae bands are general dynamic-milling practice and are tagged Chart-fallback. No article
numbers, catalogue Vc or fz are produced here.
"""
from __future__ import annotations

import math

from .materials import Material

STD = [3, 4, 5, 6, 8, 10, 12, 16, 20]
# radial engagement band, % of D, by ISO group (H after the hardness gate)
AE_PCT = {"P": (10, 15), "M": (8, 12), "K": (12, 15), "N": (15, 25), "S": (5, 8), "H": (3, 6), "O": (10, 15)}
CONF = "Chart-fallback (dynamic-milling practice; no field data for this part yet)"
WIDTH_RATIO = 0.7  # cutter Ø ≤ 70 % of the width the trochoid runs in
REFERENCES = [
    {"source": "CERATIZIT OCM milling test", "material": "1.4104", "tool": "VHM end mill Ø10",
     "conventional": "S5000, F1200, ap 5.5 mm, overlap 5 mm: 21 min 35 s; tool worn after 2 parts",
     "dynamic": "S8000, F4800, ap 22 mm, overlap 1.4 mm: 6 min 59 s; tool after 6 parts",
     "result": "machining time and tool wear each reduced by a factor of about 3"},
    {"source": "CERATIZIT trochoidal milling know-how (CCR-UNI)", "material": "1.4404, dry",
     "tool": "CCR-UNI, 6 flutes, chip breaker",
     "conventional": "12 min", "dynamic": "5½ min", "result": "tool life tripled"},
]


def chip_thinning(d: float, ae: float) -> float:
    """hex factor: feed-per-tooth multiplier that keeps the max chip thickness of a ≥ 50 % cut."""
    if ae >= d / 2:
        return 1.0
    return d / (2 * math.sqrt(ae * (d - ae)))


def ccr_family(mat: Material):
    """(ISO group after hardness gate, first family, alternative, flutes or None, max length class)."""
    lo = mat.hardness_hrc[0] if mat.hardness_hrc else None
    iso = mat.iso or "O"
    if lo is not None and lo >= 45 and iso in "PMKH":
        iso = "H"
    return {
        "P": ("P", "CCR UNI (CircularLine, chip breaker)", "SilverLine 50976/50977", 6, 3),
        "K": ("K", "CCR UNI (CircularLine, chip breaker)", "SilverLine 50976/50977", 6, 3),
        "M": ("M", "CCR VA (CircularLine)", "CCR UNI", None, 3),
        "S": ("S", "CCR TI (CircularLine)", "MonsterMill ISO-S", None, 3),
        "H": ("H", "CCR H (CircularLine)", "HCR / BlueLine", None, 2),
        "N": ("N", "CCR ALU (CCR-AL, 4 flutes)", "PCR ALU", 4, 4),
        "O": ("O", "—", "—", None, 2),
    }[iso] if not (iso == "P" and (mat.subgroup or "").startswith("P.4")) else (
        "P", "CCR UNI (CircularLine, chip breaker)", "CCR VA (stainless P.4)", 6, 3)


def _std_below(x):
    c = [d for d in STD if d <= x + 1e-9]
    return c[-1] if c else None


def _axis(v):
    a = [abs(x) for x in v]
    return a.index(max(a))


def classify_floor(floor, features):
    """Walls around a floor → ('pocket'|'slot'|'shoulder'|'open', width, length, wall ids)."""
    fb = floor.dims.get("bbox")
    if not fb:
        return "open", 0.0, 0.0, []
    a = _axis(floor.approach)
    sign = 1 if floor.approach[a] > 0 else -1
    level = fb[a]
    b, c = [i for i in range(3) if i != a]
    sides, ids = set(), []
    for w in features:
        if w.kind not in ("wall", "face", "floor") or not w.dims.get("bbox") or w.id == floor.id:
            continue
        n = w.dims.get("facing") or w.approach
        k = _axis(n)
        if k == a or abs(n[k]) < 0.9:
            continue
        wb = w.dims["bbox"]
        # wall must stand on the floor and rise from it towards the open (tool) side
        lo_a, hi_a = wb[a], wb[a + 3]
        if not (lo_a - 0.5 <= level <= hi_a + 0.5):
            continue
        rise = (hi_a - level) if sign > 0 else (level - lo_a)
        if rise < 0.5:
            continue
        o = c if k == b else b  # other in-plane axis: wall must overlap the floor along it
        if wb[o + 3] < fb[o] + 0.5 or wb[o] > fb[o + 3] - 0.5:
            continue
        pos = wb[k]
        if abs(pos - fb[k]) < 0.5 and n[k] > 0:
            sides.add((k, "min"))
        elif abs(pos - fb[k + 3]) < 0.5 and n[k] < 0:
            sides.add((k, "max"))
        else:
            continue
        ids.append(w.id)
    ext = {b: fb[b + 3] - fb[b], c: fb[c + 3] - fb[c]}
    pairs = [k for k in (b, c) if (k, "min") in sides and (k, "max") in sides]
    if len(pairs) == 2:
        kind = "pocket"
        width = min(ext.values())
        length = max(ext.values())
    elif len(pairs) == 1:
        k = pairs[0]
        kind = "slot"
        width = ext[k]
        length = ext[c if k == b else b]
    elif sides:
        kind = "shoulder"
        k = next(iter(sides))[0]
        width = ext[k]
        length = ext[c if k == b else b]
    else:
        return "open", 0.0, 0.0, []
    return kind, round(width, 3), round(length, 3), ids


def _length_class(depth, d, max_class):
    for cls in range(2, max_class + 1):
        if cls * d >= depth + 0.5:
            return cls, 1
    return max_class, math.ceil((depth + 0.5) / (max_class * d))


def _option(n, area, fids, width, length, depth, mat, conv_step, entry):
    grp, fam, alt, flutes, max_cls = ccr_family(mat)
    if fam == "—":
        return None
    cap = WIDTH_RATIO * width if width else 20
    d = _std_below(min(cap, 20, max(depth / 2.0, 6)))
    if d is None or depth < d:  # needs at least 1×D of depth to pay off
        return None
    cls, levels = _length_class(depth, d, max_cls)
    lo, hi = AE_PCT[grp]
    pct = round((lo + hi) / 2)
    ae = round(d * pct / 100, 2)
    ap = round(depth / levels, 2)
    k = round(chip_thinning(d, ae), 2)
    conv = "—"
    conv_levels = math.ceil(depth / max(conv_step["dia"] or d, 1)) if conv_step else math.ceil(depth / d)
    if conv_step:
        t = conv_step
        conv = (f"{conv_step_action(t)} Ø{t['dia']} {t['family']}: high engagement, "
                f"about {conv_levels} axial level(s) of ≤ 1×D")
    why = [f"{area} {width:.1f} wide × ↓{depth:.1f}" if width else f"{area} ↓{depth:.1f}",
           f"Ø{d} = largest standard cutter ≤ {int(WIDTH_RATIO * 100)} % of the width, so the trochoid has room to circle"
           if width else f"Ø{d} sized for ↓{depth:.1f} in {levels} level(s)",
           f"Full flute length in one cut ({cls}×D, ap {ap:.1f} mm) instead of {conv_levels} conventional level(s): "
           "wear spreads over the whole edge",
           f"Small radial step ae {ae} mm ({pct} % of D) keeps the engagement angle low; raise catalogue fz by ×{k} "
           "for chip thinning (same max chip thickness)"]
    return {
        "id": f"DY{n}", "area": area, "feature_ids": fids,
        "label": f"{area}: {width:.1f} × {length:.1f}, ↓{depth:.1f}" if width else f"{area}: ↓{depth:.1f}",
        "geometry": {"width": round(width, 3), "length": round(length, 3), "depth": round(depth, 3)},
        "tool": {"type": "Dynamic-milling end mill", "family": fam, "alternative": alt, "dia": d,
                 "flutes": flutes, "cutting_length": f"{cls}×D (≥ {ap + 1:.0f} mm)",
                 "corner": "corner radius 0.5–1.0 recommended" if d >= 6 else "sharp or small chamfer"},
        "strategy": {"path": "Trochoidal / dynamic, climb milling, constant engagement", "ap": ap,
                     "axial_levels": levels, "ae": ae, "ae_pct": pct, "ae_band_pct": [lo, hi],
                     "chip_thinning_k": k, "entry": entry,
                     "chips": "air blast or dry where the material allows (heat goes out with the chip); chip breaker "
                              "keeps chips short over the long flute"},
        "conventional": conv, "why": why, "confidence": CONF, "references": REFERENCES,
    }


def conv_step_action(t):
    return t.get("type", "End mill")


def dynamic_options(features, material: Material, plan=None) -> list[dict]:
    if material is None or material.status != "resolved":
        return []
    steps = {}
    for s in (plan.steps if plan is not None else []):
        steps.setdefault(s.feature_id, s.tool)
    out, used = [], set()
    order = sorted(features, key=lambda f: -(f.dims.get("depth") or 0) if f.kind == "floor" else 0)
    for f in order:
        if f.id in used:
            continue
        if f.kind == "slot":
            w, depth = f.dims["width"], f.dims.get("depth", 0)
            if w < 2.0 or depth / max(w, 1e-6) > 6:
                continue
            o = _option(len(out) + 1, "Slot", [f.id], w, f.dims.get("length", 0), depth, material, steps.get(f.id),
                        "from the open slot end; else helix or pre-drilled start hole")
        elif f.kind == "floor":
            kind, w, length, walls = classify_floor(f, features)
            depth = f.dims.get("depth", 0)
            if kind == "open":
                continue
            area, entry = {
                "pocket": ("Pocket", "helix Ø ≥ 1.5×D at ≤ 2° or a pre-drilled start hole (closed cavity)"),
                "slot": ("Slot", "from the open slot end; arc in, never plunge"),
                "shoulder": ("Shoulder (heavy roughing)", "from outside the part on an arc"),
            }[kind]
            o = _option(len(out) + 1, area, [f.id, *walls], 0 if kind == "shoulder" else w, length, depth, material,
                        steps.get(f.id), entry)
            if o and kind == "shoulder":
                o["geometry"]["width"] = w
        else:
            continue
        if o:
            from . import catalog
            t = o["tool"]
            r = catalog.pick({"type": "Dynamic milling end mill (trochoidal)", "family": t["family"], "dia": t["dia"],
                              "reach": f"≥ {o['strategy']['ap'] + 0.5:.1f} mm"}, material)
            if not r["article"] and t.get("alternative") and t["alternative"] != "—":
                r2 = catalog.pick({"type": "Dynamic milling end mill (trochoidal)", "family": t["alternative"],
                                   "dia": t["dia"], "reach": f"≥ {o['strategy']['ap'] + 0.5:.1f} mm"}, material)
                if r2["article"]:
                    r2["note"] = f"{t['family'].split(' (')[0]} has no Ø{t['dia']}: {t['alternative']} used."
                    t["family"], t["alternative"] = t["alternative"], t["family"]
                    t["flutes"] = None
                    r = r2
            t["article"], t["article_note"], t["cutting"] = r["article"], r["note"], r["cutting"]
            if r["article"] and r["article"].get("z"):
                t["flutes"] = r["article"]["z"]
            out.append(o)
            used.update(o["feature_ids"])
    out.sort(key=lambda o: o["feature_ids"][0])
    for i, o in enumerate(out, 1):
        o["id"] = f"DY{i}"
    return out
