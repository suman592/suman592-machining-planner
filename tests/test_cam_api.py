"""M5/M6: CAM API – run, poll, paths, engineer data entry, programs, zip, Excel."""
import io
import time
import zipfile

import openpyxl
import pytest
from fastapi.testclient import TestClient

from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
from mplanner import catalog, ctdata
from mplanner.api import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    for k in ("ADMIN_KEY", "SPACE_ID", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("MPLANNER_DATA", str(tmp_path))
    app = create_app()
    app.state.data.import_toolfinder(ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML))
    app.state.data.import_guide(ctdata.parse_guide(GUIDE_HTML))
    yield TestClient(app)
    catalog.set_data(None, None)


def analysed(c, path):
    with open(path, "rb") as fh:
        jid = c.post("/api/analyze", files={"model": (path.name, fh)}, data={"subgroup": "P.1.2"}).json()["job_id"]
    for _ in range(200):
        if c.get(f"/api/jobs/{jid}").json()["status"] == "done":
            return jid
        time.sleep(0.05)
    raise AssertionError("analysis did not finish")


def cam(c, jid, **kw):
    r = c.post(f"/api/jobs/{jid}/cam", json={"machine": "vmc_bt40_3ax", **kw})
    assert r.status_code == 200, r.text
    for _ in range(400):
        s = c.get(f"/api/jobs/{jid}/cam").json()
        if s["status"] != "running":
            return s
        time.sleep(0.05)
    raise AssertionError("CAM did not finish")


def test_machines_endpoint(client):
    m = client.get("/api/machines").json()
    assert len(m["machines"]) == 3 and m["ai_available"] is False


def test_cam_flow_with_engineer_data(client, part_thru_hole):
    jid = analysed(client, part_thru_hole)
    assert client.get(f"/api/jobs/{jid}/cam").status_code == 404
    s = cam(client, jid)
    assert s["status"] == "done" and s["totals"]["errors"] == 0
    drill = next(o for o in s["ops"] if o["kind"] in ("drill", "peck_drill"))
    assert drill["needs_data"]
    prog = client.get(f"/api/jobs/{jid}/cam/program/{drill['setup_id']}").text
    assert "SKIPPED: NEEDS CUTTING DATA" in prog
    bad = client.post(f"/api/jobs/{jid}/cam/ops/{drill['id']}", json={"vc": 900})
    assert bad.status_code == 400 and "rpm" in bad.json()["detail"]
    ok = client.post(f"/api/jobs/{jid}/cam/ops/{drill['id']}", json={"vc": 70, "f_rev": 0.08})
    assert ok.status_code == 200
    d2 = next(o for o in ok.json()["ops"] if o["id"] == drill["id"])
    assert not d2["needs_data"] and d2["params"]["source"].startswith("entered by the engineer")
    prog = client.get(f"/api/jobs/{jid}/cam/program/{drill['setup_id']}").text
    assert ("G83" in prog or "G81" in prog) and ok.json()["totals"]["errors"] == 0
    z = zipfile.ZipFile(io.BytesIO(client.get(f"/api/jobs/{jid}/cam/gcode.zip").content))
    assert any(n.endswith(".nc") for n in z.namelist()) and "VERIFY" in z.read("README.txt").decode()
    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/api/jobs/{jid}/excel").content))
    assert "CAM Operations" in wb.sheetnames


def test_cam_paths_in_model_coordinates(client, part_deep_pocket):
    jid = analysed(client, part_deep_pocket)
    s = cam(client, jid, dynamic=False)
    paths = client.get(f"/api/jobs/{jid}/cam/paths").json()
    rough = next(o for o in s["ops"] if o["kind"] == "pocket_rough")
    segs = paths[rough["id"]]
    ys = [segs[i]["p"][k + 1] for i in range(len(segs)) if segs[i]["k"] == "feed" for k in range(0, len(segs[i]["p"]), 3)]
    assert min(ys) == pytest.approx(10 + 0.1, abs=0.02)          # model Y of the pocket floor + stock_z


def test_cam_rejects_unknown_machine(client, part_thru_hole):
    jid = analysed(client, part_thru_hole)
    assert client.post(f"/api/jobs/{jid}/cam", json={"machine": "nope"}).status_code == 400
