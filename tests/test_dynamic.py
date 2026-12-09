"""Dynamic (trochoidal) milling layer: where it applies, cutter size, family, strategy."""
import pytest

from mplanner.dynamic import AE_PCT, chip_thinning, dynamic_options
from mplanner.excel import build_workbook
from mplanner.materials import from_subgroup, resolve_material
from mplanner.pipeline import analyze, retool


def run(path, sub="P.1.2", hrc=None):
    return analyze(path.read_bytes(), path.name, material_subgroup=sub, hardness=hrc)


def opts(a):
    return a.result["dynamic"]


def test_deep_open_slot_gets_trochoidal_option(part_deep_slot):
    a = run(part_deep_slot)
    o = [x for x in opts(a) if x["area"] == "Slot"]
    assert len(o) == 1
    o = o[0]
    assert o["geometry"]["width"] == pytest.approx(10.0, abs=0.05)
    assert o["geometry"]["depth"] == pytest.approx(20.0, abs=0.05)
    t, s = o["tool"], o["strategy"]
    assert t["dia"] == 6                       # largest standard Ø ≤ 0.7 × 10
    assert t["family"].startswith("CCR UNI")   # P steel
    assert 10 <= s["ae_pct"] <= 15
    assert s["ae"] == pytest.approx(t["dia"] * s["ae_pct"] / 100, abs=0.01)
    assert s["ap"] * s["axial_levels"] >= 20 - 1e-6
    assert s["chip_thinning_k"] > 1.3
    assert o["confidence"].startswith("Chart-fallback")
    assert set(o["feature_ids"])               # highlights the floor and walls
    assert "conventional" in o and o["references"]


def test_closed_pocket_is_cavity_with_helical_entry(part_deep_pocket):
    o = opts(run(part_deep_pocket))
    pk = [x for x in o if x["area"] == "Pocket"]
    assert len(pk) == 1
    pk = pk[0]
    assert pk["geometry"]["width"] == pytest.approx(40, abs=0.1)
    assert pk["tool"]["dia"] <= 0.7 * 40 and pk["tool"]["dia"] >= 6
    assert "helix" in pk["strategy"]["entry"].lower()


def test_open_shoulder_is_heavy_roughing(part_step):
    o = opts(run(part_step))
    hr = [x for x in o if x["area"] == "Shoulder (heavy roughing)"]
    assert len(hr) == 1 and hr[0]["geometry"]["depth"] == pytest.approx(18, abs=0.1)


def test_shallow_pocket_and_narrow_slot_get_none(part_pocket, part_slot):
    assert opts(run(part_pocket)) == []        # 3.7 deep: less than 1×D, conventional is fine
    assert opts(run(part_slot)) == []          # 1.40 wide: wire EDM, no room for a trochoid


@pytest.mark.parametrize("sub,hrc,fam", [
    ("M.1.1", None, "CCR VA"), ("S.3.2", None, "CCR TI"), ("K.1.2", None, "CCR UNI"),
    ("N.1.2", None, "CCR ALU"), ("P.3.3", (52, 54), "CCR H"), ("P.4.2", (40, 44), "CCR UNI"),
])
def test_family_by_material(part_deep_slot, sub, hrc, fam):
    o = opts(run(part_deep_slot, sub, hrc))
    assert o and o[0]["tool"]["family"].startswith(fam)
    iso = "H" if hrc and hrc[0] >= 45 else sub[0]
    lo, hi = AE_PCT[iso]
    assert lo <= o[0]["strategy"]["ae_pct"] <= hi


def test_unresolved_material_withholds_dynamic(part_deep_slot):
    a = analyze(part_deep_slot.read_bytes(), "x.step")
    assert a.result["dynamic"] == []


def test_retool_refreshes_dynamic(part_deep_slot):
    a = run(part_deep_slot)
    retool(a, from_subgroup("M.1.1"))
    assert a.result["dynamic"][0]["tool"]["family"].startswith("CCR VA")


def test_chip_thinning_formula():
    assert chip_thinning(10, 5) == pytest.approx(1.0)
    assert chip_thinning(10, 1.4) == pytest.approx(10 / (2 * (1.4 * 8.6) ** 0.5), rel=1e-6)


def test_options_function_direct(part_deep_slot):
    a = run(part_deep_slot)
    m = resolve_material("MATERIAL: 42CrMo4")
    assert dynamic_options(a.features, m)


def test_excel_has_dynamic_sheet(part_deep_slot):
    import io

    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(build_workbook(run(part_deep_slot).result)))
    assert "Dynamic Milling" in wb.sheetnames
    ws = wb["Dynamic Milling"]
    assert any("CCR UNI" in str(c.value) for row in ws.iter_rows() for c in row)
