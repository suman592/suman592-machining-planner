"""CAM run: plan → (Claude strategy pass) → toolpaths → post → verifier → (Claude review).

State lives on the job (memory only). Engineers can enter or change cutting data per operation;
the affected programs are regenerated and re-verified.
"""
from __future__ import annotations

import copy
import io
import threading
import time
import zipfile

import numpy as np

from . import access, aistrategy, camgeo, camplan, cycletime, jobsetup, post, stocksim
from .camplan import DRILLING

MAX_VIEW_PTS = 4000
MAX_STOCK_SIDE = 220


class CamRun:
    def __init__(self, machine="vmc_bt40_3ax", dynamic=True, ai=False, note="", setup=None, solid=None):
        self.opts = {"machine": machine, "dynamic": dynamic, "ai": ai, "note": note}
        self.status, self.stage, self.error = "running", "Planning operations", None
        self.setup_cfg, self.solid = setup or jobsetup.JobSetup(), solid     # stock, WCS / MCS (memory only)
        self.job = None                                                      # jobsetup.Resolved
        self.plan = self.paths = None
        self.raw = {}                                                        # toolpaths before fitting to the stock
        self.maps = {}                                                       # setup id -> (frame, grid, height map)
        self.programs, self.reports = {}, {}
        self.sim, self.stock, self.load = {}, {}, {}
        self.access = []
        self.ai, self.review = None, None
        self.lock = threading.Lock()
        self.started, self.seconds = time.time(), None

    # ---------------- pipeline ----------------
    def run(self, an):
        try:
            self.plan = camplan.build_plan(an.result, self.opts["machine"], self.opts["dynamic"])
            if self.opts["ai"]:
                self.stage = "Claude strategy pass"
                self.ai = aistrategy.refine(an, self.plan, note=self.opts["note"])
                self.ai = {k: v for k, v in self.ai.items() if k != "plan"}
            self.stage = "Setting up stock and datums"
            self.job = jobsetup.resolve(self.setup_cfg, an, self.plan.machine, self.plan.setups, self.solid)
            jobsetup.add_stock_ops(self.plan, an, self.job)
            self.stage = "Generating toolpaths"
            self.raw = camgeo.generate(an, self.plan, self.job)
            self.stage = "Checking hole access"
            self.access = access.resolve(an, self.plan, self.raw)
            self.job.update(an, self.plan.setups)
            for s in self.plan.setups:
                s.wcs = self.job.datum(s).code
            self.stage = "Simulating stock removal"
            self._simulate(an)
            self.stage = "Post-processing and verifying"
            self._post_all(an)
            if self.opts["ai"] and aistrategy.available():
                self.stage = "Claude review of the programs"
                try:
                    self.review = aistrategy.review(self.plan, self.reports, sim=self.sim, load=self.load,
                                                    access=self.access, job=self.job)
                except Exception as e:  # noqa: BLE001 - the review is advisory
                    self.review = {"approve": None, "findings": [{"severity": "info", "message": f"Review not available: {e}"}]}
            self.status, self.stage = "done", "Done"
        except Exception as e:  # noqa: BLE001
            self.status, self.error, self.stage = "error", str(e), "Failed"
        self.seconds = round(time.time() - self.started, 1)

    def _post_all(self, an, only=None):
        for s in self.plan.setups:
            if only and s.id not in only:
                continue
            d = self.job.datum(s)
            g = post.program(self.plan, s, self.paths, an.result["bbox"], datum=d, stock=self.job.stock)
            self.programs[s.id] = g
            lo, hi = self.job.stock.bounds(d.R if d.direct else d.frame.R)
            rep = post.verify(g, self.plan.machine, part_size=(hi - lo).tolist(), z_top=d.z_part_top)
            cut = [o for o in s.operations if not o.needs_data]
            extra = [{"sev": c["sev"], "line": 0, "msg": c["msg"]} for c in d.checks]
            extra += jobsetup.check_program(d, cut, rep["stats"], self.setup_cfg, self.plan.machine)
            extra += self._skipped_roughing(s)
            rep["items"] = extra + rep["items"]
            rep["errors"] += sum(i["sev"] == "error" for i in extra)
            rep["warnings"] += sum(i["sev"] == "warn" for i in extra)
            rep["ok"] = rep["errors"] == 0
            self.reports[s.id] = rep
            self.reports[s.id]["cycle"] = cycletime.estimate(g, self.plan.machine)

    def _skipped_roughing(self, s) -> list[dict]:
        """Programmed operations that follow a skipped one: its material is still there on the machine."""
        done = (self.sim.get(s.id) or {}).get("ops", {})
        ops = s.operations
        out = []
        for i, o in enumerate(ops):
            vol = (done.get(o.id) or {}).get("removed_cm3") or 0
            if not o.needs_data or vol < 0.02:
                continue
            later = [q.id for q in ops[i + 1:] if not q.needs_data and self.paths.get(q.id) and
                     (set(q.feature_ids) & set(o.feature_ids) or o.kind in ("stock_face", "stock_contour"))]
            if later:
                out.append({"sev": "warn", "line": 0, "msg": f"{o.id} is not programmed (no cutting data) and leaves "
                            f"{vol:g} cm³: {', '.join(later[:6])}{' …' if len(later) > 6 else ''} would cut into it. "
                            "Enter its cutting data before running this program."})
        return out

    def _simulate(self, an, start=None) -> list[str]:
        """Stock-removal simulation per setup, each from what the earlier ones left: fits the paths to the material
        that is there, then reports gouges, rapids into stock, rest stock and engagement → chip load.
        start: first setup to run (its followers depend on it). Returns the setups simulated."""
        carry, ran = self.setup_cfg.carry_over, []
        self.paths = self.paths or {}
        for s in self.plan.setups:
            if start and s.id == start:
                start = None
            if start:
                continue
            ran.append(s.id)
            eng = {}
            for o in s.operations:
                self.paths.pop(o.id, None)
                if o.id in self.raw:
                    self.paths[o.id] = copy.deepcopy(self.raw[o.id])
            k = self.plan.setups.index(s)
            prior = [self.maps[t.id] for t in self.plan.setups[:k] if t.id in self.maps] if carry else None
            rep, st = stocksim.simulate_setup(an, self.plan, s, self.paths, keep=True, engagement=eng, job=self.job,
                                              prior=prior, fit=True)
            fr = camgeo.make_frame(s.approach, an.result["bbox"])
            self.maps[s.id] = (fr, st.grid, st.h)
            for o in s.operations:
                moves = eng.get(o.id)
                if not moves:
                    self.load.pop(o.id, None)
                    continue
                cuts = np.concatenate([m["eng"] for m in moves if m["k"] != "rapid" and len(m["eng"])] or [np.zeros(0)])
                ae_plan = (o.params.ae / o.tool.dia) if o.params.ae and o.tool.dia else 0.35
                summ = cycletime.load_summary(cuts, ae_plan, o.params.fz)
                vis, n = [], sum(len(m["pts"]) for m in moves if m["k"] != "rapid")
                step = max(1, n // MAX_VIEW_PTS)
                for m in moves:
                    if m["k"] == "rapid" or len(m["pts"]) < 2:
                        continue
                    pts, e = m["pts"][1:], m["eng"]          # e[i] belongs to the step ending at pts[i]
                    if step > 1 and len(pts) > 4:
                        pts, e = pts[::step], e[::step]
                    vis.append({"p": np.round(fr.model(pts), 3).ravel().tolist(), "e": np.round(e, 3).tolist()})
                self.load[o.id] = {"summary": summ, "view": vis}
            self.sim[s.id] = rep
            self.stock[s.id] = self._stock_view(st, fr)
        return ran

    @staticmethod
    def _stock_view(st, fr) -> dict:
        g = st.grid
        f = max(1, int(np.ceil(max(g.nx, g.ny) / MAX_STOCK_SIDE)))
        ny, nx = g.ny // f * f, g.nx // f * f

        def blocks(a, red):
            return red(red(a[:ny, :nx].reshape(ny // f, f, nx // f, f), axis=3), axis=1)

        h = blocks(st.h, np.min)
        part = blocks(st.part, np.max)
        gouge = blocks((stocksim._min3(st.part) - st.h) > stocksim.GOUGE_TOL, np.max)
        rest = blocks(st.h - st.part, np.max)
        flag = np.where(gouge, 2, np.where(rest > 0.5, 1, 0)).astype(int)
        return {"nx": int(nx // f), "ny": int(ny // f), "x0": g.x0, "y0": g.y0, "cell": g.cell * f,
                "z_bottom": g.z_bottom, "R": fr.R.ravel().round(6).tolist(), "origin": fr.origin.round(4).tolist(),
                "h": np.round(h * 100).astype(int).ravel().tolist(), "part": np.round(part * 100).astype(int).ravel().tolist(),
                "flag": flag.ravel().tolist()}

    def edit_op(self, an, op_id: str, values: dict):
        """Engineer-entered cutting data (or strategy values) for one operation."""
        with self.lock:
            op = next((o for s in self.plan.setups for o in s.operations if o.id == op_id), None)
            if not op:
                raise KeyError(op_id)
            m, p = self.plan.machine, op.params
            for k in ("vc", "fz", "f_rev", "ap", "ae", "stock_xy", "stock_z", "ramp_deg", "peck"):
                if values.get(k) not in (None, ""):
                    v = float(values[k])
                    if v < 0 or (k in ("vc",) and v > 2000) or (k in ("fz", "f_rev") and v > 5):
                        raise ValueError(f"{k} = {v} is not a plausible value.")
                    setattr(p, k, v)
            if values.get("coolant"):
                p.coolant = values["coolant"]
            if p.vc and op.tool.dia:
                n = p.vc * 1000 / (np.pi * op.tool.dia)
                if n > m.max_rpm:
                    raise ValueError(f"n {n:.0f} rpm is above the machine's {m.max_rpm} rpm.")
                p.n = int(round(n))
            if op.kind in DRILLING:
                p.vf = int(round(p.f_rev * p.n)) if p.f_rev and p.n else None
            elif p.fz and p.n and op.tool.flutes:
                p.vf = int(round(p.fz * op.tool.flutes * p.n))
            if p.vf and p.vf > m.max_feed:
                raise ValueError(f"vf {p.vf} mm/min is above the machine's {m.max_feed} mm/min.")
            op.needs_data = not p.vf
            p.source = "entered by the engineer" + (f" · was: {p.source}" if p.source and "engineer" not in p.source else "")
            # geometry depends on ap/ae/stock: regenerate this operation's path, then its setup's program
            sub = camplan.MachiningPlan(part=self.plan.part, material=self.plan.material, machine=m,
                                        setups=[camplan.SetupPlan(**{**s.model_dump(exclude={"operations"}),
                                                                     "operations": [op]})
                                                for s in self.plan.setups if s.id == op.setup_id])
            self.raw.update(camgeo.generate(an, sub, self.job))
            ran = self._simulate(an, start=op.setup_id)
            self._post_all(an, only=set(ran))
            return op

    # ---------------- outputs ----------------
    def summary(self) -> dict:
        if self.status != "done":
            return {"status": self.status, "stage": self.stage, "error": self.error, "opts": self.opts}
        ops = []
        for s in self.plan.setups:
            for o in s.operations:
                pa = self.paths.get(o.id)
                cyc = (self.reports.get(s.id) or {}).get("cycle") or {}
                t_s = cyc.get("by_op", {}).get(o.id)
                ops.append({**o.model_dump(), "warnings": pa.warnings if pa else [],
                            "has_path": bool(pa and (pa.moves or pa.cycle)),
                            "feed_mm": round(pa.feed_len) if pa else 0,
                            "time_s": t_s, "time_min": round(t_s / 60, 2) if t_s is not None else None,
                            "removed_cm3": ((self.sim.get(s.id) or {}).get("ops", {}).get(o.id) or {}).get("removed_cm3"),
                            "load": (self.load.get(o.id) or {}).get("summary")})
        sim_err = sum((1 if r["gouges"]["count"] else 0) + len(r["rapid_hits"]) for r in self.sim.values())
        tot = {"ops": len(ops), "programmed": sum(1 for o in ops if o["has_path"] and not o["needs_data"]
                                                 and o["kind"] not in ("special", "external", "engrave")),
               "needs_data": sum(o["needs_data"] for o in ops),
               "blocked": sum(1 for o in ops if any("not reachable" in w for w in o["warnings"])),
               "sim_errors": sim_err,
               "errors": sum(r["errors"] for r in self.reports.values()) + sim_err,
               "warnings": sum(r["warnings"] for r in self.reports.values()),
               "time_min": round(sum(r["cycle"]["total_s"] for r in self.reports.values()) / 60, 1),
               "time_min_programmed": round(sum(r["stats"]["time_min"] for r in self.reports.values()), 1),
               "removed_cm3": round(sum(r["removed_cm3"] for r in self.sim.values()), 1),
               "access_review": len(self.access)}
        return {"status": "done", "opts": self.opts, "seconds": self.seconds, "source": self.plan.source,
                "machine": self.plan.machine.model_dump(), "warnings": self.plan.warnings, "notes": self.plan.notes,
                "setups": [{"id": s.id, "name": s.name, "wcs": s.wcs, "tilt_deg": s.tilt_deg, "approach": s.approach,
                            "ops": [o.id for o in s.operations], "report": self.reports.get(s.id),
                            "datum": self.job.datum(s).to_dict(), "sim": self.sim.get(s.id)} for s in self.plan.setups],
                "stock": {**self.job.stock.summary(), "carry_over": self.setup_cfg.carry_over},
                "table": self.setup_cfg.table.model_dump(),
                "ops": ops, "totals": tot, "access": self.access, "ai": self.ai, "review": self.review,
                "ai_available": aistrategy.available()}

    def view(self, an) -> dict:
        """Toolpaths in model coordinates for the 3D viewer (rapids and cuts), thinned for display, and the
        simulated engagement (ae/D per cut step) for the chip-load colouring."""
        return {"paths": self._paths_view(an), "load": {k: v["view"] for k, v in self.load.items()}}

    def _paths_view(self, an) -> dict:
        out = {}
        for s in self.plan.setups:
            fr = camgeo.make_frame(s.approach, an.result["bbox"])
            for o in s.operations:
                pa = self.paths.get(o.id)
                if not pa or not pa.moves:
                    continue
                n = pa.npts()
                step = max(1, n // MAX_VIEW_PTS)
                segs = []
                for mv in pa.moves:
                    pts = np.asarray(mv["p"], float)
                    if len(pts) < 2:
                        continue
                    if step > 1 and mv["k"] == "feed" and len(pts) > 4:
                        pts = np.vstack([pts[::step], pts[-1]])
                    segs.append({"k": mv["k"], "p": np.round(fr.model(pts), 3).ravel().tolist()})
                out[o.id] = segs
        return out

    def gcode_zip(self, part_name: str) -> bytes:
        bio = io.BytesIO()
        with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as z:
            for sid, g in self.programs.items():
                z.writestr(f"{part_name}_{sid}.nc", g)
            lines = [f"{part_name} – NC programs generated by Machining Planner", "",
                     "VERIFY EVERY PROGRAM IN YOUR CAM / NC SIMULATION BEFORE MACHINING.",
                     "Toolpaths are generated for proposal and review. They are checked against machine limits and simulated",
                     "on the raw stock below (each setup starts from what the earlier ones left), not against fixtures or",
                     "clamps. Operations without cutting data are left out of the programs but count as cut in the simulation.",
                     "", f"Stock: {self.job.stock.label}", *[f"   ! {w}" for w in self.job.stock.warnings], "",
                     "Datums (origin; planned work-offset register X Y Z - set the real values by probing):",
                     *[f"   {s.id}: {d.code}, {d.origin_text}" + ("" if d.base == s.id else f" (clamping of {d.base}, G68.2)")
                       + (", register " + " ".join(f"{v:.3f}" for v in d.register) if d.register is not None else "")
                       for s in self.plan.setups for d in [self.job.datum(s)]], "",
                     f"Machine profile: {self.plan.machine.name}", f"Strategy source: {self.plan.source}", ""]
            for sid, r in self.reports.items():
                lines.append(f"{sid}: {'OK' if r['ok'] else 'ERRORS'} – {r['errors']} error(s), {r['warnings']} warning(s), "
                             f"≈ {r['stats']['time_min']} min, {r['stats']['tool_changes']} tool change(s)")
                for it in r["items"][:20]:
                    lines.append(f"   [{it['sev']}] line {it['line']}: {it['msg']}")
            z.writestr("README.txt", "\n".join(lines) + "\n")
        return bio.getvalue()
