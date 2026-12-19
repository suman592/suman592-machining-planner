"""Cutting physics, checked against hand calculations (Kienzle, chip thinning, beam deflection)."""
import math

import pytest

from mplanner import physics as ph


def test_mean_chip_thickness_with_radial_thinning():
    # fz 0.05, ae/D 0.2: phi_s = acos(0.6) = 53.13°, hm = 114.59 * 0.05 * 0.2 / 53.13
    assert ph.engagement_angle(0.2) == pytest.approx(53.130, abs=1e-3)
    assert ph.hm(0.05, 0.2) == pytest.approx(0.021568, rel=1e-3)
    assert ph.hm(0.05, 1.0) == pytest.approx(0.05 * 2 / math.pi, rel=1e-3)   # full slot: 2 fz / π


def test_kienzle_force_power_torque_for_a_side_milling_pass():
    # C45 (P.1.2: kc1.1 1700, mc 0.25), Ø10 Z4, Vc 150, fz 0.05, ap 10, ae 2
    r = ph.milling(kc11=1700, mc=0.25, dia=10, z=4, vc=150, fz=0.05, ap=10, ae=2)
    assert r["hm"] == pytest.approx(0.021568, rel=1e-3)
    assert r["kc"] == pytest.approx(1700 * 0.021568 ** -0.25, rel=1e-3)          # ≈ 4446 N/mm²
    assert r["teeth_in_cut"] == pytest.approx(4 * 53.13 / 360, rel=1e-3)        # 0.590
    fc = r["kc"] * 10 * r["hm"] * r["teeth_in_cut"]
    assert r["fc"] == pytest.approx(fc, rel=1e-6)                                # ≈ 566 N
    assert r["pc_kw"] == pytest.approx(fc * 150 / 60000, rel=1e-6)               # ≈ 1.41 kW at the edge
    n = 150 * 1000 / (math.pi * 10)
    assert r["n"] == pytest.approx(n, rel=1e-6)
    assert r["torque_nm"] == pytest.approx(9550 * r["pc_kw"] / n, rel=1e-6)      # ≈ 2.8 Nm


def test_tool_deflection_as_a_cantilever():
    # F 566 N, stick-out 30, Ø10: I = π (0.8·10)^4 / 64, E carbide 600 GPa
    i = math.pi * 8 ** 4 / 64
    assert ph.deflection(566, 30, 10) == pytest.approx(566 * 30 ** 3 / (3 * 600_000 * i), rel=1e-6)   # ≈ 0.042 mm


def test_drilling_power_and_thrust():
    # Ø8 drill, f 0.15 mm/rev, Vc 80, P.1.2; point 140° (kappa 70°): h = f/2·sin κ
    r = ph.drilling(kc11=1700, mc=0.25, dia=8, vc=80, f_rev=0.15, point_deg=140)
    h = 0.15 / 2 * math.sin(math.radians(70))
    kc = 1700 * h ** -0.25
    assert r["kc"] == pytest.approx(kc, rel=1e-6)
    assert r["pc_kw"] == pytest.approx(0.15 * 80 * 8 * kc / 240_000, rel=1e-6)
    assert r["thrust_n"] > 0


def test_available_power_follows_the_spindle_curve():
    m = {"power_kw": 11, "torque_nm": 70}
    base = 11 * 60000 / (2 * math.pi * 70)             # ≈ 1500 rpm: constant torque below, constant power above
    assert ph.available(m, base / 2)["power_kw"] == pytest.approx(11 / 2, rel=1e-6)
    assert ph.available(m, 8000)["power_kw"] == pytest.approx(11)
    assert ph.available(m, 8000)["torque_nm"] == pytest.approx(9550 * 11 / 8000, rel=1e-6)


def test_check_derates_ap_when_the_spindle_is_too_small():
    small = {"power_kw": 3.0, "torque_nm": 20, "eff": 0.8}
    cut = dict(kc11=3000, mc=0.25, dia=16, z=4, vc=120, fz=0.08, ap=24, ae=8)
    r = ph.check_milling(cut, small, stickout=50, regime="rough")
    assert r["status"] == "derated"
    assert r["ap"] < 24 and r["ae"] == 8                          # depth first, step-over kept
    after = ph.milling(**{**cut, "ap": r["ap"]})
    assert after["pc_kw"] / 0.8 <= 0.70 * ph.available(small, after["n"])["power_kw"] + 1e-6
    assert ph.deflection(after["fc"], 50, 16) <= ph.DEFLECTION["rough"] + 1e-9
    assert any("ap" in s for s in r["notes"])


def test_check_reduces_ae_with_scipy_when_ap_is_already_at_its_floor():
    small = {"power_kw": 0.4, "torque_nm": 3, "eff": 0.8}
    cut = dict(kc11=3000, mc=0.25, dia=10, z=4, vc=100, fz=0.06, ap=1.0, ae=6)
    r = ph.check_milling(cut, small, stickout=35, regime="rough", ap_min=1.0, ae_adjustable=True)
    assert r["status"] == "derated" and r["ap"] == pytest.approx(1.0) and r["ae"] < 6
    after = ph.milling(**{**cut, "ae": r["ae"]})
    assert after["pc_kw"] / 0.8 <= 0.70 * ph.available(small, after["n"])["power_kw"] * 1.001


def test_thin_chip_warning_for_light_finishing_in_stainless():
    big = {"power_kw": 15, "torque_nm": 100}
    r = ph.check_milling(dict(kc11=1800, mc=0.21, dia=10, z=6, vc=120, fz=0.02, ap=10, ae=0.1), big,
                         stickout=30, regime="finish", iso="M")
    assert any("rubbing" in w for w in r["warnings"])


def _op(kind="pocket_rough", ap=20.0, ae=8.0, regime="rough"):
    from mplanner.camplan import Operation, Params, ToolRef
    return Operation(id="OP10-01", setup_id="OP10", kind=kind, strategy="", feature_ids=["P1"], regime=regime,
                     tool=ToolRef(t=1, tool_id="T1", type="End mill", dia=16, flutes=4, stickout=30, flute_length=32),
                     params=Params(vc=120, fz=0.08, n=2387, vf=764, ap=ap, ae=ae))


MAT = {"status": "resolved", "subgroup": "P.2.4", "iso": "P"}


def test_operations_get_physics_and_a_small_spindle_cuts_lighter():
    from mplanner.camplan import apply_physics, machines
    M = machines()
    big, small = _op(), _op()
    w1, w2 = [], []
    apply_physics(big, M["vmc_bt40_3ax"], MAT, w1)
    apply_physics(small, M["hsc_bt30_3ax"], MAT, w2)
    assert big.physics and small.physics
    assert small.params.ap < big.params.ap <= 20.0
    assert small.physics["status"] == "derated" and any("ap" in n for n in small.notes)
    for k in ("hm_um", "pc_kw", "torque_nm", "deflection_mm", "power_pct"):
        assert k in small.physics
    assert small.physics["machine_generic"] is True


def test_no_physics_without_catalogue_data_or_material():
    from mplanner.camplan import apply_physics, machines
    m = machines()["vmc_bt40_3ax"]
    op = _op()
    op.params.vc = None
    apply_physics(op, m, MAT, [])
    assert op.physics is None
    op2 = _op()
    apply_physics(op2, m, {"status": "unresolved"}, [])
    assert op2.physics is None and op2.params.ap == 20.0


def test_drilling_feed_is_lowered_when_the_spindle_is_too_weak():
    from mplanner.camplan import Operation, Params, ToolRef, apply_physics, machines
    op = Operation(id="OP10-02", setup_id="OP10", kind="drill", strategy="", feature_ids=["H1"],
                   tool=ToolRef(t=2, tool_id="T2", type="Drill", dia=12, flutes=2),
                   params=Params(vc=90, f_rev=0.3, n=2387, vf=716))
    apply_physics(op, machines()["hsc_bt30_3ax"], MAT, [])
    assert op.physics["status"] == "derated" and op.params.f_rev < 0.3
    assert op.params.vf == int(round(op.params.f_rev * 2387))
