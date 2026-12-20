"""Tool-pass simulation through the API on a synthetic part: which operations it covers, a full run, the page,
the offline file and the programs."""
import io
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
from mplanner import catalog, ctdata
from mplanner.api import create_app
from mplanner.toolpass import nc_reader


@pytest.fixture(scope="module")
def run(tmp_path_factory, request):
    mp = pytest.MonkeyPatch()
    for k in ("ADMIN_KEY", "SPACE_ID", "ANTHROPIC_API_KEY"):
        mp.delenv(k, raising=False)
    mp.setenv("MPLANNER_DATA", str(tmp_path_factory.mktemp("data")))
    app = create_app()
    app.state.data.import_toolfinder(ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML))
    app.state.data.import_guide(ctdata.parse_guide(GUIDE_HTML))
    c = TestClient(app)
    step = request.getfixturevalue("part_toolpass_module")
    with open(step, "rb") as fh:
        jid = c.post("/api/analyze", files={"model": ("tp.step", fh)}, data={"subgroup": "P.1.2"}).json()["job_id"]
    for _ in range(400):
        if c.get(f"/api/jobs/{jid}").json()["status"] == "done":
            break
        time.sleep(0.05)
    ops = c.get(f"/api/jobs/{jid}/toolpass").json()["ops"]
    op = next(o["op"] for o in ops if o["ok"])
    assert c.post(f"/api/jobs/{jid}/toolpass", json={"op": op}).status_code == 200
    for _ in range(1800):
        s = c.get(f"/api/jobs/{jid}/toolpass/{op}").json()
        if s["status"] in ("done", "error"):
            break
        time.sleep(0.2)
    yield c, jid, op, ops, s
    mp.undo()
    catalog.set_data(None, None)


@pytest.fixture(scope="module")
def part_toolpass_module(tmp_path_factory):
    from conftest import box, cut, cyl, rounded_rect_prism, write_step
    s = cut(box(0, 0, 0, 90, 30, 50), rounded_rect_prism(10, 15, 28, 20, 5, 18, 13), cyl((65, -1, 25), (0, 1, 0), 10, 32))
    return write_step(s, tmp_path_factory.mktemp("p") / "toolpass.step")


def test_the_closed_pocket_is_covered(run):
    c, jid, op, ops, s = run
    pocket = next(o for o in ops if o["op"] == op)
    assert pocket["ok"] and "FL1" in pocket["features"]


def test_full_run_is_verified_within_limits_and_never_above_catalogue_fz(run):
    c, jid, op, ops, s = run
    assert s["status"] == "done", s.get("error")
    assert s["fails"] == 0 and all(x["verified"] for x in s["cases"].values())
    rec = s["cases"][s["recommended"]]
    assert s["within_limits"] and rec["res"]["vm"] <= s["limits"]["stress"] and rec["res"]["wall"] <= s["limits"]["wall_um"]
    assert s["hole_d"] < 20 and s["depth"] == pytest.approx(12, abs=0.05) and not s["through"]
    fz = [r for r in s["params"] if r[0] == "Feed per tooth"][0][1]
    assert float(fz.split()[0]) <= 0.0726 + 1e-9          # the guide fixture's catalogue fz for this cutter
    assert any("start hole" in a for a in s["assumed"]) and any("Helix" in a for a in s["assumed"])


def test_page_data_offline_file_and_programs(run):
    c, jid, op, ops, s = run
    page = c.get(f"/api/jobs/{jid}/toolpass/{op}/page")
    assert page.status_code == 200 and 'fetch("data"' in page.text and "/static/vendor/three.min.js" in page.text
    data = c.get(f"/api/jobs/{jid}/toolpass/{op}/data").json()
    assert set(data["cases"]) == set(s["cases"]) and data["meta"]["rec"] == s["recommended"].split("_")
    off = c.get(f"/api/jobs/{jid}/toolpass/{op}/offline")
    assert off.status_code == 200 and 'id="simdata"' in off.text and "attachment" in off.headers["content-disposition"]
    z = zipfile.ZipFile(io.BytesIO(c.get(f"/api/jobs/{jid}/toolpass/{op}/nc.zip").content))
    progs = [n for n in z.namelist() if n.endswith(".NC")]
    assert progs and "report.json" in z.namelist()
    for n in progs:
        txt = z.read(n).decode().replace("\r\n", "\n")
        assert not nc_reader.run(txt)[1], n                  # every program passes the independent reader


def test_out_of_scope_and_unknown(run):
    c, jid, op, ops, s = run
    assert c.get(f"/api/jobs/{jid}/toolpass/NOPE").status_code == 404
    bad = c.post(f"/api/jobs/{jid}/toolpass", json={"op": "OP10-01"})        # the spot drill
    for _ in range(100):
        b = c.get(f"/api/jobs/{jid}/toolpass/OP10-01").json()
        if b["status"] == "error":
            break
        time.sleep(0.1)
    assert bad.status_code == 200 and b["status"] == "error" and "no milling pass" in b["error"]
