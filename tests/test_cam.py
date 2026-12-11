"""M4: toolpaths from the B-rep, post-processor and G-code verifier."""
import numpy as np
import pytest

from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
from mplanner import camgeo, camplan, catalog, ctdata, post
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


def cut_pts(pa):
    return np.array([q for m in pa.moves if m["k"] != "rapid" for q in m["p"]])


def op(plan, kind):
    return next(o for s in plan.setups for o in s.operations if o.kind == kind)


def test_frame_puts_part_top_at_z0(part_deep_pocket):
    an = analyze(part_deep_pocket.read_bytes(), "p.step", material_subgroup="P.1.2")
    fr = camgeo.make_frame([0, 1, 0], an.result["bbox"])
    top = fr.local([30, 25, 30])
    assert abs(top[2]) < 0.01 and np.allclose(fr.model(fr.local([1, 2, 3])), [1, 2, 3])


def test_pocket_rough_stays_inside_walls_with_stock(part_deep_pocket):
    an, plan, paths = build(part_deep_pocket)
    o = op(plan, "pocket_rough")
    pts = cut_pts(paths[o.id])
    r, s = o.tool.dia / 2, o.params.stock_xy
    lo, hi = 10 + r + s, 50 - r - s                      # pocket 40×40 from 10 to 50 in both plan axes
    inside = pts[pts[:, 2] < -0.01]
    assert inside[:, 0].min() >= lo - 0.01 and inside[:, 0].max() <= hi + 0.01
    assert inside[:, 1].min() >= lo - 0.01 and inside[:, 1].max() <= hi + 0.01
    assert inside[:, 2].min() == pytest.approx(-15 + o.params.stock_z, abs=0.01)
    assert "helix" in " ".join(paths[o.id].warnings)


def test_rapids_never_below_part_top(part_deep_pocket):
    _, _, paths = build(part_deep_pocket)
    for pa in paths.values():
        for m in pa.moves:
            if m["k"] == "rapid" and len(m["p"]) > 1:      # p[0] is where the rapid starts (end of the last cut)
                assert min(q[2] for q in m["p"][1:]) >= -1e-6


def test_trochoid_fits_slot_width(part_deep_slot):
    an, plan, paths = build(part_deep_slot, dynamic=True)
    o = op(plan, "slot_trochoidal")
    pts = cut_pts(paths[o.id])
    deep = pts[pts[:, 2] < -0.5]
    r, s = o.tool.dia / 2, o.params.stock_xy
    assert deep[:, 0].min() >= 25 + r + s - 0.02 and deep[:, 0].max() <= 35 - r - s + 0.02


def test_drill_cycle_at_hole_centre_with_breakthrough(part_thru_hole):
    an, plan, paths = build(part_thru_hole)
    o = op(plan, "peck_drill") if any(x.kind == "peck_drill" for s in plan.setups for x in s.operations) else op(plan, "drill")
    cyc = paths[o.id].cycle
    x, y, zt, zb = cyc["points"][0]
    assert (round(x, 2), round(y, 2)) == (10.0, 10.0)
    assert zb < -10 - 0.5                                 # 10 mm plate + drill point + breakthrough


def test_program_skips_ops_without_data_and_verifies(part_thru_hole):
    an, plan, paths = build(part_thru_hole)
    s = plan.setups[0]
    g = post.program(plan, s, paths, an.result["bbox"])
    assert "SKIPPED: NEEDS CUTTING DATA" in g and "M30" in g
    # user enters drill data → the drilling ops become real G-code
    for o in s.operations:
        o.params.vc, o.params.f_rev, o.params.n, o.needs_data = 80, 0.08, 7700, False
    g = post.program(plan, s, paths, an.result["bbox"])
    assert "G83" in g or "G81" in g
    rep = post.verify(g, plan.machine, part_size=an.result["size"])
    assert rep["ok"], rep["items"]
    assert rep["stats"]["tool_changes"] >= 1 and rep["stats"]["time_min"] > 0


def test_milling_program_verifies(part_deep_pocket):
    an, plan, paths = build(part_deep_pocket)
    s = plan.setups[0]
    g = post.program(plan, s, paths, an.result["bbox"])
    rep = post.verify(g, plan.machine, part_size=an.result["size"])
    assert rep["ok"], [i for i in rep["items"] if i["sev"] == "error"][:5]
    assert "G43 H" in g and "S" in g


GOOD = """%
O1000
G21 G17 G40 G49 G80 G90
T1 M6
G0 G90 G54
X0. Y0.
G43 H1 Z5.
S5000 M3
M8
G1 Z-1. F500
X10.
G0 Z5.
M9
M5
G91 G28 Z0.
G90
M30
%
"""


@pytest.mark.parametrize("bad,expect", [
    (GOOD.replace("S5000", "S25000"), "exceeds the machine's"),
    (GOOD.replace("F500", "F50000"), "exceeds the machine's"),
    (GOOD.replace("G43 H1 Z5.", "G43 H2 Z5."), "does not match"),
    (GOOD.replace("S5000 M3\n", ""), "spindle off"),
    (GOOD.replace("G1 Z-1. F500", "G0 Z-1.\nG1 F500"), "Rapid move below the part top"),
    (GOOD.replace("M30\n", ""), "no M30"),
    (GOOD.replace("X10.", "X900."), "exceeds the machine's 850"),
    (GOOD.replace(" F500", ""), "without a feed"),
])
def test_verifier_catches_faults(bad, expect):
    m = camplan.machines()["vmc_bt40_3ax"]
    assert post.verify(GOOD, m)["ok"]
    rep = post.verify(bad, m)
    assert not rep["ok"] and any(expect.lower() in i["msg"].lower() for i in rep["items"]), rep["items"]


def test_verifier_warns_on_missing_coolant_and_unknown_code():
    m = camplan.machines()["vmc_bt40_3ax"]
    rep = post.verify(GOOD.replace("M8\n", ""), m)
    assert any("coolant" in i["msg"].lower() for i in rep["items"] if i["sev"] == "warn")
    rep = post.verify(GOOD.replace("M8\n", "M88\n"), m)
    assert any("not a coolant code" in i["msg"] for i in rep["items"])


def test_narrow_slot_cut_along_centre_line(tmp_path):
    from conftest import box, cut, write_step
    p = write_step(cut(box(0, 0, 0, 40, 20, 30), box(18, 12, -1, 4, 9, 32)), tmp_path / "slot4.step")  # 4 wide, 8 deep
    an, plan, paths = build(p)
    o = next(x for s in plan.setups for x in s.operations if x.kind == "slot")
    pts = cut_pts(paths[o.id])
    deep = pts[pts[:, 2] < -0.5]
    assert len(deep) and not any("failed" in w for w in paths[o.id].warnings)
    assert np.allclose(deep[:, 0], 20.0, atol=0.05)                 # centre line of the 18–22 slot
    assert deep[:, 2].min() == pytest.approx(-8 + o.params.stock_z, abs=0.02)
