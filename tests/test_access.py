"""Holes that cannot be reached from their setup: moved to the other side, or listed for an access decision."""
import numpy as np
import pytest

from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
from mplanner import access, camgeo, camplan, catalog, ctdata
from mplanner.camplan import DRILLING
from mplanner.pipeline import analyze


@pytest.fixture(autouse=True)
def data():
    catalog.set_data(ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML), ctdata.parse_guide(GUIDE_HTML))
    yield
    catalog.set_data(None, None)


def run(path):
    an = analyze(path.read_bytes(), path.name, material_subgroup="P.1.2")
    plan = camplan.build_plan(an.result)
    paths = camgeo.generate(an, plan)
    items = access.resolve(an, plan, paths)
    return an, plan, paths, items


def hole_ops(plan, dia):
    return [(s, o) for s in plan.setups for o in s.operations
            if o.kind in DRILLING and o.tool.dia and abs(o.tool.dia - dia) < 1.0]


def test_through_hole_under_roof_is_drilled_from_below(part_roofed_thru_hole):
    an, plan, paths, items = run(part_roofed_thru_hole)
    ops = hole_ops(plan, 5.0)
    assert ops
    for s, o in ops:
        pa = paths[o.id]
        assert pa.cycle and pa.cycle["points"], (s.id, o.id, pa.warnings)
        assert np.allclose(s.approach, [0, -1, 0], atol=1e-6)
        assert o.setup_id == s.id
    assert not [i for i in items if i["feature"] in {fid for _, o in ops for fid in o.feature_ids}]


def test_moved_ops_say_where_from(part_roofed_thru_hole):
    an, plan, paths, items = run(part_roofed_thru_hole)
    moved = [o for _, o in hole_ops(plan, 5.0) if any("moved from" in n for n in o.notes)]
    planned_from_top = any(np.allclose(s.approach, [0, 1, 0]) for s in camplan.build_plan(an.result).setups
                           for o in s.operations if o.kind in DRILLING)
    assert bool(moved) == planned_from_top


def test_hidden_blind_hole_goes_to_access_review(part_hidden_hole):
    an, plan, paths, items = run(part_hidden_hole)
    assert items
    it = items[0]
    assert it["reason"].startswith("blind") or "both sides" in it["reason"]
    assert len(it["options"]) >= 3 and it["positions_blocked"] >= 1
    assert it["op"] in {o.id for s in plan.setups for o in s.operations}


def test_reachable_parts_are_untouched(part_thru_hole):
    an = analyze(part_thru_hole.read_bytes(), part_thru_hole.name, material_subgroup="P.1.2")
    plan = camplan.build_plan(an.result)
    before = [(s.id, [o.id for o in s.operations]) for s in plan.setups]
    paths = camgeo.generate(an, plan)
    assert access.resolve(an, plan, paths) == []
    assert [(s.id, [o.id for o in s.operations]) for s in plan.setups] == before
