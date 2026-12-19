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
    paths = client.get(f"/api/jobs/{jid}/cam/paths").json()["paths"]
    rough = next(o for o in s["ops"] if o["kind"] == "pocket_rough")
    segs = paths[rough["id"]]
    ys = [segs[i]["p"][k + 1] for i in range(len(segs)) if segs[i]["k"] == "feed" for k in range(0, len(segs[i]["p"]), 3)]
    assert min(ys) == pytest.approx(10 + 0.1, abs=0.02)          # model Y of the pocket floor + stock_z


def test_cam_rejects_unknown_machine(client, part_thru_hole):
    jid = analysed(client, part_thru_hole)
    assert client.post(f"/api/jobs/{jid}/cam", json={"machine": "nope"}).status_code == 400


def test_cam_simulation_cycle_time_and_stock_view(client, part_deep_pocket):
    jid = analysed(client, part_deep_pocket)
    s = cam(client, jid, dynamic=True)
    assert s["status"] == "done"
    st = s["setups"][0]
    assert st["sim"]["gouges"]["count"] == 0 and st["sim"]["rapid_hits"] == []
    assert st["sim"]["removed_cm3"] > 10
    cyc = st["report"]["cycle"]
    assert cyc["total_s"] > cyc["programmed_s"] * 0.95 and cyc["tool_changes"] >= 1
    assert s["totals"]["time_min"] == pytest.approx(sum(x["report"]["cycle"]["total_s"] for x in s["setups"]) / 60, abs=0.15)
    assert s["totals"]["time_min_programmed"] <= s["totals"]["time_min"] + 0.1
    rough = next(o for o in s["ops"] if o["kind"] in ("pocket_rough", "pocket_trochoidal") and o["has_path"])
    assert rough["load"]["steps"] > 10 and 0 <= rough["load"]["air_pct"] <= 100
    assert rough["time_s"] > 0
    v = client.get(f"/api/jobs/{jid}/cam/stock/{st['id']}").json()
    assert v["nx"] * v["ny"] == len(v["h"]) == len(v["part"]) == len(v["flag"])
    assert len(v["R"]) == 9 and len(v["origin"]) == 3
    assert min(v["h"]) < -1000                        # the pocket (heights in 1/100 mm)
    paths = client.get(f"/api/jobs/{jid}/cam/paths").json()
    assert rough["id"] in paths["load"] and len(paths["load"][rough["id"]][0]["e"]) * 3 == len(paths["load"][rough["id"]][0]["p"])
    assert rough["id"] in paths["paths"]
    assert client.get(f"/api/jobs/{jid}/cam/stock/OP99").status_code == 404


def test_sim_errors_count_in_totals(client, part_deep_pocket):
    jid = analysed(client, part_deep_pocket)
    cam(client, jid, dynamic=False)
    job = client.app.state.store.get(jid)
    run = job.cam
    o = next(o for s_ in run.plan.setups for o in s_.operations if o.kind == "pocket_rough")
    mv = min((m for m in run.paths[o.id].moves if m["k"] == "feed"), key=lambda m: min(q[2] for q in m["p"]))
    for p in mv["p"]:
        p[2] -= 2.0                                   # the deepest pass 2 mm below plan → 1.9 mm into the floor
    run._simulate(job.analysis, only={o.setup_id})
    s = run.summary()
    assert s["totals"]["sim_errors"] >= 1 and s["totals"]["errors"] >= 1


def test_fusion_script_download(client, part_deep_pocket):
    import ast
    jid = analysed(client, part_deep_pocket)
    cam(client, jid)
    r = client.get(f"/api/jobs/{jid}/cam/fusion.py")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    ast.parse(r.text)


def test_access_review_in_summary(client, part_hidden_hole):
    jid = analysed(client, part_hidden_hole)
    s = cam(client, jid)
    assert s["totals"]["access_review"] == len(s["access"]) >= 1
    assert s["access"][0]["options"]


def test_excel_simulation_sheet(client, part_hidden_hole):
    jid = analysed(client, part_hidden_hole)
    s = cam(client, jid)
    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/api/jobs/{jid}/excel").content))
    assert "Simulation" in wb.sheetnames
    ws = wb["Simulation"]
    cells = {c.value for row in ws.iter_rows() for c in row if c.value is not None}
    assert "Gouges (mm²)" in cells and "Cycle (min)" in cells and "Access review" in cells
    assert any(isinstance(v, str) and v.startswith("=SUM(") for v in cells)
    assert {st["id"] for st in s["setups"]} <= cells


def test_assessment_api_machine_check_accept_and_cam_gate(client, part_thru_hole, tmp_path):
    jid = analysed(client, part_thru_hole)
    a = client.get(f"/api/jobs/{jid}/assessment", params={"machine": "vmc_bt40_3ax"}).json()
    assert a["status"] in ("Ready", "Ready with warnings") and a["machine"] == "vmc_bt40_3ax"
    assert client.get(f"/api/jobs/{jid}/assessment", params={"machine": "nope"}).status_code == 400
    bad = client.post(f"/api/jobs/{jid}/assessment/accept", json={"code": "material_unknown", "reason": "x"})
    assert bad.status_code == 400
    # an unknown material blocks CAM
    with open(part_thru_hole, "rb") as fh:
        j2 = client.post("/api/analyze", files={"model": ("u.step", fh)}).json()["job_id"]
    for _ in range(200):
        if client.get(f"/api/jobs/{j2}").json()["status"] == "done":
            break
        time.sleep(0.05)
    r = client.post(f"/api/jobs/{j2}/cam", json={"machine": "vmc_bt40_3ax"})
    assert r.status_code == 409 and "material" in r.json()["detail"].lower()


def test_cam_operations_carry_physics(client, part_deep_pocket):
    jid = analysed(client, part_deep_pocket)
    s = cam(client, jid)
    ops = s["ops"]
    assert any(o.get("physics") for o in ops)
    ph = next(o["physics"] for o in ops if o.get("physics"))
    assert {"pc_kw", "torque_nm", "hm_um", "power_pct"} <= set(ph)


def test_cam_workbook_has_assessment_and_machine_load_chart(client, part_deep_pocket):
    jid = analysed(client, part_deep_pocket)
    cam(client, jid)
    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/api/jobs/{jid}/excel").content))
    assert wb.sheetnames[:2] == ["Overview", "Assessment"]
    ml = wb["Machine Load"]
    assert ml._images and ml["K4"].value == "Power (%)"
