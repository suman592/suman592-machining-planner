"""Export to Autodesk Fusion: a Python script that rebuilds the plan in Fusion's Manufacture workspace.

Run it in Fusion (Utilities → Scripts and Add-Ins → +, pick the file) with the part open as the active design.
It creates, per setup, a work coordinate system identical to ours (the WCS of the NC program; Z = tool axis), the raw
stock (box, cylinder or tube sizes; other shapes are noted), the CERATIZIT tools with our cutting data as presets, and one operation per planned operation.
Toolpaths are then generated and checked by Fusion's own engine and simulation.

Needs a Fusion licence that allows commercial CAM (Fusion Personal is for non-commercial use). Strategies that
need geometry Fusion cannot be given reliably by script (2D chamfer, engraving) are listed, not guessed.
Parameter names follow the Fusion CAM API; any name Fusion rejects is reported at the end, never skipped silently.
"""
from __future__ import annotations

import json

import numpy as np

from .camgeo import make_frame
from .camplan import DRILLING

STRATEGY = {
    "pocket_rough": "adaptive", "pocket_trochoidal": "adaptive", "slot": "adaptive", "slot_trochoidal": "adaptive",
    "face": "face", "pocket_finish": "horizontal", "contour_finish": "contour", "corner_rest": "contour",
    "ball_finish": "scallop", "spot": "drill", "drill": "drill", "peck_drill": "drill", "ream": "drill",
    "helical_bore": "bore", "thread_mill": "thread", "spot_face": "drill", "stock_face": "face", "stock_contour": "adaptive",
}
CYCLE = {"spot": "drilling", "drill": "drilling", "peck_drill": "deep-drilling", "ream": "reaming",
         "spot_face": "counter-boring"}
COOLANT = {"flood": "flood", "mist": "mist", "air": "air", "through": "flood through tool", "off": "disabled"}


def _tool_type(t) -> str:
    s = f"{t.type} {t.description or ''}".lower()
    if "spot" in s:
        return "spot drill"
    if "ream" in s:
        return "reamer"
    if "drill" in s and "mill" not in s:
        return "drill"
    if "thread" in s:
        return "thread mill"
    if "chamfer" in s:
        return "chamfer mill"
    if "ball" in s:
        return "ball end mill"
    if (t.corner_r or 0) > 0 or "corner-radius" in s or "corner radius" in s:
        return "bull nose end mill"
    return "flat end mill"


def _tool(t, coolant) -> dict:
    """Fusion tool-library JSON (millimetres) for one CERATIZIT tool."""
    typ = _tool_type(t)
    lcf = float(t.flute_length or max(2 * t.dia, 3))
    oal = float(max((t.stickout or lcf + 3) + 35, lcf + 30))
    geo = {"DC": t.dia, "LCF": lcf, "LB": float(t.stickout or lcf + 3), "OAL": oal, "SFDM": t.dia,
           "NOF": int(t.flutes or (2 if "drill" in typ else 4)), "RE": float(t.corner_r or 0), "shoulder-length": lcf,
           "TA": 0, "HAND": True, "CSP": False, "SIG": 90 if typ == "spot drill" else 140}
    if typ == "ball end mill":
        geo["RE"] = t.dia / 2
    return {"type": typ, "unit": "millimeters", "BMC": "carbide", "GRADE": "Mill Generic", "vendor": "CERATIZIT",
            "product-id": t.article or "", "description": (t.description or t.type or "")[:80],
            "geometry": geo,
            "post-process": {"number": t.t, "length-offset": t.t, "diameter-offset": t.t, "turret": 0,
                             "break-control": False, "manual-tool-change": False, "comment": t.article or ""},
            "start-values": {"presets": [{"name": "Machining Planner", "tool-coolant": COOLANT.get(coolant, "flood")}]}}


def _params(o) -> dict:
    """Operation parameters (Fusion names, expressions in mm). Cutting data only when we have it."""
    p, out = o.params, {}
    if p.n and p.vf and not o.needs_data:
        out["tool_spindleSpeed"] = p.n
        out["tool_feedCutting"] = p.vf
        out["tool_feedPlunge"] = max(1, int(p.vf * (1.0 if o.kind in DRILLING else 0.5)))
        out["tool_feedEntry"] = max(1, int(p.vf * 0.7)) if o.kind not in DRILLING else p.vf
    out["tool_coolant"] = COOLANT.get(p.coolant, "flood")
    if o.kind in DRILLING or o.kind == "spot_face":
        out["cycleType"] = CYCLE[o.kind]
        if o.kind == "peck_drill" and p.peck:
            out["incrementalDepth"] = p.peck
        out["drillTipThroughBottom"] = o.kind != "spot_face"
    elif STRATEGY.get(o.kind) == "adaptive":
        if p.ae:
            out["optimalLoad"] = p.ae
        if p.ap:
            out["maximumStepdown"] = p.ap
        out["stockToLeave"] = p.stock_xy
        out["axialStockToLeave"] = p.stock_z
        if p.ramp_deg:
            out["entry_rampAngle"] = p.ramp_deg
    elif STRATEGY.get(o.kind) in ("contour", "horizontal", "scallop"):
        if p.ap and STRATEGY[o.kind] == "contour":
            out["maximumStepdown"] = p.ap
        out["stockToLeave"] = 0.0
    return out


def _holes(o, pa, frame, dia) -> list:
    pts = []
    for x, y, zt, _zb in (pa.cycle or {}).get("points", []) if pa else []:
        pts.append({"point": np.round(frame.model([x, y, zt]), 4).tolist(), "dia": dia,
                    "axis": np.round(frame.R[2], 6).tolist()})
    return pts


def _setup_block(s, fr, job, first) -> dict:
    """WCS and stock of one Fusion setup. Fusion needs Z along the tool, so a tilted (G68.2) setup keeps its own plane
    there and the clamping it belongs to is noted."""
    if job is None:
        return {"stock": {"mode": "box", "offsets": [0, 0, 0, 0, 0, 0]}, "wcs_offset": None, "notes": []}
    d, notes = job.datum(s), []
    out = {"wcs_offset": d.code}
    if d.direct:
        out.update(x_axis=d.R[0].round(6).tolist(), y_axis=d.R[1].round(6).tolist(), z_axis=d.R[2].round(6).tolist(),
                   origin=d.origin.round(4).tolist())
    else:
        notes.append(f"{s.id}: programmed here through G68.2 from the clamping of {d.base} ({d.code}); in Fusion it is a "
                     "setup of its own with Z along the tool")
    R = d.R if d.direct else fr.R
    lo, hi = job.stock.bounds(R)
    if not first and job.cfg.carry_over:
        out["stock"] = {"mode": "previous"}
    else:
        p = job.part.pts @ R.T
        plo, phi = p.min(0), p.max(0)
        off = [*(plo - lo)[:2], *(hi - phi)[:2], (plo - lo)[2], (hi - phi)[2]]          # x-, y-, x+, y+, bottom, top
        out["stock"] = {"mode": "box", "offsets": [round(max(float(v), 0.0), 3) for v in off]}
        if job.cfg.stock.mode not in ("relative_box", "fixed_box") or job.cfg.stock.dovetail.on:
            notes.append(f"{s.id}: stock here is the box around \"{job.stock.label}\" – for the exact shape model it in Fusion "
                         "and choose From solid")
    out["notes"] = notes
    return out


def payload(plan, paths, result, job=None) -> dict:
    feats = {f["id"]: f for f in result.get("features", [])}
    setups = []
    for s in plan.setups:
        fr = make_frame(s.approach, result["bbox"])
        ops, skipped = [], []
        for o in s.operations:
            strat = STRATEGY.get(o.kind)
            if not strat:
                skipped.append({"id": o.id, "kind": o.kind, "why": "no reliable scripted equivalent – add it in Fusion"})
                continue
            pa = paths.get(o.id)
            if pa is not None and not (pa.moves or pa.cycle) and any("not reachable" in w for w in pa.warnings):
                skipped.append({"id": o.id, "kind": o.kind, "why": "not reachable from this setup"})
                continue
            d = (feats.get(o.feature_ids[0], {}).get("dims") or {}).get("diameter") if o.feature_ids else None
            ops.append({"id": o.id, "kind": o.kind, "strategy": strat, "name": f"{o.id} {o.kind.replace('_', ' ')}",
                        "needs_data": bool(o.needs_data), "tool": _tool(o.tool, o.params.coolant),
                        "params": _params(o),
                        "holes": _holes(o, pa, fr, float(d or o.tool.dia)) if o.kind in DRILLING | {"helical_bore", "thread_mill", "spot_face"} else [],
                        "top_z": 0.0, "bottom_z": None})
        setups.append({"id": s.id, "name": f"{s.id} {s.name}", "x_axis": fr.R[0].round(6).tolist(),
                       "y_axis": fr.R[1].round(6).tolist(), "z_axis": fr.R[2].round(6).tolist(),
                       "origin": fr.origin.round(4).tolist(), "operations": ops, "skipped": skipped,
                       **_setup_block(s, fr, job, first=not setups)})
    return {"version": 1, "units": "mm", "part": plan.part, "material": (plan.material or {}).get("designation"),
            "machine": plan.machine.name, "setups": setups}


RUNTIME = r'''
import json
import traceback

import adsk.cam
import adsk.core
import adsk.fusion

REPORT = []
UNITS = {"tool_spindleSpeed": "rpm", "tool_feedCutting": "mm/min", "tool_feedPlunge": "mm/min",
         "tool_feedEntry": "mm/min", "entry_rampAngle": "deg"}


def note(msg):
    REPORT.append(msg)


def setp(params, name, value):
    """Set one CAM parameter by name; report names Fusion does not know instead of failing."""
    try:
        prm = params.itemByName(name)
        if prm is None:
            note(f"parameter not found: {name}")
            return False
        if isinstance(value, bool):
            prm.expression = "true" if value else "false"
        elif isinstance(value, (int, float)):
            prm.expression = f"{value} {UNITS.get(name, 'mm')}"
        else:
            prm.expression = f"'{value}'"
        return True
    except Exception as e:  # noqa
        note(f"parameter {name} = {value}: {e}")
        return False


def body_of(design):
    root = design.rootComponent
    bodies = [root.bRepBodies.item(i) for i in range(root.bRepBodies.count)]
    for i in range(root.allOccurrences.count):
        occ = root.allOccurrences.item(i)
        bodies += [occ.bRepBodies.item(j) for j in range(occ.bRepBodies.count)]
    solids = [b for b in bodies if b.isSolid and b.isVisible]
    return max(solids, key=lambda b: b.volume) if solids else None


def make_tool(spec):
    try:
        return adsk.cam.Tool.createFromJson(json.dumps(spec))
    except Exception as e:  # noqa
        note(f"tool T{spec['post-process']['number']} {spec['product-id']}: {e}")
        return None


def make_setup(cam, design, body, S):
    mm = 0.1  # Fusion's internal length unit is cm
    m = adsk.core.Matrix3D.create()
    m.setWithCoordinateSystem(adsk.core.Point3D.create(*[v * mm for v in S["origin"]]),
                              adsk.core.Vector3D.create(*S["x_axis"]), adsk.core.Vector3D.create(*S["y_axis"]),
                              adsk.core.Vector3D.create(*S["z_axis"]))
    occ = design.rootComponent.occurrences.addNewComponent(m)
    occ.component.name = f"WCS {S['id']}"
    occ.isLightBulbOn = False
    inp = cam.setups.createInput(adsk.cam.OperationTypes.MillingOperation)
    inp.models = [body]
    setup = cam.setups.add(inp)
    setup.name = S["name"]
    st = S["stock"]
    if st["mode"] == "previous":
        setup.stockMode = adsk.cam.SetupStockModes.PreviousSetupStock
    else:
        setup.stockMode = adsk.cam.SetupStockModes.RelativeBoxStock
        off = st["offsets"]
        setp(setup.parameters, "job_stockOffsetMode", "simple")
        setp(setup.parameters, "job_stockOffsetSides", max(off[:4]))
        setp(setup.parameters, "job_stockOffsetTop", off[5])
        setp(setup.parameters, "job_stockOffsetBottom", off[4])
        if max(off[:4]) - min(off[:4]) > 0.01:
            note(f"{S['id']}: side stock differs (X- {off[0]}, Y- {off[1]}, X+ {off[2]}, Y+ {off[3]} mm): the largest is "
                 "set all round; choose 'Add stock to all sides' to enter them one by one")
    if S.get("wcs_offset"):
        try:
            code = S["wcs_offset"]
            setup.parameters.itemByName("job_workOffset").expression = str(
                int(code[1:]) - 53 if " " not in code else 6 + int(code.split("P")[1]))
        except Exception as e:  # noqa
            note(f"{S['id']}: set the WCS offset to {S['wcs_offset']} by hand ({e})")
    for n in S.get("notes", []):
        note(n)
    try:
        c = occ.component
        setup.parameters.itemByName("wcs_orientation_mode").expression = "'axesXY'"
        setup.parameters.itemByName("wcs_orientation_axisX").value.value = [c.xConstructionAxis.createForAssemblyContext(occ)]
        setup.parameters.itemByName("wcs_orientation_axisY").value.value = [c.yConstructionAxis.createForAssemblyContext(occ)]
        setup.parameters.itemByName("wcs_origin_mode").expression = "'point'"
        setup.parameters.itemByName("wcs_origin_point").value.value = [c.originConstructionPoint.createForAssemblyContext(occ)]
    except Exception as e:  # noqa
        note(f"{S['id']}: WCS could not be set ({e}) – set Z to {S['z_axis']} by hand")
    return setup


def hole_faces(body, holes):
    """Cylindrical faces of the body matching each hole (axis through the point, same diameter)."""
    out = []
    for h in holes:
        p = adsk.core.Point3D.create(*[v * 0.1 for v in h["point"]])
        ax = adsk.core.Vector3D.create(*h["axis"])
        for i in range(body.faces.count):
            f = body.faces.item(i)
            g = f.geometry
            if not isinstance(g, adsk.core.Cylinder):
                continue
            if abs(2 * g.radius * 10 - h["dia"]) > 0.05 or not g.axis.isParallelTo(ax):
                continue
            v = g.origin.vectorTo(p)
            if v.crossProduct(g.axis).length / g.axis.length < 0.02:
                out.append(f)
    return out


def make_operation(cam, setup, body, spec, tool):
    try:
        inp = setup.operations.createInput(spec["strategy"])
    except Exception as e:  # noqa
        note(f"{spec['id']}: strategy {spec['strategy']} not available ({e})")
        return None
    if tool:
        inp.tool = tool
    inp.displayName = spec["name"]
    for k, v in spec["params"].items():
        setp(inp.parameters, k, v)
    try:
        op = setup.operations.add(inp)
    except Exception as e:  # noqa
        note(f"{spec['id']}: {e}")
        return None
    if spec["holes"]:
        faces = hole_faces(body, spec["holes"])
        try:
            if faces:
                op.parameters.itemByName("holeFaces").value.value = faces
            else:
                note(f"{spec['id']}: hole faces not found – select them in Fusion")
        except Exception as e:  # noqa
            note(f"{spec['id']}: hole selection ({e}) – select the holes in Fusion")
    if spec["needs_data"]:
        note(f"{spec['id']}: no catalogue cutting data – enter Vc/f from the CERATIZIT catalogue")
    return op


def run(context):
    ui = None
    try:
        app = adsk.core.Application.get()
        ui = app.userInterface
        P = json.loads(PLAN)
        doc = app.activeDocument
        design = adsk.fusion.Design.cast(doc.products.itemByProductType("DesignProductType"))
        body = body_of(design) if design else None
        if body is None:
            ui.messageBox("Open the part (imported STEP) as the active design first.")
            return
        ui.workspaces.itemById("CAMEnvironment").activate()
        cam = adsk.cam.CAM.cast(doc.products.itemByProductType("CAMProductType"))
        made = 0
        for S in P["setups"]:
            setup = make_setup(cam, design, body, S)
            tools = {}
            for spec in S["operations"]:
                t = spec["tool"]["post-process"]["number"]
                if t not in tools:
                    tools[t] = make_tool(spec["tool"])
                if make_operation(cam, setup, body, spec, tools[t]):
                    made += 1
            for k in S["skipped"]:
                note(f"{k['id']} {k['kind']}: {k['why']}")
        msg = (f"Machining Planner: {made} operation(s) in {len(P['setups'])} setup(s) for {P['part']}.\n"
               "Generate the toolpaths (Ctrl+G) and simulate before posting.\n\n")
        ui.messageBox(msg + ("Check:\n" + "\n".join(REPORT[:40]) if REPORT else "No issues reported."))
    except Exception:  # noqa
        if ui:
            ui.messageBox("Failed:\n" + traceback.format_exc())
'''


def script(plan, paths, result, job=None) -> str:
    data = json.dumps(payload(plan, paths, result, job), indent=1)
    head = (f'"""Machining Planner → Autodesk Fusion: {plan.part}\n\n'
            "Run in Fusion (Utilities → Scripts and Add-Ins → + → this file) with the part open as the active design.\n"
            "Creates setups (same WCS as the NC programs), CERATIZIT tools and operations with the planned cutting data.\n"
            "Needs a Fusion licence that allows commercial CAM. Generate and simulate the toolpaths in Fusion before use.\n"
            '"""\n')
    return head + RUNTIME + f"\nPLAN = {data!r}\n"
