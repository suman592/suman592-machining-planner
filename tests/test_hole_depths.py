"""Drill depths: each step stops at its own depth, blind holes with a drill point are blind, starts are at the entry."""
import math

import pytest
from conftest import box, cut, cyl, write_step
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCone
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

from mplanner import camgeo, camplan
from mplanner.pipeline import analyze


def cone(p, d, r0, r1, h):
    return BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(*p), gp_Dir(*d)), r0, r1, h).Shape()


def part(tmp_path, shape):
    p = write_step(shape, tmp_path / "p.step")
    return analyze(p.read_bytes(), "p.step", material_subgroup="P.1.2")


@pytest.fixture
def stepped(tmp_path):
    """40x40 block, 20 high (Y): Ø6.5 through, Ø9.5 down to 11 with a conical (118°) shoulder."""
    dz = (4.75 - 3.25) / math.tan(math.radians(59))
    return part(tmp_path, cut(box(0, 0, 0, 40, 20, 40), cyl((20, -1, 20), (0, 1, 0), 3.25, 22),
                              cyl((20, 9, 20), (0, 1, 0), 4.75, 12), cone((20, 9 - dz, 20), (0, 1, 0), 3.25, 4.75, dz)))


@pytest.fixture
def blind(tmp_path):
    h = 2.5 / math.tan(math.radians(59))
    return part(tmp_path, cut(box(0, 0, 0, 40, 20, 40), cyl((20, 8, 20), (0, 1, 0), 2.5, 13),
                              cone((20, 8 - h, 20), (0, 1, 0), 0.0, 2.5, h)))


def hole(an):
    return next(f for f in an.result["features"] if f["kind"] == "hole")


def drill(an, dia, kind="drill"):
    f = hole(an)
    tl = {"id": "T99", "type": "SC drill to size", "dia": dia, "family": "x", "status": "standard"}
    m = camplan.machines()["vmc_bt40_3ax"]
    op = camplan._std_op("OP10-99", "OP10", kind, "semi", f["id"], f, tl, {"action": f"Drill step Ø{dia:g}"}, m, [], {"T99": 9})
    s = camplan.SetupPlan(id="OP10", name="Top", approach=[0, 1, 0], operations=[op])
    plan = camplan.MachiningPlan(part="p", material=an.result["material"], machine=m, setups=[s])
    return camgeo.generate(an, plan)[op.id].cycle["points"][0]


def test_larger_step_is_drilled_to_its_own_depth_only(stepped):
    x, y, zt, zb = drill(stepped, 9.5)
    assert zt == pytest.approx(0, abs=0.05)
    assert -11.8 < zb <= -10.95                    # the shoulder starts at 11: never through the Ø6.5


def test_pilot_starts_at_the_entry_and_goes_just_through(stepped):
    x, y, zt, zb = drill(stepped, 6.5)
    assert zt == pytest.approx(0, abs=0.05)
    assert zb == pytest.approx(-(20 + 0.3 * 6.5 + 0.5), abs=0.05)


def test_blind_hole_with_drill_point_is_not_through(blind):
    assert hole(blind)["dims"]["through"] is False
    _, _, zt, zb = drill(blind, 5.0)
    assert zt == pytest.approx(0, abs=0.05)
    assert -12 - 1.51 < zb <= -11.95                      # full Ø to 12 deep, tip inside the modelled point


def test_plain_through_hole_stays_through(part_thru_hole):
    an = analyze(part_thru_hole.read_bytes(), "p.step", material_subgroup="P.1.2")
    assert hole(an)["dims"]["through"] is True


def test_counterbore_floor_is_not_cut_deeper_by_the_entry_chamfer(tmp_path):
    """Ø5 counterbore 2.5 deep under a 0.5 entry chamfer (3.0 in all): the cutter stops on the floor."""
    s = cut(box(0, 0, 0, 40, 20, 40), cyl((20, -1, 20), (0, 1, 0), 1.65, 22), cyl((20, 17, 20), (0, 1, 0), 2.5, 4),
            cone((20, 19.5, 20), (0, 1, 0), 2.5, 3.0, 0.5))
    an = part(tmp_path, s)
    f = hole(an)
    tl = {"id": "T98", "type": "End mill, centre-cutting", "dia": 5.0, "family": "x", "status": "standard"}
    m = camplan.machines()["vmc_bt40_3ax"]
    op = camplan._std_op("OP10-98", "OP10", "spot_face", "semi", f["id"], f, tl, {"action": "Counterbore Ø5 (plunge)"}, m,
                         [], {"T98": 8})
    pl = camplan.MachiningPlan(part="p", material=an.result["material"], machine=m, setups=[
        camplan.SetupPlan(id="OP10", name="Top", approach=[0, 1, 0], operations=[op])])
    z = min(q[2] for mv in camgeo.generate(an, pl)[op.id].moves for q in mv["p"])
    assert z == pytest.approx(-3.0, abs=0.05)


def test_smaller_cutter_opens_the_spot_face_to_size(tmp_path):
    """Ø10 spot face with a Ø7 end mill: after the plunge it circles out to Ø10."""
    s = cut(box(0, 0, 0, 40, 20, 40), cyl((20, -1, 20), (0, 1, 0), 1.65, 22), cyl((20, 17, 20), (0, 1, 0), 5.0, 4))
    an = part(tmp_path, s)
    f = hole(an)
    tl = {"id": "T98", "type": "End mill, centre-cutting", "dia": 7.0, "family": "x", "status": "standard"}
    m = camplan.machines()["vmc_bt40_3ax"]
    op = camplan._std_op("OP10-98", "OP10", "spot_face", "semi", f["id"], f, tl, {"action": "Spot face Ø10 ↓3"}, m, [],
                         {"T98": 8})
    pl = camplan.MachiningPlan(part="p", material=an.result["material"], machine=m, setups=[
        camplan.SetupPlan(id="OP10", name="Top", approach=[0, 1, 0], operations=[op])])
    q = [p for mv in camgeo.generate(an, pl)[op.id].moves if mv["k"] == "feed" for p in mv["p"]]
    cx = an.result["bbox"]
    assert max(p[0] for p in q) - min(p[0] for p in q) == pytest.approx(3.0, abs=0.05), cx
