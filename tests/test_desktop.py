"""Desktop launcher: port choice, single instance, window launcher, idle shutdown."""
import socket

from fastapi.testclient import TestClient

from mplanner import desktop
from mplanner.api import create_app


def test_health_identifies_app():
    body = TestClient(create_app()).get("/healthz").json()
    assert body["ok"] is True and body["app"] == "machining-planner"


def test_heartbeat_updates_last_beat():
    app = create_app()
    c = TestClient(app)
    before = app.state.last_beat
    assert c.post("/api/heartbeat").status_code == 204
    assert app.state.last_beat >= before


def test_pick_port_prefers_free_preferred():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    free = s.getsockname()[1]
    s.close()
    assert desktop.pick_port(free) == free


def test_pick_port_skips_busy():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    busy = s.getsockname()[1]
    try:
        p = desktop.pick_port(busy)
        assert p != busy and p > 0
    finally:
        s.close()


def test_running_instance_false_when_nothing_listens():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert desktop.running_instance(port) is False


def test_find_edge(tmp_path):
    edge = tmp_path / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    edge.parent.mkdir(parents=True)
    edge.write_text("")
    assert desktop.find_edge({"PROGRAMFILES(X86)": str(tmp_path)}) == edge
    assert desktop.find_edge({"PROGRAMFILES(X86)": str(tmp_path / "none")}) is None


def test_window_command_uses_app_mode(tmp_path):
    cmd = desktop.window_command(tmp_path / "msedge.exe", "http://127.0.0.1:5/", tmp_path / "prof")
    assert cmd[0].endswith("msedge.exe")
    assert "--app=http://127.0.0.1:5/" in cmd
    assert any(a.startswith("--user-data-dir=") for a in cmd)


def test_idle_watch():
    w = desktop.IdleWatch(timeout=60, grace=30, start=0.0)
    assert not w.expired(last_beat=0.0, now=25)        # within grace
    assert not w.expired(last_beat=40.0, now=90)       # recent beat
    assert w.expired(last_beat=40.0, now=101)          # silent > 60 s
    assert not w.expired(last_beat=0.0, now=59)        # no beat yet, still within timeout


def test_data_dir_windows(monkeypatch, tmp_path):
    d = desktop.data_dir({"LOCALAPPDATA": str(tmp_path)})
    assert d == tmp_path / "MachiningPlanner"
