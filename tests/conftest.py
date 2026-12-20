"""Synthetic test parts built in code: no customer data, exact known answers."""
import math
import pathlib

import pytest
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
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


@pytest.fixture
def part_hidden_hole(tmp_path):
    """Block 40x40 (Y up 30) hollowed from one side: a Ø5 blind hole drilled up from the cavity floor (Y=5) under a
    solid roof, so it opens upward into the cavity but has material above it (not reachable from +Y or −Y)."""
    s = cut(box(0, 0, 0, 40, 30, 40), box(-1, 5, 10, 25, 15, 20))          # side tunnel cavity from X−, Y 5..20
    s = cut(s, cyl((12, 1, 20), (0, 1, 0), 2.5, 4.5))                        # Ø5 hole from the cavity floor down to Y=1
    return write_step(s, tmp_path / "hidden.step")


@pytest.fixture
def part_dish(tmp_path):
    """Block 50x20 (Y up) x 50 with a spherical dish in the top face: sphere R30 centred at (25, 45, 25),
    so the dish is 5 deep (lowest point Y=15) and Ø ≈ 34.6 at the top."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeSphere

    s = cut(box(0, 0, 0, 50, 20, 50), BRepPrimAPI_MakeSphere(gp_Pnt(25, 45, 25), 30).Shape())
    return write_step(s, tmp_path / "dish.step")


@pytest.fixture
def part_bowl(tmp_path):
    """Block 50x30 (Y up) x 50 with a hemispherical bowl R14 in the top face (centre on the top, Y=30):
    14 deep, walls vertical at the rim – steep freeform surface."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeSphere

    s = cut(box(0, 0, 0, 50, 30, 50), BRepPrimAPI_MakeSphere(gp_Pnt(25, 30, 25), 14).Shape())
    return write_step(s, tmp_path / "bowl.step")


@pytest.fixture
def part_roofed_thru_hole(tmp_path):
    """Block 40x30 (Y up) x 40 with a side tunnel (Y 10..20) under a solid roof and a Ø5 through hole from the
    tunnel floor to the bottom face: blocked from +Y by the roof, open from −Y."""
    s = cut(box(0, 0, 0, 40, 30, 40), box(-1, 10, 10, 25, 10, 20))
    s = cut(s, cyl((12, -1, 20), (0, 1, 0), 2.5, 12))
    return write_step(s, tmp_path / "roofed.step")


@pytest.fixture
def part_three_step_hole(tmp_path):
    """Block 30x20 (Y up) x 30 with a concentric hole from the top: Ø10 ↓3, Ø6 ↓8, Ø3 through (20)."""
    s = cut(box(0, 0, 0, 30, 20, 30), cyl((15, -1, 15), (0, 1, 0), 1.5, 22))
    s = cut(s, cyl((15, 12, 15), (0, 1, 0), 3.0, 9))
    s = cut(s, cyl((15, 17, 15), (0, 1, 0), 5.0, 4))
    return write_step(s, tmp_path / "step3.step")


@pytest.fixture
def part_stepped_holes_x6(tmp_path):
    """Plate 80x10 (Y up) x 40 with six identical counterbored holes Ø6.6 through / Ø11 ↓6.4 (M6 cap screws)."""
    s = box(0, 0, 0, 80, 10, 40)
    for i in range(3):
        for k in range(2):
            x, z = 15 + 25 * i, 12 + 16 * k
            s = cut(s, cyl((x, -1, z), (0, 1, 0), 3.3, 12))
            s = cut(s, cyl((x, 3.6, z), (0, 1, 0), 5.5, 7))
    return write_step(s, tmp_path / "cbore6.step")


def write_assembly(parts, path, name="Test assembly"):
    """parts = [(name, shape, [(dx, dy, dz), ...])]: one named XCAF part, placed once per offset."""
    from OCP.gp import gp_Trsf, gp_Vec
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopLoc import TopLoc_Location
    from OCP.XCAFApp import XCAFApp_Application
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    doc = TDocStd_Document(TCollection_ExtendedString("XmlXCAF"))
    XCAFApp_Application.GetApplication_s().InitDocument(doc)
    st = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    asm = st.NewShape()
    TDataStd_Name.Set_s(asm, TCollection_ExtendedString(name))
    for pname, shape, offsets in parts:
        lab = st.AddShape(shape, False)
        TDataStd_Name.Set_s(lab, TCollection_ExtendedString(pname))
        for dx, dy, dz in offsets:
            t = gp_Trsf()
            t.SetTranslation(gp_Vec(dx, dy, dz))
            st.AddComponent(asm, lab, TopLoc_Location(t))
    st.UpdateAssemblies()
    w = STEPCAFControl_Writer()
    w.SetNameMode(True)
    w.Transfer(doc)
    assert w.Write(str(path)) == IFSelect_RetDone
    return path


@pytest.fixture
def asm_fixture(tmp_path):
    """Base plate 60x10x40 (Y up) with two Ø6 through holes along Y; two ISO 8734 dowel pins Ø6x20 in them
    (protruding 5 below and 5 above); a clamp block 20x8x20 sitting on top with a Ø6.6 through hole."""
    plate = cut(box(0, 0, 0, 60, 10, 40), cyl((15, -1, 20), (0, 1, 0), 3, 12), cyl((45, -1, 20), (0, 1, 0), 3, 12))
    pin = cyl((0, 0, 0), (0, 1, 0), 3, 20)
    clamp = cut(box(0, 0, 0, 20, 8, 20), cyl((10, -1, 10), (0, 1, 0), 3.3, 10))
    return write_assembly([("Base plate", plate, [(0, 0, 0)]),
                           ("ISO 8734 dowel pin 6x20", pin, [(15, -5, 20), (45, -5, 20)]),
                           ("Clamp block", clamp, [(20, 10, 10)])], tmp_path / "fixture_asm.step")


@pytest.fixture
def asm_plain_solids(tmp_path):
    """Two separate solids in one plain STEP (no assembly structure): a block and a smaller block beside it."""
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound
    c = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(c)
    b.Add(c, cut(box(0, 0, 0, 30, 10, 30), cyl((15, -1, 15), (0, 1, 0), 2.5, 12)))
    b.Add(c, box(40, 0, 0, 10, 10, 10))
    return write_step(c, tmp_path / "two_solids.step")


def rotated_box(x, y, z, dx, dy, dz, axis, deg, about):
    """A box rotated `deg` about `axis` through point `about` (for cutting bevels at an angle)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Ax1, gp_Trsf
    t = gp_Trsf()
    t.SetRotation(gp_Ax1(gp_Pnt(*about), gp_Dir(*axis)), math.radians(deg))
    return BRepBuilderAPI_Transform(box(x, y, z, dx, dy, dz), t, True).Shape()


@pytest.fixture
def part_45_spotface(tmp_path):
    """Block 60 (X) x 20 (Y) x 30 (Z), Y up, like the cutting block:
    - a 45° bevel on the +X/+Y edge (plane x + y = 70, normal (1,1,0)/√2), 14.1 wide, full length in Z;
    - on it a Ø3.30 through hole normal to the bevel with a Ø5.00 ↓1.50 spot face that breaks out into the top
      face (an open spot face), centred at (50.3, 19.7, 15);
    - a second 45° bevel on the +X/+Z edge (plane x + z = 84, normal (1,0,1)/√2): its normal is square to Y, so
      it is a wall that can be side-milled from the top;
    - a vertical Ø6 through hole from the top at (20, -, 15) so the Top setup exists."""
    s = box(0, 0, 0, 60, 20, 30)
    # cut away x + y > 70: a big box rotated 45° about Z, its face on the bevel plane
    s = cut(s, rotated_box(50, 20, -10, 40, 40, 50, (0, 0, 1), -45, (50, 20, 0)))
    s = cut(s, rotated_box(54, -10, 30, 40, 40, 40, (0, 1, 0), 45, (54, 0, 30)))
    n = (1 / math.sqrt(2), 1 / math.sqrt(2), 0)
    c = (50.3, 19.7, 15.0)
    down = tuple(-v for v in n)
    s = cut(s, cyl(tuple(c[i] + 5 * n[i] for i in range(3)), down, 1.65, 40))       # Ø3.3 along -n
    s = cut(s, cyl(tuple(c[i] + 5 * n[i] for i in range(3)), down, 2.5, 5 + 1.5))   # Ø5 ↓1.5 below the bevel
    s = cut(s, cyl((20, -1, 15), (0, 1, 0), 3, 22))
    return write_step(s, tmp_path / "bevel_spotface.step")


def rounded_rect_prism(x0, z0, w, h, r, y0, depth):
    """Prism along +Y with a W x H rounded-rectangle section (corner radius r): a pocket cutter."""
    t = BRepAlgoAPI_Fuse(box(x0 + r, y0, z0, w - 2 * r, depth, h), box(x0, y0, z0 + r, w, depth, h - 2 * r)).Shape()
    for cx, cz in ((x0 + r, z0 + r), (x0 + w - r, z0 + r), (x0 + r, z0 + h - r), (x0 + w - r, z0 + h - r)):
        t = BRepAlgoAPI_Fuse(t, cyl((cx, y0, cz), (0, 1, 0), r, depth)).Shape()
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    u = ShapeUpgrade_UnifySameDomain(t, True, True, False)
    u.Build()
    return u.Shape()


@pytest.fixture
def part_toolpass(tmp_path):
    """Block 90x30x50 (top at Y=30): closed 28x20 R5 pocket 12 deep, and a through bore Ø20 at (65, 25)."""
    s = cut(box(0, 0, 0, 90, 30, 50), rounded_rect_prism(10, 15, 28, 20, 5, 18, 13), cyl((65, -1, 25), (0, 1, 0), 10, 32))
    return write_step(s, tmp_path / "toolpass.step")
