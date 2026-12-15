"""Concentric / stepped holes: all steps recognised; smallest Ø drilled first, then the larger steps; Specials."""
import json

import pytest

from masterfixtures import SILVERLINE_TEXT, advisor_xlsx, endmill_xlsx, scd_xlsx
from mplanner import catalog, master
from mplanner.pipeline import analyze


@pytest.fixture
def with_master():
    mm = master.build(scd_xlsx(), endmill_xlsx(), None, advisor_xlsx())
    mm = master.build(previous={**mm, "silverline": master.parse_silverline_text([SILVERLINE_TEXT])})
    catalog.set_data(master.toolfinder_view(mm), None)
    catalog.set_master(mm)
    yield mm
    catalog.set_data(None, None)
    catalog.set_master(None)


def hole(an):
    return next(f for f in an.features if f.kind == "hole")


def test_three_steps_recognised_from_the_entry(part_three_step_hole):
    an = analyze(part_three_step_hole.read_bytes(), "s.step", material_subgroup="P.1.2")
    st = hole(an).dims["steps"]
    assert [round(s["dia"], 2) for s in st] == [3.0, 6.0, 10.0]
    assert [round(s["depth"], 2) for s in st] == [20.0, 8.0, 3.0]
    assert st[0]["bottom"] == "through" and st[1]["flat"] and st[2]["flat"]


def test_smallest_first_then_larger_steps(part_three_step_hole, with_master):
    an = analyze(part_three_step_hole.read_bytes(), "s.step", material_subgroup="P.1.2")
    steps = [s for s in an.result["plan"]["steps"] if s["feature_id"] == hole(an).id]
    acts = [s["action"] for s in steps]
    i_pilot = next(i for i, a in enumerate(acts) if a.startswith("Pilot drill"))
    i6 = next(i for i, a in enumerate(acts) if "Ø6" in a)
    i10 = next(i for i, a in enumerate(acts) if "Ø10" in a)
    assert i_pilot < i6 < i10
    pilot = steps[i_pilot]["tool"]
    assert pilot["dia"] == 3.0 and pilot["article"]["art"] == "9000103000"   # 3×D LU 14 < 21.5 needed → 5×D
    assert steps[i6]["tool"]["dia"] == 6.0 and "plunge" in acts[i6]       # Ø6 end mill plunges the Ø6 step
    s10 = steps[i10]["tool"]                                               # Ø10: plunge with the Ø10 cutter
    assert s10["dia"] == 10.0 and s10["status"] == "standard"


def test_special_step_drill_when_steps_need_it(part_three_step_hole, with_master):
    mm = json.loads(json.dumps(with_master))
    mm["endmills"] = [r for r in mm["endmills"] if r["dc"] not in (6.0, 10.0, 4.0, 5.0, 3.0)]
    catalog.set_master(mm)
    an = analyze(part_three_step_hole.read_bytes(), "s.step", material_subgroup="P.1.2")
    st = [s for s in an.result["plan"]["steps"] if s["action"] == "Special step drill"]
    assert st, [s["action"] for s in an.result["plan"]["steps"]]
    sp = st[0]["tool"]["special"]
    assert [s["dia"] for s in sp["steps"]] == [3.0, 6.0, 10.0]
    assert sp["steps"][0]["shoulder"] == "point 140°" and sp["steps"][1]["shoulder"] == "180° flat"
    assert sp["lu_min"] >= 20 and "SPECIAL" in st[0]["note"]


def test_step_drill_option_for_series_of_identical_holes(part_stepped_holes_x6, with_master):
    an = analyze(part_stepped_holes_x6.read_bytes(), "c.step", material_subgroup="P.1.2")
    h = hole(an)
    assert h.qty == 6
    opt = [s for s in an.result["plan"]["steps"] if s["action"] == "Option: special step drill"]
    assert opt and "6 identical holes" in opt[0]["note"]
    acts = [s["action"] for s in an.result["plan"]["steps"] if s["feature_id"] == h.id]
    assert acts.index(next(a for a in acts if a.startswith("Pilot"))) < acts.index(next(a for a in acts if "Ø11" in a))


def test_non_standard_diameter_is_special_with_dimensions(part_stepped_holes_x6, with_master):
    an = analyze(part_stepped_holes_x6.read_bytes(), "c.step", material_subgroup="P.1.2")
    steps = an.result["plan"]["steps"]
    pilot = next(s for s in steps if s["action"].startswith("Pilot"))
    assert pilot["tool"]["dia"] == 6.6 and pilot["tool"]["status"] == "standard"      # Ø6.6 exists (5×D IK)
    cb = next(s for s in steps if "Ø11" in s["action"])
    assert cb["tool"]["status"] in ("standard", "special")
    if cb["tool"]["status"] == "special":
        assert "SPECIAL" in cb["note"]
