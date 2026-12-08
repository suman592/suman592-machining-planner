"""Smoke test for the INSTALLED Windows app: run with the installed python.exe.

Starts the server, analyses a synthetic part (built here with OpenCascade), fetches the
mesh and the Excel workbook, and checks the drawing reader can call pdftotext.
"""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

import httpx

PORT = 17999
here = pathlib.Path(sys.executable).resolve().parent
poppler = here.parent / "poppler" / "bin"
assert (poppler / "pdftotext.exe").exists(), "pdftotext.exe missing from install"
os.environ["PATH"] = str(poppler) + os.pathsep + os.environ["PATH"]
assert shutil.which("pdftotext"), "pdftotext not on PATH"

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut  # noqa: E402
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder  # noqa: E402
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt  # noqa: E402
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer  # noqa: E402

box = BRepPrimAPI_MakeBox(40.0, 30.0, 12.0).Shape()
cyl = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20, 15, -1), gp_Dir(0, 0, 1)), 1.65, 14.0).Shape()
part = BRepAlgoAPI_Cut(box, cyl).Shape()
step = pathlib.Path(tempfile.mkdtemp()) / "smoke.step"
w = STEPControl_Writer()
w.Transfer(part, STEPControl_AsIs)
w.Write(str(step))

srv = subprocess.Popen([sys.executable, "-m", "mplanner.desktop", "--server-only", "--port", str(PORT)])
try:
    base = f"http://127.0.0.1:{PORT}"
    for _ in range(120):
        try:
            if httpx.get(base + "/healthz", timeout=1).json().get("app") == "machining-planner":
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    else:
        raise SystemExit("server did not start")
    assert httpx.get(base + "/").status_code == 200
    assert httpx.get(base + "/static/vendor/three.min.js").status_code == 200
    r = httpx.post(base + "/api/analyze", files={"model": ("smoke.step", step.read_bytes())},
                   data={"subgroup": "P.1.2", "machine": "standard"}, timeout=30)
    r.raise_for_status()
    jid = r.json()["job_id"]
    for _ in range(240):
        j = httpx.get(f"{base}/api/jobs/{jid}").json()
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.5)
    assert j["status"] == "done", j
    res = j["result"]
    holes = [f for f in res["features"] if f["kind"] == "hole"]
    assert holes and abs(holes[0]["dims"]["diameter"] - 3.3) < 0.01, holes
    assert res["plan"]["tools"], "no tools recommended"
    assert len(httpx.get(f"{base}/api/jobs/{jid}/mesh.bin").content) > 1000
    xl = httpx.get(f"{base}/api/jobs/{jid}/excel")
    assert xl.status_code == 200 and xl.content[:2] == b"PK"
    print(f"SMOKE OK: {len(res['features'])} features, {len(res['plan']['tools'])} tools, {res['seconds']} s")
finally:
    srv.terminate()
