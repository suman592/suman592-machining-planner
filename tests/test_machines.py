"""The customers' own machines: Excel template → validated profiles, stored privately, merged with the generic classes."""
import io

import openpyxl
import pytest
from fastapi.testclient import TestClient

from mplanner import camplan, ctdata, shopmachines
from mplanner.api import create_app


def _sheet(rows):
    wb = openpyxl.load_workbook(io.BytesIO(shopmachines.template()))
    ws = wb[shopmachines.SHEET]
    for r in range(shopmachines.FIRST_ROW, ws.max_row + 1):          # drop the example row
        for c in range(1, ws.max_column + 1):
            ws.cell(r, c).value = None
    for i, row in enumerate(rows):
        for c, key in enumerate(shopmachines.COLUMNS, start=1):
            ws.cell(shopmachines.FIRST_ROW + i, c).value = row.get(key)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


ROW = {"id": "acme_dmu50", "name": "DMU 50 (Acme, cell 2)", "shop": "Acme Implants", "taper": "HSK63A", "axes": 5,
       "travel_x": 650, "travel_y": 520, "travel_z": 475, "max_rpm": 18000, "max_feed": 30000, "power_kw": 25,
       "torque_nm": 130, "tool_slots": 60, "controller": "Heidenhain"}


def test_template_has_the_columns_and_an_example_row():
    wb = openpyxl.load_workbook(io.BytesIO(shopmachines.template()))
    ws = wb[shopmachines.SHEET]
    heads = [ws.cell(shopmachines.FIRST_ROW - 1, c).value for c in range(1, len(shopmachines.COLUMNS) + 1)]
    assert [h.split(" (")[0].split(" *")[0] for h in heads] == [shopmachines.LABELS[k] for k in shopmachines.COLUMNS]
    assert ws.cell(shopmachines.FIRST_ROW, 1).value          # an example row shows the format


def test_parse_builds_nameplate_profiles():
    rows = shopmachines.parse(_sheet([ROW]))
    assert len(rows) == 1
    m = camplan.MachineProfile(**rows[0])
    assert m.power_kw == 25 and m.torque_nm == 130 and m.axes == 5 and m.travel == [650, 520, 475]
    assert m.generic is False and m.shop == "Acme Implants"


def test_parse_reports_rows_with_missing_or_wrong_values():
    bad = {**ROW, "id": "x1", "power_kw": None}
    worse = {**ROW, "id": "x2", "axes": 7}
    with pytest.raises(ValueError) as e:
        shopmachines.parse(_sheet([bad, worse]))
    msg = str(e.value)
    assert "row" in msg.lower() and "power" in msg.lower() and "axes" in msg.lower()


def test_parse_rejects_duplicate_ids_and_an_empty_sheet():
    with pytest.raises(ValueError):
        shopmachines.parse(_sheet([ROW, ROW]))
    with pytest.raises(ValueError):
        shopmachines.parse(_sheet([]))


def test_custom_machines_join_the_generic_classes():
    try:
        camplan.set_custom_machines(shopmachines.parse(_sheet([ROW])))
        M = camplan.machines()
        assert "acme_dmu50" in M and "vmc_bt40_3ax" in M
    finally:
        camplan.set_custom_machines([])
    assert "acme_dmu50" not in camplan.machines()


@pytest.fixture
def desk(tmp_path, monkeypatch):
    for k in ("ADMIN_KEY", "SPACE_ID", "DATA_STORE_REPO"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("MPLANNER_DATA", str(tmp_path))
    yield TestClient(create_app())
    camplan.set_custom_machines([])


def test_admin_template_upload_and_machine_list(desk, tmp_path):
    t = desk.get("/api/admin/machines/template")
    assert t.status_code == 200 and t.content[:2] == b"PK"
    r = desk.post("/api/admin/data/machines", files={"file": ("m.xlsx", _sheet([ROW]))})
    assert r.status_code == 200 and r.json()["machines"]["custom"] == 1
    ids = [m["id"] for m in desk.get("/api/machines").json()["machines"]]
    assert "acme_dmu50" in ids
    assert ctdata.DataHub(ctdata.LocalData(tmp_path / "ctdata")).store.get("machines.json")   # kept in the store
    bad = desk.post("/api/admin/data/machines", files={"file": ("m.xlsx", _sheet([{**ROW, "torque_nm": None}]))})
    assert bad.status_code == 400 and "torque" in bad.json()["detail"].lower()
    gone = desk.delete("/api/admin/data/machines")
    assert gone.status_code == 200 and gone.json()["machines"]["custom"] == 0
