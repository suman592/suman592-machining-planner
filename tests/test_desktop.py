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


def test_lifetime_follows_the_window():
    L = desktop.Lifetime(idle=1800, start=0.0)
    # window open: never stop, even with no heartbeat for a long time (minimised windows throttle timers)
    assert not L.should_stop(now=5000, last_beat=0, window="open", busy=False)
    # window closed: stop
    assert L.should_stop(now=5000, last_beat=4990, window="closed", busy=False)
    # but never while an analysis is running
    assert not L.should_stop(now=5000, last_beat=0, window="closed", busy=True)


def test_lifetime_without_window_tracking_uses_long_idle():
    L = desktop.Lifetime(idle=1800, start=0.0)
    assert not L.should_stop(now=600, last_beat=0, window="unknown", busy=False)     # 10 min silent: keep
    assert not L.should_stop(now=1900, last_beat=1000, window="unknown", busy=False)  # beat 15 min ago: keep
    assert L.should_stop(now=3000, last_beat=1000, window="unknown", busy=False)      # 33 min silent: stop
    assert not L.should_stop(now=3000, last_beat=1000, window="unknown", busy=True)


def test_window_state_from_process():
    class P:
        def __init__(self, rc):
            self.rc = rc

        def poll(self):
            return self.rc
    assert desktop.window_state(None, launched=0, now=100) == "unknown"
    assert desktop.window_state(P(None), launched=0, now=100) == "open"
    assert desktop.window_state(P(0), launched=0, now=100) == "closed"
    # Edge handed the window to an already-running instance and exited at once: can't track it
    assert desktop.window_state(P(0), launched=0, now=100, exited_at=3) == "unknown"


def test_busy_detects_running_jobs():
    from mplanner.jobs import JobStore
    st = JobStore()
    assert desktop.busy(st) is False
    class J:
        status = "running"
    st.jobs["x"] = J()
    assert desktop.busy(st) is True


def test_data_dir_windows(monkeypatch, tmp_path):
    d = desktop.data_dir({"LOCALAPPDATA": str(tmp_path)})
    assert d == tmp_path / "MachiningPlanner"
