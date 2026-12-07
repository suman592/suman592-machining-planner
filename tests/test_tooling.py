import pytest

from mplanner.features import Feature
from mplanner.materials import Material, from_subgroup
from mplanner.setups import plan_setups
from mplanner.tooling import recommend

SS = from_subgroup("P.4.2", (40, 44), "17-4PH", "H900")


def hole(d, length, tol=True, tolerance="+0.05/0", tilt=0.0, **extra):
    dims = {"diameter": d, "through": True, "length": length, "l_over_d": round(length / d, 2), "tilt_deg": tilt,
            "toleranced": tol, "tolerance": tolerance if tol else None, "thread": None}
    dims.update(extra)
    return Feature("H1", "hole", "hole", dims, [1], approach=(0, 1, 0))


def tools_for(features, material=SS):
    plan = recommend(features, material)
    return plan, {s.tool["family"] for s in plan.steps}


def test_toleranced_pin_hole_drill_then_ream():
    plan, fams = tools_for([hole(3.30, 15.0)])
    acts = [(s.action, s.tool["dia"]) for s in plan.steps]
    assert ("Drill", 3.20) in acts and ("Ream", 3.32) in acts
    assert any("WTX-UNI" in s.tool["family"] for s in plan.steps)
    drill = next(s for s in plan.steps if s.action == "Drill")
    assert drill.tool["reach"] == "5×D"


def test_long_hole_needs_8xd():
    plan, _ = tools_for([hole(3.30, 18.8)])
    assert next(s for s in plan.steps if s.action == "Drill").tool["reach"] == "8×D"


def test_oblique_hole_starts_with_wtx180():
    plan, fams = tools_for([hole(3.30, 6.7, tilt=30.0)])
    assert any(s.tool["family"] == "WTX-180" for s in plan.steps)


def test_loose_tolerance_is_drilled_to_size():
    plan, _ = tools_for([hole(6.50, 3.25, tolerance="±0.06")])
    assert not any(s.action == "Ream" for s in plan.steps)


def test_thread_gets_tap_drill_and_thread_mill():
    plan, _ = tools_for([hole(5.0, 13.0, tol=False, thread="M6")])
    assert [s.action for s in plan.steps][-1] == "Thread mill"


def test_narrow_slot_goes_to_wire_edm():
    f = Feature("S1", "slot", "slot", {"width": 1.40, "length": 20, "depth": 8.5, "toleranced": True}, [2])
    plan, fams = tools_for([f])
    assert fams == {"Wire EDM"}


def test_pocket_cutter_sized_by_corner_radius():
    floor = Feature("FL1", "floor", "floor", {"depth": 3.7, "facing": [0, 1, 0]}, [3], approach=(0, 1, 0))
    corner = Feature("RC1", "concave_radius", "r", {"radius": 4.06, "tilt_deg": 0.0}, [4], approach=(0, 1, 0), axis=(0, 1, 0))
    plan, fams = tools_for([floor, corner])
    rough = next(s for s in plan.steps if s.feature_id == "FL1" and s.action.startswith("Rough"))
    assert rough.tool["dia"] == 8 and "50974/50975" in rough.tool["family"]
    assert any("50991" in s.tool["family"] for s in plan.steps)


def test_hardness_gate_switches_to_blueline():
    hard = from_subgroup("P.4.2", (46, 48), "17-4PH")
    floor = Feature("FL1", "floor", "floor", {"depth": 3.0, "facing": [0, 1, 0]}, [3])
    _, fams = tools_for([floor], hard)
    assert any("BlueLine" in f for f in fams)


def test_titanium_uses_iso_s_and_wtx_ti():
    ti = from_subgroup("S.3.2", None, "Ti-6Al-4V")
    floor = Feature("FL1", "floor", "floor", {"depth": 3.0, "facing": [0, 1, 0]}, [3])
    _, fams = tools_for([floor, hole(3.3, 10.0)], ti)
    assert any("ISO S" in f for f in fams) and any("WTX-Ti" in f for f in fams)


def test_unresolved_material_withholds_tooling():
    plan, _ = tools_for([hole(3.3, 10.0)], Material(status="unresolved"))
    assert plan.steps == [] and plan.warnings


def test_every_step_has_reason_alternative_confidence():
    plan, _ = tools_for([hole(3.30, 15.0), hole(6.5, 3.0, tolerance="±0.06")])
    for s in plan.steps:
        assert s.tool["reason"] and s.tool["alternative"] and s.tool["confidence"]


def test_setups_group_by_approach_and_flag_tilts():
    fs = [Feature("H1", "hole", "", {"tilt_deg": 0.0}, [1], approach=(0, 1, 0)),
          Feature("H2", "hole", "", {"tilt_deg": 0.0}, [2], approach=(0, -1, 0)),
          Feature("H3", "hole", "", {"tilt_deg": 30.0}, [3], approach=(0, 0.866, -0.5)),
          Feature("H4", "hole", "", {"tilt_deg": 45.0}, [4], approach=(0.707, 0.707, 0))]
    setups = plan_setups(fs)
    assert len(setups) == 4
    assert [s.tilt_deg > 0 for s in setups].count(True) == 2
    assert setups[0].feature_ids == ["H1"]


def test_pocket_ignores_corner_radii_elsewhere():
    floor = Feature("FL1", "floor", "floor", {"depth": 3.7, "facing": [0, 1, 0], "bbox": [0, 0, 0, 40, 10, 40]}, [3],
                    approach=(0, 1, 0))
    near = Feature("RC1", "concave_radius", "r", {"radius": 4.06, "tilt_deg": 0.0, "bbox": [5, 6, 5, 9, 10, 9]}, [4],
                   approach=(0, 1, 0), axis=(0, 1, 0))
    far = Feature("RC2", "concave_radius", "r", {"radius": 0.5, "tilt_deg": 0.0, "bbox": [90, 0, 90, 91, 5, 91]}, [5],
                  approach=(0, 1, 0), axis=(0, 1, 0))
    plan, _ = tools_for([floor, near, far])
    rough = next(s for s in plan.steps if s.feature_id == "FL1" and s.action.startswith("Rough"))
    assert rough.tool["dia"] == 8


def test_same_tool_with_different_reach_is_one_tool():
    plan, _ = tools_for([hole(3.30, 5.0), hole(3.30, 15.0)])
    reamers = [t for t in plan.tools if t["type"] == "SC reamer"]
    assert len(reamers) == 1


def test_chamfers_do_not_create_tilted_setups():
    fs = [Feature("H1", "hole", "", {"tilt_deg": 0.0}, [1], approach=(0, 1, 0)),
          Feature("CH1", "chamfer", "", {}, [2], approach=(0.5, 0.86, 0))]
    setups = plan_setups(fs)
    assert len(setups) == 1 and set(setups[0].feature_ids) == {"H1", "CH1"}
