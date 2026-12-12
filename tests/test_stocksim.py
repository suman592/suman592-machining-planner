"""Stock-removal simulation (height map per setup): removal, rest stock, gouges, rapids into stock, engagement."""
import copy

import numpy as np
import pytest

from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
from mplanner import camgeo, camplan, catalog, ctdata, stocksim
from mplanner.pipeline import analyze


@pytest.fixture(autouse=True)
def data():
    catalog.set_data(ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML), ctdata.parse_guide(GUIDE_HTML))
    yield
    catalog.set_data(None, None)


def build(path, dynamic=False):
    an = analyze(path.read_bytes(), path.name, material_subgroup="P.1.2")
    plan = camplan.build_plan(an.result, prefer_dynamic=dynamic)
    return an, plan, camgeo.generate(an, plan)


def setup_of(plan, kind):
    return next(s for s in plan.setups if any(o.kind == kind for o in s.operations))


def at(grid, h, x, y):
    i, j = grid.index(x, y)
    return float(h[j, i])


# ---------------- tool shapes ----------------
def test_profiles_flat_ball_bull_drill():
    flat = stocksim.ToolShape.of(dia=10, corner_r=0, kind="endmill")
    ball = stocksim.ToolShape.of(dia=10, corner_r=5, kind="ball")
    bull = stocksim.ToolShape.of(dia=10, corner_r=1, kind="endmill")
    drill = stocksim.ToolShape.of(dia=10, corner_r=0, kind="drill", tip_deg=140)
    r = np.array([0.0, 3.0, 4.5, 5.0])
    assert np.allclose(flat.dz(r), 0)
    assert np.allclose(ball.dz(r), 5 - np.sqrt(25 - r ** 2))
    assert bull.dz(np.array([0.0, 4.0]))[1] == pytest.approx(0) and bull.dz(np.array([5.0]))[0] == pytest.approx(1)
    assert drill.dz(np.array([5.0]))[0] == pytest.approx(5 / np.tan(np.radians(70)))


def test_shape_from_tool_type_text():
    assert stocksim.ToolShape.from_ref(camplan.ToolRef(t=1, tool_id="a", type="SC drill to size", dia=8)).kind == "drill"
    assert stocksim.ToolShape.from_ref(camplan.ToolRef(t=1, tool_id="a", type="Spot drill 90°", dia=6)).tip_deg == 90
    assert stocksim.ToolShape.from_ref(camplan.ToolRef(t=1, tool_id="a", type="Ball nose end mill", dia=6)).corner_r == 3


# ---------------- part height map ----------------
def test_part_heightfield_of_deep_pocket(part_deep_pocket):
    an, plan, _ = build(part_deep_pocket)
    s = setup_of(plan, "pocket_rough")
    g, part = stocksim.part_heightfield(an, camgeo.make_frame(s.approach, an.result["bbox"]), cell=0.5)
    assert at(g, part, 30, 30) == pytest.approx(-15, abs=0.05)        # pocket floor
    assert at(g, part, 5, 5) == pytest.approx(0, abs=0.05)            # top face
    assert g.z_bottom == pytest.approx(-25, abs=0.05)


# ---------------- removal, rest, gouge, rapid ----------------
def test_pocket_rough_removes_to_stock_without_gouge(part_deep_pocket):
    an, plan, paths = build(part_deep_pocket)
    s = setup_of(plan, "pocket_rough")
    o = next(o for o in s.operations if o.kind == "pocket_rough")
    rough_only = s.model_copy(update={"operations": [o]})
    rep, st = stocksim.simulate_setup(an, plan, rough_only, paths, cell=0.5, keep=True)
    full, _ = stocksim.simulate_setup(an, plan, s, paths, cell=0.5)
    assert full["gouges"]["count"] == 0 and full["rapid_hits"] == []
    assert at(st.grid, st.h, 30, 30) == pytest.approx(-15 + o.params.stock_z, abs=0.05)
    assert at(st.grid, st.h, 5, 5) == pytest.approx(0, abs=0.01)     # outside the pocket: untouched
    assert rep["gouges"]["count"] == 0 and rep["rapid_hits"] == []
    assert rep["removed_cm3"] > 0.8 * 4 * 4 * 1.5                     # ≈ 40×40×15 mm pocket
    assert rep["ops"][o.id]["removed_cm3"] > 0


def test_injected_gouge_is_found_and_attributed(part_deep_pocket):
    an, plan, paths = build(part_deep_pocket)
    s = setup_of(plan, "pocket_rough")
    o = next(o for o in s.operations if o.kind == "pocket_rough")
    bad = copy.deepcopy(paths)
    pa = bad[o.id]
    mv = next(m for m in pa.moves if m["k"] == "feed" and min(p[2] for p in m["p"]) < -14)
    for p in mv["p"]:
        p[2] -= 1.0                                                   # 1 mm below the planned floor
    rep, _ = stocksim.simulate_setup(an, plan, s.model_copy(update={"operations": [o]}), bad, cell=0.5)
    g = rep["gouges"]
    assert g["count"] > 0 and g["max_depth"] == pytest.approx(1.0 - o.params.stock_z, abs=0.06)
    assert g["worst"][0]["op"] == o.id


def test_rapid_through_material_is_flagged(part_deep_pocket):
    an, plan, paths = build(part_deep_pocket)
    s = setup_of(plan, "pocket_rough")
    o = s.operations[0]
    bad = copy.deepcopy(paths)
    bad[o.id].moves.insert(0, {"k": "rapid", "p": [[2, 2, 5], [2, 2, -3], [55, 2, -3]]})
    rep, _ = stocksim.simulate_setup(an, plan, s, bad, cell=0.5)
    assert rep["rapid_hits"] and rep["rapid_hits"][0]["op"] == o.id
    assert rep["rapid_hits"][0]["depth"] == pytest.approx(3, abs=0.1)


def test_through_hole_drill_stops_at_stock_bottom(part_thru_hole):
    an, plan, paths = build(part_thru_hole)
    for s in plan.setups:
        rep, _ = stocksim.simulate_setup(an, plan, s, paths, cell=0.25)
        assert rep["gouges"]["count"] == 0


# ---------------- engagement ----------------
def test_engagement_full_slot_and_side_cut():
    g = stocksim.Grid(x0=0, y0=0, cell=0.25, nx=240, ny=160, z_bottom=-20)
    st = stocksim.Stock(g, part=np.full((g.ny, g.nx), -20.0))
    tool = stocksim.ToolShape.of(dia=10, corner_r=0, kind="endmill")
    eng_slot = st.cut([[0, 20, -2], [60, 20, -2]], tool, "slot")          # full slot through fresh stock
    assert np.median(eng_slot[5:-5]) == pytest.approx(1.0, abs=0.05)
    eng_side = st.cut([[0, 22.5, -2], [60, 22.5, -2]], tool, "side")      # next pass 2.5 mm over → ae = 2.5 mm
    assert np.median(eng_side[5:-5]) == pytest.approx(0.25, abs=0.05)
    eng_air = st.cut([[0, 20, -2], [60, 20, -2]], tool, "air")            # same slot again: cutting air
    assert np.median(eng_air[5:-5]) < 0.02


# ---------------- gouge protection in the toolpaths ----------------
def test_protect_clips_link_through_part_and_reenters(part_deep_pocket):
    an, plan, _ = build(part_deep_pocket)
    s = setup_of(plan, "pocket_rough")
    fr = camgeo.make_frame(s.approach, an.result["bbox"])
    pa = camgeo.OpPath("X")
    # a feed line at Z-5 from inside the pocket straight out through the 10 mm wall and back in
    pa.add("rapid", [[30, 30, 5], [30, 30, 2]])
    pa.add("plunge", [[30, 30, -5]])
    pa.add("feed", [[30, 30, -5], [70, 30, -5]])
    camgeo.protect(pa, an, fr, r=3.0, allow=0.0)
    cut_xy = [q for m in pa.moves if m["k"] == "feed" for q in m["p"]]
    xs = np.array([q[0] for q in cut_xy])
    assert not ((xs > 47.05) & (xs < 62.95)).any()       # nothing within r of the 50..60 wall; air beyond is allowed
    assert xs.max() == pytest.approx(70)
    assert any("part" in w.lower() for w in pa.warnings)


def test_protect_keeps_valid_paths_untouched(part_deep_pocket):
    an, plan, paths = build(part_deep_pocket)
    s = setup_of(plan, "pocket_rough")
    o = next(o for o in s.operations if o.kind == "pocket_rough")
    before = copy.deepcopy(paths[o.id].moves)
    fr = camgeo.make_frame(s.approach, an.result["bbox"])
    camgeo.protect(paths[o.id], an, fr, r=o.tool.dia / 2, allow=o.params.stock_xy)
    assert paths[o.id].moves == before


def test_hidden_hole_under_overhang_gets_no_toolpath(part_hidden_hole):
    an, plan, paths = build(part_hidden_hole)
    drills = [o for s in plan.setups for o in s.operations if o.kind in ("drill", "peck_drill", "spot")]
    assert drills
    for o in drills:
        pa = paths[o.id]
        assert not pa.cycle and not pa.moves
        assert any("not reachable" in w for w in pa.warnings)


def test_whole_part_simulates_clean(part_deep_pocket, part_step, part_deep_slot):
    for part in (part_deep_pocket, part_step, part_deep_slot):
        an, plan, paths = build(part, dynamic=True)
        for s in plan.setups:
            rep, _ = stocksim.simulate_setup(an, plan, s, paths, cell=0.25)
            assert rep["gouges"]["count"] == 0, (part.name, s.id, rep["gouges"]["worst"][:3])
            assert rep["rapid_hits"] == [], (part.name, s.id)
