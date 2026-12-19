"""The customers' own machines (nameplate data), from an Excel template the owner fills in on the admin page.

Stored only in the private data store (machines.json), never in git; merged with the generic machine classes.
"""
from __future__ import annotations

import io
import re

import openpyxl
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill

SHEET = "Machines"
FIRST_ROW = 4          # row 3 holds the headers, rows 1–2 the instructions
COLUMNS = ["id", "name", "shop", "taper", "axes", "travel_x", "travel_y", "travel_z", "max_rpm", "max_feed",
           "power_kw", "torque_nm", "tool_slots", "max_tool_length", "max_rapid", "table_load_kg", "controller",
           "accel", "tool_change_s"]
LABELS = {"id": "Machine ID", "name": "Name", "shop": "Customer / shop", "taper": "Spindle taper", "axes": "Axes",
          "travel_x": "Travel X", "travel_y": "Travel Y", "travel_z": "Travel Z", "max_rpm": "Max spindle speed",
          "max_feed": "Max feed", "power_kw": "Spindle power S1", "torque_nm": "Spindle torque S1",
          "tool_slots": "Magazine slots", "max_tool_length": "Max tool length", "max_rapid": "Rapid",
          "table_load_kg": "Table load", "controller": "Controller", "accel": "Path acceleration",
          "tool_change_s": "Tool change chip-to-chip"}
UNITS = {"travel_x": "mm", "travel_y": "mm", "travel_z": "mm", "max_rpm": "rpm", "max_feed": "mm/min",
         "power_kw": "kW", "torque_nm": "Nm", "max_tool_length": "mm", "max_rapid": "mm/min", "table_load_kg": "kg",
         "accel": "mm/s²", "tool_change_s": "s"}
REQUIRED = {"id", "name", "taper", "axes", "travel_x", "travel_y", "travel_z", "max_rpm", "max_feed", "power_kw",
            "torque_nm"}
NUMBERS = {"axes": (3, 5), "travel_x": (50, 10000), "travel_y": (50, 10000), "travel_z": (50, 5000),
           "max_rpm": (500, 100000), "max_feed": (500, 200000), "power_kw": (0.5, 200), "torque_nm": (1, 5000),
           "tool_slots": (1, 500), "max_tool_length": (30, 1000), "max_rapid": (1000, 200000),
           "table_load_kg": (1, 50000), "accel": (100, 50000), "tool_change_s": (0.5, 120)}
HELP = {"id": "Short unique key, letters, digits, _ or - (e.g. acme_dmu50)",
        "power_kw": "Continuous (S1 / 100 %) rating from the nameplate or the spindle power diagram",
        "torque_nm": "Continuous (S1) torque below the base speed",
        "axes": "3, 4 or 5 (simultaneous or 3+2)"}
EXAMPLE = {"id": "acme_vmc1", "name": "VMC 1060 (example – overwrite)", "shop": "Example Ltd", "taper": "BT40",
           "axes": 3, "travel_x": 1000, "travel_y": 600, "travel_z": 600, "max_rpm": 10000, "max_feed": 12000,
           "power_kw": 15, "torque_nm": 95, "tool_slots": 24, "max_tool_length": 300, "max_rapid": 36000,
           "table_load_kg": 800, "controller": "Fanuc", "accel": 3000, "tool_change_s": 4}

RED = "E30613"


def _head(k):
    return LABELS[k] + (f" ({UNITS[k]})" if k in UNITS else "") + (" *" if k in REQUIRED else "")


def template() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET
    f = Font(name="Arial", size=10)
    ws["A1"] = "Customer machines – Machining Planner"
    ws["A1"].font = Font(name="Arial", size=13, bold=True, color=RED)
    ws["A2"] = ("One machine per row from row 4. * = required. Power and torque are the continuous (S1) nameplate "
                "values; the planner keeps every cut at ≤ 70 % of them. Row 4 is an example: overwrite or delete it.")
    ws["A2"].font = Font(name="Arial", size=9, italic=True)
    for c, k in enumerate(COLUMNS, start=1):
        cell = ws.cell(FIRST_ROW - 1, c, _head(k))
        cell.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=RED if k in REQUIRED else "6E6E6E")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        if k in HELP:
            cell.comment = Comment(HELP[k], "Machining Planner")
        v = ws.cell(FIRST_ROW, c, EXAMPLE.get(k))
        v.font = Font(name="Arial", size=10, color="0000FF")
        v.fill = PatternFill("solid", fgColor="FFF7D6")
        ws.column_dimensions[openpyxl.utils.get_column_letter(c)].width = 22 if k in ("name", "shop") else 14
    ws.row_dimensions[FIRST_ROW - 1].height = 32
    ws.freeze_panes = ws.cell(FIRST_ROW, 2)
    for row in ws.iter_rows(min_row=FIRST_ROW + 1, max_row=FIRST_ROW + 60, max_col=len(COLUMNS)):
        for cell in row:
            cell.font = f
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _num(v):
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(v))
    return float(m.group().replace(",", ".")) if m else "bad"


def parse(raw: bytes) -> list[dict]:
    """Read the filled template; raise ValueError naming every row and field that is missing or out of range."""
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"Not an Excel workbook: {e}")
    ws = wb[SHEET] if SHEET in wb.sheetnames else wb.worksheets[0]
    out, errors, seen = [], [], set()
    for i, row in enumerate(ws.iter_rows(min_row=FIRST_ROW, max_col=len(COLUMNS), values_only=True), start=FIRST_ROW):
        vals = dict(zip(COLUMNS, row))
        if all(v is None or str(v).strip() == "" for v in vals.values()):
            continue
        err, m = [], {}
        for k in COLUMNS:
            v = vals.get(k)
            if k in NUMBERS:
                n = _num(v)
                if n == "bad":
                    err.append(f"{LABELS[k]} is not a number")
                elif n is None:
                    if k in REQUIRED:
                        err.append(f"{LABELS[k]} missing")
                elif not NUMBERS[k][0] <= n <= NUMBERS[k][1]:
                    err.append(f"{LABELS[k]} {n:g} outside {NUMBERS[k][0]:g}–{NUMBERS[k][1]:g}")
                else:
                    m[k] = n
            else:
                s = "" if v is None else str(v).strip()
                if not s and k in REQUIRED:
                    err.append(f"{LABELS[k]} missing")
                elif s:
                    m[k] = s
        mid = m.get("id", "")
        if mid and not re.fullmatch(r"[A-Za-z0-9_\-]{2,40}", mid):
            err.append("Machine ID may use only letters, digits, _ and -")
        if mid in seen:
            err.append(f"Machine ID {mid} used twice")
        if err:
            errors.append(f"Row {i}: " + "; ".join(err))
            continue
        seen.add(mid)
        prof = {"id": mid, "name": m["name"], "taper": m["taper"], "axes": int(m["axes"]),
                "travel": [m["travel_x"], m["travel_y"], m["travel_z"]], "max_rpm": int(m["max_rpm"]),
                "max_feed": int(m["max_feed"]), "power_kw": m["power_kw"], "torque_nm": m["torque_nm"],
                "generic": False}
        for k, typ in (("shop", str), ("controller", str), ("tool_slots", int), ("max_tool_length", float),
                       ("max_rapid", int), ("table_load_kg", float), ("accel", float), ("tool_change_s", float)):
            if k in m:
                prof[k] = typ(m[k])
        out.append(prof)
    if errors:
        raise ValueError("Please correct the machine sheet – " + " | ".join(errors[:12]))
    if not out:
        raise ValueError("The machine sheet has no machines (fill one row per machine from row 4).")
    return out
