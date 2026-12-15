"""Master catalogue import: SCD drills, end-mill portfolio, SilverLine neck data, SC Advisor rules."""
import pytest

from masterfixtures import SILVERLINE_TEXT, advisor_xlsx, endmill_xlsx, scd_xlsx
from mplanner import master


@pytest.fixture
def m():
    # build() merges SilverLine data parsed from the PDF; here the parsed catalogue text is passed as "previous"
    mm = master.build(scd_xlsx(), endmill_xlsx(), None, advisor_xlsx())
    return master.build(previous={**mm, "silverline": master.parse_silverline_text([SILVERLINE_TEXT])})


def test_drills_family_mode_ik_and_no_price():
    q = {}
    d = master.parse_scd(scd_xlsx(), q)
    assert len(d) == 15
    by = {r["art"]: r for r in d}
    assert by["9000003000"]["family"] == "WTX UNI" and by["9000003000"]["ik"] is False
    assert by["9000105000"]["ik"] is True                      # 1B… code / IK sheet
    assert by["9000205000"]["family"] == "WTX Deep UNI" and by["9000205000"]["ik"] is True
    assert by["9000504000"]["mode"] == "dr"
    pilot = by["9000400800"]
    assert pilot["oal"] == 55 and pilot["lc"] == 4 and q["drill_oal_lcf_swapped"] == 1
    assert all("p" not in r and "price" not in r for r in d)
    assert all(isinstance(r["art"], str) for r in d)


def test_endmills_kind_radius_edge_and_reach_from_desc():
    q = {}
    e = {r["art"]: r for r in master.parse_endmills(endmill_xlsx(), q)}
    assert e["5097004205"]["kind"] == "bull" and e["5097004205"]["re"] == 0.5
    assert e["5096306200"]["kind"] == "ball" and e["5096306200"]["re"] == 3.0
    assert e["5097406200"]["edge"] == "chamfer"
    hcr = e["5360374002"]                                       # shifted columns: APMAX holds the reach
    assert hcr["apmx"] == 4.5 and hcr["lh"] == 24 and hcr["uncertain"] is True
    mic = e["52802201"]
    assert mic["lh"] == 4.4 and mic["oal"] == 50


def test_silverline_text_neck_and_neckless_rows():
    sl = master.parse_silverline_text([SILVERLINE_TEXT])
    assert sl["5097403200"] == {"dc": 3.0, "re": None, "apmx": 6.5, "dn": 2.8, "lh": 9.0, "lpr": 19.0, "oal": 55.0,
                                "shank": 6.0, "chw": None, "z": 4}
    assert sl["5097410400"]["dn"] is None and sl["5097410400"]["lh"] is None and sl["5097410400"]["oal"] == 100


def test_build_merges_neck_data_and_reports_quality(m):
    e = {r["art"]: r for r in m["endmills"]}
    assert e["5097410200"]["dn"] == 9.7 and e["5097410200"]["lh"] == 30
    q = m["quality"]
    assert q["drills"] == 15 and q["endmills"] == len(e) and q["silverline_merged"] == 3


def test_advisor_matrix_family_master_and_params(m):
    a = m["advisor"]
    assert a["matrix"]["P"]["Full Slot"]["first"] == ["S-Cut"]
    assert a["matrix"]["P"]["Full Slot"]["second"] == ["Silverline", "PCR UNI"]
    assert a["matrix"]["S"]["Peripheral"]["first"] == ["ISO S"]
    assert a["families"]["SilverLine"]["ratings"]["P"] == "●"
    assert len(a["params"]) == 1 and a["params"][0]["source"] == "MTT-11649"


def test_toolfinder_view_is_compatible(m):
    tf = master.toolfinder_view(m)
    assert {"art", "dc", "lu", "ld", "coolant", "family"} <= set(tf["drills"][0])
    assert {"art", "dc", "apmx", "oal", "z", "family"} <= set(tf["endmills"][0])


def test_admin_upload_master_and_status(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from mplanner import catalog
    from mplanner.api import create_app
    monkeypatch.setenv("MPLANNER_DATA", str(tmp_path))
    monkeypatch.delenv("DATA_STORE_REPO", raising=False)
    app = create_app()
    c = TestClient(app)
    files = {"scd": ("scd.xlsx", scd_xlsx()), "endmills": ("em.xlsx", endmill_xlsx()), "advisor": ("adv.xlsx", advisor_xlsx())}
    r = c.post("/api/admin/data/master", files=files)
    assert r.status_code == 200, r.text
    st = r.json()["master"]
    assert st["drills"] == 15 and st["endmills"] == 13
    assert catalog.MASTER and len(catalog.TF["drills"]) == 15
    # a second upload with one file keeps the others, and earlier cached plans are not served again
    app.state.store.by_key["old-model-hash"] = "job"
    r = c.post("/api/admin/data/master", files={"advisor": ("adv.xlsx", advisor_xlsx())})
    assert "old-model-hash" not in app.state.store.by_key
    assert r.json()["master"]["drills"] == 15
    assert c.post("/api/admin/data/master", files={"scd": ("x.xlsx", b"not a workbook")}).status_code == 400
    catalog.set_data(None, None)
    catalog.set_master(None)

