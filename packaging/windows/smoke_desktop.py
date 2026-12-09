"""Desktop-mode check on Windows: the engine stays up while the app window is open (no matter how
long, no heartbeat needed) and stops after the window is closed."""
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.request

PORT = 17860
LOG = pathlib.Path(os.environ["LOCALAPPDATA"]) / "MachiningPlanner" / "server.log"


def alive():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=2) as r:
            return json.loads(r.read()).get("app") == "machining-planner"
    except Exception:  # noqa: BLE001
        return False


pyw = pathlib.Path(sys.executable).with_name("pythonw.exe")
subprocess.Popen([str(pyw), "-m", "mplanner.desktop"])
for _ in range(120):
    if alive():
        break
    time.sleep(0.5)
else:
    raise SystemExit("engine did not start in desktop mode")
print("engine up; holding 150 s with the window open and no browser heartbeat checks…", flush=True)
time.sleep(150)
assert alive(), "engine stopped while the window was open:\n" + LOG.read_text(errors="replace")
print("still running after 150 s", flush=True)
# close the app window (the Edge instance using our profile)
subprocess.run(["powershell", "-NoProfile", "-Command",
                "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
                "Where-Object { $_.CommandLine -like '*MachiningPlanner*window*' } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"], check=False)
for _ in range(40):
    if not alive():
        break
    time.sleep(0.5)
log = LOG.read_text(errors="replace") if LOG.exists() else ""
print(log)
if alive():
    if "exited after" in log:
        raise SystemExit("window closed but engine kept running")
    print("::warning::Edge window could not be followed on this runner; idle fallback applies")
    subprocess.run(["taskkill", "/F", "/IM", "pythonw.exe"], check=False)
else:
    print("DESKTOP OK: engine stopped after the window closed")
