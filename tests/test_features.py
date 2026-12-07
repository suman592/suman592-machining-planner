import pytest

from mplanner.drawing import Callouts
from mplanner.features import analyze_features
from mplanner.geometry import load_shape


def feats(path, callouts=None):
    return analyze_features(load_shape(path), callouts or Callouts())


def of_kind(fs, kind):
    return [f for f in fs if f.kind == kind]


def test_thru_hole(part_thru_hole):
    holes = of_kind(feats(part_thru_hole), "hole")
    assert len(holes) == 1
    h = holes[0]
    assert h.dims["diameter"] == pytest.approx(3.30, abs=1e-3)
    assert h.dims["through"] is True
    assert h.dims["length"] == pytest.approx(10.0, abs=0.01)
    assert h.qty == 1


def test_counterbore_chain(part_counterbore):
    holes = of_kind(feats(part_counterbore), "hole")
    assert len(holes) == 1
    h = holes[0]
    assert h.dims["diameter"] == pytest.approx(6.5, abs=1e-3)
    assert h.dims["counterbore_diameter"] == pytest.approx(9.5, abs=1e-3)
    assert h.dims["counterbore_depth"] == pytest.approx(11.0, abs=0.01)
    assert h.approach[1] == pytest.approx(1.0, abs=1e-6)  # entered from the top (+Y)


def test_slot_width(part_slot):
    slots = of_kind(feats(part_slot), "slot")
    assert len(slots) == 1
    assert slots[0].dims["width"] == pytest.approx(1.40, abs=1e-3)


def test_oblique_hole_tilt(part_oblique):
    h = of_kind(feats(part_oblique), "hole")[0]
    assert h.dims["tilt_deg"] == pytest.approx(30.0, abs=0.1)


def test_thread_from_drawing_callout(tmp_path):
    from conftest import box, cut, cyl, write_step
    p = write_step(cut(box(0, 0, 0, 20, 10, 20), cyl((10, -1, 10), (0, 1, 0), 2.5, 12)), tmp_path / "m6.step")
    holes = of_kind(feats(p, Callouts(threads={"M6"})), "hole")
    assert holes[0].dims["thread"] == "M6"


def test_toleranced_diameter_is_not_a_thread(part_thru_hole):
    h = of_kind(feats(part_thru_hole, Callouts(threads={"M4"}, toleranced={3.30})), "hole")[0]
    assert h.dims.get("thread") is None
    assert h.dims["toleranced"] is True


def test_pocket_floor_depth(part_pocket):
    floors = of_kind(feats(part_pocket), "floor")
    assert len(floors) == 1
    assert floors[0].dims["depth"] == pytest.approx(3.7, abs=1e-3)


def test_undercut_found_in_tslot(part_undercut):
    ucs = of_kind(feats(part_undercut), "undercut")
    assert ucs, "the T-slot roof faces hidden under the neck must be flagged"
    assert any(abs(f.dims["height"] - 2.0) < 0.01 for f in ucs)


def test_shallow_engraving_is_marking(tmp_path):
    from conftest import box, cut, write_step
    # three 0.2 deep, 0.3 wide engraved strokes on the top face
    s = cut(box(0, 0, 0, 30, 10, 30), box(5, 9.8, 5, 0.3, 1, 10), box(8, 9.8, 5, 0.3, 1, 10), box(11, 9.8, 5, 0.3, 1, 10))
    fs = feats(write_step(s, tmp_path / "eng.step"))
    assert not of_kind(fs, "slot")
    assert of_kind(fs, "marking")
