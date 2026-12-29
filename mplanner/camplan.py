"""Standard machining plan (CAM schema) and the deterministic strategist.

The plan is the contract between the strategy layer (rules here, optionally refined by Claude)
and the geometry engine (toolpaths + post). Cutting data comes only from the CERATIZIT catalogue
(Application Guide) or from the user: an operation without it is kept in the plan but flagged
`needs_data` and left out of the G-code until values are entered.
"""
from __future__ import annotations

import math
import pathlib
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from . import catalog

OpKind = Literal["spot_face", "spot", "drill", "peck_drill", "ream", "thread_mill", "helical_bore", "face", "pocket_rough",
                 "pocket_trochoidal", "slot", "slot_trochoidal", "pocket_finish", "contour_finish", "corner_rest",
                 "chamfer", "ball_finish", "engrave", "special", "external", "stock_face", "stock_contour"]
DRILLING = {"spot", "drill", "peck_drill", "ream"}
REGIME_FAC = {"rough": (0.9, 1.1), "semi": (1.0, 1.0), "finish": (1.1, 0.7)}  # (Vc, fz) per Application Guide model
SAFE_Z, RETRACT = 5.0, 2.0


class MachineProfile(BaseModel):
    id: str
    name: str
    taper: str
    axes: int = 3
    travel: list[float]
    max_rpm: int
    max_feed: int
    max_rapid: int = 30000
    tool_slots: int = 24
    max_tool_length: float = 250
    accel: float = 2500.0            # mm/s² path acceleration (≈0.25 g) – replace with the machine's value
    junction_dev: float = 0.02       # mm, corner rounding the controller allows (look-ahead)
    tool_change_s: float = 6.0       # chip-to-chip time
    coolant: dict[str, str] = Field(default_factory=lambda: {"flood": "M8", "mist": "M7", "air": "M7",
                                                             "through": "M8", "off": "M9"})
    controller: str = "Fanuc"
    power_kw: float | None = None    # continuous (S1) spindle power
    torque_nm: float | None = None   # continuous (S1) spindle torque
    eff: float = 0.8                 # spindle efficiency
    table_load_kg: float | None = None
    generic: bool = False            # True: class values, not the customer's nameplate
    shop: str | None = None          # customer / shop the machine belongs to


class ToolRef(BaseModel):
    t: int
    tool_id: str
    type: str
    dia: float
    flutes: int | None = None
    corner_r: float = 0.0
    article: str | None = None
    description: str | None = None
    family: str = ""
    stickout: float | None = None
    flute_length: float | None = None


class Params(BaseModel):
    vc: float | None = None
    n: int | None = None
    fz: float | None = None
    f_rev: float | None = None
    vf: int | None = None
    ap: float | None = None
    ae: float | None = None
    stock_xy: float = 0.0
    stock_z: float = 0.0
    ramp_deg: float | None = None
    entry: str = ""
    peck: float | None = None
    depth: float | None = None
    target_dia: float | None = None       # finished Ø of the hole step this operation makes
    retract: float = RETRACT
    clearance: float = SAFE_Z
    coolant: Literal["flood", "mist", "air", "through", "off"] = "flood"
    direction: Literal["climb", "conventional"] = "climb"
    source: str = ""


class Operation(BaseModel):
    id: str
    setup_id: str
    kind: OpKind
    strategy: str
    feature_ids: list[str]
    tool: ToolRef
    params: Params
    regime: Literal["rough", "semi", "finish"] = "semi"
    needs_data: bool = False
    notes: list[str] = Field(default_factory=list)
    alternative_of: str | None = None
    physics: dict | None = None


class SetupPlan(BaseModel):
    id: str
    name: str
    approach: list[float]
    tilt_deg: float = 0.0
    wcs: str = "G54"
    operations: list[Operation] = Field(default_factory=list)


class MachiningPlan(BaseModel):
    version: str = "MP-1"
    part: str
    material: dict
    machine: MachineProfile
    setups: list[SetupPlan]
    warnings: list[str] = Field(default_factory=list)
    source: str = "deterministic"
    notes: list[str] = Field(default_factory=list)


# ---------------- machines ----------------
MACHINES_FILE = pathlib.Path(__file__).parent / "data" / "machines.yaml"


CUSTOM_MACHINES: list[dict] = []     # the customers' own machines, imported by the owner (private store)


def set_custom_machines(rows: list[dict] | None) -> None:
    CUSTOM_MACHINES[:] = list(rows or [])


def machines() -> dict[str, MachineProfile]:
    raw = yaml.safe_load(MACHINES_FILE.read_text(encoding="utf-8"))
    out = {m["id"]: MachineProfile(**m) for m in raw["machines"]}
    for m in CUSTOM_MACHINES:
        out[m["id"]] = MachineProfile(**m)
    return out


# ---------------- helpers ----------------
ACTION_KIND = [("spot face", "spot_face"), ("interpolate", "helical_bore"), ("hole mill", "helical_bore"),
               ("counterbore", "spot_face"), ("face mill", "face"), ("spot", "spot"), ("pre-drill", "drill"), ("flat start", "drill"), ("drill", "drill"), ("ream", "ream"),
               ("thread", "thread_mill"), ("interpolate", "helical_bore"), ("rough", "pocket_rough"),
               ("finish walls", "pocket_finish"), ("slot", "slot"), ("profile", "contour_finish"),
               ("corner", "corner_rest"), ("3+2 finish", "contour_finish"), ("3d finish", "ball_finish"),
               ("chamfer", "chamfer"), ("engrave", "engrave"), ("undercut", "special"), ("taper", "special"),
               ("wire edm", "external")]
REGIME = {"pocket_rough": "rough", "slot": "rough", "pocket_trochoidal": "rough", "slot_trochoidal": "rough",
          "helical_bore": "semi", "pocket_finish": "finish", "contour_finish": "finish", "corner_rest": "finish",
          "ball_finish": "finish", "chamfer": "finish", "face": "finish", "spot_face": "semi",
          "stock_face": "rough", "stock_contour": "rough"}
STRATEGY = {
    "spot": "Spot drill 90°: centre and chamfer the hole edge", "drill": "Drill G81 (single feed to depth)",
    "peck_drill": "Peck drill G83 (full retract, chip clearing)", "ream": "Ream G85 (feed in, feed out)",
    "thread_mill": "Helical thread milling (climb, one pass)", "helical_bore": "Helical interpolation to size",
    "pocket_rough": "Pocket roughing: offset clearing, helical entry, climb",
    "pocket_trochoidal": "Dynamic / adaptive clearing: constant engagement, full flute depth",
    "slot": "Slot milling: full width, axial levels", "slot_trochoidal": "Trochoidal slotting: small ae, full flute depth",
    "pocket_finish": "Finish walls (one spring pass) then floor", "contour_finish": "2D contour finish, climb, arc lead-in",
    "corner_rest": "Rest machining of corner radii", "chamfer": "Chamfer contour with 45° tool",
    "ball_finish": "3D finishing: scallop / Z-level by slope", "engrave": "Engrave text (or laser mark)",
    "special": "Special tool: program per tool drawing", "external": "Outside process (wire EDM)",
    "face": "Face milling: one level, tool axis normal to the face (3+2)",
    "spot_face": "Spot face / counterbore: plunge a centre-cutting end mill along the hole axis (G82 dwell), "
                 "then exit through the open side if the spot face breaks out",
    "stock_face": "Face the raw stock down to the part top: parallel passes, entry and exit outside the stock",
    "stock_contour": "Rough the outline from the raw stock: climb contours from outside in, axial levels",
}


def _kind(action: str) -> OpKind:
    a = action.lower()
    for k, v in ACTION_KIND:
        if k in a:
            return v
    return "special"


def ramp_angle(tool: dict) -> tuple[float, str]:
    gd, a = catalog.GD, tool.get("article") or {}
    fam = catalog._first_match(tool.get("family") or "", catalog.MILL_FAMS)
    d, z = tool.get("dia") or 0, a.get("z") or 4
    lc = "long" if a.get("apmx") and d and a["apmx"] > 3 * d else "std"
    if gd:
        e = gd.get("ramp", {}).get(f"{fam}|{lc}") or gd.get("ramp", {}).get(f"{fam}|std")
        if e:
            if e.get("deg"):
                return e["deg"], f"catalogue ramp ({fam})"
            if e.get("perZ") and str(z) in e["perZ"]:
                return e["perZ"][str(z)], f"catalogue ramp ({fam}, Z{z})"
            if e.get("perD"):
                k = min(e["perD"], key=lambda x: abs(float(x) - d))
                return e["perD"][k], f"catalogue ramp ({fam}, Ø{k})"
        rm = gd.get("rampModel")
        if rm and d:
            curve = rm["dcCurve"]
            base = min(curve, key=lambda p: abs(p[0] - d))[1]
            ang = base * rm["zFactor"].get(str(z), 1.0) * rm["lcFactor"].get(lc, 1.0)
            return round(min(ang, rm["styleCap"]["standard"]), 1), "Application Guide ramp model"
    return 2.0, "conservative default (no catalogue ramp data)"


def _tool_ref(i: int, t: dict) -> ToolRef:
    a = t.get("article") or {}
    reach = max(a.get("apmx") or 0, a.get("lh") or 0, a.get("lu") or 0)
    return ToolRef(t=i, tool_id=t["id"], type=t["type"], dia=float(t.get("dia") or 0), flutes=a.get("z"),
                   corner_r=float(a.get("re") or 0) if a.get("kind") != "ball" else float(t.get("dia") or 0) / 2,
                   article=a.get("art"), description=a.get("desc"), family=t.get("family") or "",
                   flute_length=a.get("apmx") or a.get("lc"),
                   stickout=round(reach + 3, 1) if reach else None)


def _cut(params: Params, t: dict, regime: str, machine: MachineProfile, warn: list, op_id: str) -> bool:
    c = t.get("cutting")
    if not c or not c.get("vc"):
        return False
    fv, ff = REGIME_FAC[regime]
    d = t["dia"]
    params.vc = round(c["vc"] * fv, 1)
    params.fz = round(c["fz"] * ff, 4) if c.get("fz") else None
    n = params.vc * 1000 / (math.pi * d)
    if n > machine.max_rpm:
        warn.append(f"{op_id}: n {n:.0f} rpm capped at the machine's {machine.max_rpm} rpm (Vc drops to "
                    f"{machine.max_rpm * math.pi * d / 1000:.0f} m/min).")
        n = machine.max_rpm
        params.vc = round(n * math.pi * d / 1000, 1)
    params.n = int(round(n))
    z = (t.get("article") or {}).get("z")
    if params.fz and z:
        params.vf = int(round(min(params.fz * z * params.n, machine.max_feed)))
    params.source = c.get("source", "") + f" · regime {regime} (Vc ×{fv}, fz ×{ff})"
    return params.vf is not None


# ---------------- strategist ----------------
def build_plan(result: dict, machine_id: str = "vmc_bt40_3ax", prefer_dynamic: bool = True) -> MachiningPlan:
    M = machines()
    machine = M.get(machine_id) or next(iter(M.values()))
    feats = {f["id"]: f for f in result["features"]}
    tools = {t["id"]: t for t in result["plan"]["tools"]}
    dyn_by_feat = {}
    for o in result.get("dynamic", []):
        for fid in o["feature_ids"]:
            dyn_by_feat.setdefault(fid, o)
    tnum = {tid: i + 1 for i, tid in enumerate(t for t in tools if t != "EDM")}
    warn: list[str] = []
    if result["material"].get("status") != "resolved":
        warn.append("Material not identified: no cutting data until it is chosen.")
    if len(tnum) > machine.tool_slots:
        warn.append(f"{len(tnum)} tools for {machine.tool_slots} magazine slots: split the program or reload tools.")

    setups = []
    steps_by_feat: dict[str, list] = {}
    for s in result["plan"]["steps"]:
        steps_by_feat.setdefault(s["feature_id"], []).append(s)
    n_op = 0
    for k, st in enumerate(result["setups"]):
        sp = SetupPlan(id=st["id"], name=st["name"], approach=st["approach"], tilt_deg=st["tilt_deg"], wcs=f"G{54 + k}"
                       if k < 6 else f"G54.1 P{k - 5}")
        if st["tilt_deg"] > 0.5 and machine.axes < 5:
            warn.append(f"{st['id']}: tilted {st['tilt_deg']}° – needs a 5-axis machine or an angled fixture.")
        done_dyn = set()
        for fid in st["feature_ids"]:
            f = feats.get(fid)
            for step in steps_by_feat.get(fid, []):
                kind = _kind(step["action"])
                tl = tools.get(step["tool"]["id"], step["tool"])
                dims = f["dims"] if f else {}
                if kind == "drill" and dims.get("l_over_d", 0) > 3:
                    kind = "peck_drill"
                dyn = dyn_by_feat.get(fid) if kind in ("pocket_rough", "slot") else None
                if dyn and prefer_dynamic:
                    if dyn["id"] in done_dyn:
                        continue
                    done_dyn.add(dyn["id"])
                n_op += 1
                op_id = f"{st['id']}-{n_op:02d}"
                regime = REGIME.get(kind, "semi")
                if dyn and prefer_dynamic:
                    op = _dynamic_op(op_id, st["id"], dyn, machine, warn, tnum, len(tnum) + int(dyn["id"][2:]))
                else:
                    op = _std_op(op_id, st["id"], kind, regime, fid, f, tl, step, machine, warn, tnum)
                apply_physics(op, machine, result["material"], warn)
                sp.operations.append(op)
        setups.append(sp)
    plan = MachiningPlan(part=result["file"], material=result["material"], machine=machine, setups=setups, warnings=warn)
    derated = [o.id for s in setups for o in s.operations if o.physics and o.physics["status"] == "derated"]
    if derated:
        gen = " (generic machine class: enter the nameplate power and torque for exact limits)" if machine.generic else ""
        plan.notes.append(f"Physics: {len(derated)} operation(s) cut lighter to keep spindle load ≤ 70 % and tool "
                          f"deflection within limit{gen}: {', '.join(derated[:8])}{' …' if len(derated) > 8 else ''}.")
    missing = sum(1 for s in setups for o in s.operations if o.needs_data)
    if missing:
        plan.notes.append(f"{missing} operation(s) need cutting data (no catalogue values for this tool/material): "
                          "enter Vc and fz / f in the CAM tab; they are left out of the G-code until then.")
    return plan


MILLING_PHYS = {"pocket_rough", "slot", "pocket_trochoidal", "slot_trochoidal", "pocket_finish", "contour_finish",
                "corner_rest", "face", "chamfer", "stock_face", "stock_contour"}
AE_ADJUSTABLE = {"pocket_rough", "pocket_trochoidal", "face", "stock_face", "stock_contour"}


def apply_physics(op: Operation, machine: MachineProfile, material: dict, warn: list) -> None:
    """Measure the operation (chip thickness, force, power, torque, deflection) against the machine and the tool,
    and derate ap / ae / f when a limit is exceeded. Never adds cutting data that the catalogue did not give."""
    from . import physics
    from .materials import library
    p, t = op.params, op.tool
    sub = (library()["subgroups"].get(material.get("subgroup") or "") or {})
    if material.get("status") != "resolved" or not sub.get("kc11") or not p.vc:
        return
    mach = {"power_kw": machine.power_kw, "torque_nm": machine.torque_nm, "eff": machine.eff}
    try:
        if op.kind in MILLING_PHYS and p.fz and t.flutes and p.ap:
            ae = p.ae or (t.dia if op.kind in ("slot", "slot_trochoidal") else None)
            if not ae:
                return
            stick = t.stickout or ((t.flute_length or 2 * t.dia) + 3)
            r = physics.check_milling(dict(kc11=sub["kc11"], mc=sub["mc"], dia=t.dia, z=t.flutes, vc=p.vc, fz=p.fz,
                                           ap=p.ap, ae=ae), mach, stick, op.regime, material.get("iso"),
                                      ap_min=min(p.ap, max(0.2, 0.05 * t.dia)), ae_adjustable=op.kind in AE_ADJUSTABLE)
            if r["status"] == "derated":
                p.ap = r["ap"]
                if p.ae:
                    p.ae = r["ae"]
        elif op.kind in ("drill", "peck_drill") and (p.f_rev or (p.fz and t.flutes)):
            f = p.f_rev or p.fz * (t.flutes or 2)
            r = physics.check_drilling(dict(kc11=sub["kc11"], mc=sub["mc"], dia=t.dia, vc=p.vc, f_rev=f), mach, op.regime)
            if r["status"] == "derated":
                p.f_rev = r["f_rev"]
                if p.n:
                    p.vf = int(round(r["f_rev"] * p.n))
        else:
            return
    except (ValueError, ZeroDivisionError):
        return
    r["machine_generic"] = machine.generic
    op.physics = r
    for nt in r["notes"]:
        op.notes.append(f"Physics: {nt}")
    for w in r["warnings"]:
        op.notes.append(w)
        warn.append(f"{op.id}: {w}")


def _target_dia(action: str, kind: str, tool_dia: float, dims: dict, steps: list) -> float | None:
    """Finished Ø an operation on a stepped hole makes: named in the action, else the step nearest to the tool."""
    import re
    m = re.search(r"Ø\s*(\d+(?:\.\d+)?)", action or "")
    dias = [s["dia"] for s in steps] or [v for v in (dims.get("diameter"), dims.get("counterbore_diameter")) if v]
    if m and any(abs(float(m.group(1)) - v) < 0.06 for v in dias):
        return min(dias, key=lambda v: abs(v - float(m.group(1))))
    if kind in ("spot_face", "helical_bore"):
        return dims.get("counterbore_diameter") or dims.get("diameter")
    return min(dias, key=lambda v: abs(v - tool_dia)) if dias and tool_dia else None


def _std_op(op_id, setup_id, kind, regime, fid, f, tl, step, machine, warn, tnum) -> Operation:
    dims = (f or {}).get("dims", {})
    ref = _tool_ref(tnum.get(tl["id"], 0), tl)
    p = Params()
    notes = [step.get("note")] if step.get("note") else []
    d = ref.dia or 0
    depth = dims.get("depth") or dims.get("length")
    steps = sorted(dims.get("steps") or [], key=lambda s: s["dia"])
    if (f or {}).get("kind") == "hole" and kind in DRILLING | {"spot_face", "helical_bore"} and kind != "spot":
        p.target_dia = _target_dia(step.get("action", ""), kind, d, dims, steps)
    big = next((s for s in steps[1:] if p.target_dia and abs(s["dia"] - p.target_dia) < 0.06), None)
    if kind in DRILLING and kind != "spot" and big:
        p.depth = round(float(big["depth"]), 3)       # a larger step: only down to its own shoulder
        notes.append(f"Step Ø{big['dia']:g}: stops at {big['depth']:g} mm, over the smaller bore.")
        if kind == "peck_drill":
            p.peck = round(max(0.5, 1.0 * d), 2)
        p.coolant = "through" if (tl.get("article") or {}).get("coolant") else "flood"
    elif kind in DRILLING:
        p.depth = round(float(depth or 0), 3)
        if kind == "spot":
            p.depth = round(((dims.get("diameter") or d) + 0.2) / 2, 3)
        elif dims.get("through"):
            p.depth = round(p.depth + 0.3 * d + 0.5, 3)   # breakthrough: drill point + 0.5 mm
            notes.append("Through hole: depth includes the drill point and 0.5 mm breakthrough.")
        elif kind in ("drill", "peck_drill") and dims.get("drill_point_deg"):
            p.depth = round(p.depth + 0.18 * d, 3)        # 140° point: full Ø to the depth, tip inside the 118° cone
            notes.append("Blind hole: depth includes the 140° drill point (0.18 × D).")
        if kind == "peck_drill":
            p.peck = round(max(0.5, 1.0 * d), 2)
        p.coolant = "through" if (tl.get("article") or {}).get("coolant") else "flood"
        notes.append("Drill / reamer feed per rev and Vc: enter from the CERATIZIT drill catalogue.")
    elif kind in ("pocket_rough", "slot"):
        a = tl.get("article") or {}
        p.ap = round(min(depth or d, a.get("apmx") or d, d if kind == "slot" else 1.0 * d), 2)
        p.ae = round(d if kind == "slot" else 0.35 * d, 2)
        p.stock_xy, p.stock_z = 0.2, 0.1
        p.ramp_deg, src = ramp_angle(tl)
        p.entry = f"helix Ø{round(1.5 * d, 1)} at {p.ramp_deg}° ({src})" if kind == "pocket_rough" else \
            f"from the open end, else ramp {p.ramp_deg}° ({src})"
        p.depth = round(float(depth or 0), 3)
    elif kind == "spot_face":
        p.depth = round(float(dims.get("counterbore_depth") or depth or 0), 3)
        p.ramp_deg, src = ramp_angle(tl)
        p.entry = "plunge along the hole axis (centre-cutting end mill), 0.3 s dwell"
        p.coolant = "flood"
    elif kind in ("pocket_finish", "contour_finish", "corner_rest", "chamfer", "ball_finish", "face"):
        a = tl.get("article") or {}
        p.ap = round(min(depth or d, a.get("apmx") or d), 2) if depth else None
        p.ae = 0.2 if kind != "ball_finish" else round(0.1 * d, 3)
        p.entry = "arc lead-in / lead-out, tangent"
        p.depth = round(float(depth or 0), 3) if depth else None
    elif kind == "helical_bore":
        p.ramp_deg, src = ramp_angle(tl)
        p.entry = f"helical, {p.ramp_deg}° ({src})"
        p.depth = dims.get("counterbore_depth") or depth
    has = _cut(p, tl, regime, machine, warn, op_id) if kind not in DRILLING else False
    needs = kind not in ("external", "special", "engrave") and not has
    if kind in ("special", "external"):
        notes.append("Not generated as a toolpath: " + ("outside process" if kind == "external" else "special tool"))
    return Operation(id=op_id, setup_id=setup_id, kind=kind, strategy=STRATEGY[kind], feature_ids=[fid], tool=ref,
                     params=p, regime=regime, needs_data=needs, notes=notes)


def _dynamic_op(op_id, setup_id, dyn, machine, warn, tnum, tno) -> Operation:
    t, st = dyn["tool"], dyn["strategy"]
    tl = {"id": f"DYN-{dyn['id']}", "type": t["type"], "dia": t["dia"], "family": t["family"],
          "article": t.get("article"), "cutting": t.get("cutting")}
    ref = _tool_ref(tno, tl)
    kind = "slot_trochoidal" if dyn["area"] == "Slot" else "pocket_trochoidal"
    p = Params(ap=st["ap"], ae=st["ae"], stock_xy=0.2, stock_z=0.1, entry=st["entry"], depth=dyn["geometry"]["depth"],
               coolant="air")
    has = _cut(p, tl, "rough", machine, warn, op_id)
    if has and p.fz:  # chip thinning: keep the catalogue max chip thickness at the small ae
        p.fz = round(p.fz * st["chip_thinning_k"] / (catalog.chip_k_band(t["dia"]) or 1), 4)
        p.vf = int(round(min(p.fz * (ref.flutes or 4) * p.n, machine.max_feed)))
    return Operation(id=op_id, setup_id=setup_id, kind=kind, strategy=STRATEGY[kind], feature_ids=dyn["feature_ids"],
                     tool=ref, params=p, regime="rough", needs_data=not has, alternative_of=dyn["id"],
                     notes=[f"Dynamic option {dyn['id']} ({dyn['area']}) in place of conventional roughing",
                            f"Axial levels: {st['axial_levels']} × ap {st['ap']} mm; ae {st['ae']} mm "
                            f"({st['ae_pct']} % of D)"])
