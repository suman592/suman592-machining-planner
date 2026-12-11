"""M3: standard machining plan (schema) and deterministic strategist."""
import json

import pytest

from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
from mplanner import camplan, catalog, ctdata
from mplanner.pipeline import analyze


@pytest.fixture(autouse=True)
def data():
    catalog.set_data(ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML), ctdata.parse_guide(GUIDE_HTML))
    yield
    catalog.set_data(None, None)


def run(path, sub="P.1.2"):
    return analyze(path.read_bytes(), path.name, material_subgroup=sub).result


def ops(plan):
    return [o for s in plan.setups for o in s.operations]


def test_machines_load():
    m = camplan.machines()
    assert {"vmc_bt40_3ax", "vmc_hsk63_5ax", "hsc_bt30_3ax"} <= set(m)
    assert m["vmc_bt40_3ax"].max_rpm == 10000 and m["vmc_hsk63_5ax"].axes == 5


def test_schema_roundtrip_and_json_schema(part_thru_hole):
    plan = camplan.build_plan(run(part_thru_hole))
    again = camplan.MachiningPlan.model_validate_json(plan.model_dump_json())
    assert again == plan
    schema = camplan.MachiningPlan.model_json_schema()
    assert "Operation" in json.dumps(schema)


def test_hole_operations_and_drill_data_flag(part_thru_hole):
    o = ops(camplan.build_plan(run(part_thru_hole)))
    kinds = [x.kind for x in o]
    assert kinds[:2] == ["spot", "drill"] or "spot" in kinds
    d = next(x for x in o if x.kind in ("drill", "peck_drill"))
    assert d.tool.article in ("1060033000", "1060033001")   # Ø3.30 WTX UNI (3×D or 5×D) from the fixture
    assert d.needs_data and "drill catalogue" in " ".join(d.notes)   # no invented drill feeds
    assert d.params.depth and d.params.depth > 0


def test_pocket_rough_uses_catalogue_with_regime_factor(part_deep_pocket):
    plan = camplan.build_plan(run(part_deep_pocket), prefer_dynamic=False)
    r = next(x for x in ops(plan) if x.kind == "pocket_rough")
    t = r.tool
    assert r.params.ramp_deg and "helix" in r.params.entry
    if t.article:  # Ø with an article in the fixture
        assert r.params.vc is not None and r.params.source.startswith("Application Guide")


def test_dynamic_preference_replaces_rough(part_deep_slot):
    res = run(part_deep_slot)
    dyn = camplan.build_plan(res, prefer_dynamic=True)
    conv = camplan.build_plan(res, prefer_dynamic=False)
    assert any(o.kind == "slot_trochoidal" for o in ops(dyn))
    assert not any(o.kind == "slot_trochoidal" for o in ops(conv))
    t = next(o for o in ops(dyn) if o.kind == "slot_trochoidal")
    assert t.alternative_of == "DY1" and t.params.coolant == "air" and t.params.ae < 0.2 * t.tool.dia


def test_rpm_capped_by_machine(part_deep_slot):
    plan = camplan.build_plan(run(part_deep_slot), machine_id="vmc_bt40_3ax")
    for o in ops(plan):
        if o.params.n:
            assert o.params.n <= 10000


def test_unknown_material_gives_no_cutting_data(part_thru_hole):
    res = analyze(part_thru_hole.read_bytes(), "x.step").result
    plan = camplan.build_plan(res)
    assert any("Material not identified" in w for w in plan.warnings)
    assert all(o.params.vc is None for o in ops(plan))
