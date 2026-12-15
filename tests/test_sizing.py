"""Feature-wise sizing: requirement first, then the best standard article or an exact Special."""
from types import SimpleNamespace

import pytest

from masterfixtures import SILVERLINE_TEXT, advisor_xlsx, endmill_xlsx, scd_xlsx
from mplanner import master, sizing


@pytest.fixture(scope="module")
def M():
    mm = master.build(scd_xlsx(), endmill_xlsx(), None, advisor_xlsx())
    return master.build(previous={**mm, "silverline": master.parse_silverline_text([SILVERLINE_TEXT])})


def mat(iso="P", hrc=None):
    return SimpleNamespace(iso=iso, hardness_hrc=hrc)


def test_iso_key_hardness_gate():
    assert sizing.iso_key(mat("P")) == "P"
    assert sizing.iso_key(mat("P", (48, 52))) == "H1"
    assert sizing.iso_key(mat("P", (58, 62))) == "H2"
    assert sizing.iso_key(mat("S")) == "S"


def test_drill_exact_diameter_shortest_length_that_reaches(M):
    s = sizing.Sizer(mat(), M)
    r = s.drill(5.0, 12.0)                                   # needs LU ≥ 12 + 0.91 = 12.9 → 3×D (LU 20)
    assert r["status"] == "standard" and r["article"]["art"] == "9000005000"
    assert r["requirement"]["lu_min"] == pytest.approx(12.9, abs=0.1)
    r = s.drill(5.0, 30.0)                                   # 3×D too short → 5×D IK (LU 36)
    assert r["article"]["art"] == "9000105000" and r["article"]["ik"]
    r = s.drill(5.0, 70.0)                                   # → WTX Deep UNI 16×D
    assert r["article"]["family"] == "WTX Deep UNI"


def test_drill_through_adds_break_through(M):
    s = sizing.Sizer(mat(), M)
    assert s.drill(5.0, 19.0, through=False)["article"]["art"] == "9000005000"   # 19+0.9 ≤ 20
    assert s.drill(5.0, 19.0, through=True)["article"]["art"] == "9000105000"    # +1 → 20.9 > 20


def test_drill_special_when_no_exact_diameter(M):
    s = sizing.Sizer(mat(), M)
    r = s.drill(5.3, 10.0)
    assert r["status"] == "special" and r["article"] is None
    sp = r["special"]
    assert sp["dc"] == 5.3 and sp["lu_min"] == pytest.approx(10 + 5.3 * sizing.POINT_FAC, abs=0.1)
    assert sp["type"] == "Special SC drill" and "no standard Ø5.3" in sp["reason"]
    assert r["alternatives"] and r["alternatives"][0]["dc"] in (5.0, 6.0)


def test_drill_material_tiers(M):
    assert sizing.Sizer(mat("M"), M).drill(5.0, 10)["article"]["family"] == "WTX VA"
    assert sizing.Sizer(mat("P"), M).drill(5.0, 10)["article"]["family"] == "WTX UNI"


def test_drill_reamer_only_in_dr_mode(M):
    s = sizing.Sizer(mat(), M)
    assert s.drill(4.0, 10, mode="dr")["article"]["family"] == "WTX Finish BR"
    assert s.drill(4.0, 10)["status"] == "special"


def test_nearest_drill_below_for_ream_prep(M):
    assert sizing.Sizer(mat(), M).nearest_drill_below(6.7, 6.4, 20) == 6.6


def test_endmill_largest_fitting_diameter_and_contact_length(M):
    s = sizing.Sizer(mat(), M)
    r = s.mill("Peripheral", dc_max=11, contact=20, reach=20)
    assert r["status"] == "standard" and r["dia"] == 10 and r["article"]["apmx"] >= 20
    r = s.mill("Peripheral", dc_max=11, contact=35, reach=35)      # only the EL Ø10 has APMX 40
    assert r["article"]["art"] == "5097410400"


def test_endmill_reach_through_neck(M):
    s = sizing.Sizer(mat(), M)
    r = s.mill("Peripheral", dc_max=3.2, contact=5, reach=9)       # APMX 6.5, neck LH 9 (catalogue)
    assert r["status"] == "standard" and r["article"]["art"] == "5097403200" and r["article"]["dn"] == 2.8


def test_endmill_corner_radius_exact(M):
    s = sizing.Sizer(mat(), M)
    r = s.mill("Peripheral", dc_max=12, contact=10, reach=10, corner=1.0, kind="bull")
    assert r["article"]["art"] == "5097010210" and r["article"]["re"] == 1.0
    r = s.mill("Peripheral", dc_max=12, contact=10, reach=10, corner=2.5, kind="bull")
    assert r["status"] == "special" and r["special"]["re"] == 2.5


def test_endmill_special_states_all_dimensions(M):
    s = sizing.Sizer(mat(), M)
    r = s.mill("Peripheral", dc_max=10, contact=55, reach=70)
    sp = r["special"]
    assert r["status"] == "special" and sp["dc"] == 10 and sp["apmx_min"] == 55 and sp["reach_min"] == 70
    assert sp["dn_max"] == pytest.approx(9.8) and "nearest standard" in sp["reason"]


def test_endmill_family_from_advisor_matrix(M):
    assert sizing.Sizer(mat("S"), M).mill("Peripheral", 12, 10, 10, corner=1.5, kind="bull")["family"] == "ISO S"
    full = sizing.Sizer(mat("P"), M).mill("Full Slot", 8.5, 8, 8)
    assert full["family"] == "S-Cut" and full["tier"] == 1
    assert sizing.Sizer(mat("P"), M).mill("Peripheral", 12, 20, 20)["validated"] == []


def test_uncertain_rows_are_flagged(M):
    r = sizing.Sizer(mat("P", (58, 60)), M).mill("Peripheral", 4.2, 4, 20, corner=0.2, kind="bull")
    assert r["article"]["art"] == "5360374002" and "confirm" in r["note"]
