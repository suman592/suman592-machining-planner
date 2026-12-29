"""Job setup: stock models, dovetail, WCS axes and origins, clampings, MCS register, stock ops, carry-over."""
import math
import re
from types import SimpleNamespace

import numpy as np
import pytest
from conftest import box, cut, write_step
from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML

from mplanner import camgeo, camplan, catalog, ctdata, jobsetup, post, stocksim
from mplanner.camrun import CamRun
from mplanner.jobsetup import Dovetail, JobSetup, Pick, SetupError, StockDef, WcsDef
from mplanner.pipeline import analyze


@pytest.fixture(autouse=True)
def data():
    catalog.set_data(ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML), ctdata.parse_guide(GUIDE_HTML))
    yield
    catalog.set_data(None, None)


def load(path):
    return analyze(path.read_bytes(), path.name, material_subgroup="P.1.2")


@pytest.fixture
def pk(part_deep_pocket):
    return load(part_deep_pocket)


def stock(an, approach=None, **kw):
    return jobsetup.build_stock(StockDef(**kw), an, jobsetup.axes_of(
        WcsDef(), approach or an.result["setups"][0]["approach"], an))


def m3():
    return camplan.machines()["vmc_bt40_3ax"]


def m5():
    return camplan.machines()["vmc_hsk63_5ax"]


# ---------------- stock ----------------
def test_default_stock_is_the_part_box(pk):
    s = stock(pk)
    assert s.plain and s.volume >= s.part_volume
    assert sorted(v for k, v in s.dims.items()) == pytest.approx(sorted(pk.result["size"]), abs=0.05)


def test_relative_box_offsets_all_sides_and_round_up(pk):
    a, b = stock(pk).dims, stock(pk, offset_mode="all", xn=1, xp=2, yn=3, yp=4, top=5, bottom=6).dims
    assert [b[k] - a[k] for k in "xyz"] == pytest.approx([3, 7, 11], abs=1e-3)
    c = stock(pk, offset_mode="simple", sides=5, top=5, bottom=5, round_up=10).dims
    assert all(abs(c[k] / 10 - round(c[k] / 10)) < 1e-6 and c[k] >= a[k] + 10 - 1e-6 for k in "xyz")


def test_fixed_box_must_contain_the_part(pk):
    d = stock(pk).dims
    ok = stock(pk, mode="fixed_box", width=d["x"] + 10, depth=d["y"] + 10, height=d["z"] + 4, pos_z="max", off_z=1)
    assert ok.dims["x"] == pytest.approx(d["x"] + 10)
    fr = camgeo.make_frame(pk.result["setups"][0]["approach"], pk.result["bbox"])
    assert ok.top_above(fr) == pytest.approx(1, abs=1e-3)
    with pytest.raises(SetupError, match="smaller than the part"):
        stock(pk, mode="fixed_box", width=5, depth=100, height=100)
    with pytest.raises(SetupError, match="sticks out"):
        stock(pk, mode="fixed_box", width=d["x"] + 2, depth=d["y"] + 2, height=d["z"] + 2, off_x=5)
    with pytest.raises(SetupError, match="Enter the stock"):
        stock(pk, mode="fixed_box")


@pytest.mark.parametrize("axis", ["X", "Y", "Z"])
def test_cylinder_contains_the_part(pk, axis):
    s = stock(pk, mode="relative_cylinder", axis=axis, sides=2, top=1, bottom=3)
    assert jobsetup._outside(pk.shape, s.shape) < 0.5
    with pytest.raises(SetupError, match="smaller than the part needs"):
        stock(pk, mode="fixed_cylinder", axis=axis, diameter=10, length=500)


def test_tube_needs_a_free_centre(pk, tmp_path):
    with pytest.raises(SetupError, match="bore does not clear"):
        stock(pk, mode="fixed_tube", diameter=300, inner_diameter=40, length=300)
    ring = load(write_step(cut(box(0, 0, 0, 60, 10, 60), box(15, -1, 15, 30, 12, 30)), tmp_path / "r.step"))
    s = stock(ring, [0, 1, 0], mode="fixed_tube", axis="Z", diameter=100, inner_diameter=20, length=12)
    assert s.dims["inner_dia"] == 20 and jobsetup._outside(ring.shape, s.shape) < 0.5


def test_contour_stock_follows_the_outline(tmp_path):
    """L-shaped plate: a contour casting is much smaller than the box, and the part is inside it."""
    el = load(write_step(cut(box(0, 0, 0, 80, 12, 80), box(30, -1, 30, 60, 14, 60)), tmp_path / "l.step"))
    s = stock(el, [0, 1, 0], mode="contour", sides=3, top=1, bottom=1)
    b = stock(el, [0, 1, 0], offset_mode="simple", sides=3, top=1, bottom=1)
    assert s.volume < 0.8 * b.volume
    assert jobsetup._outside(el.shape, s.shape) < 0.5
    assert s.dims["x"] == pytest.approx(b.dims["x"], abs=0.2)


def test_dovetail_base_below_the_stock(pk):
    base = stock(pk, offset_mode="simple", bottom=3)
    s = stock(pk, offset_mode="simple", bottom=3, dovetail=Dovetail(on=True, width=20, height=4, angle=60, along="X"))
    neck = 20 - 2 * 4 / math.tan(math.radians(60))
    assert s.dims["dovetail"]["neck"] == pytest.approx(neck, abs=0.01)
    assert s.volume - base.volume == pytest.approx((20 + neck) / 2 * 4 * s.dims["dovetail"]["length"], rel=1e-3)
    R = s.R
    assert base.bounds(R)[0][2] - s.bounds(R)[0][2] == pytest.approx(4, abs=1e-3)       # grows downwards only
    with pytest.raises(SetupError, match="neck"):
        stock(pk, dovetail=Dovetail(on=True, width=5, height=6, angle=45))
    assert any("bottom allowance" in w for w in stock(pk, dovetail=Dovetail(on=True)).warnings)


def test_solid_stock_is_checked_against_the_part(pk):
    b = pk.result["bbox"]
    blank = box(b[0] - 2, b[1] - 2, b[2] - 2, b[3] - b[0] + 4, b[4] - b[1] + 4, b[5] - b[2] + 4)
    R = np.eye(3)
    s = jobsetup.build_stock(StockDef(mode="solid"), pk, R, blank)
    assert not s.warnings
    moved = jobsetup.build_stock(StockDef(mode="solid", off_x=10), pk, R, blank)
    assert any("outside the stock" in w for w in moved.warnings)
    away = box(500, 500, 500, b[3] - b[0] + 4, b[4] - b[1] + 4, b[5] - b[2] + 4)
    assert not jobsetup.build_stock(StockDef(mode="solid", align="center"), pk, R, away).warnings
    with pytest.raises(SetupError, match="Upload"):
        jobsetup.build_stock(StockDef(mode="solid"), pk, R)


# ---------------- axes ----------------
@pytest.mark.parametrize("o,a,b", [("zx", "+Z", "+X"), ("zx", "-Y", "+Z"), ("zy", "+X", "-Z"), ("xy", "+Y", "+Z")])
def test_axes_are_right_handed_and_follow_the_picks(pk, o, a, b):
    d = WcsDef(orientation=o, **{o[0]: Pick(value=a), o[1]: Pick(value=b)})
    for fz in (False, True):
        for fx in (False, True):
            R = jobsetup.axes_of(d.model_copy(update={"flip_z": fz, "flip_x": fx}), [0, 0, 1], pk)
            assert np.linalg.det(R) == pytest.approx(1) and np.allclose(R @ R.T, np.eye(3))
    R = jobsetup.axes_of(d, [0, 0, 1], pk)
    assert np.allclose(R["xyz".index(o[0])], jobsetup.AXES[a]) and np.allclose(R["xyz".index(o[1])], jobsetup.AXES[b])


def test_bad_picks_are_explained(pk):
    with pytest.raises(SetupError, match="parallel"):
        jobsetup.axes_of(WcsDef(orientation="zx", z=Pick(value="+Z"), x=Pick(value="-Z")), [0, 0, 1], pk)
    with pytest.raises(SetupError, match="Pick the X"):
        jobsetup.axes_of(WcsDef(orientation="zx", z=Pick(value="+Z")), [0, 0, 1], pk)
    with pytest.raises(SetupError, match="does not exist"):
        jobsetup.axes_of(WcsDef(orientation="zx", z=Pick(type="face", value=9999), x=Pick(value="+X")), [0, 0, 1], pk)
    with pytest.raises(ValueError, match="G54"):
        WcsDef(code="G53")


# ---------------- datums ----------------
SETUPS = [{"id": "OP10", "approach": [0, 1, 0]}, {"id": "OP20", "approach": [0, -1, 0]},
          {"id": "OP30", "approach": [0, math.cos(math.radians(30)), math.sin(math.radians(30))]}]


def datums(an, cfg, machine, setups=SETUPS):
    return jobsetup.resolve(cfg, an, machine, setups)


def test_default_datum_equals_the_toolpath_frame(pk):
    r = datums(pk, None, m3())
    for sid in ("OP10", "OP20"):
        d = r.datums[sid]
        assert d.direct and np.allclose(d.program([[1.0, 2.0, 3.0]]), [[1, 2, 3]], atol=1e-6)


def test_stock_corner_origin_moves_the_program(pk):
    cfg = JobSetup(stock=StockDef(offset_mode="all", xn=5, xp=5, yn=5, yp=5, top=2, bottom=5))
    d = datums(pk, cfg, m3()).datums["OP10"]
    assert np.allclose(d.program([0, 0, 0]), [5, 5, -2], atol=1e-3) and d.z_part_top == pytest.approx(-2, abs=1e-3)
    d2 = datums(pk, cfg, m3()).datums["OP20"]
    assert d2.z_part_top == pytest.approx(0, abs=1e-3)               # later clampings: on the machined part


def test_register_codes_are_unique_beyond_six_clampings(pk):
    many = [{"id": f"OP{k}0", "approach": a} for k, a in enumerate(
        [[0, 1, 0], [0, -1, 0], [1, 0, 0], [-1, 0, 0], [0, 0, 1], [0, 0, -1], [0, .8, .6], [0, -.8, .6]], 1)]
    codes = [d.code for d in datums(pk, None, m3(), many).datums.values()]
    assert len(set(codes)) == 8 and codes[6:] == ["G54.1 P1", "G54.1 P2"]


def test_user_code_is_kept_and_not_given_twice(pk):
    r = datums(pk, JobSetup(wcs={"OP20": WcsDef(code="G54")}), m3())
    assert r.datums["OP20"].code == "G54" and r.datums["OP10"].code == "G55"
    clash = datums(pk, JobSetup(wcs={"OP10": WcsDef(code="G57"), "OP20": WcsDef(code="G57")}), m3())
    assert any("also used by" in c["msg"] for c in clash.datums["OP20"].checks)


def test_tilted_setup_shares_the_clamping_on_5_axis_only(pk):
    d = datums(pk, None, m5()).datums["OP30"]
    assert d.base == "OP10" and not d.direct and d.tool_angle == pytest.approx(30, abs=1e-3)
    d3 = datums(pk, None, m3()).datums["OP30"]
    assert d3.base == "OP30" and d3.direct
    own = datums(pk, JobSetup(wcs={"OP30": WcsDef(base="own")}), m5()).datums["OP30"]
    assert own.direct and own.base == "OP30"


def test_wrong_z_axis_on_3_axis_is_an_error(pk):
    r = datums(pk, JobSetup(wcs={"OP10": WcsDef(orientation="zx", z=Pick(value="+Z"), x=Pick(value="+X"))}), m3())
    assert any(c["sev"] == "error" and "cannot tilt" in c["msg"] for c in r.datums["OP10"].checks)


def test_mcs_register_is_checked_against_the_travel(pk):
    ok = datums(pk, None, m3()).datums["OP10"]
    assert not ok.checks and all(-t <= v <= 0 for v, t in zip(ok.register[:2], m3().travel))
    bad = datums(pk, JobSetup(wcs={"OP10": WcsDef(mcs=(-5, -200, -500))}), m3()).datums["OP10"]
    assert any("outside the travel" in c["msg"] for c in bad.checks)


def rot(i, j, k):
    """Fanuc G68.2: Z by I, then X by J, then Z by K."""
    def rz(a):
        c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
        return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])

    def rx(a):
        c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
        return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])
    return rz(i) @ rx(j) @ rz(k)


@pytest.mark.parametrize("a", [[0, .8, .6], [.6, .8, 0], [.48, .8, -.36], [0, .8, -.6]])
def test_g682_line_puts_every_point_where_the_toolpath_wants_it(pk, a):
    """Program point → G68.2 plane → WCS → model must give the toolpath frame's own model point."""
    setups = [SETUPS[0], {"id": "OP30", "approach": a}]
    cfg = JobSetup(stock=StockDef(offset_mode="simple", sides=4, top=3, bottom=2))
    d = datums(pk, cfg, m5(), setups).datums["OP30"]
    s = camplan.SetupPlan(id="OP30", name="Tilted", approach=a, tilt_deg=30, operations=[camplan.Operation(
        id="OP30-01", setup_id="OP30", kind="drill", strategy="d", feature_ids=[], params=camplan.Params(
            vc=50, n=1000, vf=100, depth=5), tool=camplan.ToolRef(t=1, tool_id="T", type="drill", dia=5))])
    pa = camgeo.OpPath("OP30-01")
    pa.cycle = {"g": 81, "points": [[1.0, 2.0, 0.0, -5.0]], "q": None, "r": 2.0}
    plan = camplan.MachiningPlan(part="p", material={}, machine=m5(), setups=[s])
    g = post.program(plan, s, {"OP30-01": pa}, pk.result["bbox"], datum=d)
    lines = g.splitlines()
    i = next(n for n, ln in enumerate(lines) if ln.startswith("G68.2"))
    assert lines[i - 1].endswith(d.code) and lines[i + 1] == "G53.1" and "G69" in lines      # WCS active before the plane
    v = {k: float(x) for k, x in re.findall(r"([XYZIJK])(-?[\d.]+)", lines[i])}
    M = rot(v["I"], v["J"], v["K"])
    q = np.array([1.0, 2.0, -5.0])
    wcs = np.array([v["X"], v["Y"], v["Z"]]) + M @ q
    assert np.allclose(wcs @ d.R + d.origin, d.frame.model(q), atol=2e-3)
    assert post.verify(g, m5(), z_top=d.z_part_top)["ok"]


# ---------------- simulation ----------------
def run(an, machine="vmc_bt40_3ax", solid=None, **cfg):
    r = CamRun(machine, True, False, "", setup=JobSetup(**cfg), solid=solid)
    r.run(an)
    assert r.status == "done", r.error
    return r


def test_plain_stock_adds_no_operations(pk):
    r = run(pk)
    assert not any(o.kind.startswith("stock_") for s in r.plan.setups for o in s.operations)
    assert r.summary()["stock"]["plain"]


def test_allowance_is_faced_and_contoured_away(pk):
    r = run(pk, stock=StockDef(offset_mode="simple", sides=5, top=3, bottom=6))
    s = r.summary()
    kinds = [o.kind for o in r.plan.setups[0].operations]
    assert kinds[:2] == ["stock_face", "stock_contour"]
    assert len(r.plan.setups) >= 2 and any("Turn over" in x.name for x in r.plan.setups)
    assert s["totals"]["sim_errors"] == 0, [(x["id"], x["sim"]["gouges"], x["sim"]["rapid_hits"]) for x in s["setups"]]
    st = r.job.stock
    left = r.maps[r.plan.setups[-1].id]
    assert "stock_contour" in [o.kind for o in r.plan.setups[-1].operations]        # the ring the first cutter could not reach
    assert left[2].max() < 0.05                                       # nothing above the part after turning over
    total = sum(x["sim"]["removed_cm3"] for x in s["setups"])
    assert total == pytest.approx((st.volume - st.part_volume) / 1000, rel=0.025)


def test_material_removed_once_is_not_there_again(part_deep_pocket):
    """The same setup run twice: the second one has nothing left to cut."""
    an = load(part_deep_pocket)
    r = run(an)
    s = r.plan.setups[0]
    rep, _ = stocksim.simulate_setup(an, r.plan, s, r.paths, keep=True, job=r.job, prior=[r.maps[s.id]])
    assert rep["removed_cm3"] < 0.02 * max(r.sim[s.id]["removed_cm3"], 0.1)


def test_carry_over_can_be_switched_off(pk):
    a = run(pk, stock=StockDef(offset_mode="simple", sides=5, top=3, bottom=6), carry_over=False)
    b = run(pk, stock=StockDef(offset_mode="simple", sides=5, top=3, bottom=6))
    k = a.plan.setups[-1].id
    assert a.sim[k]["removed_cm3"] >= b.sim[k]["removed_cm3"] - 1e-6
    assert "earlier setups removed" not in a.sim[k]["start"] and "earlier setups removed" in b.sim[k]["start"]


def test_rapids_are_lifted_over_raw_stock(pk):
    r = run(pk, stock=StockDef(offset_mode="simple", sides=2, top=12, bottom=2), stock_ops=False)
    assert all(not x["rapid_hits"] for x in r.sim.values())
    s = r.plan.setups[0]
    tall = [r.paths[o.id].clear for o in s.operations if o.id in r.paths and (r.paths[o.id].moves or r.paths[o.id].cycle)]
    assert tall and tall[0] >= 12 + 5 - 0.1


def test_edit_updates_following_setups(pk):
    r = run(pk, stock=StockDef(offset_mode="simple", sides=5, top=3, bottom=6))
    o = r.plan.setups[0].operations[0]
    before = dict(r.programs)
    r.edit_op(pk, o.id, {"vc": 100, "fz": 0.05, "ap": 1.0})
    assert r.programs[r.plan.setups[0].id] != before[r.plan.setups[0].id]
    assert r.summary()["totals"]["sim_errors"] == 0


def test_dovetail_part_from_casting_contour(pk):
    r = run(pk, stock=StockDef(mode="contour", sides=3, top=2, bottom=4, dovetail=Dovetail(on=True, width=25, height=5)))
    s = r.summary()
    assert "dovetail" in s["stock"]["label"] and s["totals"]["sim_errors"] == 0
    assert any("dovetail" in n for n in s["notes"])


def test_program_header_names_the_datum_and_the_readme_the_stock(pk):
    r = run(pk, stock=StockDef(offset_mode="simple", sides=5, top=3, bottom=6))
    g = next(iter(r.programs.values()))
    assert "ORIGIN = STOCK BOX FRONT-LEFT, TOP" in g and "REGISTER" in g
    assert all(ord(c) < 127 for c in g)
    import io
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(r.gcode_zip("p")))
    assert "Stock: Relative size box" in z.read("README.txt").decode()


def test_skipped_roughing_is_flagged():
    from mplanner.camrun import CamRun as C
    r = C()
    op = lambda i, need: SimpleNamespace(id=i, needs_data=need, feature_ids=["F1"], kind="pocket_rough")  # noqa: E731
    s = SimpleNamespace(id="OP10", operations=[op("OP10-01", True), op("OP10-02", False)])
    r.sim = {"OP10": {"ops": {"OP10-01": {"removed_cm3": 3.2}}}}
    r.paths = {"OP10-02": object()}
    out = r._skipped_roughing(s)
    assert len(out) == 1 and "OP10-02" in out[0]["msg"]
