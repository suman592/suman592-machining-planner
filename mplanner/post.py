"""Post-processor (Fanuc-style ISO G-code) and the deterministic G-code verifier.

One program per setup. Operations flagged needs_data, special or external are listed as comments
and not cut. Coordinates are written in the setup's WCS (jobsetup.Datum). Where the tool axis is not the WCS Z,
the tilted plane is set by G68.2 / G53.1 after every tool change and cancelled by G69 before the next one.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np

from .camgeo import make_frame

HEADER_NOTE = "VERIFY IN CAM SIMULATION BEFORE MACHINING"


def _f(v):
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0." if s in ("-0", "0", "") else (s if "." in s else s + ".")


def _c(text):
    """Comment text a Fanuc control accepts: plain capitals, no nested brackets."""
    s = str(text).upper().replace("×", "X").replace("Ø", "D").replace("°", " DEG").replace("–", "-").replace("(", "- ")
    return re.sub(r"[^\x20-\x7e]", "", s.replace(")", ""))[:110]


def euler_zxz(R):
    """Fanuc G68.2 I J K (Euler Z-X-Z, degrees) for a tilted plane whose rows are its axes in WCS coordinates."""
    M = R.T  # columns = local axes
    beta = math.degrees(math.acos(max(-1.0, min(1.0, M[2][2]))))
    if abs(M[2][2]) > 0.999999:
        alpha, gamma = math.degrees(math.atan2(M[1][0], M[0][0])), 0.0
    else:
        alpha = math.degrees(math.atan2(M[0][2], -M[1][2]))
        gamma = math.degrees(math.atan2(M[2][0], M[2][1]))
    return round(alpha, 3), round(beta, 3), round(gamma, 3)


def default_datum(plan, setup, bbox):
    """Datum without a job setup: part lower-left corner, Z0 = part top; tilted planes on 5-axis from the top WCS."""
    from .jobsetup import PARALLEL, Datum
    frame = make_frame(setup.approach, bbox)
    ref = make_frame([0, 0, 1], bbox) if setup.tilt_deg > 0.5 and plan.machine.axes >= 5 else frame
    return Datum(setup.id, setup.id, setup.wcs, ref.R, ref.origin, frame, float(frame.R[2] @ ref.R[2]) > PARALLEL,
                 "part box front-left, top")


def program(plan, setup, paths, bbox, number=1000, datum=None, stock=None) -> str:
    m = plan.machine
    dat = datum or default_datum(plan, setup, bbox)
    wcs, P = dat.code, dat.program
    onum = number + int(re.sub(r"\D", "", setup.id) or 0)
    L = ["%", f"O{onum:04d} ({plan.part[:40].upper()} {setup.id})",
         f"({HEADER_NOTE})", f"(MACHINE: {m.name.upper()[:60]})",
         f"(SETUP {setup.id}: {_c(setup.name)})",
         f"(WCS {wcs}: ORIGIN = {_c(dat.origin_text)}{'' if dat.base == setup.id else ' - CLAMPING OF ' + dat.base})",
         f"(PART TOP AT {'Z' if dat.direct else 'TILTED-PLANE Z'}{_f(dat.z_part_top)})",
         *([f"(STOCK: {_c(stock.label)})"] if stock is not None else []),
         *([f"({wcs} REGISTER, PLANNED: " + " ".join(f"{a}{_f(v)}" for a, v in zip("XYZ", dat.register))
            + " - SET BY PROBING)"] if dat.register is not None else []),
         f"(MATERIAL: {str(plan.material.get('designation') or '-').upper()[:50]} {plan.material.get('subgroup') or ''})",
         "G21 G17 G40 G49 G80 G90"]
    tilted = setup.tilt_deg > 0.5
    if abs(setup.approach[2] - 1) > 1e-6 and not tilted:
        L.append(f"(FIXTURE: {setup.name.upper()} FACING THE SPINDLE - TOOL AXIS "
                 f"{tuple(round(v, 3) for v in setup.approach)} IN PART COORDINATES)")
    plane = []
    if not dat.direct:
        o, M = dat.plane()
        a, b, c = euler_zxz(M)
        plane = [f"G68.2 X{_f(o[0])} Y{_f(o[1])} Z{_f(o[2])} I{_f(a)} J{_f(b)} K{_f(c)}", "G53.1"]
        L.append("(TILTED WORK PLANE - CHECK KINEMATICS)")
    elif tilted and m.axes < 5:
        L.append(f"(3-AXIS MACHINE: FIXTURE THE PART SO THE TOOL AXIS IS {tuple(round(v, 3) for v in setup.approach)})")
    skipped = []
    for op in setup.operations:
        path = paths.get(op.id)
        if op.needs_data or op.kind in ("special", "external", "engrave") or not path or (not path.moves and not path.cycle):
            why = "needs cutting data" if op.needs_data else "no toolpath" if not path or not (path.moves or path.cycle) \
                else op.kind
            skipped.append(f"({op.id} {op.kind.upper()} T{op.tool.t} SKIPPED: {why.upper()})")
            continue
        p, t = op.params, op.tool
        cool = m.coolant.get(p.coolant, "M8")
        L += ["", f"({op.id} {op.strategy.upper()[:60]})",
              f"(T{t.t} {t.article or '-'} D{_f(t.dia)} {t.type.upper()[:40]})",
              f"T{t.t} M6", f"G0 G90 {wcs}"]
        L += plane
        clear = path.clear if path.clear is not None else p.clearance
        z_clear = P([0.0, 0.0, clear])[2]
        first = path.cycle["points"][0][:2] if path.cycle and path.cycle["points"] else path.moves[0]["p"][0][:2]
        first = P([*first, clear])
        L.append(f"X{_f(first[0])} Y{_f(first[1])}")
        L += [f"G43 H{t.t} Z{_f(z_clear)}", f"S{p.n} M3", cool]
        if path.cycle:
            g = path.cycle["g"]
            fr = p.vf or (round(p.f_rev * p.n) if p.f_rev and p.n else None)
            Rs = path.cycle.get("R")
            for i, (x, y, zt, zb) in enumerate(path.cycle["points"]):
                r = P([x, y, Rs[i] if Rs else zt + (path.cycle.get("r") or 2.0)])[2]
                x, y, zb = P([x, y, zb])
                if i == 0:
                    q = f" Q{_f(path.cycle['q'])}" if g == 83 and path.cycle.get("q") else ""
                    L.append(f"G98 G{g} X{_f(x)} Y{_f(y)} Z{_f(zb)} R{_f(r)}{q} F{fr}")
                else:
                    L.append(f"X{_f(x)} Y{_f(y)} Z{_f(zb)} R{_f(r)}")
            L.append("G80")
        else:
            feed, plunge = p.vf, max(1, int((p.vf or 0) * 0.5))
            last = None
            for mv in path.moves:
                code = "G0" if mv["k"] == "rapid" else "G1"
                f_here = None if mv["k"] == "rapid" else (plunge if mv["k"] == "plunge" else feed)
                cur_f = None
                for q in P(np.asarray(mv["p"], float)):
                    if last is not None and np.allclose(q, last, atol=5e-4):
                        continue
                    words = [code]
                    for ax, v, lv in (("X", q[0], None if last is None else last[0]),
                                      ("Y", q[1], None if last is None else last[1]),
                                      ("Z", q[2], None if last is None else last[2])):
                        if lv is None or abs(v - lv) > 5e-4:
                            words.append(f"{ax}{_f(v)}")
                    if f_here and f_here != cur_f:
                        words.append(f"F{f_here}")
                        cur_f = f_here
                    L.append(" ".join(words))
                    last = q
        L += [f"G0 Z{_f(z_clear)}", m.coolant.get("off", "M9"), "M5"]
        if plane:
            L.append("G69")
    L += [""] + skipped + ["", "G91 G28 Z0.", "G90", "M30", "%"]
    return "\n".join(L) + "\n"


# ---------------- verifier ----------------
@dataclass
class Report:
    ok: bool = True
    items: list = field(default_factory=list)        # {"sev": error|warn|info, "line": n, "msg": ...}
    stats: dict = field(default_factory=dict)

    def add(self, sev, line, msg):
        self.items.append({"sev": sev, "line": line, "msg": msg})
        if sev == "error":
            self.ok = False

    def to_dict(self):
        return {"ok": self.ok, "items": self.items, "stats": self.stats,
                "errors": sum(i["sev"] == "error" for i in self.items),
                "warnings": sum(i["sev"] == "warn" for i in self.items)}


WORD = re.compile(r"([A-Z])\s*(-?\d+(?:\.\d*)?|-?\.\d+)")


def verify(gcode: str, machine, part_size=None, max_tool=None, z_top=0.0) -> dict:
    """Check a program against machine limits and safe-programming rules (no Claude needed).

    z_top: Z of the part top in program coordinates (0 unless the WCS origin sits elsewhere)."""
    rep = Report()
    allowed_cool = set(machine.coolant.values())
    pos = {"X": None, "Y": None, "Z": None}
    mode, spindle, cool, tool, h_ok, feed = "G0", False, False, None, False, None
    lo = {"X": math.inf, "Y": math.inf, "Z": math.inf}
    hi = {"X": -math.inf, "Y": -math.inf, "Z": -math.inf}
    flen = rlen = 0.0
    t_time = 0.0
    tool_changes, ended, in_cycle = 0, False, False
    max_s = 0
    for n, raw in enumerate(gcode.splitlines(), 1):
        line = re.sub(r"\(.*?\)", "", raw).strip().upper()
        if not line or line == "%":
            continue
        words = WORD.findall(line)
        g = [int(float(v)) if float(v).is_integer() else float(v) for k, v in words if k == "G"]
        mm = [int(float(v)) for k, v in words if k == "M"]
        vals = {k: float(v) for k, v in words if k not in "GM"}
        if "T" in vals:
            tool = int(vals["T"])
            if machine.tool_slots and tool > machine.tool_slots and tool < 100:
                rep.add("warn", n, f"T{tool} is above the magazine size ({machine.tool_slots}).")
        if 6 in mm:
            tool_changes += 1
            h_ok, spindle, cool = False, False, False
        if 43 in g:
            if "H" in vals and tool is not None and int(vals["H"]) != tool:
                rep.add("error", n, f"G43 H{int(vals['H'])} does not match the active tool T{tool}.")
            h_ok = True
        if 3 in mm or 4 in mm:
            spindle = True
        if 5 in mm:
            spindle = False
        for c in mm:
            code = f"M{c}"
            if c in (7, 8, 88):
                if code not in allowed_cool:
                    rep.add("warn", n, f"{code} is not a coolant code of this machine ({', '.join(sorted(allowed_cool))}).")
                cool = True
            if c == 9:
                cool = False
        if 30 in mm or 2 in mm:
            ended = True
            if spindle:
                rep.add("warn", n, "Program ends with the spindle running (no M5).")
            if cool:
                rep.add("warn", n, "Program ends with coolant on (no M9).")
        if "S" in vals:
            s = vals["S"]
            max_s = max(max_s, s)
            if s > machine.max_rpm:
                rep.add("error", n, f"S{s:.0f} exceeds the machine's {machine.max_rpm} rpm.")
            if s <= 0:
                rep.add("error", n, "Spindle speed is zero.")
        if "F" in vals:
            feed = vals["F"]
            if feed > machine.max_feed:
                rep.add("error", n, f"F{feed:.0f} exceeds the machine's {machine.max_feed} mm/min.")
        for gc in g:
            if gc in (0, 1, 2, 3):
                mode = f"G{gc}"
            if gc in (81, 82, 83, 85, 73):
                in_cycle = True
                mode = f"G{gc}"
            if gc == 80:
                in_cycle = False
                mode = "G0"
            if gc == 91 and 28 not in g:
                rep.add("warn", n, "Incremental mode G91 used outside a G28 return.")
            if gc in (2, 3):
                rep.add("info", n, "Arc move: verify radius on the control.")
        if 68.2 in g or 69 in g:                             # new coordinate frame: the old position means nothing in it
            pos = {"X": None, "Y": None, "Z": None}
            continue
        if 53.1 in g or 28 in g or (53 in g and 1 not in g):
            continue
        moved = {k: vals[k] for k in "XYZ" if k in vals}
        if not moved:
            continue
        new = {k: moved.get(k, pos[k]) for k in "XYZ"}
        cutting = mode == "G1" or in_cycle
        if cutting:
            if not spindle:
                rep.add("error", n, "Cutting move with the spindle off.")
            if not h_ok:
                rep.add("error", n, "Cutting move before tool length compensation (G43) for this tool.")
            if feed is None:
                rep.add("error", n, "Feed move without a feed rate.")
            if not cool:
                rep.add("warn", n, "Cutting without coolant / air on.")
        if mode == "G0" and not in_cycle and new["Z"] is not None and new["Z"] < z_top - 1e-3:
            rep.add("error", n, f"Rapid move below the part top (Z{new['Z']:.3f}).")
        if mode == "G0" and not h_ok and tool is not None and "Z" in moved:
            rep.add("error", n, "Z move before G43 after a tool change.")
        if all(v is not None for v in pos.values()) and all(v is not None for v in new.values()):
            d = math.dist([pos[k] for k in "XYZ"], [new[k] for k in "XYZ"])
            if cutting and not in_cycle:
                flen += d
                if feed:
                    t_time += d / feed * 60
            else:
                rlen += d
                t_time += d / machine.max_rapid * 60
        if in_cycle and "Z" in vals and "R" in vals and feed:
            t_time += 2 * abs(vals["R"] - vals["Z"]) / feed * 60
        for k in "XYZ":
            if new[k] is not None:
                lo[k], hi[k] = min(lo[k], new[k]), max(hi[k], new[k])
        pos = new
    if not ended:
        rep.add("error", 0, "Program has no M30 / M2 end.")
    span = {k: (hi[k] - lo[k]) if hi[k] > -math.inf else 0.0 for k in "XYZ"}
    for i, k in enumerate("XYZ"):
        if span[k] > machine.travel[i]:
            rep.add("error", 0, f"{k} motion span {span[k]:.1f} mm exceeds the machine's {machine.travel[i]} mm travel.")
    if part_size:
        for i, k in enumerate("XY"):
            if span[k] > part_size[i] + 100:
                rep.add("warn", 0, f"{k} motion span {span[k]:.1f} mm is much larger than the part ({part_size[i]:.1f} mm).")
    t_time += tool_changes * 6
    rep.stats = {"lines": len(gcode.splitlines()), "tool_changes": tool_changes, "feed_mm": round(flen),
                 "rapid_mm": round(rlen), "time_min": round(t_time / 60, 1), "max_rpm": int(max_s),
                 "envelope": {k: [round(lo[k], 3), round(hi[k], 3)] for k in "XYZ" if hi[k] > -math.inf}}
    return rep.to_dict()
