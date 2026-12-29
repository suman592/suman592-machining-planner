"""Job setup over HTTP: preview, save, refuse, casting upload, CAM run on it, Excel and Fusion outputs."""
import io

import pytest
from conftest import box, cut, cyl, write_step
from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
from fastapi.testclient import TestClient
from test_cam_api import analysed, cam

from mplanner import catalog, ctdata
from mplanner.api import create_app


@pytest.fixture
def client():
    app = create_app()
    with TestClient(app) as c:
        catalog.set_data(ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML), ctdata.parse_guide(GUIDE_HTML))
        yield c
    catalog.set_data(None, None)


STOCK = {"stock": {"offset_mode": "simple", "sides": 5, "top": 3, "bottom": 6}}


def test_preview_save_reset(client, part_deep_pocket):
    jid = analysed(client, part_deep_pocket)
    url = f"/api/jobs/{jid}/setup"
    v = client.get(url).json()
    assert v["stock"]["plain"] and v["setups"][0]["code"] == "G54" and len(v["stock"]["pts"]) >= 24 and not v["saved"]
    w = client.put(url, json=STOCK).json()
    assert w["saved"] and w["stock"]["volume_cm3"] > v["stock"]["volume_cm3"]
    assert client.get(url).json()["config"]["stock"]["sides"] == 5
    assert client.delete(url).json()["stock"]["plain"]


def test_bad_setup_is_refused_and_not_saved(client, part_deep_pocket):
    jid = analysed(client, part_deep_pocket)
    url = f"/api/jobs/{jid}/setup"
    client.put(url, json=STOCK)
    r = client.put(url, json={"stock": {"mode": "fixed_box", "width": 1, "depth": 1, "height": 1}})
    assert r.status_code == 400 and "smaller than the part" in r.json()["detail"]
    assert client.put(url, json={"wcs": {"OP10": {"code": "G53"}}}).status_code == 422
    assert client.get(url).json()["config"]["stock"]["sides"] == 5
    assert client.get(url, params={"machine": "nope"}).status_code == 400


def test_casting_upload_and_cam_on_it(client, part_deep_pocket, tmp_path):
    jid = analysed(client, part_deep_pocket)
    an = client.app.state.store.get(jid).analysis
    b = an.result["bbox"]
    p = write_step(box(b[0] - 4, b[1] - 4, b[2] - 4, b[3] - b[0] + 8, b[4] - b[1] + 8, b[5] - b[2] + 8), tmp_path / "c.step")
    url = f"/api/jobs/{jid}/setup"
    assert client.put(url, json={"stock": {"mode": "solid"}}).status_code == 400
    assert client.post(f"/api/jobs/{jid}/stock", files={"model": ("x.txt", b"no")}).status_code == 400
    assert client.post(f"/api/jobs/{jid}/stock", files={"model": ("x.step", b"garbage")}).status_code == 400
    assert client.post(f"/api/jobs/{jid}/stock", files={"model": ("c.step", p.read_bytes())}).json()["solid"] == "c.step"
    v = client.put(url, json={"stock": {"mode": "solid"}}).json()
    assert v["solid"] == "c.step" and "From solid" in v["stock"]["label"] and not v["stock"]["warnings"]
    s = cam(client, jid)
    assert s["status"] == "done" and s["totals"]["sim_errors"] == 0
    assert any(o["kind"] == "stock_face" for o in s["ops"])


def test_datum_reaches_program_excel_and_fusion(client, part_deep_pocket):
    from openpyxl import load_workbook
    jid = analysed(client, part_deep_pocket)
    client.put(f"/api/jobs/{jid}/setup", json={**STOCK, "wcs": {"OP10": {"code": "G57", "box_point": [0, 0, 1]}}})
    s = cam(client, jid)
    d = s["setups"][0]["datum"]
    assert d["code"] == "G57" and d["origin_text"] == "stock box centre, top"
    g = client.get(f"/api/jobs/{jid}/cam/program/OP10").text
    assert "(WCS G57: ORIGIN = STOCK BOX CENTRE, TOP)" in g
    wb = load_workbook(io.BytesIO(client.get(f"/api/jobs/{jid}/excel").content))
    ws = wb["Stock and Datum"]
    txt = " ".join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
    assert "G57" in txt and "Relative size box" in txt
    f = client.get(f"/api/jobs/{jid}/cam/fusion.py").text
    assert "PreviousSetupStock" in f and "job_stockOffsetSides" in f
    compile(f, "fusion.py", "exec")


def test_bore_centre_origin(client, tmp_path):
    p = write_step(cut(box(0, 0, 0, 40, 20, 40), cyl((12, -1, 14), (0, 1, 0), 4, 22)), tmp_path / "b.step")
    jid = analysed(client, p)
    an = client.app.state.store.get(jid).analysis
    k = next(i for i, f in enumerate(an.faces) if f.kind == "cylinder")
    v = client.put(f"/api/jobs/{jid}/setup", json={"wcs": {an.result["setups"][0]["id"]: {
        "origin": "point", "point": [16, 20, 14], "point_face": k}}}).json()
    assert v["setups"][0]["origin"] == pytest.approx([12, 20, 14], abs=1e-3) and v["setups"][0]["origin_text"] == "bore centre"
