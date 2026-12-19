"""Machinability assessment: Ready / Ready with warnings / Blocked, with issues that point at faces and features."""
import pytest

from conftest import box, cut, write_step
from mplanner import assess
from mplanner.camplan import machines
from mplanner.pipeline import analyze


def _r(**kw):
    base = {"file": "x.step", "size": [60, 20, 30], "material": {"status": "resolved", "subgroup": "P.2.2", "iso": "P",
                                                                  "hardness_hrc": None, "condition": None},
            "features": [], "setups": [{"id": "OP10", "tilt_deg": 0.0, "kind": "milling", "feature_ids": []}],
            "plan": {"tools": [], "steps": [], "warnings": []}, "drawing": {"callouts": {"tolerance": {}}},
            "geometry_check": {"valid": True, "solid": True, "thin_walls": []}}
    base.update(kw)
    return base


def codes(a):
    return {i["code"] for i in a["issues"]}


def test_clean_part_is_ready():
    a = assess.assess(_r())
    assert a["status"] == "Ready" and a["issues"] == []


def test_unknown_material_blocks():
    a = assess.assess(_r(material={"status": "unresolved"}))
    assert a["status"] == "Blocked" and "material_unknown" in codes(a)


def test_hardness_above_65_hrc_blocks_and_hardened_grade_without_hardness_warns():
    hard = assess.assess(_r(material={"status": "resolved", "subgroup": "H.1.4", "iso": "H", "hardness_hrc": [66, 68]}))
    assert hard["status"] == "Blocked" and "too_hard" in codes(hard)
    nohrc = assess.assess(_r(material={"status": "resolved", "subgroup": "P.4.2", "iso": "P", "condition": "H900",
                                       "hardness_hrc": None}))
    assert "hardness_missing" in codes(nohrc)


def test_open_solid_blocks():
    a = assess.assess(_r(geometry_check={"valid": False, "solid": False, "thin_walls": []}))
    assert a["status"] == "Blocked" and "not_solid" in codes(a)


def test_part_bigger_than_the_machine_blocks_on_that_machine_only():
    big = _r(size=[1200, 300, 200])
    assert "too_big" in codes(assess.assess(big, machines()["vmc_bt40_3ax"]))
    assert "too_big" not in codes(assess.assess(big))                                    # no machine chosen yet


def test_tilted_setups_on_a_3_axis_machine_are_major():
    r = _r(setups=[{"id": "OP10", "tilt_deg": 0.0, "kind": "milling", "feature_ids": ["H1"]},
                   {"id": "OP20", "tilt_deg": 45.0, "kind": "milling", "feature_ids": ["H2"]}])
    a = assess.assess(r, machines()["vmc_bt40_3ax"])
    i = next(i for i in a["issues"] if i["code"] == "tilt_on_3axis")
    assert i["severity"] == "major" and i["feature_ids"] == ["H2"] and a["status"] == "Ready with warnings"
    assert "tilt_on_3axis" not in codes(assess.assess(r, machines()["vmc_hsk63_5ax"]))


def test_feature_rules_deep_hole_micro_radius_edm_tight_tolerance_specials():
    feats = [
        {"id": "H1", "kind": "hole", "face_ids": [3], "dims": {"diameter": 2.0, "depth": 40, "l_over_d": 20}},
        {"id": "RC1", "kind": "concave_radius", "face_ids": [7], "dims": {"radius": 0.2}},
        {"id": "H2", "kind": "hole", "face_ids": [9], "dims": {"diameter": 6.0, "tolerance": "+0.008/0",
                                                               "toleranced": True}},
        {"id": "S2", "kind": "slot", "face_ids": [11], "dims": {"width": 0.8}},
    ]
    plan = {"tools": [{"id": "T1", "special": True, "status": "special"}, {"id": "T2", "dia": 0.2}],
            "steps": [{"feature_id": "S2", "action": "Wire EDM", "tool": {"id": "EDM"}}], "warnings": []}
    a = assess.assess(_r(features=feats, plan=plan))
    c = codes(a)
    assert {"deep_hole", "micro_radius", "edm", "tight_tolerance", "specials", "micro_tool"} <= c
    deep = next(i for i in a["issues"] if i["code"] == "deep_hole")
    assert deep["feature_ids"] == ["H1"] and deep["face_ids"] == [3] and deep["fix"]
    tol = next(i for i in a["issues"] if i["code"] == "tight_tolerance")
    assert "IT" in tol["detail"]


def test_it_grade_of_a_tolerance_band():
    assert assess.it_grade(6.0, 0.008) == 6        # 8 µm on Ø6 → IT6
    assert assess.it_grade(6.0, 0.005) == 5
    assert assess.it_grade(40.38, 0.10) == 10      # ±0.05 on 40 mm → IT10


def test_accepting_a_major_issue_keeps_it_visible_but_clears_the_warning_status():
    r = _r(setups=[{"id": "OP20", "tilt_deg": 30.0, "kind": "milling", "feature_ids": ["A1"]}])
    m = machines()["vmc_bt40_3ax"]
    r["assessment_accepted"] = {"tilt_on_3axis": {"reason": "4th-axis angle fixture", "by": "test"}}
    a = assess.assess(r, m)
    i = next(i for i in a["issues"] if i["code"] == "tilt_on_3axis")
    assert i["accepted"]["reason"] == "4th-axis angle fixture" and a["status"] == "Ready"
    with pytest.raises(ValueError):
        assess.accept(_r(material={"status": "unresolved"}), "material_unknown", "trust me")   # blockers can't be waived


def test_pipeline_finds_a_thin_wall_and_reports_the_assessment(tmp_path):
    s = cut(box(0, 0, 0, 40, 20, 20), box(2, 2, -1, 37.7, 16, 18))           # wall 0.3 mm thick at x 39.7–40
    p = write_step(s, tmp_path / "thin.step")
    r = analyze(p.read_bytes(), "thin.step", material_subgroup="P.2.2").result
    g = r["geometry_check"]
    assert g["solid"] and g["valid"]
    t = [w for w in g["thin_walls"] if w["thickness"] < 0.5]
    assert t and min(w["thickness"] for w in t) == pytest.approx(0.3, abs=0.02)
    assert "thin_wall" in codes(r["assessment"])
    assert r["assessment"]["status"] in ("Ready with warnings", "Blocked")


def test_pipeline_ready_for_a_plain_block(part_thru_hole):
    r = analyze(part_thru_hole.read_bytes(), "t.step", material_subgroup="P.2.2").result
    assert r["geometry_check"]["thin_walls"] == []
    assert r["assessment"]["status"] in ("Ready", "Ready with warnings")
    assert "thin_wall" not in codes(r["assessment"])


def test_walls_finished_in_the_profile_pass_are_not_unreachable():
    feats = [{"id": "WL1", "kind": "wall", "face_ids": [1], "dims": {}},
             {"id": "P1", "kind": "pocket", "face_ids": [2], "dims": {}},
             {"id": "C1", "kind": "chamfer", "face_ids": [3], "dims": {}}]
    r = _r(features=feats, setups=[{"id": "OP10", "tilt_deg": 0, "kind": "milling", "feature_ids": ["P1"]}],
           plan={"tools": [], "steps": [{"feature_id": "C1", "action": "Chamfer", "tool": {"id": "T1"}}], "warnings": []})
    assert "unreachable" not in codes(assess.assess(r))
    r["features"].append({"id": "U1", "kind": "undercut", "face_ids": [4], "dims": {}})
    assert next(i for i in assess.assess(r)["issues"] if i["code"] == "unreachable")["feature_ids"] == ["U1"]


def test_engraved_marking_is_not_a_thin_wall(tmp_path):
    from mplanner.geometry import face_table, geometry_check, load_shape
    s = cut(box(0, 0, 0, 30, 30, 10), box(5, 5, 9.7, 0.6, 0.6, 1))      # 0.6 × 0.6 engraved dot, 0.3 deep
    p = write_step(s, tmp_path / "dot.step")
    shape = load_shape(p)
    assert geometry_check(shape, face_table(shape))["thin_walls"] == []    # faces under 1 mm² are engraving
