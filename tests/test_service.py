"""In-process tests of `serve` (threads, fake probes, temp data dir)."""

import logging
import socket
import threading

import pytest

from hubwatch.alerts import LogOnlyNotifier
from hubwatch.cli import main
from hubwatch.config import Config, EmailConfig, StatusPageConfig, WatchConfig
from hubwatch.lock import SingleInstanceLock, is_locked
from hubwatch.probes import AppResult, CheckResult, Status
from hubwatch.service import build_demo_watchdog, make_health, run_demo, serve
from hubwatch.web import render_html
from tests.helpers import free_port, get_json, http, wait_for


class UpProber:
    def __init__(self):
        self.calls = 0

    def probe(self, apps):
        self.calls += 1
        return {a.name: AppResult(a.name, Status.UP, (CheckResult("port", Status.UP, "fake"),), 0.0) for a in apps}


@pytest.fixture(autouse=True)
def _reset_logging():
    yield
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_hubwatch", False):
            root.removeHandler(handler)
            handler.close()


def start_serve(home, port):
    cfg = Config(
        watch=WatchConfig(interval_seconds=120),
        status_page=StatusPageConfig(port=port),
        email=EmailConfig(enabled=False),
    )
    result = {}
    prober = UpProber()

    def target():
        result["code"] = serve(home, cfg, prober=prober, notifier=LogOnlyNotifier(), console=False)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, result, prober, cfg


def test_serve_runs_and_stops_on_stop_file(home):
    port = free_port()
    thread, result, prober, _ = start_serve(home, port)
    wait_for(lambda: http("GET", f"http://127.0.0.1:{port}/health")[0] == 200, 10, what="/health")
    wait_for(lambda: get_json(f"http://127.0.0.1:{port}/api/status")[1]["service"]["cycles"] >= 1, 10, what="cycle")
    assert is_locked(home.lock_file)
    home.stop_file.write_text("stop")
    thread.join(10)
    assert not thread.is_alive()
    assert result["code"] == 0
    assert not home.stop_file.exists()
    assert not is_locked(home.lock_file)
    assert "HubWatch stopped" in home.log_file.read_text(encoding="utf-8")
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()


def test_second_instance_exits_3(home):
    home.ensure()
    with SingleInstanceLock(home.lock_file):
        cfg = Config(email=EmailConfig(enabled=False), status_page=StatusPageConfig(port=free_port()))
        assert serve(home, cfg, prober=UpProber(), notifier=LogOnlyNotifier(), console=False) == 3


def test_busy_status_port_does_not_stop_watching(home):
    blocker = socket.socket()
    blocker.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()
    port = blocker.getsockname()[1]
    try:
        thread, result, prober, _ = start_serve(home, port)
        wait_for(lambda: prober.calls >= 1, 10, what="first cycle")
        assert "cannot bind 127.0.0.1" in home.log_file.read_text(encoding="utf-8")
        home.stop_file.write_text("stop")
        thread.join(10)
        assert result["code"] == 0
    finally:
        blocker.close()


def test_cli_stop_when_not_running(home, capsys):
    assert main(["stop"]) == 0
    assert "not running" in capsys.readouterr().out
    assert not home.stop_file.exists()


def test_cli_stop_stops_running_service(home, capsys):
    port = free_port()
    thread, result, _prober, _ = start_serve(home, port)
    wait_for(lambda: is_locked(home.lock_file), 10, what="lock")
    assert main(["stop", "--timeout", "10"]) == 0
    assert "stopped" in capsys.readouterr().out
    thread.join(10)
    assert result["code"] == 0


def test_health_goes_stale():
    class WD:
        started_at = 1000.0
        last_cycle_at = None
        cycles = 0

    wd = WD()
    clock = {"t": 1000.0}
    health = make_health(wd, interval=120, clock=lambda: clock["t"])
    assert health()[0] is True
    clock["t"] = 1000.0 + 3 * 120 + 61  # never completed a cycle
    assert health() == (False, {"status": "stale", "version": health()[1]["version"], "cycles": 0, "last_cycle_at": None})
    wd.last_cycle_at = clock["t"] - 10
    assert health()[0] is True


def test_demo_snapshot_is_fake_and_realistic():
    wd = build_demo_watchdog(now=1_700_000_000.0)
    snap = wd.snapshot()
    statuses = {a["name"]: a["status"] for a in snap["apps"]}
    assert statuses == {
        "recipes": "up",
        "photo-share": "down",
        "backup-verifier": "up",
        "clipboard-tray": "up",
        "media-indexer": "unknown",
    }
    photo = [a for a in snap["apps"] if a["name"] == "photo-share"][0]
    assert photo["alert_sent"] is True
    assert wd.notifier.sent and wd.notifier.sent[0][0] == "[HubWatch] DOWN: photo-share"
    assert "1 of 5 down" in render_html(snap, now=1_700_000_000.0)


def test_run_demo_serves_and_exits(capsys):
    assert run_demo(port=0, seconds=0.3) == 0
    assert "fake data" in capsys.readouterr().out
