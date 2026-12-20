"""Tool-pass simulation engine (woven in from the toolpass-simulation skill): Numba kernels match the skill's C
kernels, every generated program passes the independent verification, and the page renders."""
import importlib
import shutil
import sys
from pathlib import Path

import pytest

from mplanner.toolpass import engine

JOB = {"title": "Rectangular pocket test", "material": {"name": "42CrMo4 280 HB", "kc11": 2000, "mc": 0.25},
       "profile": {"type": "rect", "width": 20, "height": 16, "corner_r": 4}, "hole_d": 10, "depth": 8, "rpm": 6000,
       "tools": {"A": {"label": "Ø6 Z4", "d": 6, "z": 4, "helix": 38, "flute": 13, "shank": 6, "stickout": 18}},
       "strategies": {"dyn": {"label": "Dynamic", "type": "dynamic", "levels": 1, "ae": 0.6, "fz": 0.05,
                              "corner_feed": {"arc": 55, "factor": 0.5}, "prog": 4000},
                      "hel": {"label": "Helical ramp", "type": "helical", "pitch": 1.0, "fz": 0.04, "prog": 5000}},
       "recommended": ["dyn", "A"], "baseline": ["hel", "A"]}


@pytest.fixture(scope="module")
def built():
    J = engine.Job(JOB)
    return J, engine.build(J)


def test_every_program_is_verified_and_the_data_are_complete(built):
    J, out = built
    assert out["fails"] == 0, [r["summary"] for r in out["report"] if not r["verified"]]
    assert set(out["nc"]) == {"dyn_A", "hel_A"} and out["files"]["dyn_A"] == "O4004.NC"
    d = out["data"]
    assert {"meta", "cases", "nc", "fe", "tool", "outer", "profile"} <= set(d)
    r = d["cases"]["dyn_A"]["res"]
    assert r["t"] > 0 and r["Fpk"] > 0 and 0 < r["vm"] < 4000 and r["vol"] > 0
    assert d["fe"]["dyn_A"]["max"] > 0
    prog = out["nc"]["dyn_A"]
    assert prog.startswith("%\nO4004") and "M30" in prog and "G43 H01" in prog


def test_removed_volume_matches_the_pocket(built):
    J, out = built
    want = (J.prof.area - J.hole.area) * JOB["depth"]       # the drilled hole is already empty
    got = out["data"]["cases"]["dyn_A"]["res"]["vol"]
    assert got == pytest.approx(want, rel=0.03)


def test_page_renders_with_fetched_or_inlined_data(built, tmp_path):
    _, out = built
    page = engine.render(out["data"], data_url="data")
    assert 'fetch("data"' in page and "/vendor/three.min.js" in page and "cdnjs" not in page
    three = Path(__file__).parents[1] / "web" / "vendor" / "three.min.js"
    offline = engine.render(out["data"], three_src=str(three))
    assert 'id="simdata"' in offline and "cdnjs" not in offline and len(offline) > 500_000


def test_outside_scope_is_an_error_not_a_crash():
    bad = dict(JOB, tools={"A": dict(JOB["tools"]["A"], d=12)})                  # cutter wider than the hole
    with pytest.raises(engine.ToolpassError):
        engine.Job(bad)
    with pytest.raises(engine.ToolpassError):
        engine.Job(dict(JOB, hole_d=30))                                             # hole outside the profile


def test_sweep_stays_at_or_below_the_catalogue_feed():
    J = engine.Job(JOB)
    rows = engine.sweep(J, "dyn", "A", grid=[dict(levels=1, ae=0.5, fz=0.05), dict(levels=2, ae=0.6, fz=0.06)],
                        fz_max=0.05)
    assert len(rows) == 1 and rows[0][5]["fz"] == 0.05


@pytest.mark.skipif(shutil.which("gcc") is None, reason="needs gcc to build the skill's original C kernels")
def test_numba_port_matches_the_skills_c_engine(built, tmp_path):
    ref_dir = Path(__file__).parent / "toolpass_ref"
    sys.path[:0] = [str(ref_dir), str(Path(engine.__file__).parent)]
    try:
        ref = importlib.import_module("millsim")
        import json
        jf = tmp_path / "job.json"
        jf.write_text(json.dumps(JOB))
        R = ref.Job(str(jf))
        J, out = built
        for sk in ("dyn", "hel"):
            txt = ref.program(R, sk, "A")
            assert txt == out["nc"][f"{sk}_A"]                                    # same program, line for line
            a = ref.simulate(R, txt, sk, "A")["res"]
            b = out["data"]["cases"][f"{sk}_A"]["res"]
            for k in ("t", "Fpk", "vm", "wall", "vol", "tip"):
                assert b[k] == pytest.approx(a[k], rel=0.01, abs=0.5), (sk, k)
    finally:
        sys.path[:] = [p for p in sys.path if p not in (str(ref_dir), str(Path(engine.__file__).parent))]
        sys.modules.pop("millsim", None)


def test_long_titles_keep_comments_closed():
    """The skill cut the header comment at 78 characters, dropping its ')' and failing its own verification."""
    J = engine.Job(dict(JOB, title="A very long job title " * 6, material=dict(JOB["material"], name="X" * 70)))
    txt = engine.program(J, "dyn", "A")
    assert all(ln.count("(") == ln.count(")") and len(ln) <= 80 for ln in txt.split("\n"))
    assert not engine.nc_reader.run(txt)[1]


def test_search_never_rounds_fz_above_the_catalogue():
    J = engine.Job(JOB)
    rows = engine.sweep(J, "dyn", "A", grid=[dict(levels=1, ae=0.6, fz=0.0476)], fz_max=0.0476)
    assert rows and rows[0][5]["fz"] <= 0.0476
