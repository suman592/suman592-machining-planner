import time

import pytest
from fastapi.testclient import TestClient

from mplanner.api import create_app


@pytest.fixture
def client():
    return TestClient(create_app())


def wait(client, job_id, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = client.get(f"/api/jobs/{job_id}").json()
        if r["status"] in ("done", "error"):
            return r
        time.sleep(0.2)
    raise AssertionError("job did not finish")


def upload(client, path, **form):
    with open(path, "rb") as fh:
        return client.post("/api/analyze", files={"model": (path.name, fh.read())}, data=form)


def test_health(client):
    assert client.get("/healthz").json()["ok"] is True


def test_materials_list(client):
    m = client.get("/api/materials").json()
    assert any(s["id"] == "P.4.2" for s in m["subgroups"])
    assert any("17-4PH" in g["designation"] for g in m["grades"])


def test_analyze_and_fetch_everything(client, part_counterbore):
    r = upload(client, part_counterbore, subgroup="P.4.2", hardness_lo="40", hardness_hi="44")
    assert r.status_code == 200
    job = wait(client, r.json()["job_id"])
    assert job["status"] == "done"
    assert any(f["kind"] == "hole" for f in job["result"]["features"])
    mesh = client.get(f"/api/jobs/{job['id']}/mesh.bin")
    assert mesh.status_code == 200 and mesh.content[:4] == b"MPM1"
    xl = client.get(f"/api/jobs/{job['id']}/excel")
    assert xl.status_code == 200 and "spreadsheetml" in xl.headers["content-type"]
    off = client.get(f"/api/jobs/{job['id']}/offline")
    assert off.status_code == 200 and "__MPLAN__" in off.text


def test_same_upload_is_served_from_cache(client, part_thru_hole):
    j1 = wait(client, upload(client, part_thru_hole).json()["job_id"])
    r2 = upload(client, part_thru_hole).json()
    assert r2["cached"] is True
    assert wait(client, r2["job_id"])["result"]["features"] == j1["result"]["features"]


def test_bad_file_is_400(client, tmp_path):
    p = tmp_path / "bad.step"
    p.write_text("nonsense")
    r = upload(client, p)
    assert r.status_code == 400 and "could not be read" in r.json()["detail"]


def test_wrong_extension_is_400(client, tmp_path):
    p = tmp_path / "part.dwg"
    p.write_text("x")
    assert upload(client, p).status_code == 400


def test_pick_material_after_upload(client, part_thru_hole):
    job = wait(client, upload(client, part_thru_hole).json()["job_id"])
    assert job["result"]["material"]["status"] == "unresolved"
    r = client.post(f"/api/jobs/{job['id']}/material", json={"subgroup": "S.3.2"}).json()
    assert r["result"]["material"]["subgroup"] == "S.3.2"
    assert r["result"]["plan"]["steps"]


def test_correction_is_stored(client, part_thru_hole):
    job = wait(client, upload(client, part_thru_hole).json()["job_id"])
    fid = job["result"]["features"][0]["id"]
    r = client.post(f"/api/jobs/{job['id']}/corrections", json={"feature_id": fid, "field": "label", "value": "Pin hole"})
    assert r.status_code == 200
    again = client.get(f"/api/jobs/{job['id']}").json()
    assert again["result"]["corrections"][0]["value"] == "Pin hole"


def test_exports_with_non_ascii_file_name(client, part_thru_hole, tmp_path):
    p = tmp_path / "Bauteil_Ø3,3_größe – Ä.step"
    p.write_bytes(part_thru_hole.read_bytes())
    job = wait(client, upload(client, p, subgroup="P.1.2").json()["job_id"])
    for kind in ("excel", "offline"):
        r = client.get(f"/api/jobs/{job['id']}/{kind}")
        assert r.status_code == 200, kind
        cd = r.headers["content-disposition"]
        assert "filename*=UTF-8''" in cd and cd.isascii()


def test_offline_export_contains_dynamic_tab(client, part_deep_slot):
    job = wait(client, upload(client, part_deep_slot, subgroup="P.1.2").json()["job_id"])
    assert job["result"]["dynamic"]
    off = client.get(f"/api/jobs/{job['id']}/offline").text
    assert 'data-tab="dyn"' in off and '"dynamic"' in off
