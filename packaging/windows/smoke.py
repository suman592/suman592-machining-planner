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
import json
import urllib.request
import uuid


def get(url, timeout=10):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.status, r.read()


def getj(url):
    return json.loads(get(url)[1])


def post_multipart(url, files, data):
    b = uuid.uuid4().hex
    body = b''
    for k, v in data.items():
        body += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for k, (fn, content) in files.items():
        body += (f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{fn}"\r\n'
                 'Content-Type: application/octet-stream\r\n\r\n').encode() + content + b'\r\n'
    body += f'--{b}--\r\n'.encode()
    req = urllib.request.Request(url, data=body, headers={'Content-Type': f'multipart/form-data; boundary={b}'})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())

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
            if json.loads(get(base + "/healthz", 1)[1]).get("app") == "machining-planner":
                break
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
    else:
        raise SystemExit("server did not start")
    assert get(base + "/")[0] == 200
    assert get(base + "/static/vendor/three.min.js")[0] == 200
    jid = post_multipart(base + "/api/analyze", {"model": ("smoke.step", step.read_bytes())},
                         {"subgroup": "P.1.2", "machine": "standard"})["job_id"]
    for _ in range(240):
        j = getj(f"{base}/api/jobs/{jid}")
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.5)
    assert j["status"] == "done", j
    res = j["result"]
    holes = [f for f in res["features"] if f["kind"] == "hole"]
    assert holes and abs(holes[0]["dims"]["diameter"] - 3.3) < 0.01, holes
    assert res["plan"]["tools"], "no tools recommended"
    assert len(get(f"{base}/api/jobs/{jid}/mesh.bin")[1]) > 1000
    st, xl = get(f"{base}/api/jobs/{jid}/excel")
    assert st == 200 and xl[:2] == b"PK"
    st, off = get(f"{base}/api/jobs/{jid}/offline")
    assert st == 200 and b"__MPLAN__" in off and b'data-tab="dyn"' in off
    assert "dynamic" in res
    assert getj(f"{base}/api/machines")["ocl3d"] is True, "OpenCAMLib (3D finishing) is missing from the build"
    print(f"SMOKE OK: {len(res['features'])} features, {len(res['plan']['tools'])} tools, {res['seconds']} s")
finally:
    srv.terminate()
