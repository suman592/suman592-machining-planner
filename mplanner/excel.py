"""Excel machining plan: overview, features, operations, tools, surface dimensions, cutting data."""
from __future__ import annotations

import io
from collections import OrderedDict

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

ARIAL, RED = "Arial", "E2001A"
HDR = PatternFill("solid", fgColor="1F2327")
INPUT = PatternFill("solid", fgColor="FFFF00")
ALT = PatternFill("solid", fgColor="F4F4F2")
THIN = Side(style="thin", color="C8CCD0")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _title(ws, t, sub):
    ws["A1"] = t
    ws["A1"].font = Font(name=ARIAL, bold=True, size=14, color=RED)
    ws["A2"] = sub
    ws["A2"].font = Font(name=ARIAL, size=10, italic=True, color="5D646B")


def _table(ws, hrow, headers, rows, widths, inputs=()):
    for c, h in enumerate(headers, 1):
        cell = ws.cell(hrow, c, h)
        cell.font = Font(name=ARIAL, bold=True, color="FFFFFF", size=10)
        cell.fill, cell.border = HDR, BORDER
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    for r, row in enumerate(rows, hrow + 1):
        for c, v in enumerate(row, 1):
            cell = ws.cell(r, c, v)
            cell.font = Font(name=ARIAL, size=10)
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            cell.border = BORDER
            if c in inputs:
                cell.fill = INPUT
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = ws.cell(hrow + 1, 3)
    if rows:
        ws.auto_filter.ref = f"A{hrow}:{get_column_letter(len(headers))}{hrow + len(rows)}"


def _dims(f):
    d = f["dims"]
    skip = {"facing", "toleranced", "interrupted", "counterbore_partial", "faces"}
    parts = []
    for k, v in d.items():
        if k in skip or v in (None, [], False):
            continue
        if isinstance(v, float):
            v = f"{v:.3f}".rstrip("0").rstrip(".")
        parts.append(f"{k.replace('_', ' ')}: {v}")
    return "; ".join(parts)


def _stock_sheet(wb, cam):
    """Raw stock and the work / machine coordinate systems of the CAM run."""
    ws = wb.create_sheet("Stock and Datum")
    st, tb = cam["stock"], cam.get("table") or {}
    _title(ws, "Raw stock and coordinate systems",
           "Work offsets are planned values (stock centred on the table unless entered): set the real ones by probing.")
    rows = [("Stock", st["label"]), ("Stock volume (cm³)", st["volume_cm3"]), ("Part volume (cm³)", st["part_cm3"]),
            ("Material use (%)", st["utilisation_pct"]),
            ("Later setups start from", "what the earlier setups left" if st.get("carry_over") else "the raw stock"),
            ("Fixture height assumed (mm)", tb.get("fixture_height"))] + [("Check", w) for w in st["warnings"]]
    _table(ws, 4, ["Item", "Value"], rows, [30, 44])
    r0 = 7 + len(rows)
    ws.cell(r0, 1, "Datum per setup").font = Font(name=ARIAL, bold=True, size=11, color=RED)
    ax = lambda v: ", ".join(f"{x + 0.0:.3f}" for x in v)  # noqa: E731
    drows = []
    for s in cam["setups"]:
        d = s["datum"]
        reg = d.get("register") or [None] * 3
        drows.append((f"{s['id']} {s['name']}", d["origin_text"], d["code"], d["base"],
                      "straight in the WCS" if d["direct"] else f"G68.2 tilted plane, {d['tool_angle']:.1f}°",
                      ax(d["x"]), ax(d["y"]), ax(d["z"]), ax(d["origin"]), *reg, "; ".join(c["msg"] for c in d["checks"])))
    _table(ws, r0 + 1, ["Setup", "WCS origin", "Work offset", "Clamping of", "Programmed", "WCS X (model)", "WCS Y (model)",
                        "WCS Z (model)", "Origin (model X, Y, Z)", "Register X", "Register Y", "Register Z", "Checks"], drows,
           [30, 44, 12, 12, 30, 20, 20, 20, 26, 11, 11, 11, 50])
    ws.freeze_panes = "B5"


def _sim_sheet(wb, cam):
    """Stock simulation, cycle time, engagement and access review of the CAM run."""
    ws = wb.create_sheet("Simulation")
    t = cam["totals"]
    _title(ws, "Stock simulation and cycle time",
           f"Height-map simulation of every move · cycle with the machine's acceleration and tool changes "
           f"({cam['machine']['name']}) · estimates for proposals – verify in CAM simulation before machining")
    rows = []
    for s in cam["setups"]:
        sm, cy = s.get("sim") or {}, (s["report"] or {}).get("cycle") or {}
        g, r = sm.get("gouges") or {}, sm.get("rest") or {}
        rows.append((s["id"], sm.get("removed_cm3"), r.get("max_mm"), r.get("over_0_5_pct"), g.get("area_mm2"),
                     g.get("max_depth"), len(sm.get("rapid_hits") or []), (sm.get("edge_breaks") or {}).get("area_mm2"),
                     cy.get("total_min"), cy.get("programmed_min"), cy.get("tool_changes")))
    hdr = ["Setup", "Removed (cm³)", "Max rest (mm)", "Area > 0.5 mm rest (%)", "Gouges (mm²)", "Max gouge (mm)",
           "Rapids into material", "Edge breaks (mm²)", "Cycle (min)", "At programmed feed (min)", "Tool changes"]
    _table(ws, 4, hdr, rows, [8, 12, 11, 13, 11, 11, 11, 12, 10, 12, 10])
    tr = 5 + len(rows)
    ws.cell(tr, 1, "Total").font = Font(name=ARIAL, bold=True)
    for col in (2, 5, 7, 9, 10, 11):
        L = get_column_letter(col)
        c = ws.cell(tr, col, f"=SUM({L}5:{L}{tr - 1})")
        c.font = Font(name=ARIAL, bold=True)
        c.number_format = "0.0"
    r0 = tr + 2
    ws.cell(r0, 1, "Operations").font = Font(name=ARIAL, bold=True, size=11, color=RED)
    orows = []
    for o in cam["ops"]:
        ld = o.get("load") or {}
        orows.append((o["setup_id"], o["id"], o["kind"], o["tool"]["dia"], o.get("time_s"), o.get("removed_cm3"),
                      ld.get("ae_d_plan"), ld.get("ae_d_p50"), ld.get("ae_d_max"), ld.get("air_pct"),
                      ld.get("overload_pct"), ld.get("hm_plan_um"), ld.get("hm_p10_um"), ld.get("hm_p90_um")))
    _table(ws, r0 + 1, ["Setup", "Op", "Kind", "Ø", "Time (s)", "Removed (cm³)", "ae/D planned", "ae/D median",
                        "ae/D max", "Air cutting (%)", "Overload (%)", "hm planned (µm)", "hm P10 (µm)", "hm P90 (µm)"],
           orows, [8, 10, 16, 6, 9, 11, 10, 10, 9, 10, 10, 11, 10, 10])
    a0 = r0 + 3 + len(orows)
    ws.cell(a0, 1, "Access review").font = Font(name=ARIAL, bold=True, size=11, color=RED)
    acc = cam.get("access") or []
    if acc:
        _table(ws, a0 + 1, ["Op", "Setup", "Kind", "Ø", "Reason", "Positions", "Options"],
               [(a["op"], a["setup"], a["kind"], a["dia"], a["reason"], a["positions_blocked"], " / ".join(a["options"]))
                for a in acc], [10, 8, 14, 6, 34, 9, 120])
        a0 += 2 + len(acc)
    else:
        ws.cell(a0 + 1, 1, "All hole positions are reachable from their setups.")
        a0 += 2
    lim = next(((s.get("sim") or {}).get("limits") for s in cam["setups"] if s.get("sim")), None)
    if lim:
        ws.cell(a0 + 1, 1, "Limits: " + lim).font = Font(name=ARIAL, italic=True, size=9)
    ws.cell(a0 + 2, 1, f"Totals: {t.get('time_min')} min cycle, {t.get('removed_cm3')} cm³ removed, "
                       f"{t.get('sim_errors', 0)} simulation error(s).").font = Font(name=ARIAL, size=9)
    ws.freeze_panes = "B5"


SEV_FILL = {"critical": "F8D7DA", "major": "FFF3CD", "minor": "E8F0FB"}


def _assess_line(a):
    if not a:
        return "—"
    c = a.get("counts", {})
    return (f"{a['status']} · {c.get('critical', 0)} critical, {c.get('major', 0)} major, {c.get('minor', 0)} minor"
            + (f" (checked for {a['machine']})" if a.get("machine") else ""))


def _assessment_sheet(wb, a):
    ws = wb.create_sheet("Assessment", 1)
    _title(ws, f"Machinability assessment – {a['status'] if a else 'not run'}",
           "Critical issues block CAM; a major issue can be accepted with a reason; minor issues are notes.")
    rows = [(i["severity"].upper(), i["title"], i["detail"], i["fix"], ", ".join(i["feature_ids"][:12]),
             len(i["face_ids"]), ("Accepted: " + i["accepted"]["reason"]) if i.get("accepted") else "")
            for i in (a or {}).get("issues", [])]
    if not rows:
        rows = [("—", "No issues found", "The part can be programmed with the planned tools.", "", "", 0, "")]
    _table(ws, 4, ["Severity", "Issue", "Detail", "How to resolve", "Features", "Faces", "Decision"], rows,
           [10, 30, 60, 60, 20, 7, 30])
    for r, i in enumerate((a or {}).get("issues", []), 5):
        ws.cell(r, 1).fill = PatternFill("solid", fgColor=SEV_FILL[i["severity"]])
        ws.cell(r, 1).font = Font(name=ARIAL, size=10, bold=True)


def _load_sheet(wb, cam):
    ops = [o for o in cam["ops"] if o.get("physics")]
    if not ops:
        return
    from openpyxl.drawing.image import Image as XLImage

    from .charts import machine_load_png
    m = cam["machine"]
    ws = wb.create_sheet("Machine Load")
    _title(ws, f"Machine load – {m['name']}",
           f"Spindle S1 {m.get('power_kw') or '—'} kW / {m.get('torque_nm') or '—'} Nm, η {m.get('eff', 0.8)}; "
           "cuts kept at ≤ 70 % of the available power and torque at their rpm and within the tool-deflection limit "
           "(Kienzle force, carbide cantilever)." + (" GENERIC machine class: enter the nameplate data on the admin "
                                                     "page for exact limits." if m.get("generic") else ""))
    rows = []
    for o in ops:
        ph = o["physics"]
        rows.append((o["setup_id"], o["id"], o["kind"], o["tool"]["dia"], ph.get("n"), ph.get("hm_um"), ph.get("fc_n"),
                     ph.get("pc_kw"), ph.get("spindle_kw"), ph.get("power_avail_kw"), ph.get("power_pct"),
                     ph.get("torque_nm"), ph.get("torque_pct"), ph.get("deflection_mm"), ph.get("deflection_limit_mm"),
                     ph.get("stickout"), ph.get("q_cm3_min"), "cut lighter" if ph["status"] == "derated" else "ok",
                     "; ".join(ph.get("notes", []) + ph.get("warnings", []))[:300]))
    _table(ws, 4, ["Setup", "Op", "Kind", "Ø", "n (rpm)", "hm (µm)", "Fc (N)", "Pc edge (kW)", "Spindle (kW)",
                   "Available (kW)", "Power (%)", "Torque (Nm)", "Torque (%)", "δ (mm)", "δ limit (mm)",
                   "Stick-out (mm)", "Q (cm³/min)", "Status", "Notes"], rows,
           [7, 10, 15, 6, 8, 8, 8, 9, 9, 9, 8, 9, 8, 8, 8, 9, 9, 11, 60])
    png = machine_load_png(cam)
    if png:
        img = XLImage(io.BytesIO(png))
        img.width, img.height = img.width * 0.75, img.height * 0.75
        ws.add_image(img, f"A{6 + len(rows)}")


def req_text(t: dict) -> str:
    """Geometric requirement the tool was sized to (from the cutting contact of the feature)."""
    q = t.get("requirement") or {}
    if not q:
        return ""
    g = (lambda k: f"{q[k]:g}" if isinstance(q.get(k), (int, float)) else str(q.get(k)))
    parts = []
    if "lu_min" in q:
        if q.get("dc") is not None:
            parts.append(f"Ø{g('dc')}")
        parts.append(f"LU ≥ {g('lu_min')} mm" + (f" ({g('ld')}×D)" if q.get("ld") else ""))
        if q.get("depth") is not None:
            parts.append(f"for {g('depth')} deep")
        if q.get("ik"):
            parts.append(f"IK {q['ik']}")
        return " · ".join(parts)
    if q.get("dc_max") is not None:
        parts.append(f"Ø {g('dc_min')}–{g('dc_max')}" if q.get("dc_min") else f"Ø ≤ {g('dc_max')}")
    if q.get("apmx_min") is not None:
        parts.append(f"APMX ≥ {g('apmx_min')}")
    if q.get("reach_min") and q["reach_min"] > (q.get("apmx_min") or 0) + 0.5:
        parts.append(f"reach ≥ {g('reach_min')}")
    if q.get("re"):
        parts.append(f"RE {g('re')}")
    if (q.get("passes") or 1) > 1:
        parts.append(f"{q['passes']} axial passes of {g('contact_total')} total")
    if not parts:
        parts = [f"{k} {v}" for k, v in q.items() if v not in (None, "", [])]
    return " · ".join(parts) + (f" ({q['op']})" if q.get("op") else "")


def special_text(t: dict) -> str:
    from .toolplan import _spec_text
    return _spec_text(t.get("special") or {})


def status_text(t: dict) -> str:
    return {"standard": "Standard (master catalogue)", "special": "SPECIAL – quote required",
            "catalogue": "Catalogue (Toolfinder)"}.get(t.get("status") or "", t.get("status") or "Rule-based")


def build_workbook(result: dict, licensed_to: str | None = None, cam: dict | None = None) -> bytes:
    wb = Workbook()
    mat, plan = result["material"], result["plan"]
    feats = {f["id"]: f for f in result["features"]}
    setup_of = {fid: s for s in result["setups"] for fid in s["feature_ids"]}

    ov = wb.active
    ov.title = "Overview"
    _title(ov, f"{result['file']} – machining layout and CERATIZIT tool plan",
           "Generated by Machining Planner" + (f" · Licensed to: {licensed_to} · © Suman Chandra, internal use only"
                                               if licensed_to else ""))
    hr = (f"{mat['hardness_hrc'][0]}–{mat['hardness_hrc'][1]} HRC" if mat.get("hardness_hrc") else "not given")
    rows = [
        ("Model", result["file"]),
        ("Envelope (X × Y × Z)", " × ".join(f"{v:.2f}" for v in result["size"]) + " mm"),
        ("Material", f"{mat.get('designation') or 'NOT IDENTIFIED – pick a material'}"),
        ("CERATIZIT subgroup", f"{mat.get('subgroup') or '—'} {mat.get('name') or ''}"),
        ("Hardness", hr),
        ("Material source", mat.get("source_text") or "—"),
        ("Tool family basis", plan.get("family_basis") or "—"),
        ("Assessment", _assess_line(result.get("assessment"))),
        ("Warnings", " | ".join(plan.get("warnings") or []) or "None"),
        ("Features found", str(len(result["features"]))),
        ("Setups", ", ".join(f"{s['id']} {s['name']}" for s in result["setups"])),
        ("", ""),
        ("Confidence", "End-mill series are chart-fallback unless a field record exists. Drill families follow catalogue "
                       "positioning. Specials and catalogue checks are flagged. No article numbers are invented."),
        ("Not covered", "Cutting data values: enter catalogue Vc / fz in the Cutting Data sheet."),
    ]
    for i, (a, b) in enumerate(rows, 4):
        ov.cell(i, 1, a).font = Font(name=ARIAL, bold=True, size=10)
        c = ov.cell(i, 2, b)
        c.font = Font(name=ARIAL, size=10)
        c.alignment = Alignment(wrap_text=True, vertical="top")
    ov.column_dimensions["A"].width, ov.column_dimensions["B"].width = 24, 110

    _assessment_sheet(wb, result.get("assessment"))

    ops_rows = []
    order = list(result["setups"]) + [{"id": "OPX", "name": "Finishing / other", "feature_ids": []}]
    steps_by_f = OrderedDict()
    for s in plan["steps"]:
        steps_by_f.setdefault(s["feature_id"], []).append(s)
    placed = set()
    for st in order:
        fids = st["feature_ids"] if st["id"] != "OPX" else [f for f in steps_by_f if f not in placed]
        n = 0
        for fid in fids:
            for s in steps_by_f.get(fid, []):
                n += 1
                t = s["tool"]
                ops_rows.append((st["id"], st["name"], f"{st['id'][2:]}-{n}", fid, feats.get(fid, {}).get("label", ""),
                                 s["action"], t["id"], t["type"], t["dia"], t["family"], t["reach"], t["reason"],
                                 t["confidence"]))
            placed.add(fid)

    fr = wb.create_sheet("Feature Register")
    _title(fr, "Feature register", "Measured from the model; IDs match the 3D planner")
    frows = []
    for f in result["features"]:
        tools = sorted({s["tool"]["id"] for s in plan["steps"] if s["feature_id"] == f["id"]})
        st = setup_of.get(f["id"])
        frows.append((f["id"], f["kind"], f["label"], _dims(f), f["qty"], ", ".join(f"{v:.2f}" for v in f["approach"]),
                      st["id"] + " " + st["name"] if st else "", ", ".join(tools), None))
    _table(fr, 4, ["ID", "Kind", "Feature", "Dimensions", "Qty", "Approach", "Setup", "Tools", "Plan steps"], frows,
           [7, 14, 40, 60, 6, 16, 26, 18, 10])
    for r in range(5, 5 + len(frows)):
        fr.cell(r, 9, f"=COUNTIF('Operation Plan'!$D:$D,A{r})")

    op = wb.create_sheet("Operation Plan")
    _title(op, "Operation plan", "Setups in order; each step with its CERATIZIT tool")
    _table(op, 4, ["OP", "Setup", "Step", "Feature ID", "Feature", "Action", "Tool #", "Tool type", "Ø (mm)",
                   "CERATIZIT family / series", "Reach", "Why", "Confidence"], ops_rows,
           [7, 26, 7, 9, 34, 18, 8, 26, 8, 36, 14, 48, 22])
    for r in range(5, 5 + len(ops_rows)):
        if r % 2 == 0:
            for c in range(1, 14):
                op.cell(r, c).fill = ALT

    tl = wb.create_sheet("Tool List")
    cat = plan.get("catalogue") or {}
    src = " · ".join(f"{k}: {v.get('version')}" for k, v in cat.items() if v) or "no catalogue data loaded"
    _title(tl, "Tool list", f"Articles and cutting data from CERATIZIT sources ({src}). Yellow: fill in where empty.")

    def _ev(t):
        ev = t.get("evidence") or {}
        if not ev.get("n"):
            return None
        s = f"{ev['n']} field record(s): {ev['wins']} win, {ev['critical']} critical, {ev['losses']} loss"
        return s + (f" · validated {', '.join(ev['validated'][:3])}" if ev.get("validated") else "")

    trows = []
    for t in plan["tools"]:
        a, c = t.get("article") or {}, t.get("cutting") or {}
        trows.append((t["id"], t["type"], t["dia"], t["reach"], t["family"], a.get("art") or None,
                      a.get("desc") or t.get("note") or None, c.get("vc"), c.get("fz"), c.get("n"), c.get("vf"),
                      _ev(t), t["reason"], t["alternative"], t["confidence"], ", ".join(t["features"]),
                      status_text(t), req_text(t) or None, special_text(t) or None, None, None))
    _table(tl, 4, ["Tool #", "Tool type", "Ø (mm)", "Reach", "CERATIZIT family / series", "Article no.", "Description / note",
                   "Vc (m/min)", "fz (mm)", "n (rpm)", "vf (mm/min)", "Field evidence", "Why", "Alternative",
                   "Confidence", "Features", "Status", "Requirement (sized from the cutting contact)",
                   "Special tool – dimensions to quote", "Plan steps", "Stock checked? (Y/N)"], trows,
           [8, 28, 8, 14, 34, 14, 34, 10, 9, 9, 10, 34, 44, 26, 30, 16, 20, 40, 50, 10, 12], inputs=(21,))
    for r in range(5, 5 + len(trows)):
        tl.cell(r, 20, f"=COUNTIF('Operation Plan'!$G:$G,A{r})")
        if tl.cell(r, 6).value is None:
            tl.cell(r, 6).fill = PatternFill("solid", fgColor="FFFF00")
        if tl.cell(r, 17).value and tl.cell(r, 17).value.startswith("SPECIAL"):
            tl.cell(r, 17).font = Font(name=ARIAL, size=10, bold=True, color=RED)
    if trows:
        dv = DataValidation(type="list", formula1='"Y,N"', allow_blank=True)
        tl.add_data_validation(dv)
        dv.add(f"U5:U{4 + len(trows)}")

    sp = wb.create_sheet("Setup Positions")
    datum = {s["id"]: s["datum"]["to_program"] for s in (cam or {}).get("setups") or [] if s.get("datum")}
    _title(sp, "Feature positions per setup",
           ("X / Y / Z in the coordinates of the NC program: the WCS on sheet 'Stock and Datum', tilted setups in their "
            "G68.2 plane." if datum else
            "X / Y / Z in each setup's work coordinate system: Z = tool axis, origin at the part's lower-left corner on top.")
           + " Oblique features read as positions on their own plane.")
    feats = {f["id"]: f for f in result["features"]}
    mode_txt = {"face": "Face mill (tool normal)", "wall": "Side mill (wall)", "chamfer": "Chamfer mill / ball"}
    prow = []

    def prog(sid, pt):
        t = datum.get(sid)
        if not t:
            return pt["x"], pt["y"], pt["z"]
        q, m = (pt["x"], pt["y"], pt["z"]), t["m"]
        return tuple(round(sum(q[i] * m[3 * i + j] for i in range(3)) + t["t"][j], 3) for j in range(3))
    for st in result["setups"]:
        axis = ", ".join(f"{v:.3f}" for v in st["approach"])
        for pos in st.get("positions", []):
            f = feats.get(pos["feature_id"], {})
            d = f.get("dims", {})
            how = mode_txt.get(d.get("mill_mode"), "")
            if d.get("entry_plane"):
                how = f"Entry face {d['entry_plane']['angle_deg']:.1f}° off square" + \
                      ("; open spot face, mill first" if d.get("spot_face_open") else "")
            for k, pt in enumerate(pos["points"][:40]):
                prow.append((st["id"], st["name"], axis, st["tilt_deg"], pos["feature_id"], f.get("label"),
                             k + 1, *prog(st["id"], pt), pt.get("depth"), how or None))
    _table(sp, 4, ["Setup", "Setup name", "Tool axis (model X, Y, Z)", "Tilt (°)", "Feature", "Description", "Point",
                   "X (mm)", "Y (mm)", "Z (mm)", "Depth ↓ (mm)", "How"], prow,
           [8, 30, 22, 8, 8, 44, 6, 10, 10, 10, 11, 40])

    sd = wb.create_sheet("Surface Dimensions")
    _title(sd, "Surface dimensions measured from the model", "Identical surfaces grouped (Qty) – same text as the 3D hover")
    agg = OrderedDict()
    for fi in result["faces"]:
        if fi["k"] and feats.get(fi["k"], {}).get("kind") == "marking":
            continue
        key = (fi["k"] or "", fi["big"], fi["lines"][0] if fi["lines"] else "", fi["call"] or "")
        agg[key] = agg.get(key, 0) + 1
    srows = sorted(((k[0], feats.get(k[0], {}).get("label", ""), k[1], k[2], k[3], q) for k, q in agg.items()),
                   key=lambda r: (r[0], r[2]))
    _table(sd, 4, ["Feature ID", "Feature", "Dimension", "Detail", "Drawing callout", "Qty"], srows, [10, 38, 16, 50, 30, 7])
    n = len(srows)
    sd.cell(5 + n, 5, "Total surfaces").font = Font(name=ARIAL, bold=True, size=10)
    sd.cell(5 + n, 6, f"=SUM(F5:F{4 + n})").font = Font(name=ARIAL, bold=True, size=10)

    cd = wb.create_sheet("Cutting Data")
    _title(cd, "Cutting data calculator", "Enter catalogue Vc and fz (milling) or f (drilling / reaming) in the yellow cells")
    crows = [("EXAMPLE", "Illustrative row only – not catalogue data", 6, 6, 80, 0.03, None)]
    for t in plan["tools"]:
        if t["family"] == "Wire EDM" or not t["dia"]:
            continue
        crows.append((t["id"], t["type"], t["dia"], 4 if "mill" in t["type"].lower() or "end" in t["type"].lower() else 2,
                      None, None, None))
    _table(cd, 4, ["Tool #", "Tool type", "Ø Dc (mm)", "Flutes Z", "Vc (m/min)", "fz (mm/tooth)", "f (mm/rev)",
                   "n (rpm)", "vf (mm/min)"], crows, [9, 34, 10, 9, 12, 13, 12, 12, 12], inputs=(5, 6, 7))
    for r in range(5, 5 + len(crows)):
        cd.cell(r, 8, f"=IF(AND(C{r}>0,E{r}>0),E{r}*1000/(PI()*C{r}),0)").number_format = "#,##0"
        cd.cell(r, 9, f"=IF(F{r}>0,F{r}*D{r}*H{r},G{r}*H{r})").number_format = "#,##0"
    for c in range(1, 10):
        cd.cell(5, c).font = Font(name=ARIAL, size=10, italic=True, color="808080")
        cd.cell(5, c).fill = PatternFill()
    lr = 6 + len(crows)
    cd.cell(lr, 1, "n = Vc·1000/(π·Dc); vf = fz·Z·n for milling, f·n for drilling / reaming. Flute counts are "
                   "typical – check the article.").font = Font(name=ARIAL, size=10)

    dy = wb.create_sheet("Dynamic Milling")
    _title(dy, "Dynamic (trochoidal) milling options",
           "Alternative to conventional roughing for slots, cavities and deep shoulders. Enter catalogue Vc and fz "
           "(at ae ≥ 50 %) in the yellow cells; fz is raised by the chip-thinning factor k.")
    dopts = result.get("dynamic", [])
    drows = []
    for o in dopts:
        t, st, g = o["tool"], o["strategy"], o["geometry"]
        drows.append((o["id"], o["area"], ", ".join(o["feature_ids"]), g["width"] or None, g["depth"], t["family"],
                      t["alternative"], t["dia"], t["flutes"], t["cutting_length"], st["ap"], st["axial_levels"],
                      st["ae"], st["ae_pct"] / 100, st["chip_thinning_k"], st["entry"], o["conventional"],
                      None, None, None, None, None, o["confidence"]))
    if not drows:
        drows.append(("—", "No area qualifies (needs a resolved material and a slot, cavity or shoulder at least 1×D deep)",
                      *[None] * 21))
    hdr = ["ID", "Area", "Features", "Width (mm)", "Depth (mm)", "CCR family", "Alternative", "Ø Dc", "Flutes Z",
           "Cutting length", "ap (mm)", "Axial levels", "ae (mm)", "ae % of D", "Chip thinning k", "Entry",
           "Conventional roughing (from plan)", "Vc (m/min)", "fz catalogue", "fz dynamic", "n (rpm)", "vf (mm/min)",
           "Confidence"]
    _table(dy, 4, hdr, drows, [6, 18, 14, 9, 9, 26, 20, 7, 8, 14, 8, 8, 8, 9, 10, 34, 40, 10, 10, 10, 10, 11, 30],
           inputs=(9, 18, 19) if dopts else ())
    for r in range(5, 5 + len(drows)):
        if not dopts:
            break
        dy.cell(r, 14).number_format = "0%"
        dy.cell(r, 20, f"=IF(S{r}>0,S{r}*O{r},0)").number_format = "0.000"
        dy.cell(r, 21, f"=IF(AND(H{r}>0,R{r}>0),R{r}*1000/(PI()*H{r}),0)").number_format = "#,##0"
        dy.cell(r, 22, f"=IF(AND(T{r}>0,I{r}>0),T{r}*I{r}*U{r},0)").number_format = "#,##0"
    rr = 6 + len(drows)
    dy.cell(rr, 1, "Reference cases").font = Font(name=ARIAL, bold=True, size=11, color=RED)
    from .dynamic import REFERENCES
    _table(dy, rr + 1, ["Source", "Material", "Tool", "Conventional", "Dynamic", "Result"],
           [(x["source"], x["material"], x["tool"], x["conventional"], x["dynamic"], x["result"]) for x in REFERENCES],
           [6, 18, 14, 9, 9, 26])
    dy.freeze_panes = "C5"
    dy.cell(rr + 5, 1, "k = D / (2·√(ae·(D−ae))) for ae < D/2. Cutter ≤ 70 % of the width; full flute length in one cut; "
                       "climb milling; CAM dynamic / adaptive path with constant engagement. Flutes shown only where "
                       "CERATIZIT states them (CCR-UNI 6, CCR-AL 4).").font = Font(name=ARIAL, size=10)
    if cam and cam.get("status") == "done":
        cs = wb.create_sheet("CAM Operations")
        _title(cs, f"CAM operations – {cam['machine']['name']}",
               f"Strategy: {cam['source']} · {cam['totals']['programmed']} of {cam['totals']['ops']} operations programmed · "
               f"≈ {cam['totals']['time_min']} min · verify in CAM simulation before machining")
        crows = []
        for o in cam["ops"]:
            p, t = o["params"], o["tool"]
            crows.append((o["setup_id"], o["id"], o["kind"], o["strategy"], ", ".join(o["feature_ids"][:6]), f"T{t['t']}",
                          t.get("article"), t["dia"], p.get("vc"), p.get("n"), p.get("fz"), p.get("f_rev"), p.get("vf"),
                          p.get("ap"), p.get("ae"), p.get("stock_xy"), p.get("entry"), p.get("coolant"),
                          "needs cutting data" if o["needs_data"] else ("programmed" if o["has_path"] else "not programmed"),
                          o.get("time_min"), "; ".join((o.get("notes") or []) + (o.get("warnings") or []))[:300]))
        _table(cs, 4, ["Setup", "Op", "Kind", "Strategy", "Features", "Tool", "Article", "Ø", "Vc", "n", "fz", "f/rev",
                       "vf", "ap", "ae", "Stock XY", "Entry", "Coolant", "Status", "Cut time (min)", "Notes"], crows,
               [7, 10, 16, 34, 16, 6, 13, 6, 7, 8, 7, 7, 8, 7, 7, 8, 30, 8, 18, 9, 60])
        rr = 6 + len(crows)
        cs.cell(rr, 1, "Program checks").font = Font(name=ARIAL, bold=True, size=11, color=RED)
        _table(cs, rr + 1, ["Setup", "WCS", "Result", "Errors", "Warnings", "Cycle (min)", "At programmed feed (min)",
                            "Tool changes"],
               [(s["id"], s["wcs"], "OK" if s["report"]["ok"] else "ERRORS", s["report"]["errors"], s["report"]["warnings"],
                 (s["report"].get("cycle") or {}).get("total_min", s["report"]["stats"]["time_min"]),
                 s["report"]["stats"]["time_min"], s["report"]["stats"]["tool_changes"]) for s in cam["setups"]],
               [7, 10, 16, 34, 16, 6, 13, 9])
        cs.freeze_panes = "C5"
        if cam.get("stock"):
            _stock_sheet(wb, cam)
        _load_sheet(wb, cam)
        _sim_sheet(wb, cam)

    for ws in wb.worksheets:
        ws.sheet_view.showGridLines = False
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_assembly_workbook(result: dict, parts: dict, licensed_to: str | None = None) -> bytes:
    """Assembly plan: components, machining sequence, every part's operations, consolidated tool list."""
    wb = Workbook()
    asm, mat = result["assembly"], result["material"]
    comb = asm["combined"]
    ov = wb.active
    ov.title = "Assembly"
    _title(ov, f"{result['file']} – assembly machining plan",
           "Generated by Machining Planner" + (f" · Licensed to: {licensed_to} · © Suman Chandra, internal use only"
                                               if licensed_to else ""))
    sm = comb["summary"]
    rows = [("Model", result["file"]),
            ("Envelope (X × Y × Z)", " × ".join(f"{v:.2f}" for v in result["size"]) + " mm"),
            ("Material", mat.get("designation") or "NOT IDENTIFIED – pick a material"),
            ("Components", f"{sm['components']} different parts, {sm['parts_total']} pieces in total"),
            ("Machined / purchased", f"{sm['planned']} planned · {sm['purchased']} purchased"),
            ("Distinct tools", f"{sm['distinct_tools']} ({sm['specials']} special)"),
            ("Warnings", " | ".join(comb["warnings"]) or "None")]
    for i, (a, b) in enumerate(rows, 4):
        ov.cell(i, 1, a).font = Font(name=ARIAL, bold=True, size=10)
        c = ov.cell(i, 2, b)
        c.font, c.alignment = Font(name=ARIAL, size=10), Alignment(wrap_text=True, vertical="top")
    ov.column_dimensions["A"].width, ov.column_dimensions["B"].width = 24, 100
    hr = 6 + len(rows)
    crow = [(s["seq"], s["cid"], s["name"], s["qty"], s["status"], s["material"], s["features"], s["setups"], s["ops"],
             len(s["tools"]), s["specials"], None) for s in comb["sequence"]]
    _table(ov, hr, ["Seq", "Part", "Name", "Qty", "Status", "Material", "Features", "Setups", "Operations / part",
                    "Tools", "Specials", "Operations × qty"], crow, [6, 7, 36, 6, 12, 10, 10, 8, 12, 8, 9, 14])
    for r in range(hr + 1, hr + 1 + len(crow)):
        ov.cell(r, 12, f"=I{r}*D{r}")
    ov.freeze_panes = ov.cell(hr + 1, 3)

    sq = wb.create_sheet("Sequence")
    _title(sq, "Machining sequence", "Parts in the order set in the planner, each with its setups and operations")
    srows = []
    for s in comb["sequence"]:
        r = parts.get(s["cid"])
        if r is None:
            srows.append((s["seq"], s["cid"], s["name"], "—", "—", "Purchased part" if s["status"] == "purchased"
                          else "Not planned yet", None, None, None, None))
            continue
        feats = {f["id"]: f for f in r["features"]}
        tools = {t["id"]: t for t in r["plan"]["tools"]}
        setup_of = {fid: st for st in r["setups"] for fid in st["feature_ids"]}
        for st in r["setups"]:
            for p in r["plan"]["steps"]:
                if setup_of.get(p["feature_id"]) is not st:
                    continue
                t = tools.get(p["tool"]["id"], p["tool"])
                a = t.get("article") or {}
                srows.append((s["seq"], s["cid"], s["name"], f"{st['id']} {st['name']}", p["feature_id"],
                              f"{p['action']} – {feats.get(p['feature_id'], {}).get('label', '')}",
                              f"{t['type']}{' Ø' + format(t['dia'], 'g') if t.get('dia') else ''}",
                              a.get("art") or None, status_text(t), special_text(t) or req_text(t) or None))
    _table(sq, 4, ["Seq", "Part", "Name", "Setup", "Feature", "Operation", "Tool", "Article no.", "Status",
                   "Special spec / requirement"], srows, [6, 7, 30, 26, 9, 44, 24, 14, 22, 60])

    tl = wb.create_sheet("Consolidated Tools")
    _title(tl, "Consolidated tool list", "One row per distinct tool across the assembly, with the parts that use it")
    trows = []
    for t in comb["tools"]:
        a = t.get("article") or {}
        trows.append((t["id"], t["type"], t["dia"], t["family"], a.get("art") or None, a.get("desc") or None,
                      status_text(t), req_text(t) or None, special_text(t) or None,
                      ", ".join(f"{u['name']} ({u['tool_id']})" for u in t["used_by"]), len(t["used_by"]), None))
    _table(tl, 4, ["#", "Tool type", "Ø (mm)", "CERATIZIT family / series", "Article no.", "Description", "Status",
                   "Requirement", "Special – dimensions to quote", "Used by", "Parts", "Stock checked? (Y/N)"], trows,
           [6, 26, 8, 30, 14, 40, 22, 40, 50, 40, 7, 12], inputs=(12,))
    for r in range(5, 5 + len(trows)):
        if (tl.cell(r, 7).value or "").startswith("SPECIAL"):
            tl.cell(r, 7).font = Font(name=ARIAL, size=10, bold=True, color=RED)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
