"""M1: CERATIZIT data import (Toolfinder, Application Guide), storage, admin Data API."""
import json

import pytest
from fastapi.testclient import TestClient

from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
from mplanner import ctdata
from mplanner.api import create_app


def test_toolfinder_parse_drops_prices():
    tf = ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML, {"app": "1.5.0", "build": "b1"})
    assert len(tf["drills"]) == 6 and len(tf["endmills"]) == 6
    assert tf["drills"][0] == {"art": "1060033000", "dc": 3.3, "shank": 6.0, "oal": 62.0, "lc": 20.0, "lu": 14.0,
                               "ld": 3, "desc": "WTX 3.3 3XD", "shape": "SH", "family": "WTX UNI", "coolant": 0}
    for r in tf["drills"] + tf["endmills"]:
        assert "p" not in r and "price" not in r
    assert tf["drill_choice"]["M – Stainless Steel"]["firstChoice"] == ["WTX VA"]
    assert tf["endmill_choice"]["P – Steel"]["firstChoice"] == ["Silverline", "CCR UNI"]
    assert tf["version"] == "1.5.0"


def test_toolfinder_parse_rejects_wrong_page():
    with pytest.raises(ValueError):
        ctdata.parse_toolfinder("<html></html>", ENDMILL_HTML)


def test_guide_parse_sanitises_field_library():
    g = ctdata.parse_guide(GUIDE_HTML)
    assert g["version"] == "CT-SCM test" and "SilverLine · End mill" in g["cat"]
    blob = json.dumps(g)
    for secret in ("ACME", "EUR", "DMG", "Kennametal", "Harvi", "KC123", "notes", "mach"):
        assert secret not in blob, secret
    comp = [r for r in g["library"] if r["vendor"] == "competitor"][0]
    assert comp["fam"] == "competitor tool" and comp["art"] is None
    own = [r for r in g["library"] if r["vendor"] == "CERATIZIT"][0]
    assert own["Vc"] == 180.0 and own["D"] == 10.0 and own["verdict"] == "Win"


def test_guide_parse_rejects_other_html():
    with pytest.raises(ValueError):
        ctdata.parse_guide("<html>nothing</html>")


def test_local_store_roundtrip(tmp_path):
    hub = ctdata.DataHub(ctdata.LocalData(tmp_path))
    assert hub.status() == {"toolfinder": None, "guide": None, "master": None,
                            "machines": {"custom": 0, "ids": [], "names": []}}
    hub.import_toolfinder(ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML))
    hub.import_guide(ctdata.parse_guide(GUIDE_HTML))
    st = ctdata.DataHub(ctdata.LocalData(tmp_path)).status()
    assert st["toolfinder"]["endmills"] == 6 and st["guide"]["field_records"] == 2


# ---------- admin Data API ----------
@pytest.fixture
def desk(tmp_path, monkeypatch):
    for k in ("ADMIN_KEY", "SPACE_ID", "DATA_STORE_REPO"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("MPLANNER_DATA", str(tmp_path))
    monkeypatch.setattr(ctdata, "fetch_toolfinder", lambda *a, **k: ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML))
    return TestClient(create_app())


def test_data_api_desktop_owner(desk):
    assert desk.get("/api/admin/data").json()["toolfinder"] is None
    r = desk.post("/api/admin/data/toolfinder")
    assert r.status_code == 200 and r.json()["toolfinder"]["drills"] == 6
    r = desk.post("/api/admin/data/guide", files={"file": ("guide.html", GUIDE_HTML.encode())})
    assert r.status_code == 200 and r.json()["guide"]["field_records"] == 2
    bad = desk.post("/api/admin/data/guide", files={"file": ("x.html", b"<html></html>")})
    assert bad.status_code == 400


def test_data_api_needs_owner_when_licensed(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_KEY", "k" * 24)
    monkeypatch.setenv("MPLANNER_DATA", str(tmp_path))
    c = TestClient(create_app())
    assert c.get("/api/admin/data").status_code == 401
    assert c.post("/api/admin/login", json={"key": "k" * 24}).status_code == 200
    assert c.get("/api/admin/data").status_code == 200
