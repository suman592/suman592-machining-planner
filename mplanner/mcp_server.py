"""MCP endpoint (/mcp): lets Claude or any MCP client run analyses, read plans and record corrections.

Protected by a bearer token in the MCP_TOKEN environment variable. Without it the endpoint is disabled.
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import os
import time

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

from .jobs import JobStore


def build_mcp(store: JobStore):
    mcp = MCPServer("machining-planner", instructions=(
        "Analyse 3D part models (STEP/IGES) into machining features, setups and CERATIZIT tooling. "
        "Start with analyze_part, then use the job id with the other tools."))

    def _job(job_id):
        j = store.get(job_id)
        if not j:
            raise ValueError("Unknown or expired job id.")
        if j.status != "done":
            raise ValueError(f"Job is {j.status}: {j.stage}")
        return j

    @mcp.tool()
    async def analyze_part(model_base64: str, filename: str, drawing_pdf_base64: str | None = None,
                           material_subgroup: str | None = None, hardness_lo: int | None = None,
                           hardness_hi: int | None = None) -> dict:
        """Analyse a STEP/STP/IGES model (base64). Optional drawing PDF (base64) gives the material and
        toleranced sizes. Returns the job id and a summary."""
        model = base64.b64decode(model_base64)
        drawing = base64.b64decode(drawing_pdf_base64) if drawing_pdf_base64 else None
        hard = (hardness_lo, hardness_hi or hardness_lo) if hardness_lo else None
        job, cached = store.submit(model, filename, drawing, material_subgroup, hard)
        t0 = time.time()
        while job.status in ("queued", "running") and time.time() - t0 < 180:
            await asyncio.sleep(0.25)
        if job.status != "done":
            return {"job_id": job.id, "status": job.status, "error": job.error}
        r = job.analysis.result
        if "assembly" in r:
            asm = job.assembly_view()
            return {"job_id": job.id, "cached": cached, "assembly": True, "material": r["material"],
                    "size_mm": r["size"], "components": [{k: c[k] for k in ("cid", "name", "qty", "status", "job")}
                                                         for c in asm["components"]],
                    "summary": asm["combined"]["summary"], "seconds": r["seconds"],
                    "next": "Use each component's job id with the other tools, or get_assembly_plan."}
        return {"job_id": job.id, "cached": cached, "material": r["material"], "size_mm": r["size"],
                "features": len(r["features"]), "setups": [f"{s['id']} {s['name']}" for s in r["setups"]],
                "tools": len(r["plan"]["tools"]), "warnings": r["plan"]["warnings"], "seconds": r["seconds"]}

    @mcp.tool()
    def get_assembly_plan(job_id: str, order: list[str] | None = None) -> dict:
        """For an assembly job: its components (with each part's own job id), the machining sequence and the
        consolidated tool list. Optional order = component ids (C1, C2…) in machining sequence."""
        j = _job(job_id)
        if not j.analysis.parts:
            raise ValueError("This job is a single part, not an assembly.")
        if order:
            from .assembly import combine
            combine(j.analysis.result["assembly"], {}, order)
            j.order = list(order)
        a = j.assembly_view()
        return {"components": a["components"], "combined": a["combined"]}

    @mcp.tool()
    def get_features(job_id: str) -> list:
        """All recognised features with their measured dimensions."""
        return [{k: f[k] for k in ("id", "kind", "label", "dims", "qty")} for f in _job(job_id).analysis.result["features"]]

    @mcp.tool()
    def get_operation_plan(job_id: str) -> dict:
        """Setups in order and every machining step with its tool."""
        r = _job(job_id).analysis.result
        return {"setups": r["setups"], "steps": r["plan"]["steps"]}

    @mcp.tool()
    def get_tool_plan(job_id: str) -> dict:
        """The tool list (CERATIZIT family / series, reason, alternative, confidence) and the family basis."""
        p = _job(job_id).analysis.result["plan"]
        return {"family_basis": p["family_basis"], "tools": p["tools"], "warnings": p["warnings"]}

    @mcp.tool()
    def get_dynamic_milling(job_id: str) -> list:
        """Dynamic (trochoidal) milling options for slots, cavities and deep shoulders: CCR family, cutter Ø,
        cutting length, ap / ae, chip-thinning factor, entry, and the conventional step it replaces."""
        return _job(job_id).analysis.result.get("dynamic", [])

    @mcp.tool()
    def generate_cam(job_id: str, machine: str = "vmc_bt40_3ax", dynamic: bool = True, ai: bool = False,
                     setup: dict | None = None) -> dict:
        """Build the machining plan, toolpaths, NC programs and verifier reports for an analysed part (runs to completion).

        setup (optional): raw stock and coordinate systems, e.g. {"stock": {"mode": "relative_box", "offset_mode":
        "simple", "sides": 5, "top": 3, "bottom": 5, "dovetail": {"on": true, "width": 20, "height": 4, "angle": 60}},
        "wcs": {"OP10": {"origin": "stock_box", "box_point": [0, 0, 1], "code": "G54"}}}. stock.mode: relative_box,
        fixed_box, relative_cylinder, fixed_cylinder, relative_tube, fixed_tube, contour (casting / forging near net).
        Without it the setup saved in the app is used, else the part's own bounding box."""
        from .camrun import CamRun
        from .jobsetup import JobSetup
        j = _job(job_id)
        if setup is not None:
            j.setup = JobSetup(**setup)
        j.cam = CamRun(machine, dynamic, ai, setup=j.setup, solid=j.stock_shape)
        j.cam.run(j.analysis)
        s = j.cam.summary()
        return {k: s.get(k) for k in ("status", "error", "totals", "warnings", "notes", "setups", "stock", "access", "ai",
                                      "review")}

    @mcp.tool()
    def get_cam_simulation(job_id: str) -> dict:
        """Stock simulation of the last generate_cam run: per setup removed volume, rest stock, gouges (with the
        operation that caused them), rapids into material and cycle time; per operation engagement and chip load;
        holes that need an access decision."""
        j = _job(job_id)
        if j.cam is None or j.cam.status != "done":
            raise ValueError("Run generate_cam first.")
        s = j.cam.summary()
        return {"setups": [{"id": x["id"], "sim": x["sim"], "cycle": (x["report"] or {}).get("cycle")} for x in s["setups"]],
                "ops": [{"id": o["id"], "kind": o["kind"], "time_s": o["time_s"], "removed_cm3": o["removed_cm3"],
                         "load": o["load"]} for o in s["ops"]],
                "access": s["access"], "totals": s["totals"]}

    @mcp.tool()
    def get_fusion_script(job_id: str) -> str:
        """Python script that rebuilds the setups (same WCS), CERATIZIT tools and operations of the last
        generate_cam run in Autodesk Fusion CAM (run it in Fusion with the part open)."""
        from .fusion_export import script
        j = _job(job_id)
        if j.cam is None or j.cam.status != "done":
            raise ValueError("Run generate_cam first.")
        return script(j.cam.plan, j.cam.paths, j.analysis.result, j.cam.job)

    @mcp.tool()
    def get_cam_program(job_id: str, setup_id: str) -> str:
        """NC program (G-code) of one setup from the last generate_cam run."""
        j = _job(job_id)
        if j.cam is None or setup_id not in j.cam.programs:
            raise ValueError("Run generate_cam first, or check the setup id.")
        return j.cam.programs[setup_id]

    @mcp.tool()
    def explain_recommendation(job_id: str, item_id: str) -> dict:
        """Why a feature (e.g. H3) got its tools, or why a tool (e.g. T05) was chosen."""
        r = _job(job_id).analysis.result
        tools = {t["id"]: t for t in r["plan"]["tools"]}
        if item_id in tools:
            return tools[item_id]
        steps = [s for s in r["plan"]["steps"] if s["feature_id"] == item_id]
        if not steps:
            raise ValueError("No feature or tool with that id.")
        feat = next(f for f in r["features"] if f["id"] == item_id)
        return {"feature": feat, "steps": steps, "basis": r["plan"]["family_basis"]}

    @mcp.tool()
    def add_correction(job_id: str, feature_id: str, field: str, value: str, note: str = "") -> dict:
        """Record an engineer's correction (e.g. field='kind', value='notch cut slot'). Stored for review and
        for turning into a regression test."""
        j = _job(job_id)
        entry = {"feature_id": feature_id, "field": field, "value": value, "note": note, "at": time.time()}
        j.corrections.append(entry)
        return {"ok": True, "count": len(j.corrections)}

    @mcp.tool()
    def export_links(job_id: str) -> dict:
        """Relative download links for the Excel plan, the offline 3D planner and the mesh."""
        _job(job_id)
        return {"excel": f"/api/jobs/{job_id}/excel", "offline_html": f"/api/jobs/{job_id}/offline",
                "viewer": f"/?job={job_id}"}

    sec = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    asgi = mcp.streamable_http_app(streamable_http_path="/", stateless_http=True, json_response=True,
                                   transport_security=sec)
    return mcp, asgi


class TokenGate:
    """ASGI wrapper: require 'Authorization: Bearer <MCP_TOKEN or a valid licence key>'."""

    def __init__(self, app, check=None):
        self.app, self.check = app, check

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            token = os.environ.get("MCP_TOKEN")
            if not token and self.check is None:
                await JSONResponse({"detail": "MCP is disabled: set MCP_TOKEN on the server."}, 503)(scope, receive, send)
                return
            auth = dict(scope.get("headers") or []).get(b"authorization", b"").decode()
            bearer = auth[7:] if auth.startswith("Bearer ") else ""
            ok = (token and hmac.compare_digest(bearer, token)) or (self.check is not None and bearer and self.check(bearer))
            if not ok:
                await JSONResponse({"detail": "Missing or wrong MCP token."}, 401)(scope, receive, send)
                return
        await self.app(scope, receive, send)
