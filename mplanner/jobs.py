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

    def public(self, with_result=True):
        d = {"id": self.id, "file": self.filename, "status": self.status, "stage": self.stage, "pct": self.pct,
             "error": self.error}
        if with_result and self.analysis is not None:
            r = dict(self.analysis.result)
            r["corrections"] = self.corrections
            d["result"] = r
        return d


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
        for jid in [j.id for j in self.jobs.values() if now - j.created > TTL_SECONDS]:
            j = self.jobs.pop(jid)
            self.by_key.pop(j.key, None)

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
                job.analysis = analyze(model, filename, drawing, subgroup, hardness, machine, progress)
                job.status, job.stage, job.pct = "done", "Done", 100
            except ValueError as e:
                job.status, job.error = "error", str(e)
            except Exception as e:  # unexpected: report without leaking file content
                job.status, job.error = "error", f"Analysis failed: {type(e).__name__}"

        self.pool.submit(run)
        return job, False

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)
