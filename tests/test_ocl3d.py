"""OpenCAMLib 3D finishing (drop-cutter raster / waterline) for freeform faces."""
import math

import numpy as np
import pytest

from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
from mplanner import camgeo, camplan, catalog, ctdata, ocl3d, stocksim
from mplanner.pipeline import analyze

needs_ocl = pytest.mark.skipif(not ocl3d.available(), reason="OpenCAMLib not installed (Python ≤ 3.11 wheels)")


@pytest.fixture(autouse=True)
def data():
    catalog.set_data(ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML), ctdata.parse_guide(GUIDE_HTML))
    yield
    catalog.set_data(None, None)


def build(path):
    an = analyze(path.read_bytes(), path.name, material_subgroup="P.1.2")
    plan = camplan.build_plan(an.result)
    return an, plan, camgeo.generate(an, plan)


def ball_op(plan):
    return next(((s, o) for s in plan.setups for o in s.operations if o.kind == "ball_finish"), (None, None))


def test_dish_gets_a_ball_finish_operation(part_dish):
    _, plan, _ = build(part_dish)
    s, o = ball_op(plan)
    assert o is not None and "ball" in o.tool.type.lower()


@needs_ocl
def test_raster_follows_the_sphere_without_gouge(part_dish):
    an, plan, paths = build(part_dish)
    s, o = ball_op(plan)
    pa = paths[o.id]
    assert not any("approximation" in w for w in pa.warnings)
    assert any("OpenCAMLib" in w for w in pa.warnings)
    fr = camgeo.make_frame(s.approach, an.result["bbox"])
    R = o.tool.dia / 2
    pts = np.array([q for m in pa.moves if m["k"] == "feed" for q in m["p"]])
    assert len(pts) > 50
    # every tool-centre (ball centre = tip + R) stays R from the sphere surface or above it
    centre = fr.local([25, 45, 25])
    tipc = pts + np.array([0, 0, R])
    d = np.linalg.norm(tipc - centre, axis=1)
    inside_dish = np.hypot(pts[:, 0] - centre[0], pts[:, 1] - centre[1]) < 15
    assert (d[inside_dish] <= 30 - R + 0.05).all()                    # ball never deeper than the sphere offset
    assert pts[:, 2].min() == pytest.approx(-5, abs=0.1)              # reaches the dish bottom
    rep, _ = stocksim.simulate_setup(an, plan, s.model_copy(update={"operations": [o]}), paths, cell=0.25)
    assert rep["gouges"]["count"] == 0


@needs_ocl
def test_stepover_matches_scallop_target(part_dish):
    an, plan, paths = build(part_dish)
    _, o = ball_op(plan)
    lines = ocl3d.LAST_STEP.get(o.id)
    assert lines == pytest.approx(o.params.ae, rel=0.01)


def test_fallback_without_ocl(part_dish, monkeypatch):
    monkeypatch.setattr(ocl3d, "available", lambda: False)
    _, plan, paths = build(part_dish)
    _, o = ball_op(plan)
    assert any("approximation" in w for w in paths[o.id].warnings)


def test_scallop_height_formula():
    assert ocl3d.scallop(6, 0.6) == pytest.approx(3 - math.sqrt(9 - 0.09), rel=1e-9)


def test_steep_share_of_bowl_and_dish(part_bowl, part_dish):
    for part, lo, hi in ((part_bowl, 0.3, 0.8), (part_dish, 0.0, 0.05)):
        an, plan, _ = build(part)
        s, o = ball_op(plan)
        fr = camgeo.make_frame(s.approach, an.result["bbox"])
        assert lo <= ocl3d.steep_share(an, fr, o.feature_ids) <= hi


@needs_ocl
def test_bowl_gets_z_level_pass_without_gouge(part_bowl):
    an, plan, paths = build(part_bowl)
    s, o = ball_op(plan)
    pa = paths[o.id]
    assert any("Z-level" in w for w in pa.warnings)
    flat_z = [round(m["p"][0][2], 3) for m in pa.moves if m["k"] == "feed" and len(m["p"]) > 3
              and abs(m["p"][0][2] - m["p"][-1][2]) < 1e-6 and len({round(q[2], 6) for q in m["p"]}) == 1]
    levels = sorted(set(flat_z))
    assert len(levels) >= 5
    gaps = np.diff(levels)
    assert gaps.max() <= o.params.ae + 1e-3                 # stepdown ≤ stepover → same scallop on walls
    rep, _ = stocksim.simulate_setup(an, plan, s.model_copy(update={"operations": [o]}), paths, cell=0.25)
    assert rep["gouges"]["count"] == 0


@needs_ocl
def test_shallow_dish_has_no_z_level_pass(part_dish):
    _, plan, paths = build(part_dish)
    _, o = ball_op(plan)
    assert not any("Z-level" in w for w in paths[o.id].warnings)
