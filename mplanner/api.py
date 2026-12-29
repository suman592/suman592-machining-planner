"""FastAPI app: upload, job progress, results, downloads, material choice, corrections, MCP."""
from __future__ import annotations

import asyncio
import re
import hmac
import json
import os
import pathlib
from urllib.parse import quote
import time

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import ctdata
from . import licensing as lic
from . import jobsetup
from .camrun import CamRun
from .excel import build_workbook
from .jobs import JobStore
from .materials import from_subgroup, library
from .offline import build_offline
from .pipeline import ALLOWED, MAX_BYTES, retool

WEB = pathlib.Path(__file__).resolve().parent.parent / "web"
DATA_DIR = pathlib.Path(os.environ.get("MPLANNER_DATA", "/tmp/mplanner"))


class AssemblyOrder(BaseModel):
    order: list[str] = Field(..., max_length=500)


class MaterialChoice(BaseModel):
    subgroup: str
    hardness_lo: int | None = None
    hardness_hi: int | None = None
    machine: str = "standard"


class KeyIn(BaseModel):
    key: str
    accept_terms: bool = False


class NewLicence(BaseModel):
    name: str
    email: str = ""
    days: int | None = 365
    note: str = ""


class Days(BaseModel):
    days: int = 365


class ToolpassIn(BaseModel):
    op: str
    machine: str = "vmc_bt40_3ax"


class AcceptIn(BaseModel):
    code: str
    reason: str
    machine: str | None = None


class CamRequest(BaseModel):
    machine: str = "vmc_bt40_3ax"
    dynamic: bool = True
    ai: bool = False
    note: str = ""


class OpEdit(BaseModel):
    vc: float | None = None
    fz: float | None = None
    f_rev: float | None = None
    ap: float | None = None
    ae: float | None = None
    stock_xy: float | None = None
    stock_z: float | None = None
    ramp_deg: float | None = None
    peck: float | None = None
    coolant: str | None = None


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
    licensing = lic.enabled()
    reg = lic.Registry(lic.default_store()) if licensing else None
    sessions = lic.Sessions(os.environ["ADMIN_KEY"]) if licensing else None
    limiter = lic.FailLimiter()

    @asynccontextmanager
    async def lifespan(_app):
        stop = asyncio.Event()

        async def flusher():  # batch usage-log writes (at most one store commit a minute)
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), 60)
                except asyncio.TimeoutError:
                    pass
                if reg:
                    await asyncio.to_thread(reg.flush)

        task = asyncio.create_task(flusher())
        async with mcp.session_manager.run():
            yield
        stop.set()
        await task

    app = FastAPI(title="Machining Planner", version="0.1.0", lifespan=lifespan)
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.mount("/mcp", TokenGate(mcp_asgi, check=(lambda k: reg.verify(k) is not None) if licensing else None))
    app.state.store = store
    app.state.registry = reg
    data = ctdata.DataHub()
    app.state.data = data

    OPEN = {"/login", "/admin", "/healthz", "/api/login", "/api/logout", "/api/me", "/api/admin/login", "/favicon.ico"}

    def who(request: Request):
        c = sessions.read(request.cookies.get("mp_s"))
        if not c:
            return None
        if c.get("adm"):
            return {"id": "OWNER", "name": "Owner (admin)", "admin": True, "expires": None}
        rec = reg.get_valid(c.get("lid", ""))
        return rec and {"id": rec["id"], "name": rec["name"], "admin": False, "expires": rec.get("expires")}

    @app.middleware("http")
    async def gate(request: Request, call_next):
        request.state.user = None
        if not licensing:
            if os.environ.get("SPACE_ID") and request.url.path != "/healthz":  # hosted: never run unlocked
                return HTMLResponse("<h1>Machining Planner is locked</h1><p>Set the <b>ADMIN_KEY</b> secret in the "
                                    "Space settings to turn on licence keys, then restart the Space.</p>", 503)
            return await call_next(request)
        path = request.url.path
        if path.startswith("/mcp"):
            return await call_next(request)
        user = who(request)
        request.state.user = user
        if path.startswith("/api/admin/") and path != "/api/admin/login":
            if not (user and user["admin"]):
                return JSONResponse({"detail": "Owner sign-in required."}, 401)
        elif path not in OPEN and not user:
            if path == "/" or path.endswith(".html"):
                return RedirectResponse("/login", 307)
            return JSONResponse({"detail": "Licence sign-in required."}, 401)
        return await call_next(request)

    def _cookie(resp, request, token, ttl):
        https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        resp.set_cookie("mp_s", token, max_age=ttl, httponly=True, samesite="lax", secure=https, path="/")
        return resp

    def _ip(request):
        return (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "?")).split(",")[0]

    def stamp(request):
        u = getattr(request.state, "user", None)
        return u["name"] if u else None

    @app.get("/login", response_class=HTMLResponse)
    def login_page():
        return FileResponse(WEB / "login.html")

    @app.get("/admin", response_class=HTMLResponse)
    def admin_page():
        return FileResponse(WEB / "admin.html")

    @app.get("/api/me")
    def me(request: Request):
        if not licensing:
            return {"licensing": False}
        u = request.state.user
        if not u:
            return JSONResponse({"licensing": True, "detail": "not signed in", "terms": lic.TERMS}, 401)
        return {"licensing": True, **u}

    @app.post("/api/login")
    def login(body: KeyIn, request: Request):
        if not licensing:
            raise HTTPException(400, "Licensing is not enabled on this server.")
        ip = _ip(request)
        if limiter.blocked(ip):
            raise HTTPException(429, "Too many wrong keys. Try again in 15 minutes.")
        if not body.accept_terms:
            raise HTTPException(400, "Please accept the licence terms.")
        rec = reg.verify(body.key)
        if not rec:
            limiter.fail(ip)
            raise HTTPException(401, "This licence key is not valid, has expired or was revoked.")
        reg.touch(rec["id"], terms=True)
        reg.log(rec["id"], "login")
        return _cookie(JSONResponse({"name": rec["name"]}), request, sessions.issue({"lid": rec["id"]}, lic.USER_TTL),
                       lic.USER_TTL)

    @app.post("/api/logout")
    def logout():
        r = JSONResponse({"ok": True})
        r.delete_cookie("mp_s", path="/")
        return r

    @app.post("/api/admin/login")
    def admin_login(body: KeyIn, request: Request):
        if not licensing:
            raise HTTPException(400, "Licensing is not enabled on this server.")
        ip = _ip(request)
        if limiter.blocked(ip):
            raise HTTPException(429, "Too many wrong keys. Try again in 15 minutes.")
        if not hmac.compare_digest(body.key.strip(), os.environ["ADMIN_KEY"]):
            limiter.fail(ip)
            raise HTTPException(401, "Wrong admin key.")
        return _cookie(JSONResponse({"ok": True}), request, sessions.issue({"adm": 1}, lic.ADMIN_TTL), lic.ADMIN_TTL)

    def _need_reg():
        if not reg:
            raise HTTPException(404, "Licence keys are off on this copy (no ADMIN_KEY).")

    @app.get("/api/admin/licences")
    def lic_list():
        _need_reg()
        return reg.public()

    @app.post("/api/admin/licences")
    def lic_new(body: NewLicence):
        _need_reg()
        if not body.name.strip():
            raise HTTPException(400, "Name is required.")
        rec, key = reg.create(body.name, body.email, body.days, body.note)
        return {**{k: v for k, v in rec.items() if k != "key_hash"}, "key": key}

    def _rec(lid):
        _need_reg()
        if lid not in reg.records:
            raise HTTPException(404, "Unknown licence.")
        return lid

    @app.post("/api/admin/licences/{lid}/revoke")
    def lic_revoke(lid: str):
        reg.revoke(_rec(lid))
        return {"ok": True}

    @app.post("/api/admin/licences/{lid}/restore")
    def lic_restore(lid: str):
        reg.restore(_rec(lid))
        return {"ok": True}

    @app.post("/api/admin/licences/{lid}/extend")
    def lic_extend(lid: str, body: Days):
        reg.extend(_rec(lid), body.days)
        return {"ok": True}

    @app.get("/api/admin/usage")
    def lic_usage():
        _need_reg()
        return reg.usage[-500:]

    # ---------- CERATIZIT data (owner) ----------
    @app.get("/api/admin/data")
    def data_status():
        return data.status()

    @app.post("/api/admin/data/toolfinder")
    async def data_toolfinder():
        try:
            tf = await asyncio.to_thread(ctdata.fetch_toolfinder)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"Could not read the Toolfinder site: {e}")
        await asyncio.to_thread(data.import_toolfinder, tf)
        store.by_key.clear()   # new data: re-analyse uploads instead of serving cached plans
        return data.status()

    @app.post("/api/admin/data/guide")
    async def data_guide(file: UploadFile = File(...)):
        raw = await file.read()
        if len(raw) > 30 * 1024 * 1024:
            raise HTTPException(400, "The file is larger than 30 MB.")
        try:
            gd = await asyncio.to_thread(ctdata.parse_guide, raw.decode("utf-8", "replace"))
        except ValueError as e:
            raise HTTPException(400, str(e))
        await asyncio.to_thread(data.import_guide, gd)
        store.by_key.clear()
        return data.status()
    @app.get("/api/admin/machines/template")
    def machines_template():
        from . import shopmachines
        return Response(shopmachines.template(), media_type="application/vnd.openxmlformats-officedocument."
                        "spreadsheetml.sheet", headers={"Content-Disposition":
                                                        'attachment; filename="machine_profiles_template.xlsx"'})

    @app.post("/api/admin/data/machines")
    async def data_machines(file: UploadFile = File(...)):
        """The customers' machines (nameplate power / torque / travel) from the filled template."""
        from . import shopmachines
        raw = await file.read()
        if len(raw) > 5 * 1024 * 1024:
            raise HTTPException(400, "The file is larger than 5 MB.")
        try:
            rows = await asyncio.to_thread(shopmachines.parse, raw)
        except ValueError as e:
            raise HTTPException(400, str(e))
        await asyncio.to_thread(data.import_machines, rows)
        return data.status()

    @app.delete("/api/admin/data/machines")
    async def data_machines_clear():
        await asyncio.to_thread(data.import_machines, [])
        return data.status()

    @app.post("/api/admin/data/master")
    async def data_master(scd: UploadFile | None = File(None), endmills: UploadFile | None = File(None),
                          silverline: UploadFile | None = File(None), advisor: UploadFile | None = File(None)):
        """CERATIZIT master files: SCD drill catalogue, end-mill portfolio, SilverLine catalogue PDF, SC Advisor."""
        raw = {}
        for k, f in (("scd", scd), ("endmills", endmills), ("silverline", silverline), ("advisor", advisor)):
            if f is not None:
                b = await f.read()
                if len(b) > 40 * 1024 * 1024:
                    raise HTTPException(400, f"{f.filename} is larger than 40 MB.")
                raw[k] = b
        if not raw:
            raise HTTPException(400, "Upload at least one master file.")
        try:
            await asyncio.to_thread(data.import_master, raw)
        except Exception as e:  # noqa: BLE001 - a wrong file must give a clear message
            raise HTTPException(400, f"Could not read the master files: {e}")
        store.by_key.clear()
        return data.status()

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

    def part_only(j):
        if j.analysis is not None and j.analysis.parts:
            raise HTTPException(400, "This is an assembly: open one of its parts to program it.")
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
    async def analyze_ep(request: Request, model: UploadFile = File(...), drawing: UploadFile | None = File(None),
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
        u = request.state.user
        if reg and u and not u["admin"]:
            reg.log(u["id"], "analyze", name)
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
    def excel(job_id: str, request: Request):
        j = done_or_409(job_id)
        name = pathlib.Path(j.filename).stem + " Machining Plan.xlsx"
        if j.analysis.parts:
            from .excel import build_assembly_workbook
            return Response(build_assembly_workbook(j.public()["result"], {cid: c.analysis.result for cid, c in
                                                                           j.children.items()}, stamp(request)),
                            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            headers=attachment(pathlib.Path(j.filename).stem + " Assembly Plan.xlsx"))
        cam = j.cam.summary() if j.cam is not None and j.cam.status == "done" else None
        return Response(build_workbook(j.analysis.result, licensed_to=stamp(request), cam=cam),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=attachment(name))

    @app.get("/api/jobs/{job_id}/offline")
    def offline(job_id: str, request: Request):
        j = done_or_409(job_id)
        name = pathlib.Path(j.filename).stem + " 3D Planner.html"
        return HTMLResponse(build_offline(j.analysis.result, j.analysis.mesh, licensed_to=stamp(request)),
                            headers=attachment(name))

    # ---------- CAM ----------
    from .camplan import machines as _machines

    @app.get("/api/machines")
    def machine_list():
        from . import aistrategy, ocl3d
        return {"machines": [m.model_dump() for m in _machines().values()], "ai_available": aistrategy.available(),
                "ocl3d": ocl3d.available()}

    def _assessment(j, machine_id):
        from . import assess
        M = _machines()
        if machine_id and machine_id not in M:
            raise HTTPException(400, "Unknown machine profile.")
        a = assess.assess(j.analysis.result, M.get(machine_id) if machine_id else None)
        j.analysis.result["assessment"] = a
        return a

    @app.get("/api/jobs/{job_id}/assessment")
    def assessment_get(job_id: str, machine: str | None = None):
        return _assessment(part_only(done_or_409(job_id)), machine)

    @app.post("/api/jobs/{job_id}/assessment/accept")
    def assessment_accept(job_id: str, body: AcceptIn, request: Request):
        from . import assess
        j = part_only(done_or_409(job_id))
        u = request.state.user
        try:
            assess.accept(j.analysis.result, body.code, body.reason, (u or {}).get("name", ""))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return _assessment(j, body.machine)

    # ---- job setup: raw stock, WCS and MCS per setup
    def _resolve_setup(j, machine, cfg):
        M = _machines()
        if machine not in M:
            raise HTTPException(400, "Unknown machine profile.")
        return jobsetup.resolve(cfg, j.analysis, M[machine], None, j.stock_shape)

    def _setup_job(job_id):
        j = part_only(done_or_409(job_id))
        if j.analysis.shape is None:
            raise HTTPException(409, "This analysis came from the cache without its model: upload the file again.")
        return j

    def _setup_view(j, machine, cfg):
        try:
            v = jobsetup.preview(_resolve_setup(j, machine, cfg), j.analysis)
        except jobsetup.SetupError as e:
            raise HTTPException(400, str(e))
        return {**v, "solid": j.stock_name, "saved": j.setup is not None}

    @app.get("/api/jobs/{job_id}/setup")
    def setup_get(job_id: str, machine: str = "vmc_bt40_3ax"):
        j = _setup_job(job_id)
        return _setup_view(j, machine, j.setup)

    @app.put("/api/jobs/{job_id}/setup")
    def setup_put(job_id: str, body: jobsetup.JobSetup, machine: str = "vmc_bt40_3ax"):
        j = _setup_job(job_id)
        v = _setup_view(j, machine, body)                    # refused setups are not saved
        j.setup = body
        return {**v, "saved": True}

    @app.delete("/api/jobs/{job_id}/setup")
    def setup_reset(job_id: str, machine: str = "vmc_bt40_3ax"):
        j = _setup_job(job_id)
        j.setup = None
        return _setup_view(j, machine, None)

    @app.post("/api/jobs/{job_id}/stock")
    async def stock_upload(job_id: str, model: UploadFile = File(...)):
        """Casting / forging model. Kept in memory with the job, never stored."""
        j = _setup_job(job_id)
        name = pathlib.Path(model.filename or "stock.step").name
        if pathlib.Path(name).suffix.lower() not in ALLOWED:
            raise HTTPException(400, "Unsupported file type. Upload STEP, STP, IGES or IGS.")
        data = await model.read()
        if len(data) > MAX_BYTES:
            raise HTTPException(400, "The model is larger than 20 MB.")
        try:
            shape = await asyncio.to_thread(jobsetup.load_solid, data, name)
        except ValueError as e:
            raise HTTPException(400, str(e))
        j.stock_shape, j.stock_name = shape, name[:80]
        return {"solid": j.stock_name}

    @app.post("/api/jobs/{job_id}/cam")
    async def cam_start(job_id: str, body: CamRequest, request: Request):
        j = part_only(done_or_409(job_id))
        if j.analysis.shape is None:
            raise HTTPException(409, "This analysis came from the cache without its model: upload the file again.")
        if body.machine not in _machines():
            raise HTTPException(400, "Unknown machine profile.")
        a = _assessment(j, body.machine)
        if a["status"] == "Blocked":
            raise HTTPException(409, "Blocked: " + "; ".join(i["title"] for i in a["issues"]
                                                             if i["severity"] == "critical") + ". Fix this first.")
        if j.cam is not None and j.cam.status == "running":
            return j.cam.summary()
        try:                                                 # a setup that cannot work is refused here, with the reason
            await asyncio.to_thread(_resolve_setup, j, body.machine, j.setup)
        except jobsetup.SetupError as e:
            raise HTTPException(400, f"Job setup: {e}")
        j.cam = CamRun(body.machine, body.dynamic, body.ai, body.note[:1000], setup=j.setup, solid=j.stock_shape)
        u = request.state.user
        if reg and u and not u["admin"]:
            reg.log(u["id"], "cam", j.filename, f"{body.machine}{' +AI' if body.ai else ''}")
        asyncio.get_running_loop().run_in_executor(None, j.cam.run, j.analysis)
        return j.cam.summary()

    @app.get("/api/jobs/{job_id}/cam")
    def cam_get(job_id: str):
        j = done_or_409(job_id)
        if j.cam is None:
            raise HTTPException(404, "No CAM program generated yet.")
        return j.cam.summary()

    # ---- tool-pass simulation (toolpass-simulation skill: verified Fanuc program, loads, FE stress, 3D page)
    def _tp(job_id, op):
        j = part_only(done_or_409(job_id))
        r = j.toolpass.get(op)
        if r is None:
            raise HTTPException(404, "No tool-pass simulation for this operation yet.")
        return j, r

    def _tp_done(job_id, op):
        j, r = _tp(job_id, op)
        if r.status != "done":
            raise HTTPException(409, r.error or "The simulation has not finished.")
        return r

    @app.get("/api/jobs/{job_id}/toolpass")
    async def toolpass_list(job_id: str, machine: str = "vmc_bt40_3ax"):
        """The plan's roughing operations, each with whether the simulation covers it (and why not)."""
        from .camplan import build_plan
        from .toolpass.bridge import simulatable
        j = part_only(done_or_409(job_id))
        if j.analysis.shape is None:
            raise HTTPException(409, "This analysis came from the cache without its model: upload the file again.")
        if machine not in _machines():
            raise HTTPException(400, "Unknown machine profile.")
        ops = await asyncio.to_thread(lambda: simulatable(j.analysis, build_plan(j.analysis.result, machine)))
        return {"ops": [{**o, "run": j.toolpass[o["op"]].summary() if o["op"] in j.toolpass else None} for o in ops]}

    @app.post("/api/jobs/{job_id}/toolpass")
    async def toolpass_start(job_id: str, body: ToolpassIn, request: Request):
        from .toolpass.run import ToolpassRun
        j = part_only(done_or_409(job_id))
        if j.analysis.shape is None:
            raise HTTPException(409, "This analysis came from the cache without its model: upload the file again.")
        if body.machine not in _machines():
            raise HTTPException(400, "Unknown machine profile.")
        from .camplan import build_plan
        from .toolpass.bridge import _rough_op
        op, _ = await asyncio.to_thread(lambda: _rough_op(build_plan(j.analysis.result, body.machine), body.op))
        key = op.id if op is not None else body.op      # a feature id runs (and is kept) as its roughing operation
        r = j.toolpass.get(key)
        if r is not None and r.status in ("queued", "running"):
            return r.summary()
        r = j.toolpass[key] = ToolpassRun(key, body.machine)
        u = request.state.user
        if reg and u and not u["admin"]:
            reg.log(u["id"], "toolpass", j.filename, body.op)
        asyncio.get_running_loop().run_in_executor(None, r.run, j.analysis)
        return r.summary()

    @app.get("/api/jobs/{job_id}/toolpass/{op}")
    def toolpass_get(job_id: str, op: str):
        return _tp(job_id, op)[1].summary()

    @app.get("/api/jobs/{job_id}/toolpass/{op}/data")
    def toolpass_data(job_id: str, op: str):
        return _tp_done(job_id, op).out["data"]

    @app.get("/api/jobs/{job_id}/toolpass/{op}/page", response_class=HTMLResponse)
    def toolpass_page(job_id: str, op: str):
        from .toolpass import engine
        r = _tp_done(job_id, op)
        return HTMLResponse(engine.render(r.out["data"], three_src="/static/vendor/three.min.js", data_url="data"))

    @app.get("/api/jobs/{job_id}/toolpass/{op}/offline")
    def toolpass_offline(job_id: str, op: str):
        """One self-contained HTML file (data and three.js inlined) that opens without the app."""
        from .toolpass import engine
        r = _tp_done(job_id, op)
        page = engine.render(r.out["data"], three_src=str(WEB / "vendor" / "three.min.js"))
        name = re.sub(r"[^\w.-]+", "_", f"{op}_toolpass_simulation").strip("_")
        return Response(page, media_type="text/html",
                        headers={"Content-Disposition": f'attachment; filename="{name}.html"'})

    @app.get("/api/jobs/{job_id}/toolpass/{op}/nc.zip")
    def toolpass_zip(job_id: str, op: str):
        r = _tp_done(job_id, op)
        name = re.sub(r"[^\w.-]+", "_", f"{op}_toolpass_programs").strip("_")
        return Response(r.zip_bytes(), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}.zip"'})

    @app.get("/api/jobs/{job_id}/cam/paths")
    def cam_paths(job_id: str):
        j = done_or_409(job_id)
        if j.cam is None or j.cam.status != "done":
            raise HTTPException(409, "The CAM run has not finished.")
        return j.cam.view(j.analysis)

    @app.get("/api/jobs/{job_id}/cam/stock/{setup_id}")
    def cam_stock(job_id: str, setup_id: str):
        j = done_or_409(job_id)
        if j.cam is None or j.cam.status != "done" or setup_id not in j.cam.stock:
            raise HTTPException(404, "No simulated stock for this setup.")
        return {**j.cam.stock[setup_id], "report": j.cam.sim.get(setup_id)}

    @app.post("/api/jobs/{job_id}/cam/ops/{op_id}")
    def cam_edit(job_id: str, op_id: str, body: OpEdit):
        j = done_or_409(job_id)
        if j.cam is None or j.cam.status != "done":
            raise HTTPException(409, "The CAM run has not finished.")
        try:
            j.cam.edit_op(j.analysis, op_id, body.model_dump(exclude_none=True))
        except KeyError:
            raise HTTPException(404, "Unknown operation.")
        except ValueError as e:
            raise HTTPException(400, str(e))
        return j.cam.summary()

    @app.get("/api/jobs/{job_id}/cam/program/{setup_id}")
    def cam_program(job_id: str, setup_id: str):
        j = done_or_409(job_id)
        if j.cam is None or setup_id not in j.cam.programs:
            raise HTTPException(404, "Unknown program.")
        return Response(j.cam.programs[setup_id], media_type="text/plain")

    @app.get("/api/jobs/{job_id}/cam/fusion.py")
    def cam_fusion(job_id: str):
        j = done_or_409(job_id)
        if j.cam is None or j.cam.status != "done":
            raise HTTPException(409, "The CAM run has not finished.")
        from .fusion_export import script
        stem = pathlib.Path(j.filename).stem
        return Response(script(j.cam.plan, j.cam.paths, j.analysis.result, j.cam.job), media_type="text/x-python",
                        headers=attachment(stem + "_fusion_setup.py"))

    @app.get("/api/jobs/{job_id}/cam/gcode.zip")
    def cam_zip(job_id: str):
        j = done_or_409(job_id)
        if j.cam is None or j.cam.status != "done":
            raise HTTPException(409, "The CAM run has not finished.")
        stem = pathlib.Path(j.filename).stem
        return Response(j.cam.gcode_zip(stem), media_type="application/zip", headers=attachment(stem + " NC programs.zip"))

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

    # ---------- assemblies ----------
    @app.get("/api/jobs/{job_id}/assembly")
    def assembly_get(job_id: str):
        j = done_or_409(job_id)
        if not j.analysis.parts:
            raise HTTPException(400, "This model is a single part, not an assembly.")
        return j.assembly_view()

    @app.post("/api/jobs/{job_id}/components/{cid}/plan")
    def component_plan(job_id: str, cid: str):
        j = done_or_409(job_id)
        if not j.analysis.parts:
            raise HTTPException(400, "This model is a single part, not an assembly.")
        cid = cid.upper()
        if cid not in j.children:
            from .pipeline import analyze_component
            try:
                a = analyze_component(j.analysis, cid)
            except ValueError as e:
                raise HTTPException(404, str(e))
            child = j.adopt(cid, a)
            store.jobs[child.id] = child
        return {"job_id": j.children[cid].id, "assembly": j.assembly_view()}

    @app.put("/api/jobs/{job_id}/assembly/order")
    def assembly_order(job_id: str, body: AssemblyOrder):
        j = done_or_409(job_id)
        if not j.analysis.parts:
            raise HTTPException(400, "This model is a single part, not an assembly.")
        from .assembly import combine
        try:
            combine(j.analysis.result["assembly"], {}, body.order)
        except ValueError as e:
            raise HTTPException(400, str(e))
        j.order = list(body.order)
        return j.assembly_view()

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
