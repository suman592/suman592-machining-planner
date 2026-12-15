"""CERATIZIT master catalogue: SC drills, SC end mills, SilverLine neck/reach data and the SC Advisor rules.

Sources (uploaded by an admin, stored privately, never in git):
* SCD_Catalog_All_Families.xlsx – one sheet per drill family / L/D (ARTICLE NO, DC, SHANK, OAL, LCF, LU, L/D,
  DESCRIPTION, Type, PRICE). Family, material group and application mode follow the SCD Tool Finder spec.
* Endmill_Portfolio_Consolidated.xlsx – "Unified Portfolio" (family, article, description, DC, APMAX, OAL, LH,
  LPR, SHANK, Z, …, tool type, geometry note).
* Silverline_Catalogue.pdf – catalogue tables with neck diameter DN, reach LH and projection LPR per article.
* SC_Advisor_Workbook.xlsx – ISO group × operation family matrix, family master and validated cutting data.

Prices are never imported. Every data fix applied on import is listed in the returned "quality" report.
"""
from __future__ import annotations

import datetime as dt
import io
import re
from collections import Counter, defaultdict

# ---------------- SCD Tool Finder spec: sheet → (family, material group, application mode) ----------------
SHEET_FAMILY_MAP = {
    "WTX UNI 3": ("WTX UNI", "Steel/Universal", "std"), "VA 3": ("WTX VA", "Stainless", "std"),
    "WPC UNI VA 3": ("WPC UNI / VA", "Steel/Universal", "std"), "WTX H 3": ("WTX H", "Hardened Steel", "std"),
    "WTX UNI 3 IK": ("WTX UNI", "Steel/Universal", "std"), "VA 3 IK": ("WTX VA", "Stainless", "std"),
    "WTX SPEED UNI 3 IK": ("WTX Speed UNI", "Steel/Universal", "hsd"),
    "WPC UNI VA 3 IK": ("WPC UNI / VA", "Steel/Universal", "std"), "WTX ISO S 3": ("WTX ISO-S", "HRSA/Titanium", "std"),
    "WTX 180 3": ("WTX 180°", "Steel/Universal", "std"),
    "WTX UNI 5": ("WTX UNI", "Steel/Universal", "std"), "VA 5": ("WTX VA", "Stainless", "std"),
    "WPC UNI 5": ("WPC UNI / VA", "Steel/Universal", "std"), "WTX UNI 5 IK": ("WTX UNI", "Steel/Universal", "std"),
    "Quattro 5": ("WTX Quattro", "Steel/Universal", "std"),
    "WTX Speed UNI VA 5": ("WTX Speed UNI/VA", "Steel/Universal", "hsd"), "VA 5 IK": ("WTX VA", "Stainless", "std"),
    "WTX AL 5": ("WTX AL", "Non-Ferrous/Alu", "std"), "WTX AL Pilot 5": ("WTX AL Pilot", "Non-Ferrous/Alu", "std"),
    "WPC UNI VA 5 IK": ("WPC UNI / VA", "Steel/Universal", "std"), "ISO S 5": ("WTX ISO-S", "HRSA/Titanium", "std"),
    "WTX 180 5": ("WTX 180°", "Steel/Universal", "std"), "Feed UNI": ("WTX Feed UNI", "Steel/Universal", "hfd"),
    "WTX HFDS": ("WTX HFDS", "Steel/Universal", "hfd"),
    "WTX Quattro 8": ("WTX Quattro", "Steel/Universal", "std"),
    "WTX Speed UNI VA 8": ("WTX Speed UNI/VA", "Steel/Universal", "hsd"),
    "WPC UNI 8 IK": ("WPC UNI / VA", "Steel/Universal", "std"), "WPC VA 8 IK": ("WTX VA", "Stainless", "std"),
    "WTX AL 8": ("WTX AL", "Non-Ferrous/Alu", "std"), "Feed UNI 8": ("WTX Feed UNI", "Steel/Universal", "hfd"),
    "WTX Quattro 12": ("WTX Quattro", "Steel/Universal", "std"),
    "WTX Speed VA 12": ("WTX Speed VA", "Stainless", "hsd"), "WTX AL 12": ("WTX AL", "Non-Ferrous/Alu", "std"),
    "WPC UNI 12 IK": ("WPC UNI / VA", "Steel/Universal", "std"), "Feed UNI 12": ("WTX Feed UNI", "Steel/Universal", "hfd"),
    "WTX Deep UNI 16": ("WTX Deep UNI", "Steel/Universal", "std"), "WTX Deep Al 16": ("WTX Deep AL", "Non-Ferrous/Alu", "std"),
    "WTX Deep UNI 20": ("WTX Deep UNI", "Steel/Universal", "std"), "WTX Deep AL 20": ("WTX Deep AL", "Non-Ferrous/Alu", "std"),
    "WTX Deep UNI 25": ("WTX Deep UNI", "Steel/Universal", "std"), "WTX Deep AL 25": ("WTX Deep AL", "Non-Ferrous/Alu", "std"),
    "WTX Deep UNI 30": ("WTX Deep UNI", "Steel/Universal", "std"), "WTX Deep AL 30": ("WTX Deep AL", "Non-Ferrous/Alu", "std"),
    "WTX Deep UNI 40": ("WTX Deep UNI", "Steel/Universal", "std"), "WTX Deep UNI 50": ("WTX Deep UNI", "Steel/Universal", "std"),
    "WTX Micro Pilot": ("WTX Micro Pilot", "Steel/Universal", "std"), "Mini 5": ("Mini Drill", "Steel/Universal", "std"),
    **{f"WTX Micro {k} IK": ("WTX Micro", "Steel/Universal", "std") for k in (5, 8, 12, 16, 20, 25, 30)},
    "WTX Finish BR 3": ("WTX Finish BR", "Steel/Universal", "dr"),
    "WTX Finish BR 100 3": ("WTX Finish BR100", "Steel/Universal", "dr"),
    "WTX Finish BR 5": ("WTX Finish BR", "Steel/Universal", "dr"),
    "WTX Feed BR100 3": ("WTX Feed BR100", "Steel/Universal", "dr"),
    "WTX Feed BR 100 5": ("WTX Feed BR100", "Steel/Universal", "dr"),
    "WTX Feed BR 3": ("WTX Feed BR", "Steel/Universal", "dr"), "WTX Feed BR 5": ("WTX Feed BR", "Steel/Universal", "dr"),
}
IK_BY_DESIGN = ("WTX DEEP", "WTX 180", "WTX HFDS", "FEED UNI", "WTX FINISH BR", "WTX FEED BR")

# SCD spec B.1 – drill families by ISO group, in priority tiers (H added for the hardened-steel line)
DRILL_TIERS = {
    "P": [["WTX UNI", "WTX Quattro", "WTX Feed UNI", "WTX HFDS"], ["WPC UNI / VA", "WTX Speed UNI/VA", "WTX 180°"],
          ["WTX VA"]],
    "M": [["WTX VA", "WTX Speed UNI/VA", "WTX Speed VA"], ["WPC UNI / VA", "WTX UNI"], []],
    "K": [["WTX UNI", "WTX Quattro"], ["WPC UNI / VA"], []],
    "N": [["WTX AL", "WTX AL Pilot", "WTX Deep AL"], [], []],
    "S": [["WTX ISO-S"], ["WTX VA", "WTX Speed UNI/VA"], []],
    "H": [["WTX H"], [], []],
}
APP_MODES = {"hfd": ("High Feed Drilling", ["WTX Feed UNI", "WTX HFDS"]),
             "hsd": ("High Speed Drilling", ["WTX Speed UNI/VA", "WTX Speed UNI", "WTX Speed VA"]),
             "dr": ("Drill Reaming", ["WTX Finish BR", "WTX Finish BR100", "WTX Feed BR", "WTX Feed BR100"])}
# families that only make sense in their own mode (not as a plain drill)
SPECIALIST = {"WTX Finish BR", "WTX Finish BR100", "WTX Feed BR", "WTX Feed BR100"}
DEEP_FAMILY = {"N": "WTX Deep AL"}            # deep-hole family per ISO group (default WTX Deep UNI)

# advisor family names → portfolio family names
ADVISOR_FAMILY = {
    "silverline": "Silverline", "s-cut uni": "S-Cut", "s-cut unimax": "S-Cut", "s-cut nr": "S-Cut", "s-cut": "S-Cut",
    "pcr uni": "PCR UNI", "ccr uni": "CCR UNI", "ccr va": "CCR VA", "ccr-va": "CCR VA", "iso-s": "ISO S",
    "monstermill iso-s": "ISO S", "tcr": "TCR", "ccr ti": "CCR TI", "scr": "SCR", "icr": "ICR", "hcr": "HCR",
    "blueline": "Blueline", "ccr h": "CCR H", "aluline": "Aluline", "pcr alu": "PCR ALU", "ccr alu": "CCR ALU",
    "coreline": "Core Line", "micro coreline": "Micro", "mcr": "MCR", "frp cr": "FRP CR",
}
OPS = ("Peripheral", "Full Slot", "Plunge", "Helical Plunge", "Ramping", "3D Profile", "Trochoidal", "Deburring")


def _num(v):
    if v is None or v == "" or v == "—" or v == "n/a":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------------- drills ----------------
def drill_ik(desc: str, sheet: str) -> bool:
    d, s = (desc or "").upper(), (sheet or "").upper()
    if ".IK." in d or "-IK-" in d or ".IK " in d or d.endswith(".IK"):
        return True
    if d.startswith("1B"):                       # CERATIZIT code: 1B = with internal coolant, 1A = without
        return True
    if s.endswith(" IK") or " IK " in s:
        return True
    return any(s.startswith(k) for k in IK_BY_DESIGN)


def parse_scd(xlsx: bytes, quality: dict | None = None) -> list[dict]:
    import openpyxl

    q = quality if quality is not None else {}
    wb = openpyxl.load_workbook(io.BytesIO(xlsx), read_only=True, data_only=True)
    out, unknown, fixes = [], [], []
    for ws in wb.worksheets:
        fam = SHEET_FAMILY_MAP.get(ws.title.strip())
        if not fam:
            unknown.append(ws.title)
            continue
        rows = ws.iter_rows(values_only=True)
        hdr = [str(h or "").strip().upper() for h in next(rows)]
        ix = {h: i for i, h in enumerate(hdr)}

        def col(r, name):
            i = ix.get(name)
            return r[i] if i is not None and i < len(r) else None

        for r in rows:
            art = col(r, "ARTICLE NO")
            if art is None or str(art).strip() == "":
                continue
            rec = {"art": str(art).strip().split(".")[0] if isinstance(art, float) else str(art).strip(),
                   "dc": _num(col(r, "DC")), "shank": _num(col(r, "SHANK")), "oal": _num(col(r, "OAL")),
                   "lc": _num(col(r, "LCF")), "lu": _num(col(r, "LU")), "ld": _num(col(r, "L/D")),
                   "desc": str(col(r, "DESCRIPTION") or "").strip(), "tp": col(r, "TYPE"),
                   "family": fam[0], "group": fam[1], "mode": fam[2], "sheet": ws.title.strip()}
            if rec["oal"] and rec["lc"] and rec["lc"] > rec["oal"]:        # OAL / LCF swapped in the source
                rec["oal"], rec["lc"] = rec["lc"], rec["oal"]
                fixes.append(rec["art"])
            if rec["lu"] and rec["lc"] and rec["lu"] > rec["lc"] + 1e-6:
                rec["lu"] = rec["lc"]
            rec["ld"] = int(rec["ld"]) if rec["ld"] else None
            rec["ik"] = drill_ik(rec["desc"], rec["sheet"])
            rec["coolant"] = 1 if rec["ik"] else 0          # Toolfinder-compatible key
            if rec["dc"]:
                out.append(rec)
    q["drill_sheets_unknown"] = unknown
    q["drill_oal_lcf_swapped"] = len(fixes)
    return out


# ---------------- end mills ----------------
REACH_IN_DESC = re.compile(r"\.(?:K|L|ML|EL|XL)(\d+(?:,\d+)?)(?:/(\d+(?:,\d+)?))?(?:\.|$|\s)")
RE_IN_DESC = re.compile(r"\.R(?:e)?(\d+(?:,\d+)?)\.")
CHAMFER_IN_DESC = re.compile(r"\.F(\d+,\d+)?\.")


def _kind(tool_type: str, desc: str) -> str:
    t = (tool_type or "").lower()
    if "ball" in t or ".RD." in desc:
        return "ball"
    if "bull" in t:
        return "bull"
    return "flat"


def parse_endmills(xlsx: bytes, quality: dict | None = None) -> list[dict]:
    import openpyxl

    q = quality if quality is not None else {}
    wb = openpyxl.load_workbook(io.BytesIO(xlsx), read_only=True, data_only=True)
    ws = wb["Unified Portfolio"] if "Unified Portfolio" in wb.sheetnames else wb.worksheets[-1]
    rows = ws.iter_rows(values_only=True)
    hdr = [str(h or "").strip() for h in next(rows)]
    ix = {h.lower(): i for i, h in enumerate(hdr)}

    def col(r, *names):
        for n in names:
            i = ix.get(n.lower())
            if i is not None and i < len(r):
                return r[i]
        return None

    out, oal_fix = [], 0
    for r in rows:
        art = col(r, "Article No.", "Article No")
        if art is None:
            continue
        desc = str(col(r, "Description") or "").strip()
        rec = {"art": str(art).strip(), "family": str(col(r, "Product Family") or "").strip(), "desc": desc,
               "dc": _num(col(r, "DC")), "apmx": _num(col(r, "APMAX", "APMX")), "oal": _num(col(r, "OAL")),
               "lh": _num(col(r, "LH")), "lpr": _num(col(r, "LPR")), "shank": _num(col(r, "SHANK")),
               "z": _num(col(r, "Z")), "remark": col(r, "Existing Remarks"), "type": col(r, "Tool Type")}
        rec["z"] = int(rec["z"]) if rec["z"] else None
        rec["kind"] = _kind(rec["type"], desc)
        geo = str(col(r, "Geometry Note") or "")
        m = re.search(r"R\s*(\d+(?:,\d+)?)", geo) or RE_IN_DESC.search(desc)
        rec["re"] = (rec["dc"] / 2 if rec["dc"] else None) if rec["kind"] == "ball" else \
            (float(m.group(1).replace(",", ".")) if m else 0.0)
        cm = CHAMFER_IN_DESC.search(desc)
        rec["edge"] = "radius" if rec["re"] else ("chamfer" if cm or "CHAMFER" in str(rec["remark"] or "").upper()
                                                   else "sharp")
        rm = REACH_IN_DESC.search(desc)
        if rm:
            reach = float(rm.group(1).replace(",", "."))
            rec["lh"] = max(rec["lh"] or 0, reach) or None
            if rm.group(2):
                o = float(rm.group(2).replace(",", "."))
                if not rec["oal"] or rec["oal"] < o * 0.6:
                    rec["oal"], oal_fix = o, oal_fix + 1
        if rec["oal"] and rec["apmx"] and rec["oal"] < rec["apmx"]:
            # shifted columns in the source: "APMAX" holds the reach, "OAL" the cutting length. Use the smaller as
            # flute length (safe for contact-length checks), the larger as reach; flag for confirmation.
            short, long_ = rec["oal"], rec["apmx"]
            rec["apmx"], rec["lh"] = short, max(rec["lh"] or 0, long_)
            rec["oal"], rec["uncertain"] = None, True
            oal_fix += 1
        rec["ik"] = ".IK" in desc.upper()
        if rec["dc"]:
            out.append(rec)
    q["endmill_oal_fixed"] = oal_fix
    return out


# ---------------- SilverLine catalogue (neck / reach) ----------------
COLS = ("DC", "RE", "APMX", "DN", "LH", "LPR", "OAL", "DCONMS", "CHW", "ZEFP")


def parse_silverline_text(pages: list[str]) -> dict:
    """{article: {dc, re, apmx, dn, lh, lpr, oal, shank, chw, z}} from the catalogue table text."""
    out = {}
    for txt in pages:
        cols = None
        for line in txt.splitlines():
            s = line.strip()
            if s.startswith("DC ") and "APMX" in s:
                toks = [t for t in re.split(r"\s+", s) if t.upper() in COLS or t.startswith("±")]
                cols = [t for t in toks if t in COLS]
                continue
            if not cols:
                continue
            arts = re.findall(r"\b(5\d{9})\b", s)
            if not arts:
                continue
            body = s[: s.find(arts[0])]
            nums = [float(x.replace(",", ".")) for x in re.findall(r"\d+(?:,\d+)?", body)]
            use = list(cols)
            if len(nums) == len(use) - 2 and "DN" in use and "LH" in use:   # no neck on this size
                use = [c for c in use if c not in ("DN", "LH")]
            elif len(nums) == len(use) - 1 and "CHW" in use:
                use = [c for c in use if c != "CHW"]
            if len(nums) != len(use):
                continue
            rec = dict(zip(use, nums))
            row = {"dc": rec.get("DC"), "re": rec.get("RE"), "apmx": rec.get("APMX"), "dn": rec.get("DN"),
                   "lh": rec.get("LH"), "lpr": rec.get("LPR"), "oal": rec.get("OAL"), "shank": rec.get("DCONMS"),
                   "chw": rec.get("CHW"), "z": int(rec["ZEFP"]) if rec.get("ZEFP") else None}
            for a in arts:
                out[a] = row
    return out


def parse_silverline(pdf: bytes) -> dict:
    from pypdf import PdfReader

    r = PdfReader(io.BytesIO(pdf))
    return parse_silverline_text([p.extract_text() or "" for p in r.pages])


# ---------------- SC Advisor workbook ----------------
def _families(cell) -> list[str]:
    out = []
    for part in re.split(r"\|", str(cell or "")):
        k = part.strip().lower()
        if not k or k == "-":
            continue
        fam = ADVISOR_FAMILY.get(k) or next((v for kk, v in ADVISOR_FAMILY.items() if k.startswith(kk)), None)
        if fam and fam not in out:
            out.append(fam)
    return out


def parse_advisor(xlsx: bytes) -> dict:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(xlsx), read_only=True, data_only=True)
    matrix = defaultdict(dict)
    fams, params = {}, []
    if "Application Guide" in wb.sheetnames:
        part = "A"
        for r in wb["Application Guide"].iter_rows(values_only=True):
            c0 = str(r[0] or "").strip()
            if c0.startswith("PART B"):
                part = "B"
                continue
            if part == "A" and len(r) > 3 and str(r[1] or "").strip() in OPS:
                iso = c0.replace(" ", "")
                matrix[iso][str(r[1]).strip()] = {"first": _families(r[2]), "second": _families(r[3]),
                                                  "note": str(r[4] or "").strip() or None}
            elif part == "B" and c0 and c0 != "Family" and not c0.startswith("●") and len(r) > 13:
                ratings = {g: (str(r[6 + i] or "").strip() or None) for i, g in enumerate(("P", "M", "K", "N", "S",
                                                                                           "H1", "H2", "O"))}
                fams[c0] = {"designation": r[1], "flutes": r[2], "helix": r[3], "coating": r[4], "usp": r[5],
                            "ratings": ratings, "status": r[14] if len(r) > 14 else None,
                            "portfolio": (_families(c0) or [None])[0]}
    if "Parameters & Strategy" in wb.sheetnames:
        for r in wb["Parameters & Strategy"].iter_rows(values_only=True):
            if len(r) < 13 or str(r[11] or "").strip() not in ("Validated", "Critical-learning"):
                continue
            params.append({"material": r[0], "iso": str(r[1] or "").strip(), "application": r[2],
                           "family": r[3], "portfolio": (_families(r[3]) or [None])[0],
                           "dc": _num(r[4]), "z": _num(r[5]), "vc": _num(r[6]), "fz": _num(r[7]),
                           "ap": _num(r[8]), "ae": _num(r[9]), "coolant": r[10], "confidence": r[11],
                           "source": r[12], "note": r[13] if len(r) > 13 else None})
    return {"matrix": dict(matrix), "families": fams, "params": params}


# ---------------- build ----------------
def build(scd: bytes | None = None, endmills: bytes | None = None, silverline: bytes | None = None,
          advisor: bytes | None = None, previous: dict | None = None) -> dict:
    """Master catalogue from any subset of the four sources; sources not given are kept from `previous`."""
    prev = previous or {}
    q = dict(prev.get("quality") or {})
    m = {"version": 2, "imported": _now(), "drill_tiers": DRILL_TIERS,
         "app_modes": {k: {"label": v[0], "families": v[1]} for k, v in APP_MODES.items()}}
    m["drills"] = parse_scd(scd, q) if scd else prev.get("drills", [])
    m["endmills"] = parse_endmills(endmills, q) if endmills else prev.get("endmills", [])
    sl = parse_silverline(silverline) if silverline else prev.get("silverline", {})
    m["silverline"] = sl
    m["advisor"] = parse_advisor(advisor) if advisor else prev.get("advisor", {})
    # merge SilverLine neck data into the portfolio rows; check the dimensions both sources give
    merged = mismatch = 0
    for r in m["endmills"]:
        s = sl.get(r["art"])
        if not s:
            continue
        merged += 1
        if s.get("apmx") and r.get("apmx") and abs(s["apmx"] - r["apmx"]) > 0.05:
            mismatch += 1
        for k in ("dn", "lh", "lpr", "apmx", "oal"):      # the manufacturer catalogue wins over the consolidated sheet
            if s.get(k):
                r[k] = s[k]
        r.pop("uncertain", None)
        if s.get("chw") and r.get("edge") != "radius":
            r["edge"], r["chw"] = "chamfer", s["chw"]
    q["silverline_rows"] = len(sl)
    q["silverline_merged"] = merged
    q["silverline_apmx_mismatch"] = mismatch
    q["drills"] = len(m["drills"])
    q["drill_families"] = dict(Counter(r["family"] for r in m["drills"]))
    q["endmills"] = len(m["endmills"])
    q["endmill_families"] = dict(Counter(r["family"] for r in m["endmills"]))
    q["advisor_matrix_cells"] = sum(len(v) for v in m["advisor"].get("matrix", {}).values())
    q["advisor_params"] = len(m["advisor"].get("params", []))
    m["quality"] = q
    for r in m["drills"] + m["endmills"]:            # belt and braces: never carry a price
        r.pop("p", None)
        r.pop("price", None)
    return m


def toolfinder_view(m: dict) -> dict:
    """Toolfinder-compatible lists for catalog.pick (drills: lc/lu/ld/coolant; end mills: apmx/z)."""
    return {"version": f"master {m.get('imported')}", "build": "master", "drills": m.get("drills", []),
            "endmills": m.get("endmills", [])}
