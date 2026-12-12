"""Acceleration-aware cycle time from G-code, and chip load from engagement."""
import math

import pytest

from mplanner import camplan, cycletime


def machine(**kw):
    base = dict(id="m", name="m", taper="BT40", travel=[800, 500, 500], max_rpm=10000, max_feed=10000,
                max_rapid=30000, accel=3000.0, junction_dev=0.02, tool_change_s=5.0)
    base.update(kw)
    return camplan.MachineProfile(**base)


def test_long_straight_feed_is_close_to_programmed():
    g = "G21 G90\nT1 M6\nG0 X0 Y0 Z5\nG1 Z0 F600\nG1 X1000 F6000\nM30\n"
    t = cycletime.estimate(g, machine())
    # 5 mm plunge at 10 mm/s + 1000 mm at 100 mm/s = 10.5 s; accel 3000 mm/s² adds a few hundredths
    assert t["feed_s"] == pytest.approx(10.55, abs=0.1)
    assert t["programmed_s"] == pytest.approx(10.0 + 5 / 10, abs=0.05)       # Z plunge 5 mm at 600 mm/min
    assert t["tool_changes"] == 1 and t["total_s"] >= t["feed_s"] + 5.0


def test_short_zigzag_is_slower_than_programmed():
    pts = "\n".join(f"G1 X{(i % 2) * 2} Y{i * 0.5}" for i in range(1, 400))
    g = f"G0 X0 Y0 Z1\nG1 Z0 F10000\n{pts}\nM30\n"
    t = cycletime.estimate(g, machine())
    assert t["feed_s"] > 2.0 * t["programmed_feed_s"]             # sharp reversals: the machine never reaches F


def test_corner_speed_follows_junction_deviation():
    a, jd = 3000.0, 0.02
    v = cycletime.junction_speed((1, 0, 0), (0, 1, 0), a, jd)        # 90° corner
    s = math.sin(math.radians(90) / 2)
    assert v == pytest.approx(math.sqrt(a * jd * s / (1 - s)), rel=1e-6)
    assert cycletime.junction_speed((1, 0, 0), (1, 0, 0), a, jd) == math.inf
    assert cycletime.junction_speed((1, 0, 0), (-1, 0, 0), a, jd) == 0.0


def test_peck_cycle_counts_retracts():
    g = "G0 X0 Y0 Z10\nG98 G83 X0 Y0 Z-20 R2 Q5 F100\nG80\nM30\n"
    t = cycletime.estimate(g, machine())
    # 22 mm of feed at 100 mm/min = 13.2 s minimum, plus 4 pecks of rapid in/out
    assert t["feed_s"] == pytest.approx(22 * 0.6 + 3 * 0.5 * 0.6, abs=1.0)
    assert t["rapid_s"] > 0


def test_time_per_operation_from_comments():
    g = ("(OP10-01 ROUGH)\nT1 M6\nG0 X0 Y0 Z5\nG1 Z0 F600\nG1 X100 F1200\n"
         "(OP10-02 FINISH)\nT2 M6\nG0 X0 Y0 Z5\nG1 Z0 F600\nG1 X100 F600\nM30\n")
    t = cycletime.estimate(g, machine())
    assert set(t["by_op"]) == {"OP10-01", "OP10-02"}
    assert t["by_op"]["OP10-02"] > t["by_op"]["OP10-01"]


def test_chip_thickness_from_engagement():
    assert cycletime.hm(0.1, 1.0) == pytest.approx(0.1 * 2 / math.pi, rel=1e-3)      # full slot
    phi = math.degrees(math.acos(1 - 2 * 0.1))
    assert cycletime.hm(0.1, 0.1) == pytest.approx(114.59 * 0.1 * 0.1 / phi, rel=1e-3)
    assert cycletime.hm(0.1, 0.0) == 0.0


def test_load_summary_flags_air_and_overload():
    eng = [0.0] * 50 + [0.35] * 40 + [1.0] * 10
    s = cycletime.load_summary(eng, ae_plan=0.35, fz=0.05)
    assert s["air_pct"] == pytest.approx(50, abs=1)
    assert s["overload_pct"] == pytest.approx(10, abs=1)
    assert s["hm_plan_um"] == pytest.approx(1000 * cycletime.hm(0.05, 0.35), abs=0.1)
