"""Assemblies: split into components, group identical parts, explode cleanly, plan each, combine in sequence."""
import numpy as np
import pytest

from mplanner import assembly


def test_reads_named_components_and_groups_instances(asm_fixture):
    inst = assembly.read_instances(asm_fixture)
    assert len(inst) == 4
    comps = assembly.group(inst)
    by = {c.name: c for c in comps}
    assert set(by) == {"Base plate", "ISO 8734 dowel pin 6x20", "Clamp block"}
    assert by["ISO 8734 dowel pin 6x20"].qty == 2
    assert by["ISO 8734 dowel pin 6x20"].purchased          # ISO standard part: bought, not machined
    assert not by["Base plate"].purchased and not by["Clamp block"].purchased
    assert comps[0].name == "Base plate"                     # largest machined part first
    pins = [i for i in inst if i.cid == by["ISO 8734 dowel pin 6x20"].cid]
    assert sorted(round(i.bbox[0], 2) for i in pins) == [12.0, 42.0]   # placed in the holes, not at the origin


def test_plain_multi_solid_step_is_split(asm_plain_solids):
    inst = assembly.read_instances(asm_plain_solids)
    assert len(inst) == 2
    assert {i.name for i in inst} == {"Body 1", "Body 2"}
    assert len(assembly.group(inst)) == 2


def test_single_part_is_not_an_assembly(part_counterbore):
    assert len(assembly.read_instances(part_counterbore)) <= 1


def test_exploded_view_pulls_parts_out_along_their_free_direction(asm_fixture):
    inst = assembly.read_instances(asm_fixture)
    off = assembly.explode(inst)
    by = {}
    for i in inst:
        by.setdefault(i.name, []).append(np.asarray(off[i.iid]))
    assert np.allclose(by["Base plate"][0], 0)              # the base stays put
    for v in by["ISO 8734 dowel pin 6x20"]:                  # pins leave along the hole axis (Y), not sideways
        assert abs(v[0]) < 1e-6 and abs(v[2]) < 1e-6 and abs(v[1]) > 15
    clamp = by["Clamp block"][0]
    assert clamp[1] > 0 and abs(clamp[0]) < 1e-6 and abs(clamp[2]) < 1e-6   # lifted straight up
    # exploded bounding boxes no longer overlap
    boxes = []
    for i in inst:
        o = np.asarray(off[i.iid])
        boxes.append((np.asarray(i.bbox[:3]) + o, np.asarray(i.bbox[3:]) + o))
    for a in range(len(boxes)):
        for b in range(a + 1, len(boxes)):
            lo = np.maximum(boxes[a][0], boxes[b][0])
            hi = np.minimum(boxes[a][1], boxes[b][1])
            assert (hi - lo <= 1e-6).any(), (inst[a].name, inst[b].name)


@pytest.fixture
def asm_job(asm_fixture):
    from mplanner.pipeline import analyze
    from mplanner.materials import from_subgroup  # noqa: F401
    return analyze(asm_fixture.read_bytes(), "fixture_asm.step", material_subgroup="P.2.2")


def test_pipeline_plans_each_machined_component(asm_job):
    a = asm_job
    asm = a.result["assembly"]
    assert [c["name"] for c in asm["components"]] == ["Base plate", "Clamp block", "ISO 8734 dowel pin 6x20"]
    plate, clamp, pin = asm["components"]
    assert plate["status"] == "planned" and clamp["status"] == "planned" and pin["status"] == "purchased"
    assert set(a.components) == {plate["cid"], clamp["cid"]}
    holes = [f for f in a.components[plate["cid"]].result["features"] if f["kind"] == "hole"]
    assert holes and holes[0]["qty"] == 2 and abs(holes[0]["dims"]["diameter"] - 6.0) < 0.01
    # the parent mesh carries every instance, with face/vertex ranges for the explode slider
    assert len(asm["instances"]) == 4
    nf = sum(i["faces"][1] - i["faces"][0] for i in asm["instances"])
    assert nf == len(a.result["faces"])
    assert all(len(i["offset"]) == 3 for i in asm["instances"])


def test_combined_plan_runs_components_in_sequence(asm_job):
    a = asm_job
    asm = a.result["assembly"]
    order = [c["cid"] for c in asm["components"]][::-1]
    comb = assembly.combine(asm, a.components, order)
    assert [s["cid"] for s in comb["sequence"]] == order
    pin = next(s for s in comb["sequence"] if s["status"] == "purchased")
    assert pin["ops"] == 0
    planned = [s for s in comb["sequence"] if s["status"] == "planned"]
    assert all(s["ops"] > 0 and s["setups"] > 0 for s in planned)
    # consolidated tool list: one row per distinct tool, with every component that uses it
    keys = [t["key"] for t in comb["tools"]]
    assert len(keys) == len(set(keys))
    assert all(t["used_by"] for t in comb["tools"])
    with pytest.raises(ValueError):
        assembly.combine(asm, a.components, ["nope"])


def test_assembly_api_end_to_end(asm_fixture):
    import io
    import time

    from fastapi.testclient import TestClient
    from openpyxl import load_workbook

    from mplanner.api import create_app
    c = TestClient(create_app())
    jid = c.post("/api/analyze", files={"model": (asm_fixture.name, asm_fixture.read_bytes())},
                 data={"subgroup": "P.2.2"}).json()["job_id"]
    t0 = time.time()
    while (j := c.get(f"/api/jobs/{jid}").json())["status"] not in ("done", "error") and time.time() - t0 < 60:
        time.sleep(0.2)
    assert j["status"] == "done", j["error"]
    asm = j["result"]["assembly"]
    plate = asm["components"][0]
    assert plate["job"] and asm["components"][2]["job"] is None          # purchased pin not planned up front
    part = c.get(f"/api/jobs/{plate['job']}").json()
    assert part["result"]["assembly_of"]["job"] == jid and part["result"]["features"]
    assert c.get(f"/api/jobs/{plate['job']}/mesh.bin").status_code == 200
    assert c.get(f"/api/jobs/{plate['job']}/excel").status_code == 200
    # plan the purchased part anyway, on request
    r = c.post(f"/api/jobs/{jid}/components/C3/plan").json()
    assert r["job_id"] and r["assembly"]["components"][2]["job"] == r["job_id"]
    # reorder: clamp first
    r = c.put(f"/api/jobs/{jid}/assembly/order", json={"order": ["C2", "C1", "C3"]})
    assert r.status_code == 200 and [s["cid"] for s in r.json()["combined"]["sequence"]] == ["C2", "C1", "C3"]
    assert c.put(f"/api/jobs/{jid}/assembly/order", json={"order": ["C9"]}).status_code == 400
    # programming needs a part, not the assembly
    assert c.post(f"/api/jobs/{jid}/cam", json={"machine": "vmc-bt40"}).status_code in (400, 422)
    # changing the material on the assembly re-tools every part
    r = c.post(f"/api/jobs/{jid}/material", json={"subgroup": "M.1.1"}).json()
    assert c.get(f"/api/jobs/{plate['job']}").json()["result"]["material"]["subgroup"] == "M.1.1"
    assert r["result"]["assembly"]["combined"]["sequence"][1]["material"] == "M.1.1"
    assert c.get(f"/api/jobs/{jid}/offline").status_code == 200
    wb = load_workbook(io.BytesIO(c.get(f"/api/jobs/{jid}/excel").content))
    assert wb.sheetnames == ["Assembly", "Sequence", "Consolidated Tools"]
    assert wb["Sequence"]["C5"].value == "Clamp block"


def test_tiny_bodies_stay_with_their_part(tmp_path):
    """A part with a 0.1 mm raised marking body is one part, not an assembly."""
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    from conftest import box, write_step
    c, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(c)
    b.Add(c, box(0, 0, 0, 40, 10, 30))
    b.Add(c, box(5, 10, 5, 2, 0.1, 2))
    p = write_step(c, tmp_path / "marked.step")
    inst = assembly.consolidate(assembly.read_instances(p))
    assert len(inst) == 1 and abs(inst[0].volume - (12000 + 0.4)) < 1e-3


def test_multi_body_product_keeps_product_name(tmp_path):
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    from conftest import box, write_assembly
    c, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(c)
    b.Add(c, box(0, 0, 0, 40, 10, 30))
    b.Add(c, box(5, 10, 5, 2, 0.1, 2))                    # marking body inside the same product
    p = write_assembly([("Tray", c, [(0, 0, 0)]), ("Lid", box(0, 0, 0, 20, 5, 20), [(60, 0, 0)])], tmp_path / "t.step")
    inst = assembly.consolidate(assembly.read_instances(p))
    assert sorted(i.name for i in inst) == ["Lid", "Tray"]
