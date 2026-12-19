import io

import pytest
from openpyxl import load_workbook

from mplanner.pipeline import analyze, decode_mesh


@pytest.fixture(scope="module")
def cbore_result(tmp_path_factory):
    from conftest import box, cut, cyl, write_step
    p = tmp_path_factory.mktemp("p") / "cb.step"
    write_step(cut(box(0, 0, 0, 30, 15, 30), cyl((15, -1, 15), (0, 1, 0), 3.25, 17), cyl((15, 4, 15), (0, 1, 0), 4.75, 12)), p)
    return analyze(p.read_bytes(), "cb.step", material_subgroup="P.4.2", hardness=(40, 44))


def test_result_has_features_setups_tools(cbore_result):
    r = cbore_result.result
    assert r["material"]["subgroup"] == "P.4.2"
    assert any(f["kind"] == "hole" for f in r["features"])
    assert r["setups"] and r["plan"]["steps"] and r["plan"]["tools"]


def test_mesh_round_trip(cbore_result):
    m = decode_mesh(cbore_result.mesh)
    assert m["positions"].shape[1] == 3 and m["indices"].shape[1] == 3
    assert len(m["face_starts"]) == len(cbore_result.result["faces"]) + 1
    assert cbore_result.mesh[:4] == b"MPM1"


def test_face_info_for_hole_shows_diameter(cbore_result):
    faces = cbore_result.result["faces"]
    assert any(f["big"] == "Ø 6.500" for f in faces)
    assert any(f["big"] == "Ø 9.500" for f in faces)


def test_workbook_sheets_and_no_formula_errors(cbore_result):
    from mplanner.excel import build_workbook
    data = build_workbook(cbore_result.result)
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames == ["Overview", "Assessment", "Feature Register", "Operation Plan", "Tool List", "Setup Positions", "Surface Dimensions", "Cutting Data", "Dynamic Milling"]


def test_unresolved_material_still_returns_features(tmp_path):
    from conftest import box, cut, cyl, write_step
    p = write_step(cut(box(0, 0, 0, 20, 10, 20), cyl((10, -1, 10), (0, 1, 0), 1.65, 12)), tmp_path / "t.step")
    out = analyze(p.read_bytes(), "t.step")
    assert out.result["material"]["status"] == "unresolved"
    assert out.result["features"] and out.result["plan"]["steps"] == []
    assert out.result["plan"]["warnings"]


def test_bad_file_raises_value_error():
    with pytest.raises(ValueError):
        analyze(b"garbage", "x.step")
