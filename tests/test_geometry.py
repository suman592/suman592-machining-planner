import pytest

from mplanner.geometry import face_table, load_shape, ray_hit, bounding_box


def test_thru_hole_is_one_concave_full_cylinder(part_thru_hole):
    shape = load_shape(part_thru_hole)
    faces = face_table(shape)
    cyls = [f for f in faces if f.kind == "cylinder"]
    assert len(cyls) == 1
    c = cyls[0]
    assert c.radius == pytest.approx(1.65, abs=1e-4)
    assert c.concave is True
    assert c.span_deg == pytest.approx(360, abs=1)
    assert abs(c.axis[1]) == pytest.approx(1.0, abs=1e-6)


def test_planes_have_outward_normals(part_thru_hole):
    faces = face_table(load_shape(part_thru_hole))
    top = [f for f in faces if f.kind == "plane" and f.bbox[1] > 9.99]
    assert top and top[0].normal[1] == pytest.approx(1.0)


def test_inch_file_is_converted_to_mm(part_inch):
    shape = load_shape(part_inch)
    bb = bounding_box(shape)
    assert bb[3] - bb[0] == pytest.approx(20.0, abs=0.01)


def test_ray_from_slot_wall_hits_opposite_wall(part_slot):
    shape = load_shape(part_slot)
    faces = face_table(shape)
    wall = next(f for f in faces if f.kind == "plane" and abs(f.bbox[0] - 14.3) < 1e-3 and abs(f.normal[0] - 1) < 1e-6)
    hit = ray_hit(shape, wall.centre, wall.normal)
    assert hit is not None
    assert hit[0] == pytest.approx(1.40, abs=1e-3)


def test_unreadable_file_raises_value_error(tmp_path):
    bad = tmp_path / "bad.step"
    bad.write_text("not a step file")
    with pytest.raises(ValueError):
        load_shape(bad)
