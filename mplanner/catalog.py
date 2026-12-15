"""Query layer over the imported CERATIZIT data (filled in by ctdata.DataHub.reload).

pick(tool, material) turns a planned tool (family / series, Ø, reach) into:
- article: the shortest standard Toolfinder article that has the Ø and the reach,
- cutting: catalogue Vc (and range) and fz for the operation band, n and vf,
- evidence: CERATIZIT field records (MTT) for this subgroup and portfolio.
Nothing is invented: when the data has no match, the field is None with a note.
"""
from __future__ import annotations

import copy
import math
import re

TF = None   # Toolfinder catalogue (no prices)
GD = None   # Application Guide engine bundle (sanitised)
MASTER = None   # CERATIZIT master catalogue (master.build): drills, end mills, neck data, advisor rules

MILL_FAMS = [("silverline", "Silverline"), ("blueline", "Blueline"), ("hcr", "HCR"), ("ccr ti", "CCR TI"),
             ("ccr h", "CCR H"), ("ccr va", "CCR VA"), ("ccr uni", "CCR UNI"), ("ccr alu", "CCR ALU"),
             ("iso s", "ISO S"), ("iso-s", "ISO S"), ("pcr alu", "PCR ALU"), ("aluline", "Aluline"),
             ("pcr uni", "PCR UNI"), ("s-cut", "S-Cut"), ("micro", "Micro"), ("frp", "FRP CR"), ("scr", "SCR"),
             ("tcr", "TCR"), ("icr", "ICR"), ("mcr", "MCR"), ("core line", "Core Line")]
DRILL_FAMS = [("wtx-deep", "WTX Deep UNI"), ("wtx-speed", "WTX Speed UNI"), ("wtx-180", "WTX 180°"),
              ("wtx-ti", "WTX ISO-S"), ("wtx-va", "WTX VA"), ("wtx (aluminium", "WTX AL"), ("wtx-uni", "WTX UNI")]
NO_PICK = ("spot drill", "reamer", "thread mill", "wire edm", "engraving", "taper", "t-slot", "undercut")


def set_data(toolfinder, guide):
    global TF, GD
    TF, GD = toolfinder, guide


def set_master(m):
    global MASTER
    MASTER = m


def loaded() -> dict:
    return {"toolfinder": TF is not None, "guide": GD is not None}


def status() -> dict:
    return {"toolfinder": TF and {"version": TF.get("version"), "build": TF.get("build")},
            "guide": GD and {"version": GD.get("version"), "built": GD.get("built")}}


# ---------------- helpers ----------------
def _first_match(text: str, table):
    t = text.lower()
    hits = [(t.find(k), v) for k, v in table if k in t]
    return min(hits)[1] if hits else None


def series_of(family: str) -> list[str]:
    out = []
    for a, b in re.findall(r"\b(5\d{4})\s*[–-]\s*(5\d{4})\b", family):
        out += [str(x) for x in range(int(a), int(b) + 1)]
    out += re.findall(r"\b(5\d{4})\b", family)
    seen = []
    for s in out:
        if s not in seen:
            seen.append(s)
    return seen


def reach_mm(reach: str | None, dia: float | None) -> float:
    if not reach:
        return 0.0
    m = re.search(r"(\d+(?:\.\d+)?)", reach)
    v = float(m.group(1)) if m else 0.0
    return v * (dia or 0) if "×D" in reach else v


def _ld_class(reach: str | None) -> int:
    m = re.search(r"(\d+)\s*×D", reach or "")
    return int(m.group(1)) if m else 3


def band_of(tool_type: str) -> float:
    t = tool_type.lower()
    if "slot" in t or "centre-cutting" in t:
        return 0.8
    if "rough" in t:
        return 0.35
    return 0.15


REGIME = [("trochoid", "Trochoidal"), ("dynamic", "Trochoidal"), ("slot", "Slotting"), ("centre-cutting", "Ramping"),
          ("rough", "Side milling"), ("finish", "Finishing"), ("ball", "Finishing"), ("corner", "Finishing")]


def regime_of(tool_type: str) -> str:
    return _first_match(tool_type, REGIME) or "Side milling"


# ---------------- articles ----------------
def _article_row(r: dict, kind: str) -> dict:
    keys = ("art", "desc", "dc", "apmx", "oal", "shank", "z") if kind == "mill" else \
        ("art", "desc", "dc", "lc", "lu", "ld", "oal", "shank", "coolant", "family")
    return {k: r.get(k) for k in keys}


def _pick_mill(t: dict):
    fam, dia = t.get("family") or "", t.get("dia")
    series = series_of(fam)
    tff = _first_match(fam, MILL_FAMS)
    rows = [r for r in TF["endmills"] if dia and abs((r.get("dc") or 0) - dia) < 0.005]
    if series:
        rows = [r for r in rows if any(r["art"].startswith(s) for s in series)]
        rows.sort(key=lambda r: (min(i for i, s in enumerate(series) if r["art"].startswith(s)),))
    elif tff:
        rows = [r for r in rows if r.get("family") == tff]
    else:
        return None, [], "Family not in the Toolfinder catalogue."
    if not rows:
        return None, [], f"No standard Ø{dia} article in {', '.join(series) or tff}."
    need = reach_mm(t.get("reach"), dia)
    fit = [r for r in rows if (r.get("apmx") or 0) + 1e-6 >= need] or []
    if not fit:
        longest = max(rows, key=lambda r: r.get("apmx") or 0)
        return None, [_article_row(longest, "mill")], (f"No standard Ø{dia} article reaches {need:.0f} mm "
                                                        f"(longest ap max {longest.get('apmx')} mm): reduced-neck or special.")
    order = {s: i for i, s in enumerate(series)}
    fit.sort(key=lambda r: (order.get(r["art"][:5], 0), r.get("apmx") or 0, r.get("oal") or 0))
    return _article_row(fit[0], "mill"), [_article_row(r, "mill") for r in fit[1:4]], ""


def _pick_drill(t: dict):
    fam, dia = t.get("family") or "", t.get("dia")
    tff = _first_match(fam, DRILL_FAMS)
    if not tff:
        return None, [], "Drill family not in the Toolfinder catalogue."
    rows = [r for r in TF["drills"] if r.get("family") == tff and dia and abs((r.get("dc") or 0) - dia) < 0.005]
    ld = _ld_class(t.get("reach")) if "×D" in (t.get("reach") or "") else 0
    fit = [r for r in rows if (r.get("ld") or 0) >= ld]
    if not fit and tff == "WTX UNI" and ld > 5:
        deep = [r for r in TF["drills"] if r.get("family") == "WTX Deep UNI" and abs((r.get("dc") or 0) - dia) < 0.005
                and (r.get("ld") or 0) >= ld]
        if deep:
            deep.sort(key=lambda r: (r.get("ld") or 0, r["art"]))
            return _article_row(deep[0], "drill"), [_article_row(r, "drill") for r in deep[1:4]], \
                f"WTX UNI has no Ø{dia} at {ld}×D: WTX Deep UNI used."
    if not rows:
        return None, [], f"No standard Ø{dia} article in {tff}."
    if not fit:
        return None, [_article_row(max(rows, key=lambda r: r.get("ld") or 0), "drill")], \
            f"No {tff} Ø{dia} at {ld}×D: use WTX Deep UNI or a special."
    fit.sort(key=lambda r: (r.get("ld") or 0, -(r.get("coolant") or 0) if ld >= 5 else (r.get("coolant") or 0), r["art"]))
    return _article_row(fit[0], "drill"), [_article_row(r, "drill") for r in fit[1:4]], ""


# ---------------- cutting data ----------------
def _cat_entry(t: dict, art: dict | None, sub: str):
    fam = t.get("family") or ""
    cands = []
    for s in ([art["art"][:5]] if art else []) + series_of(fam):
        for e in GD.get("seriesIndex", {}).get(s, []):
            cands.append((e["fam"], e.get("lc", "std")))
    if not cands:
        tff = _first_match(fam, MILL_FAMS)
        typ = "Ball nose" if "ball" in t.get("type", "").lower() else "End mill"
        for k, v in GD["cat"].items():
            if v.get("portfolio") == tff and k.endswith(typ):
                cands.append((k, "std"))
    for name, lc in cands:
        e = GD["cat"].get(name, {}).get("len", {}).get(lc, {}).get(sub)
        if e and e.get("vc"):
            return name, lc, e
    return None, None, None


def _fz_at(grid: dict, dia: float, band: float):
    if not grid:
        return None
    mids = GD.get("bandMid", [0.15, 0.35, 0.8])
    bi = min(range(len(mids)), key=lambda i: abs(mids[i] - band))
    pts = sorted((float(k), v) for k, v in grid.items())
    d0, vals = min(pts, key=lambda p: abs(math.log(p[0] / dia)))
    v = vals[bi] if bi < len(vals) and vals[bi] else next((x for x in vals if x), None)
    if v is None:
        return None
    return v * (dia / d0) ** GD.get("dcExp", 0.84)


def cutting(t: dict, art: dict | None, sub: str | None):
    if not GD or not sub or not t.get("dia"):
        return None
    name, lc, e = _cat_entry(t, art, sub)
    if not e:
        return None
    dia = t["dia"]
    band = band_of(t.get("type", ""))
    vc = e["vc"] if lc != "long" or not e.get("vcLong") else e["vcLong"]
    fz = _fz_at(e.get("fz") or {}, dia, band)
    n = round(vc * 1000 / (math.pi * dia))
    z = (art or {}).get("z")
    return {"vc": vc, "vc_range": [e.get("vcmin"), e.get("vcmax")], "fz": round(fz, 4) if fz else None,
            "band": band, "n": n, "vf": round(fz * z * n) if fz and z else None, "z": z,
            "source": f"Application Guide {GD.get('version')} · {name} ({lc})"}


# ---------------- field evidence ----------------
def evidence(t: dict, sub: str | None, iso: str | None):
    if not GD:
        return None
    port = _first_match(t.get("family") or "", MILL_FAMS) or _first_match(t.get("family") or "", DRILL_FAMS)
    reg = regime_of(t.get("type", ""))
    rows = [r for r in GD["library"] if r.get("vendor") == "CERATIZIT" and r.get("portfolio") == port
            and (r.get("sub") == sub)]
    if not rows:
        return {"n": 0, "wins": 0, "critical": 0, "losses": 0, "reports": [], "validated": None, "regime": reg}
    v = lambda s: sum(1 for r in rows if (r.get("verdict") or "").startswith(s))  # noqa: E731
    val = [r for r in rows if r.get("regime") == reg and (r.get("verdict") or "").startswith("Win")]
    return {"n": len(rows), "wins": v("Win"), "critical": v("Critical"), "losses": v("Loss"), "regime": reg,
            "reports": sorted({r["id"] for r in rows if (r.get("src") == "MTT")}),
            "validated": sorted({r["id"] for r in val if r.get("src") == "MTT"}) or None}


# ---------------- public ----------------
def pick(t: dict, material) -> dict:
    out = {"article": None, "alternatives": [], "cutting": None, "evidence": None, "note": ""}
    typ = (t.get("type") or "").lower()
    if t.get("status") in ("standard", "special", "catalogue"):     # sized from the master catalogue already
        out.update(article=t.get("article"), alternatives=t.get("alternatives", []), note=t.get("note", ""))
    elif TF and not any(k in typ for k in NO_PICK) and t.get("dia"):
        if "drill" in typ:
            out["article"], out["alternatives"], out["note"] = _pick_drill(t)
        else:
            out["article"], out["alternatives"], out["note"] = _pick_mill(t)
    elif TF and any(k in typ for k in NO_PICK):
        out["note"] = "Special or catalogue-only item: not in the Toolfinder data."
    sub = getattr(material, "subgroup", None)
    if "drill" not in typ:
        out["cutting"] = cutting(t, out["article"], sub)
        out["evidence"] = evidence(t, sub, getattr(material, "iso", None))
    return out


def enrich(plan: dict, material) -> dict:
    plan = copy.deepcopy(plan)
    plan["catalogue"] = status()
    if not (TF or GD) or material is None or getattr(material, "status", "") != "resolved":
        return plan
    for t in plan.get("tools", []):
        r = pick(t, material)
        t.update(r)
        tags = []
        if r["article"] and t.get("status") == "standard":
            tags.append("Article: CERATIZIT master catalogue")
        elif r["article"]:
            tags.append("Article: Toolfinder")
        if r["cutting"]:
            tags.append("Cutting data: catalogue")
        if r["evidence"] and r["evidence"].get("validated"):
            tags.append("Validated per " + ", ".join(r["evidence"]["validated"][:3]))
        elif r["evidence"] and r["evidence"].get("critical"):
            tags.append("Critical-learning on record: check the field reports")
        if tags:
            t["confidence"] = (t.get("confidence") or "") + " · " + " · ".join(tags)
    return plan


def chip_k_band(dia: float, band: float = 0.15) -> float:
    """Chip-thinning factor already contained in a catalogue fz quoted for ae = band × D."""
    from .dynamic import chip_thinning
    return chip_thinning(dia, band * dia)
