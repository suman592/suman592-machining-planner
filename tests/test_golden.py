"""Regression against the two parts verified by hand (kept out of git)."""
import time

import pytest
from conftest import golden

from mplanner.drawing import read_drawing
from mplanner.features import analyze_features
from mplanner.geometry import load_shape

pytestmark = pytest.mark.golden


def analyse(name):
    shape = load_shape(golden(name + ".step"))
    drawing = read_drawing(golden(name + ".pdf").read_bytes())
    t0 = time.time()
    fs = analyze_features(shape, drawing.callouts)
    return fs, time.time() - t0


def qty(fs, kind, **dims):
    n = 0
    for f in fs:
        if f.kind != kind:
            continue
        if all(abs(f.dims.get(k, -1) - v) < 0.011 if isinstance(v, float) else f.dims.get(k) == v for k, v in dims.items()):
            n += f.qty
    return n


@pytest.fixture(scope="module")
def cutting_block():
    return analyse("MF-AAXD00A")


@pytest.fixture(scope="module")
def tibial_tray():
    return analyse("MF-CBX400A")


def test_cb_five_pin_holes(cutting_block):
    assert qty(cutting_block[0], "hole", diameter=3.30) == 5


def test_cb_counterbored_holes(cutting_block):
    assert qty(cutting_block[0], "hole", diameter=6.50, counterbore_diameter=9.50, counterbore_depth=11.0) == 2


def test_cb_m6_thread(cutting_block):
    assert qty(cutting_block[0], "hole", thread="M6") == 1


def test_cb_five_saw_slots(cutting_block):
    assert len([f for f in cutting_block[0] if f.kind == "slot" and abs(f.dims["width"] - 1.40) < 0.01]) == 5


def test_cb_windows(cutting_block):
    assert len([f for f in cutting_block[0] if f.kind == "slot" and abs(f.dims["width"] - 3.30) < 0.01]) >= 1


def test_tt_six_pin_holes(tibial_tray):
    assert qty(tibial_tray[0], "hole", diameter=3.30) == 6


def test_tt_two_holes_square_to_datum_b(tibial_tray):
    hs = [f for f in tibial_tray[0] if f.kind == "hole" and abs(f.dims["diameter"] - 4.0) < 0.01]
    assert sum(h.qty for h in hs) == 2
    assert all(abs(h.dims["tilt_deg"] - 3.0) < 0.1 for h in hs)


def test_tt_inclined_floor_3deg(tibial_tray):
    assert any(f.kind == "inclined_floor" and abs(f.dims["angle_deg"] - 3.0) < 0.1 for f in tibial_tray[0])


def test_tt_undercut_lip(tibial_tray):
    assert any(f.kind == "undercut" and abs(f.dims["height"] - 2.03) < 0.02 for f in tibial_tray[0])


def test_tt_taper(tibial_tray):
    assert any(f.kind == "taper" and abs(f.dims["included_deg"] - 7.0) < 0.2 for f in tibial_tray[0])


def test_speed_budget(cutting_block, tibial_tray):
    assert cutting_block[1] < 15 and tibial_tray[1] < 15


def test_cb_marking_is_grouped_not_slots(cutting_block):
    fs = cutting_block[0]
    assert len([f for f in fs if f.kind == "slot"]) <= 15
    assert any(f.kind == "marking" for f in fs)


def test_drawings_resolve_material_and_callouts():
    for name, tol in (("MF-AAXD00A", {3.30, 6.50, 1.40}), ("MF-CBX400A", {3.30, 4.0})):
        d = read_drawing(golden(name + ".pdf").read_bytes())
        assert d.material.subgroup == "P.4.2" and d.material.hardness_hrc == (40, 44)
        assert tol <= d.callouts.toleranced
