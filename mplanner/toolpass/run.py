"""Run a tool-pass simulation for one feature of an analysed part: job → cutting-data search → build → page data."""
from __future__ import annotations

import time

from . import engine
from .bridge import make_job


def _grid(st, d, fz, f=1.0):
    n = st["levels"]
    return [dict(levels=lv, ae=round(a * d, 3), fz=round(f * fz, 4), corner_feed=dict(arc=48, factor=c))
            for lv in sorted({n, n + 1, n + 2}) for a in (0.08, 0.1) for c in (0.4, 0.6)]


def simulate_feature(an, fid: str, machine_id: str = "vmc_bt40_3ax", progress=None, budget_s: float = 150.0) -> dict:
    """Everything the page and the API need. The cutting-data search never raises fz above the catalogue value."""
    say = progress or (lambda msg, frac=None: None)
    say("Reading the profile from the model", 0.02)
    job, info = make_job(an, fid, machine_id)
    J = engine.Job(job)
    say("Finite-element model of the cutter (first run of a cutter ≈ 20 s)", 0.05)
    J.tool("T")
    coarse = engine.Job(dict(job, grid_dx=0.04))       # the search ranks settings on a 0.04 mm grid (4× fewer cells);
    coarse.quiet = True                                 # the chosen one is rebuilt and verified at full resolution
    P = J.j["strategies"]["P"]
    t0 = time.time()
    d, fz = J.tools["T"]["d"], info["catalogue_fz"]
    own = dict(levels=P["levels"], ae=P["ae"], fz=P["fz"])

    def sub(msg, frac=None):
        if time.time() - t0 > budget_s:      # keep the request bounded on a small server
            raise TimeoutError
        say(msg, 0.1 + 0.4 * (frac or 0))
    grid = [own] + _grid(P, d, fz)               # stage 1 at the catalogue fz; stage 2 at 0.8 fz only if nothing passes
    done = engine.sweep(coarse, "P", "T", grid=grid, progress=sub, fz_max=fz)
    if done and not any(r[0] for r in done) and time.time() - t0 < budget_s:
        g2 = _grid(P, d, fz, 0.8)
        grid += g2
        done = sorted(done + engine.sweep(coarse, "P", "T", grid=g2, progress=sub, fz_max=fz), key=lambda r: (not r[0], r[1]))
    if len(done) < len(grid):
        info["assumed"].append(f"The cutting-data search stopped at its time limit after {len(done)} of {len(grid)} "
                               "settings; the best one found is shown.")
    best = next((r for r in done if r[0]), None)
    if best and best[5] != own:                  # only when it beats the planner's own data
        g = best[5]
        lv = g["levels"]
        J.j["strategies"]["O"] = dict(P, **g, label=f"Optimised, {lv} level{'s' if lv > 1 else ''}", prog=3000,
                                       caption=f"Optimised dynamic: {lv} level(s), ae {g['ae']:g}, fz {g['fz']:g}, "
                                               f"corners at {g['corner_feed']['factor']:.0%} feed")
        J.j["recommended"] = ["O", "T"]
    out = engine.build(J, progress=lambda m, f=None: say(m, 0.5 + 0.5 * (f or 0)))
    ok = {r["case"]: r for r in out["report"]}
    lim = J.lim
    within = lambda k: ok[k]["verified"] and ok[k]["res"]["vm"] <= lim["stress"] and ok[k]["res"]["wall"] <= lim["wall_um"]
    rec = "_".join(J.j["recommended"])
    out["recommended"] = rec
    out["within_limits"] = within(rec)
    out["info"] = {k: v for k, v in info.items() if k not in ("frame", "dims")}
    out["info"]["centre_local"] = [round(float(x), 3) for x in info["centre_local"]]
    out["job"] = J.j
    out["sweep"] = [dict(ok=bool(r[0]), t=round(r[1], 2), vm=round(r[2]), wall=round(r[3], 1), edge=round(r[4], 3),
                         settings=r[5]) for r in done[:12]]
    out["warnings"] = list(dict.fromkeys(out["warnings"] + J.warnings))
    return out


_ONE = __import__("threading").Semaphore(1)     # one simulation at a time: they are CPU-bound on a small server


class ToolpassRun:
    """A background tool-pass simulation of one roughing operation (memory only, like the CAM run)."""

    def __init__(self, key: str, machine: str):
        self.key, self.machine = key, machine
        self.status, self.stage, self.pct, self.error = "queued", "Waiting for another simulation to finish", 0, None
        self.out: dict | None = None
        self.started = time.time()

    def _say(self, msg, frac=None):
        self.stage = msg
        if frac is not None:
            self.pct = max(self.pct, min(99, int(100 * frac)))

    def run(self, an):
        with _ONE:
            self.status = "running"
            try:
                self.out = simulate_feature(an, self.key, self.machine, progress=self._say)
                self.status, self.pct, self.stage = "done", 100, "Done"
            except engine.ToolpassError as e:
                self.status, self.error = "error", str(e)
            except Exception as e:  # noqa: BLE001 - report, never crash the server
                self.status, self.error = "error", f"The simulation failed: {type(e).__name__}: {e}"

    def summary(self) -> dict:
        d = {"key": self.key, "machine": self.machine, "status": self.status, "stage": self.stage, "pct": self.pct,
             "error": self.error, "seconds": round(time.time() - self.started)}
        if self.out:
            o = self.out
            rec = o["recommended"]
            d.update(op=o["info"].get("op"), recommended=rec, within_limits=o["within_limits"], fails=o["fails"],
                     files=o["files"], warnings=o["warnings"], assumed=o["info"].get("assumed", []),
                     cases={r["case"]: {"label": o["data"]["meta"]["strat"][r["case"].split("_")[0]], "res": r["res"],
                                        "verified": r["verified"], "risk": r["risk"],
                                        "checks": r["checks"]} for r in o["report"]},
                     params=o["data"]["meta"]["params"], limits=o["job"]["limits"], sweep=o["sweep"],
                     hole_d=o["job"]["hole_d"], depth=o["job"]["depth"], through=bool(o["job"]["through"]),
                     centre_local=o["info"]["centre_local"], setup=o["info"].get("setup"),
                     instances=o["info"].get("instances", 1), title=o["job"]["title"])
        return d

    def zip_bytes(self) -> bytes:
        import io
        import json
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for k, name in self.out["files"].items():
                z.writestr(name, self.out["nc"][k].replace("\n", "\r\n"))
            z.writestr("report.json", json.dumps(self.out["report"], indent=1))
        return buf.getvalue()
