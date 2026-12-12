"""CAM run: plan → (Claude strategy pass) → toolpaths → post → verifier → (Claude review).

State lives on the job (memory only). Engineers can enter or change cutting data per operation;
the affected programs are regenerated and re-verified.
"""
from __future__ import annotations

import io
import threading
import time
import zipfile

import numpy as np

from . import aistrategy, camgeo, camplan, post
from .camplan import DRILLING

MAX_VIEW_PTS = 4000


class CamRun:
    def __init__(self, machine="vmc_bt40_3ax", dynamic=True, ai=False, note=""):
        self.opts = {"machine": machine, "dynamic": dynamic, "ai": ai, "note": note}
        self.status, self.stage, self.error = "running", "Planning operations", None
        self.plan = self.paths = None
        self.programs, self.reports = {}, {}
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
            self.stage = "Generating toolpaths"
            self.paths = camgeo.generate(an, self.plan)
            self.stage = "Post-processing and verifying"
            self._post_all(an)
            if self.opts["ai"] and aistrategy.available():
                self.stage = "Claude review of the programs"
                try:
                    self.review = aistrategy.review(self.plan, self.reports)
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
            g = post.program(self.plan, s, self.paths, an.result["bbox"])
            self.programs[s.id] = g
            self.reports[s.id] = post.verify(g, self.plan.machine, part_size=an.result["size"])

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
            self.paths.update(camgeo.generate(an, sub))
            self._post_all(an, only={op.setup_id})
            return op

    # ---------------- outputs ----------------
    def summary(self) -> dict:
        if self.status != "done":
            return {"status": self.status, "stage": self.stage, "error": self.error, "opts": self.opts}
        ops = []
        for s in self.plan.setups:
            for o in s.operations:
                pa = self.paths.get(o.id)
                ops.append({**o.model_dump(), "warnings": pa.warnings if pa else [],
                            "has_path": bool(pa and (pa.moves or pa.cycle)),
                            "feed_mm": round(pa.feed_len) if pa else 0,
                            "time_min": round(pa.feed_len / o.params.vf, 2) if pa and o.params.vf else None})
        tot = {"ops": len(ops), "programmed": sum(1 for o in ops if o["has_path"] and not o["needs_data"]
                                                 and o["kind"] not in ("special", "external", "engrave")),
               "needs_data": sum(o["needs_data"] for o in ops),
               "errors": sum(r["errors"] for r in self.reports.values()),
               "warnings": sum(r["warnings"] for r in self.reports.values()),
               "time_min": round(sum(r["stats"]["time_min"] for r in self.reports.values()), 1)}
        return {"status": "done", "opts": self.opts, "seconds": self.seconds, "source": self.plan.source,
                "machine": self.plan.machine.model_dump(), "warnings": self.plan.warnings, "notes": self.plan.notes,
                "setups": [{"id": s.id, "name": s.name, "wcs": s.wcs, "tilt_deg": s.tilt_deg, "approach": s.approach,
                            "ops": [o.id for o in s.operations], "report": self.reports.get(s.id)} for s in self.plan.setups],
                "ops": ops, "totals": tot, "ai": self.ai, "review": self.review,
                "ai_available": aistrategy.available()}

    def view(self, an) -> dict:
        """Toolpaths in model coordinates for the 3D viewer (rapids and cuts), thinned for display."""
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
                     "Toolpaths are generated for proposal and review; they are checked against machine limits but",
                     "not against fixtures, clamps or the stock model.", "",
                     f"Machine profile: {self.plan.machine.name}", f"Strategy source: {self.plan.source}", ""]
            for sid, r in self.reports.items():
                lines.append(f"{sid}: {'OK' if r['ok'] else 'ERRORS'} – {r['errors']} error(s), {r['warnings']} warning(s), "
                             f"≈ {r['stats']['time_min']} min, {r['stats']['tool_changes']} tool change(s)")
                for it in r["items"][:20]:
                    lines.append(f"   [{it['sev']}] line {it['line']}: {it['msg']}")
            z.writestr("README.txt", "\n".join(lines) + "\n")
        return bio.getvalue()
