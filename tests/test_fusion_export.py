"""Export to Fusion: a self-contained Python script that rebuilds setups, tools and operations in Fusion CAM."""
import ast
import json

import numpy as np
import pytest

from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
from mplanner import camgeo, camplan, catalog, ctdata, fusion_export
from mplanner.pipeline import analyze


@pytest.fixture(autouse=True)
def data():
    catalog.set_data(ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML), ctdata.parse_guide(GUIDE_HTML))
    yield
    catalog.set_data(None, None)


def build(path):
    an = analyze(path.read_bytes(), path.name, material_subgroup="P.1.2")
    plan = camplan.build_plan(an.result, prefer_dynamic=True)
    return an, plan, camgeo.generate(an, plan)


def payload(script):
    tree = ast.parse(script)
    node = next(n for n in tree.body if isinstance(n, ast.Assign) and n.targets[0].id == "PLAN")
    return json.loads(ast.literal_eval(node.value))


def test_script_is_valid_python_with_entry_point(part_deep_pocket):
    an, plan, paths = build(part_deep_pocket)
    s = fusion_export.script(plan, paths, an.result)
    tree = ast.parse(s)
    names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert {"run", "make_tool", "make_setup", "make_operation"} <= names
    assert "import adsk.core" in s and "adsk.cam" in s


def test_payload_carries_frames_tools_and_data(part_deep_pocket):
    an, plan, paths = build(part_deep_pocket)
    P = payload(fusion_export.script(plan, paths, an.result))
    assert P["units"] == "mm" and len(P["setups"]) == len(plan.setups)
    s0 = P["setups"][0]
    fr = camgeo.make_frame(plan.setups[0].approach, an.result["bbox"])
    assert np.allclose(s0["x_axis"], fr.R[0]) and np.allclose(s0["z_axis"], fr.R[2]) and np.allclose(s0["origin"], fr.origin)
    ops = [o for s in P["setups"] for o in s["operations"]]
    assert ops and all(o["strategy"] for o in ops)
    rough = next(o for o in ops if o["kind"] in ("pocket_rough", "pocket_trochoidal"))
    assert rough["strategy"] == "adaptive" and rough["tool"]["geometry"]["DC"] > 0
    assert rough["params"]["tool_spindleSpeed"] == plan_op(plan, rough["id"]).params.n


def plan_op(plan, oid):
    return next(o for s in plan.setups for o in s.operations if o.id == oid)


def test_drill_ops_carry_hole_positions_in_model_coordinates(part_thru_hole):
    an, plan, paths = build(part_thru_hole)
    P = payload(fusion_export.script(plan, paths, an.result))
    drill = next(o for s in P["setups"] for o in s["operations"] if o["kind"] in ("drill", "peck_drill"))
    assert drill["strategy"] == "drill"
    (h,) = drill["holes"]
    assert h["point"] == pytest.approx([10, 10, 10], abs=0.05) and h["dia"] == pytest.approx(3.3, abs=0.01)


def test_ops_without_data_are_listed_not_invented(part_thru_hole):
    an, plan, paths = build(part_thru_hole)
    P = payload(fusion_export.script(plan, paths, an.result))
    drill = next(o for s in P["setups"] for o in s["operations"] if o["kind"] in ("drill", "peck_drill"))
    assert drill["needs_data"] is True
    assert "tool_spindleSpeed" not in drill["params"] and "tool_feedCutting" not in drill["params"]


def test_no_prices_or_competitor_text(part_deep_pocket):
    an, plan, paths = build(part_deep_pocket)
    s = fusion_export.script(plan, paths, an.result)
    low = s.lower()
    assert "price" not in low and "€" not in s and "competitor" not in low
