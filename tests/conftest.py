"""Synthetic test parts built in code: no customer data, exact known answers."""
import math
import pathlib

import pytest
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

GOLDEN_DIR = pathlib.Path(__file__).parent / "golden" / "private"


def box(x, y, z, dx, dy, dz):
    return BRepPrimAPI_MakeBox(gp_Pnt(x, y, z), dx, dy, dz).Shape()


def cyl(p, d, r, h):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*p), gp_Dir(*d)), r, h).Shape()


def cut(a, *tools):
    for t in tools:
        a = BRepAlgoAPI_Cut(a, t).Shape()
    return a


def write_step(shape, path, unit="MM"):
    Interface_Static.SetCVal_s("write.step.unit", unit)
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    assert w.Write(str(path)) == IFSelect_RetDone
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    return path


@pytest.fixture
def part_thru_hole(tmp_path):
    """Block 20 x 10 (Y) x 20 with one Ø3.30 through hole along Y at (10, 10)."""
    s = cut(box(0, 0, 0, 20, 10, 20), cyl((10, -1, 10), (0, 1, 0), 1.65, 12))
    return write_step(s, tmp_path / "thru.step")


@pytest.fixture
def part_counterbore(tmp_path):
    """Block 30x15x30: Ø6.5 through + Ø9.5 counterbore 11 deep from the top (Y=15)."""
    s = cut(box(0, 0, 0, 30, 15, 30),
            cyl((15, -1, 15), (0, 1, 0), 3.25, 17),
            cyl((15, 4, 15), (0, 1, 0), 4.75, 12))
    return write_step(s, tmp_path / "cbore.step")


@pytest.fixture
def part_slot(tmp_path):
    """Block 30x10x30 with a 1.40 wide slot through Y, 20 long in Z."""
    s = cut(box(0, 0, 0, 30, 10, 30), box(14.3, -1, 5, 1.4, 12, 20))
    return write_step(s, tmp_path / "slot.step")


@pytest.fixture
def part_oblique(tmp_path):
    """Block 30x15x30 with a Ø3.30 hole tilted 30° from Y in the Y-Z plane."""
    a = math.radians(30)
    d = (0, math.cos(a), math.sin(a))
    s = cut(box(0, 0, 0, 30, 15, 30), cyl((15, -5 * d[1], 10 - 5 * d[2]), d, 1.65, 30))
    return write_step(s, tmp_path / "oblique.step")


@pytest.fixture
def part_pocket(tmp_path):
    """Block 40x10x40 with a 20x20 pocket 3.7 deep from the top (floor at Y=6.3)."""
    s = cut(box(0, 0, 0, 40, 10, 40), box(10, 6.3, 10, 20, 5, 20))
    return write_step(s, tmp_path / "pocket.step")


@pytest.fixture
def part_deep_slot(tmp_path):
    """Block 60x30x40 with a 10 wide, 20 deep slot open at the top (Y) and both ends (Z)."""
    s = cut(box(0, 0, 0, 60, 30, 40), box(25, 10, -1, 10, 21, 42))
    return write_step(s, tmp_path / "dslot.step")


@pytest.fixture
def part_deep_pocket(tmp_path):
    """Block 60x25x60 with a closed 40x40 pocket 15 deep from the top (floor at Y=10)."""
    s = cut(box(0, 0, 0, 60, 25, 60), box(10, 10, 10, 40, 16, 40))
    return write_step(s, tmp_path / "dpocket.step")


@pytest.fixture
def part_step(tmp_path):
    """Block 60x30x40 with an open shoulder: 15 wide x 18 deep step along one edge (open at the end faces)."""
    s = cut(box(0, 0, 0, 60, 30, 40), box(46, 12, -1, 15, 19, 42))
    return write_step(s, tmp_path / "step.step")


@pytest.fixture
def part_undercut(tmp_path):
    """Closed T-slot: 4 wide neck from the top, 10 wide x 2 high undercut below it, closed at both ends."""
    s = cut(box(0, 0, 0, 30, 10, 30), box(13, 5, 5, 4, 6, 20), box(10, 3, 5, 10, 2, 20))
    return write_step(s, tmp_path / "tslot.step")


@pytest.fixture
def part_inch(tmp_path):
    """Same as part_thru_hole but written in inches."""
    s = cut(box(0, 0, 0, 20, 10, 20), cyl((10, -1, 10), (0, 1, 0), 1.65, 12))
    return write_step(s, tmp_path / "inch.step", unit="IN")


def golden(name):
    p = GOLDEN_DIR / name
    if not p.exists():
        pytest.skip(f"golden part {name} not present (kept out of git)")
    return p
