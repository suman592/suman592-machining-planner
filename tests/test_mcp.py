import base64
import json

from fastapi.testclient import TestClient

from mplanner.api import create_app

HDR = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def rpc(c, method, params, token="secret", i=1):
    h = dict(HDR, Authorization=f"Bearer {token}")
    return c.post("/mcp/", headers=h, content=json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}))


def test_mcp_needs_token(monkeypatch):
    monkeypatch.setenv("MCP_TOKEN", "secret")
    with TestClient(create_app()) as c:
        assert rpc(c, "tools/list", {}, token="wrong").status_code == 401


def test_mcp_disabled_without_env(monkeypatch):
    monkeypatch.delenv("MCP_TOKEN", raising=False)
    with TestClient(create_app()) as c:
        assert rpc(c, "tools/list", {}).status_code == 503


def test_mcp_analyze_then_explain(monkeypatch, part_thru_hole):
    monkeypatch.setenv("MCP_TOKEN", "secret")
    with TestClient(create_app()) as c:
        init = rpc(c, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "t", "version": "1"}})
        assert init.status_code == 200, init.text
        names = {t["name"] for t in rpc(c, "tools/list", {}, i=2).json()["result"]["tools"]}
        assert {"analyze_part", "get_features", "get_operation_plan", "get_tool_plan", "get_dynamic_milling", "generate_cam", "get_cam_program", "get_cam_simulation", "get_fusion_script", "get_assembly_plan", "explain_recommendation",
                "add_correction", "export_links"} <= names
        b64 = base64.b64encode(part_thru_hole.read_bytes()).decode()
        r = rpc(c, "tools/call", {"name": "analyze_part", "arguments": {"model_base64": b64, "filename": "t.step",
                                                                       "material_subgroup": "P.4.2"}}, i=3).json()
        out = r["result"]["structuredContent"] if "structuredContent" in r["result"] else json.loads(r["result"]["content"][0]["text"])
        assert out["material"]["subgroup"] == "P.4.2" and out["features"] >= 1
        r = rpc(c, "tools/call", {"name": "explain_recommendation", "arguments": {"job_id": out["job_id"], "item_id": "H1"}}, i=4)
        assert "steps" in r.text
        jid = out["job_id"]
        r = rpc(c, "tools/call", {"name": "generate_cam", "arguments": {"job_id": jid}}, i=5).json()
        assert "error" not in r, r
        r = rpc(c, "tools/call", {"name": "get_cam_simulation", "arguments": {"job_id": jid}}, i=6).json()
        res = r["result"]
        sim = res["structuredContent"] if "structuredContent" in res else json.loads(res["content"][0]["text"])
        sim = sim.get("result", sim)
        assert sim["setups"] and "gouges" in sim["setups"][0]["sim"] and "access" in sim
        r = rpc(c, "tools/call", {"name": "get_fusion_script", "arguments": {"job_id": jid}}, i=7)
        assert "adsk.cam" in r.text
