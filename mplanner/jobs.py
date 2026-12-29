"""In-memory job store with a content-hash cache. Only derived results are kept (never the uploaded file)."""
from __future__ import annotations

import hashlib
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .pipeline import Analysis, analyze

TTL_SECONDS = 24 * 3600


@dataclass
class Job:
    id: str
    key: str
    filename: str
    status: str = "queued"  # queued | running | done | error
    stage: str = "Queued"
    pct: int = 0
    error: str | None = None
    analysis: Analysis | None = None
    created: float = field(default_factory=time.time)
    corrections: list = field(default_factory=list)
    cam: object = None  # camrun.CamRun (memory only)
    setup: object = None                           # jobsetup.JobSetup: stock and datums
    stock_shape: object = None                     # uploaded casting / forging (memory only)
    stock_name: str | None = None
    toolpass: dict = field(default_factory=dict)   # op id -> toolpass.run.ToolpassRun (memory only)
    parent: str | None = None                      # assembly part: the assembly's job id
    children: dict = field(default_factory=dict)   # assembly: cid -> Job of that part
    order: list | None = None                      # assembly: machining sequence of components

    def public(self, with_result=True):
        d = {"id": self.id, "file": self.filename, "status": self.status, "stage": self.stage, "pct": self.pct,
             "error": self.error}
        if with_result and self.analysis is not None:
            r = dict(self.analysis.result)
            r["corrections"] = self.corrections
            if self.parent:
                r["assembly_of"] = {"job": self.parent, **r.get("component", {})}
            if "assembly" in r:
                r["assembly"] = self.assembly_view()
            d["result"] = r
        return d

    def assembly_view(self) -> dict:
        """The assembly block with each part's job id and the combined plan from the parts' current plans."""
        from .assembly import combine
        asm = dict(self.analysis.result["assembly"])
        asm["components"] = [{**c, "job": self.children[c["cid"]].id if c["cid"] in self.children else None}
                             for c in asm["components"]]
        asm["combined"] = combine(asm, {cid: j.analysis for cid, j in self.children.items()}, self.order)
        return asm

    def adopt(self, cid: str, analysis) -> "Job":
        """Register a planned assembly part as its own job, so every per-part endpoint works on it."""
        child = Job(id=f"{self.id}-{cid.lower()}", key=f"{self.key}:{cid}", filename=analysis.result["file"],
                    status="done", stage="Done", pct=100, analysis=analysis, parent=self.id)
        self.children[cid] = child
        return child


class JobStore:
    def __init__(self, workers: int = 2):
        self.jobs: dict[str, Job] = {}
        self.by_key: dict[str, str] = {}
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=workers)

    @staticmethod
    def key(model: bytes, drawing: bytes | None, subgroup, hardness, machine) -> str:
        h = hashlib.sha256(model)
        h.update(drawing or b"")
        h.update(f"{subgroup}|{hardness}|{machine}".encode())
        return h.hexdigest()

    def _evict(self):
        now = time.time()
        for jid in [j.id for j in self.jobs.values() if now - j.created > TTL_SECONDS and not j.parent]:
            j = self.jobs.pop(jid)
            self.by_key.pop(j.key, None)
            for c in j.children.values():
                self.jobs.pop(c.id, None)

    def submit(self, model: bytes, filename: str, drawing: bytes | None = None, subgroup=None, hardness=None,
               machine="standard") -> tuple[Job, bool]:
        k = self.key(model, drawing, subgroup, hardness, machine)
        with self.lock:
            self._evict()
            if k in self.by_key and self.jobs[self.by_key[k]].status in ("queued", "running", "done"):
                return self.jobs[self.by_key[k]], True
            job = Job(id=uuid.uuid4().hex[:12], key=k, filename=filename)
            self.jobs[job.id], self.by_key[k] = job, job.id

        def progress(stage, pct):
            job.stage, job.pct = stage, pct

        def run():
            job.status = "running"
            try:
                a = analyze(model, filename, drawing, subgroup, hardness, machine, progress)
                for cid, ca in a.components.items():
                    child = job.adopt(cid, ca)
                    self.jobs[child.id] = child
                job.analysis = a
                job.status, job.stage, job.pct = "done", "Done", 100
            except ValueError as e:
                job.status, job.error = "error", str(e)
            except Exception as e:  # unexpected: report without leaking file content
                job.status, job.error = "error", f"Analysis failed: {type(e).__name__}"

        self.pool.submit(run)
        return job, False

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)
