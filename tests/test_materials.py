import pytest

from mplanner.drawing import parse_callouts, parse_material_text
from mplanner.materials import library, resolve_material

CB_TEXT = """1. MATERIAL: In accordance with ASTM Designation: A693 or A564 grade 630
(AMS 4504B) UNS S17400 for 17-4PHH900 (Precipitation Hardened Stainless Steel).
                    +0.05
            3.30 0.00 THRU, 2 PLCS        6.50±0.06 THRU     7 M6 X 1.0 THRU
   M4X0.7 9.0 MIN,     1.40±0.06 TYP.    40.38±0.05"""


def test_material_line_is_found():
    assert "17-4PH" in parse_material_text(CB_TEXT).replace("PHH", "PH H")


def test_17_4ph_h900_maps_to_martensitic_stainless_with_hardness():
    m = resolve_material(parse_material_text(CB_TEXT))
    assert m.status == "resolved"
    assert m.subgroup == "P.4.2"
    assert m.condition == "H900"
    assert m.hardness_hrc == (40, 44)


@pytest.mark.parametrize("text,sub", [
    ("MATERIAL: Ti-6Al-4V ELI (ASTM F136)", "S.3.2"),
    ("MATERIAL: AISI 316L / 1.4404", "M.1.1"),
    ("MATERIAL: C45 (EN8)", "P.1.2"),
    ("MATERIAL: Aluminium 6061-T6", "N.1.2"),
    ("MATERIAL: CoCrMo ASTM F75", "S.2.2"),
])
def test_other_materials(text, sub):
    assert resolve_material(parse_material_text(text)).subgroup == sub


def test_no_material_line_is_unresolved():
    m = resolve_material(parse_material_text("TITLE BLOCK ONLY, NO SPEC"))
    assert m.status == "unresolved"
    assert m.subgroup is None


def test_explicit_hrc_in_text_overrides_condition():
    m = resolve_material("17-4PH H900, HARDNESS 45-48 HRC")
    assert m.hardness_hrc == (45, 48)


def test_callouts_toleranced_and_threads():
    c = parse_callouts(CB_TEXT)
    assert {3.30, 6.50, 1.40}.issubset(c.toleranced)
    assert c.threads == {"M6", "M4"}


def test_library_has_iso_groups():
    groups = {m["iso"] for m in library()["subgroups"].values()}
    assert {"P", "M", "K", "N", "S", "H", "O"} <= groups
