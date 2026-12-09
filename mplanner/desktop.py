"""Desktop launcher: runs the planner on this PC and opens it in its own app window.

The server listens on 127.0.0.1 only. The window is Microsoft Edge in app mode (no tabs or
address bar), with a separate profile. The page sends a heartbeat; when the window has
been closed (or, if the window can't be followed, after 30 minutes without activity) the
server stops by itself. It never stops while an analysis is running.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

DEFAULT_PORT = 17860
APP_NAME = "MachiningPlanner"


def data_dir(env=None) -> pathlib.Path:
    env = os.environ if env is None else env
    base = env.get("LOCALAPPDATA")
    if base:
        return pathlib.Path(base) / APP_NAME
    return pathlib.Path.home() / ".machining-planner"


def pick_port(preferred: int = DEFAULT_PORT) -> int:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", preferred))
        return preferred
    except OSError:
        s.close()
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def running_instance(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1.5) as r:
            return json.loads(r.read()).get("app") == "machining-planner"
    except Exception:  # noqa: BLE001
        return False


def find_edge(env=None) -> pathlib.Path | None:
    env = os.environ if env is None else env
    for var in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        base = env.get(var)
        if base:
            p = pathlib.Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.exists():
                return p
    return None


def window_command(edge: pathlib.Path, url: str, profile: pathlib.Path) -> list[str]:
    return [str(edge), f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
            "--no-default-browser-check", "--window-size=1500,920"]


def open_window(url: str, ddir: pathlib.Path):
    """Open the app window. Returns the Edge process (to follow its lifetime) or None."""
    edge = find_edge()
    if edge:
        kw = {"creationflags": 0x08000000} if sys.platform == "win32" else {}  # CREATE_NO_WINDOW
        return subprocess.Popen(window_command(edge, url, ddir / "window"), **kw)
    webbrowser.open(url)
    return None


def window_state(proc, launched: float, now: float, exited_at: float | None = None) -> str:
    """'open' | 'closed' | 'unknown'. Edge exits within seconds when it hands the window to an
    instance that is already running; then the process says nothing about the window."""
    if proc is None:
        return "unknown"
    if proc.poll() is None:
        return "open"
    if exited_at is not None and exited_at - launched < 15:
        return "unknown"
    return "closed"


def busy(store) -> bool:
    return any(getattr(j, "status", "") in ("queued", "running") for j in list(store.jobs.values()))


class Lifetime:
    """When to stop the local engine.

    Follows the app window: stop when it is closed. If the window can't be followed, stop after
    `idle` seconds without a heartbeat (minimised windows only send one about every minute).
    Never stop while an analysis is running.
    """

    def __init__(self, idle: float = 1800, start: float | None = None):
        self.idle = idle
        self.start = time.time() if start is None else start

    def should_stop(self, now: float, last_beat: float, window: str, busy: bool) -> bool:
        if busy:
            return False
        if window == "open":
            return False
        if window == "closed":
            return True
        return now - max(last_beat, self.start) > self.idle


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="machining-planner")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--server-only", action="store_true", help="run without opening a window or idle shutdown")
    a = ap.parse_args(argv)

    # installed layout: <app>/python/pythonw.exe, <app>/poppler/bin (pdftotext for drawings)
    poppler = pathlib.Path(sys.executable).resolve().parent.parent / "poppler" / "bin"
    if poppler.is_dir():
        os.environ["PATH"] = str(poppler) + os.pathsep + os.environ.get("PATH", "")

    ddir = data_dir()
    ddir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MPLANNER_DATA", str(ddir))

    if not a.server_only and running_instance(a.port):
        open_window(f"http://127.0.0.1:{a.port}/", ddir)
        return 0

    import uvicorn

    from .api import create_app

    port = a.port if a.server_only else pick_port(a.port)
    app = create_app()
    log = None if a.server_only else str(ddir / "server.log")
    if log:  # pythonw has no console; keep a small log for support
        sys.stdout = sys.stderr = open(log, "w", buffering=1, encoding="utf-8")  # noqa: SIM115
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))

    if not a.server_only:
        life = Lifetime()
        state = {"proc": None, "launched": time.time(), "exited_at": None}

        def watchdog():
            while not server.should_exit:
                time.sleep(3)
                p = state["proc"]
                if p is not None and state["exited_at"] is None and p.poll() is not None:
                    state["exited_at"] = time.time()
                    print(f"window process exited after {state['exited_at'] - state['launched']:.0f} s", flush=True)
                w = window_state(p, state["launched"], time.time(), state["exited_at"])
                if life.should_stop(time.time(), app.state.last_beat, w, busy(app.state.store)):
                    print(f"stopping: window {w}", flush=True)
                    server.should_exit = True

        def opener():
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.05)
            state["launched"] = time.time()
            state["proc"] = open_window(f"http://127.0.0.1:{port}/", ddir)

        threading.Thread(target=watchdog, daemon=True).start()
        threading.Thread(target=opener, daemon=True).start()

    print(f"Machining Planner on http://127.0.0.1:{port}/", flush=True)
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
