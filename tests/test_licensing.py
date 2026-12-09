"""Licence-key access: keys, sessions, admin control, usage log, name stamps."""
import io
import time

import openpyxl
import pytest
from fastapi.testclient import TestClient

from mplanner import licensing as L
from mplanner.api import create_app

ADMIN = "admin-secret-for-tests-0123456789"


# ---------- keys and records ----------
def test_key_format_and_hash():
    k = L.new_key()
    assert k.startswith("MPL-") and len(k.split("-")) == 5
    assert L.hash_key(k) == L.hash_key(k.lower().replace("-", " - "))  # forgiving input
    assert L.hash_key(k) != L.hash_key(L.new_key())


def test_registry_create_verify_revoke_expire(tmp_path):
    reg = L.Registry(L.LocalStore(tmp_path / "lic.json"))
    rec, key = reg.create("Asha Rao", "asha@example.com", days=30, note="Chennai AE")
    assert reg.verify(key)["id"] == rec["id"]
    assert "key_hash" in rec and key not in str(reg.store.load())        # key itself never stored
    assert reg.verify("MPL-AAAA-BBBB-CCCC-DDDD") is None
    reg.revoke(rec["id"])
    assert reg.verify(key) is None
    rec2, key2 = reg.create("Old", "", days=1)
    reg.records[rec2["id"]]["expires"] = "2000-01-01"
    assert reg.verify(key2) is None
    reg.extend(rec2["id"], 30)
    assert reg.verify(key2) is not None


def test_registry_persists(tmp_path):
    p = tmp_path / "lic.json"
    reg = L.Registry(L.LocalStore(p))
    _, key = reg.create("A", "", days=None)
    assert L.Registry(L.LocalStore(p)).verify(key) is not None


# ---------- sessions ----------
def test_session_sign_and_tamper():
    s = L.Sessions("secret")
    tok = s.issue({"lid": "L0001"}, ttl=60)
    assert s.read(tok)["lid"] == "L0001"
    assert s.read(tok[:-2] + "xx") is None
    assert L.Sessions("other").read(tok) is None
    assert s.read(s.issue({"lid": "L1"}, ttl=-1)) is None


# ---------- API ----------
@pytest.fixture
def lic_app(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_KEY", ADMIN)
    monkeypatch.setenv("MPLANNER_DATA", str(tmp_path))
    monkeypatch.delenv("LICENCE_STORE_REPO", raising=False)
    return create_app()


def admin_client(app):
    c = TestClient(app)
    assert c.post("/api/admin/login", json={"key": ADMIN}).status_code == 200
    return c


def new_licence(app, name="Asha Rao", days=30):
    r = admin_client(app).post("/api/admin/licences", json={"name": name, "email": "a@x.com", "days": days})
    assert r.status_code == 200
    return r.json()


def user_client(app, key):
    c = TestClient(app)
    r = c.post("/api/login", json={"key": key, "accept_terms": True})
    assert r.status_code == 200, r.text
    return c


def test_open_when_licensing_off(tmp_path, monkeypatch):
    monkeypatch.delenv("ADMIN_KEY", raising=False)
    c = TestClient(create_app())
    assert c.get("/api/materials").status_code == 200
    assert c.get("/api/me").json() == {"licensing": False}


def test_locked_without_licence(lic_app):
    c = TestClient(lic_app)
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/login"
    assert c.get("/api/materials").status_code == 401
    assert c.get("/login").status_code == 200
    assert c.get("/healthz").status_code == 200


def test_login_flow_and_terms(lic_app):
    lic = new_licence(lic_app)
    c = TestClient(lic_app)
    assert c.post("/api/login", json={"key": lic["key"], "accept_terms": False}).status_code == 400
    assert c.post("/api/login", json={"key": "MPL-AAAA-BBBB-CCCC-DDDD", "accept_terms": True}).status_code == 401
    c = user_client(lic_app, lic["key"])
    assert c.get("/api/materials").status_code == 200
    me = c.get("/api/me").json()
    assert me["name"] == "Asha Rao" and me["licensing"] is True
    c.post("/api/logout")
    assert c.get("/api/materials").status_code == 401


def test_revoke_takes_effect_immediately(lic_app):
    lic = new_licence(lic_app)
    c = user_client(lic_app, lic["key"])
    admin_client(lic_app).post(f"/api/admin/licences/{lic['id']}/revoke")
    assert c.get("/api/materials").status_code == 401


def test_admin_list_hides_keys_and_needs_admin(lic_app):
    lic = new_licence(lic_app)
    assert TestClient(lic_app).get("/api/admin/licences").status_code == 401
    assert TestClient(lic_app).post("/api/admin/login", json={"key": "wrong"}).status_code == 401
    rows = admin_client(lic_app).get("/api/admin/licences").json()
    assert rows[0]["name"] == "Asha Rao" and "key" not in rows[0] and "key_hash" not in rows[0]
    assert rows[0]["hint"] == lic["key"][-4:]
    # a user session is not an admin session
    assert user_client(lic_app, lic["key"]).get("/api/admin/licences").status_code == 401


def test_login_rate_limit(lic_app):
    lic = new_licence(lic_app)
    c = TestClient(lic_app)
    for _ in range(L.MAX_FAILS):
        c.post("/api/login", json={"key": "MPL-AAAA-BBBB-CCCC-DDDD", "accept_terms": True})
    r = c.post("/api/login", json={"key": lic["key"], "accept_terms": True})
    assert r.status_code == 429


def _upload_wait(c, path):
    with open(path, "rb") as fh:
        jid = c.post("/api/analyze", files={"model": (path.name, fh)}, data={"subgroup": "P.1.2"}).json()["job_id"]
    for _ in range(200):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("done", "error"):
            return j
        time.sleep(0.05)


def test_usage_log_and_licensed_to_stamp(lic_app, part_thru_hole):
    lic = new_licence(lic_app)
    c = user_client(lic_app, lic["key"])
    j = _upload_wait(c, part_thru_hole)
    assert j["status"] == "done"
    wb = openpyxl.load_workbook(io.BytesIO(c.get(f"/api/jobs/{j['id']}/excel").content))
    assert any("Licensed to: Asha Rao" in str(cell.value) for row in wb["Overview"].iter_rows() for cell in row)
    assert "Licensed to: Asha Rao" in c.get(f"/api/jobs/{j['id']}/offline").text
    usage = admin_client(lic_app).get("/api/admin/usage").json()
    assert usage[-1]["name"] == "Asha Rao" and usage[-1]["file"] == part_thru_hole.name
    rows = admin_client(lic_app).get("/api/admin/licences").json()
    assert rows[0]["uses"] >= 1 and rows[0]["last_used"]


def test_mcp_accepts_licence_key(lic_app, monkeypatch):
    monkeypatch.delenv("MCP_TOKEN", raising=False)
    lic = new_licence(lic_app)
    c = TestClient(lic_app)
    hdr = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    with c:
        assert c.post("/mcp/", json=body, headers=hdr).status_code == 401
        r = c.post("/mcp/", json=body, headers={**hdr, "Authorization": f"Bearer {lic['key']}"})
        assert r.status_code == 200


def test_hosted_without_admin_key_fails_closed(tmp_path, monkeypatch):
    monkeypatch.delenv("ADMIN_KEY", raising=False)
    monkeypatch.setenv("SPACE_ID", "someone/machining-planner")
    c = TestClient(create_app())
    assert c.get("/healthz").status_code == 200
    r = c.get("/")
    assert r.status_code == 503 and "ADMIN_KEY" in r.text
    assert c.get("/api/materials").status_code == 503
