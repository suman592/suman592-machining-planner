"""Plane-wise recognition: features on inclined planes get the tool axis of that plane.

Case from the cutting block MF-AAXD00A (H4): a Ø3.30 hole with a Ø5.00 ↓1.50 spot face on a 45° face. The spot
face mill and the drill must approach normal to the 45° face, the spot face comes first, and a 45° face whose
normal is square to an existing setup axis is side-milled there instead of needing its own tilt.
"""
import math

import numpy as np
import pytest

from mplanner.features import analyze_features
from mplanner.geometry import load_shape
from mplanner.pipeline import analyze

N45 = np.array([1, 1, 0]) / math.sqrt(2)
NXZ = np.array([1, 0, 1]) / math.sqrt(2)


def _par(a, b, tol=1e-3):
    return abs(abs(float(np.dot(a, b))) - 1) < tol


@pytest.fixture
def feats(part_45_spotface):
    return analyze_features(load_shape(part_45_spotface))


@pytest.fixture
def result(part_45_spotface):
    return analyze(part_45_spotface.read_bytes(), "bevel.step", material_subgroup="P.2.2").result


def test_open_spot_face_belongs_to_the_hole(feats):
    h = next(f for f in feats if f.kind == "hole" and abs(f.dims["diameter"] - 3.3) < 0.01)
    assert _par(h.approach, N45) and float(np.dot(h.approach, N45)) > 0
    assert abs(h.dims["counterbore_diameter"] - 5.0) < 0.01 and abs(h.dims["counterbore_depth"] - 1.5) < 0.02
    assert h.dims["spot_face_open"] is True
    floors = [f for f in feats if f.kind in ("angled_face", "inclined_floor", "floor") and set(f.face_ids) & set(h.face_ids)]
    assert not floors, "the spot face floor must not be a separate face feature"
    assert len(h.face_ids) == 3                                # Ø3.3 wall, Ø5 wall, spot face floor
    assert h.dims["entry_plane"]["angle_deg"] < 0.5            # it opens onto the 45° face, square to its axis


def test_angled_faces_are_grouped_by_plane_not_by_angle(feats):
    af = [f for f in feats if f.kind == "angled_face"]
    assert len(af) == 2
    normals = [np.asarray(f.dims["normal"]) for f in af]
    assert any(_par(n, N45) for n in normals) and any(_par(n, NXZ) for n in normals)


def test_setups_follow_the_plane(result):
    F = {f["id"]: f for f in result["features"]}
    S = {fid: s for s in result["setups"] for fid in s["feature_ids"]}
    h = next(f for f in result["features"] if f["kind"] == "hole" and abs(f["dims"]["diameter"] - 3.3) < 0.01)
    bevel = next(f for f in result["features"] if f["kind"] == "angled_face" and _par(f["dims"]["normal"], N45))
    wall = next(f for f in result["features"] if f["kind"] == "angled_face" and _par(f["dims"]["normal"], NXZ))
    s45 = S[h["id"]]
    assert _par(s45["approach"], N45) and abs(s45["tilt_deg"] - 45) < 0.1
    assert S[bevel["id"]]["id"] == s45["id"] and F[bevel["id"]]["dims"]["mill_mode"] == "face"
    top = S[wall["id"]]
    assert _par(top["approach"], (0, 1, 0)) and F[wall["id"]]["dims"]["mill_mode"] == "wall"


def test_spot_face_is_milled_before_drilling(result):
    h = next(f for f in result["features"] if f["kind"] == "hole" and abs(f["dims"]["diameter"] - 3.3) < 0.01)
    acts = [s["action"].lower() for s in result["plan"]["steps"] if s["feature_id"] == h["id"]]
    i_sf = next(i for i, a in enumerate(acts) if "spot face" in a)
    i_dr = next(i for i, a in enumerate(acts) if "drill" in a and "spot" not in a)
    assert i_sf < i_dr, acts


def test_positions_are_given_in_each_setups_frame(result):
    h = next(f for f in result["features"] if f["kind"] == "hole" and abs(f["dims"]["diameter"] - 3.3) < 0.01)
    s = next(s for s in result["setups"] if h["id"] in s["feature_ids"])
    pos = next(p for p in s["positions"] if p["feature_id"] == h["id"])
    # the hole sits on the 45° plane: local Z of its entry = the spot face floor, depth along the tool axis
    assert pos["points"] and abs(pos["points"][0]["depth"] - 1.5) < 0.05
    assert "plane" in pos and abs(pos["plane"]["angle_deg"] - 45) < 0.1


def test_cam_machines_the_spot_face_and_hole_along_the_45_axis(part_45_spotface):
    from mplanner import camgeo
    from mplanner.camplan import build_plan
    an = analyze(part_45_spotface.read_bytes(), "bevel.step", material_subgroup="P.2.2")
    plan = build_plan(an.result, "vmc_hsk63_5ax")
    paths = camgeo.generate(an, plan)
    h = next(f for f in an.result["features"] if f["kind"] == "hole" and abs(f["dims"]["diameter"] - 3.3) < 0.01)
    sp = next(s for s in plan.setups if any(h["id"] in o.feature_ids for o in s.operations))
    ops = [o for o in sp.operations if h["id"] in o.feature_ids]
    kinds = [o.kind for o in ops]
    assert "special" not in kinds, kinds
    sf = next(o for o in ops if o.kind == "spot_face")
    assert paths[sf.id].moves or paths[sf.id].cycle
    dr = next(o for o in ops if o.kind in ("drill", "peck_drill"))
    assert paths[dr.id].cycle and paths[dr.id].cycle["points"]
    assert kinds.index(sf.kind) < kinds.index(dr.kind)


def test_deep_counterbore_keeps_the_pilot_first(part_counterbore):
    r = analyze(part_counterbore.read_bytes(), "cb.step", material_subgroup="P.2.2").result
    h = next(f for f in r["features"] if f["kind"] == "hole")
    acts = [s["action"].lower() for s in r["plan"]["steps"] if s["feature_id"] == h["id"]]
    assert not any("mill first" in a for a in acts), acts


def test_angle_between_opposite_normals_does_not_crash():
    """Rounding can give a dot product of −1.0000000002 for opposite normals (MF-BFXD00A: math domain error)."""
    import numpy as np

    from mplanner.setups import angle_deg
    a = np.array([0.0, 0.6, 0.8])
    assert angle_deg(a, -a * (1 + 1e-12)) == 180.0
    assert angle_deg(a, a * (1 + 1e-12)) == 0.0
    assert abs(angle_deg(np.array([1.0, 0, 0]), np.array([0, 1.0, 0])) - 90) < 1e-9
