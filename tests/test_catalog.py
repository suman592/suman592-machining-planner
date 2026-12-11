"""M2: catalogue articles, cutting data and field evidence attached to the tool plan."""
import math

import pytest

from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
from mplanner import catalog, ctdata
from mplanner.materials import from_subgroup


@pytest.fixture(autouse=True)
def data():
    catalog.set_data(ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML), ctdata.parse_guide(GUIDE_HTML))
    yield
    catalog.set_data(None, None)


def tool(**kw):
    t = {"id": "T01", "type": "Roughing end mill, ramp-capable", "dia": 10, "family": "SilverLine 50974/50975 VHVP",
         "reach": "≥ 20 mm", "geometry": "", "confidence": "Chart-fallback", "features": ["FL1"]}
    t.update(kw)
    return t


P12 = from_subgroup("P.1.2")


def test_series_and_reach_pick_shortest_fitting_article():
    a = catalog.pick(tool(), P12)["article"]
    assert a["art"] == "50974100" and a["apmx"] == 22
    b = catalog.pick(tool(reach="≥ 25 mm"), P12)["article"]
    assert b["art"] == "50975100"


def test_series_range_expands():
    a = catalog.pick(tool(family="SilverLine 50972–50975 VHVP", type="Slot end mill", dia=6, reach="≥ 10 mm"), P12)
    assert a["article"]["art"] == "50974060"


def test_family_without_series():
    a = catalog.pick(tool(family="CCR UNI (CircularLine, chip breaker)", dia=6, reach="≥ 15 mm"), P12)
    assert a["article"]["art"] == "53200060"


def test_no_article_when_diameter_missing():
    r = catalog.pick(tool(dia=7), P12)
    assert r["article"] is None and "no standard" in r["note"].lower()


def test_drill_article_by_reach_class():
    assert catalog.pick(tool(type="SC drill to size", family="WTX-UNI", dia=3.3, reach="3×D"), P12)["article"]["art"] == "1060033000"
    d5 = catalog.pick(tool(type="SC drill to size", family="WTX-UNI", dia=3.3, reach="5×D"), P12)["article"]
    assert d5["art"] == "1060033001" and d5["coolant"] == 1


def test_cutting_data_from_catalogue_grid():
    c = catalog.pick(tool(), P12)["cutting"]
    assert c["vc"] == 180 and c["vc_range"] == [150, 210]
    assert c["band"] == 0.35 and c["fz"] == pytest.approx(0.064)
    n = 180 * 1000 / (math.pi * 10)
    assert c["n"] == round(n) and c["vf"] == round(0.064 * 4 * n)
    assert "Application Guide" in c["source"]


def test_cutting_data_scales_fz_between_diameters():
    c = catalog.pick(tool(dia=8, family="SilverLine 50974/50975 VHVP"), P12)["cutting"]
    # no Ø8 article in the fixture, but cutting data still scales from the nearest grid Ø with Dc^0.84
    assert c["fz"] == pytest.approx(0.04 * (8 / 6) ** 0.84, rel=1e-3) or c["fz"] == pytest.approx(0.064 * (8 / 10) ** 0.84, rel=1e-3)


def test_no_cutting_data_for_unknown_subgroup():
    assert catalog.pick(tool(), from_subgroup("M.1.1"))["cutting"] is None


def test_field_evidence_ceratizit_only():
    ev = catalog.pick(tool(type="Finishing end mill"), P12)["evidence"]
    assert ev["n"] == 1 and ev["wins"] == 1 and ev["reports"] == ["MTT-1"]


def test_enrich_plan_and_without_data():
    plan = {"tools": [tool(), tool(id="T02", type="SC drill to size", family="WTX-UNI", dia=3.3, reach="3×D")], "steps": []}
    out = catalog.enrich(plan, P12)
    assert out["tools"][0]["article"]["art"] == "50974100" and out["tools"][1]["article"]["art"] == "1060033000"
    assert out["catalogue"]["toolfinder"] and out["catalogue"]["guide"]
    catalog.set_data(None, None)
    bare = catalog.enrich({"tools": [tool()], "steps": []}, P12)
    assert bare["tools"][0].get("article") is None and bare["catalogue"] == {"toolfinder": None, "guide": None}


def test_flat_bottom_drill_maps_to_wtx_180():
    a = catalog.pick(tool(type="Flat-bottom / inclined-entry drill", family="WTX-180", dia=3.2, reach="short"), P12)
    assert a["article"]["art"] == "1065032000"


def test_deep_hole_falls_back_to_wtx_deep():
    a = catalog.pick(tool(type="SC drill (ream prep)", family="WTX-UNI", dia=3.2, reach="8×D"), P12)
    assert a["article"]["art"] == "1063032000" and "WTX Deep UNI" in a["note"]
