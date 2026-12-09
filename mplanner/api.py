"""FastAPI app: upload, job progress, results, downloads, material choice, corrections, MCP."""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
from urllib.parse import quote
import time

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .excel import build_workbook
from .jobs import JobStore
from .materials import from_subgroup, library
from .offline import build_offline
from .pipeline import ALLOWED, MAX_BYTES, retool

WEB = pathlib.Path(__file__).resolve().parent.parent / "web"
DATA_DIR = pathlib.Path(os.environ.get("MPLANNER_DATA", "/tmp/mplanner"))


class MaterialChoice(BaseModel):
    subgroup: str
    hardness_lo: int | None = None
    hardness_hi: int | None = None
    machine: str = "standard"


class Correction(BaseModel):
    feature_id: str
    field: str
    value: str
    note: str = ""


def _hard(lo, hi):
    try:
        if lo not in (None, "") and hi not in (None, ""):
            return (int(lo), int(hi))
        if lo not in (None, ""):
            return (int(lo), int(lo))
    except ValueError:
        raise HTTPException(400, "Hardness must be a whole number of HRC.")
    return None


def attachment(name: str) -> dict:
    """Content-Disposition that survives any file name (RFC 6266 / 5987)."""
    ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in name)
    return {"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"}


def create_app(store: JobStore | None = None) -> FastAPI:
    from contextlib import asynccontextmanager

    from .mcp_server import TokenGate, build_mcp

    store = store or JobStore()
    mcp, mcp_asgi = build_mcp(store)

    @asynccontextmanager
    async def lifespan(_app):
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="Machining Planner", version="0.1.0", lifespan=lifespan)
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.mount("/mcp", TokenGate(mcp_asgi))
    app.state.store = store
    if (WEB / "vendor").exists():
        app.mount("/static", StaticFiles(directory=WEB), name="static")

    def job_or_404(job_id):
        j = store.get(job_id)
        if not j:
            raise HTTPException(404, "Unknown or expired job.")
        return j

    def done_or_409(job_id):
        j = job_or_404(job_id)
        if j.status != "done":
            raise HTTPException(409, "The analysis has not finished.")
        return j

    app.state.last_beat = time.time()

    @app.get("/healthz")
    def health():
        return {"ok": True, "app": "machining-planner"}

    @app.post("/api/heartbeat", status_code=204)
    def heartbeat():
        app.state.last_beat = time.time()
        return Response(status_code=204)

    @app.get("/", response_class=HTMLResponse)
    def index():
        return FileResponse(WEB / "index.html")

    @app.get("/api/materials")
    def materials():
        lib = library()
        return {"subgroups": [{"id": k, **v} for k, v in lib["subgroups"].items()],
                "grades": [{"designation": g["designation"], "subgroup": g["subgroup"]} for g in lib["grades"]]}

    @app.post("/api/analyze")
    async def analyze_ep(model: UploadFile = File(...), drawing: UploadFile | None = File(None),
                         subgroup: str = Form(""), hardness_lo: str = Form(""), hardness_hi: str = Form(""),
                         machine: str = Form("standard")):
        name = model.filename or "model.step"
        if pathlib.Path(name).suffix.lower() not in ALLOWED:
            raise HTTPException(400, "Unsupported file type. Upload STEP, STP, IGES or IGS.")
        data = await model.read()
        if len(data) > MAX_BYTES:
            raise HTTPException(400, "The model is larger than 20 MB.")
        dbytes = await drawing.read() if drawing is not None else None
        if dbytes is not None and dbytes[:4] != b"%PDF":
            raise HTTPException(400, "The drawing must be a PDF.")
        job, cached = store.submit(data, name, dbytes or None, subgroup or None, _hard(hardness_lo, hardness_hi), machine)
        if not cached:
            for _ in range(600):  # validate quickly so a bad file returns 400, not a failed job
                await asyncio.sleep(0.05)
                if job.status != "queued" and job.stage not in ("Queued", "Reading drawing", "Loading model"):
                    break
                if job.status == "error":
                    break
        if job.status == "error":
            store.jobs.pop(job.id, None)
            store.by_key.pop(job.key, None)
            raise HTTPException(400, job.error)
        return {"job_id": job.id, "cached": cached}

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        return job_or_404(job_id).public()

    @app.get("/api/jobs/{job_id}/events")
    async def events(job_id: str):
        j = job_or_404(job_id)

        async def gen():
            last = None
            t0 = time.time()
            while time.time() - t0 < 300:
                state = (j.status, j.stage, j.pct)
                if state != last:
                    yield f"data: {json.dumps({'status': j.status, 'stage': j.stage, 'pct': j.pct, 'error': j.error})}\n\n"
                    last = state
                if j.status in ("done", "error"):
                    return
                await asyncio.sleep(0.2)

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get("/api/jobs/{job_id}/mesh.bin")
    def mesh(job_id: str):
        return Response(done_or_409(job_id).analysis.mesh, media_type="application/octet-stream",
                        headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/jobs/{job_id}/excel")
    def excel(job_id: str):
        j = done_or_409(job_id)
        name = pathlib.Path(j.filename).stem + " Machining Plan.xlsx"
        return Response(build_workbook(j.analysis.result),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=attachment(name))

    @app.get("/api/jobs/{job_id}/offline")
    def offline(job_id: str):
        j = done_or_409(job_id)
        name = pathlib.Path(j.filename).stem + " 3D Planner.html"
        return HTMLResponse(build_offline(j.analysis.result, j.analysis.mesh),
                            headers=attachment(name))

    @app.post("/api/jobs/{job_id}/material")
    def material(job_id: str, choice: MaterialChoice):
        j = done_or_409(job_id)
        lo, hi = choice.hardness_lo, choice.hardness_hi
        hard = (lo, hi or lo) if lo else None
        m = from_subgroup(choice.subgroup, hard, source_text="selected by user")
        if m.status != "resolved":
            raise HTTPException(400, "Unknown material subgroup.")
        retool(j.analysis, m, choice.machine)
        return j.public()

    @app.post("/api/jobs/{job_id}/corrections")
    def correct(job_id: str, c: Correction):
        j = done_or_409(job_id)
        if c.feature_id not in {f["id"] for f in j.analysis.result["features"]}:
            raise HTTPException(400, "Unknown feature id.")
        entry = {"feature_id": c.feature_id, "field": c.field, "value": c.value, "note": c.note, "at": time.time()}
        j.corrections.append(entry)
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(DATA_DIR / "corrections.jsonl", "a", encoding="utf-8") as fh:  # no file content, only the model hash + correction
            fh.write(json.dumps({"model": j.key[:16], **entry}) + "\n")
        return {"ok": True, "count": len(j.corrections)}

    return app


app = create_app()
