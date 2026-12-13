import pytest

from hubwatch.config import WatchConfig
from hubwatch.probes import AppResult, CheckResult, Status
from hubwatch.registry import App, RegistryError
from hubwatch.watchdog import Watchdog, run_loop

WATCH = WatchConfig(interval_seconds=120, grace_seconds=300, alert_after_seconds=600)


class FakeClock:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


class FakeProber:
    """Returns whatever status the test put in `status` for each app (default up)."""

    def __init__(self):
        self.status: dict[str, Status] = {}
        self.calls = 0

    def probe(self, apps):
        self.calls += 1
        out = {}
        for a in apps:
            st = self.status.get(a.name, Status.UP)
            out[a.name] = AppResult(a.name, st, (CheckResult("port", st, f"fake {st}"),), 0.0)
        return out


class FakeNotifier:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []
        self.fail = False
        self.last_error = None

    def send(self, subject, body):
        if self.fail:
            self.last_error = "fake failure"
            return False
        self.last_error = None
        self.sent.append((subject, body))
        return True


@pytest.fixture
def env():
    clock = FakeClock()
    start = clock.t
    apps = [App("web", "web", port=8701), App("job", "task", task="J"), App("demo-x", "web", port=8702, sample=True)]
    registry = {"apps": apps}

    def load():
        value = registry["apps"]
        if isinstance(value, Exception):
            raise value
        return list(value)

    prober, notifier = FakeProber(), FakeNotifier()
    wd = Watchdog(WATCH, load, prober, notifier, clock=clock, started_at=start, status_port=8712)

    def at(offset: float):
        clock.t = start + offset
        return wd.run_cycle()

    return wd, prober, notifier, registry, at


def app_status(snapshot, name):
    return [a for a in snapshot["apps"] if a["name"] == name][0]["status"]


def test_pending_before_first_cycle(env):
    wd, *_ = env
    snap = wd.snapshot()
    assert snap["service"]["cycles"] == 0
    assert snap["apps"] == []  # registry not loaded until the first cycle


def test_down_from_logon_alerts_ten_minutes_after_grace(env):
    wd, prober, notifier, _reg, at = env
    prober.status["web"] = Status.DOWN
    snap = at(0)
    assert app_status(snap, "web") == "starting"
    assert snap["service"]["in_grace"] is True
    for t in range(120, 900, 120):  # 120 .. 840: no alert yet (grace ends 300, +600 = 900)
        at(t)
    assert notifier.sent == []
    snap = at(960)
    assert app_status(snap, "web") == "down"
    assert len(notifier.sent) == 1
    subject, body = notifier.sent[0]
    assert subject == "[HubWatch] DOWN: web"
    assert "port: down - fake down" in body
    assert "127.0.0.1:8712" in body
    at(1080)
    at(5000)
    assert len(notifier.sent) == 1  # once only


def test_down_after_grace_alerts_after_ten_minutes(env):
    _wd, prober, notifier, _reg, at = env
    at(0)
    prober.status["web"] = Status.DOWN
    at(1000)
    at(1599)
    assert notifier.sent == []
    at(1600)
    assert [s for s, _ in notifier.sent] == ["[HubWatch] DOWN: web"]


def test_short_outage_sends_nothing_and_resets_clock(env):
    _wd, prober, notifier, _reg, at = env
    at(1000)
    prober.status["web"] = Status.DOWN
    at(1100)
    prober.status["web"] = Status.UP
    at(1500)
    prober.status["web"] = Status.DOWN
    at(1600)
    at(2100)  # only 500 s into the second outage
    assert notifier.sent == []
    at(2200)
    assert len(notifier.sent) == 1


def test_recovery_sent_once_after_alert(env):
    _wd, prober, notifier, _reg, at = env
    prober.status["web"] = Status.DOWN
    at(400)
    at(1100)
    assert len(notifier.sent) == 1
    prober.status["web"] = Status.UP
    snap = at(1500)
    assert app_status(snap, "web") == "up"
    assert [s for s, _ in notifier.sent] == ["[HubWatch] DOWN: web", "[HubWatch] RECOVERED: web"]
    assert "after 18 min down" in notifier.sent[1][1]
    at(1700)
    assert len(notifier.sent) == 2
    # A new outage needs a fresh 10 minutes and alerts again.
    prober.status["web"] = Status.DOWN
    at(2000)
    at(2599)
    assert len(notifier.sent) == 2
    at(2600)
    assert len(notifier.sent) == 3


def test_failed_send_is_retried_next_cycle(env):
    _wd, prober, notifier, _reg, at = env
    prober.status["web"] = Status.DOWN
    notifier.fail = True
    at(400)
    at(1100)
    snap = at(1220)
    assert notifier.sent == []
    assert snap["service"]["email"]["last_error"] == "fake failure"
    notifier.fail = False
    at(1340)
    at(1460)
    assert [s for s, _ in notifier.sent] == ["[HubWatch] DOWN: web"]


def test_failed_recovery_send_is_retried(env):
    _wd, prober, notifier, _reg, at = env
    prober.status["web"] = Status.DOWN
    at(400)
    at(1100)
    prober.status["web"] = Status.UP
    notifier.fail = True
    at(1220)
    notifier.fail = False
    at(1340)
    assert [s for s, _ in notifier.sent] == ["[HubWatch] DOWN: web", "[HubWatch] RECOVERED: web"]


def test_apps_crossing_together_share_one_email(env):
    _wd, prober, notifier, _reg, at = env
    prober.status["web"] = Status.DOWN
    prober.status["job"] = Status.DOWN
    at(0)
    at(1000)
    assert [s for s, _ in notifier.sent] == ["[HubWatch] DOWN: web, job"]


def test_unknown_never_alerts(env):
    _wd, prober, notifier, _reg, at = env
    prober.status["job"] = Status.UNKNOWN
    for t in range(0, 5000, 120):
        snap = at(t)
    assert notifier.sent == []
    assert app_status(snap, "job") == "unknown"


def test_unknown_does_not_reset_down_clock(env):
    _wd, prober, notifier, _reg, at = env
    prober.status["web"] = Status.DOWN
    at(400)
    prober.status["web"] = Status.UNKNOWN
    at(700)
    prober.status["web"] = Status.DOWN
    at(1000)
    assert len(notifier.sent) == 1


def test_sample_apps_never_alert(env):
    _wd, prober, notifier, _reg, at = env
    prober.status["demo-x"] = Status.DOWN
    for t in range(0, 5000, 120):
        snap = at(t)
    assert notifier.sent == []
    assert app_status(snap, "demo-x") == "down"
    assert snap["summary"]["samples"] == 1
    assert snap["summary"]["down"] == 0  # summary counts real apps only


def test_invalid_registry_keeps_previous_apps(env):
    _wd, _prober, _notifier, registry, at = env
    at(0)
    registry["apps"] = RegistryError("apps.toml: bad")
    snap = at(120)
    assert snap["service"]["registry_error"] == "apps.toml: bad"
    assert {a["name"] for a in snap["apps"]} == {"web", "job", "demo-x"}


def test_removed_app_is_forgotten(env):
    wd, prober, notifier, registry, at = env
    prober.status["web"] = Status.DOWN
    at(400)
    registry["apps"] = [App("job", "task", task="J")]
    snap = at(1100)
    assert [a["name"] for a in snap["apps"]] == ["job"]
    assert notifier.sent == []


def test_snapshot_shape(env):
    wd, prober, _notifier, _reg, at = env
    prober.status["web"] = Status.DOWN
    snap = at(500)
    assert set(snap) == {"service", "summary", "apps", "generated_at"}
    web = [a for a in snap["apps"] if a["name"] == "web"][0]
    assert web["down_since"] == wd.started_at + 500
    assert web["checks"] == [{"check": "port", "status": "down", "detail": "fake down"}]
    assert snap["summary"] == {"apps": 2, "samples": 1, "up": 1, "down": 1, "starting": 0, "unknown": 0, "pending": 0}
    assert wd.snapshot() is snap


# --------------------------------------------------------------------------- loop


def test_run_loop_runs_every_interval_until_stopped(env):
    wd, prober, *_ = env
    fake_time = {"t": 0.0}
    waits = []

    def wait(seconds):
        waits.append(seconds)
        fake_time["t"] += seconds

    def should_stop():
        return prober.calls >= 3 and fake_time["t"] >= 240

    run_loop(wd, 120, should_stop, wait, monotonic=lambda: fake_time["t"])
    assert prober.calls == 3
    assert max(waits) <= 1.0  # stop requests are checked at least every second
    assert fake_time["t"] == pytest.approx(240)


def test_run_loop_survives_a_crashing_cycle(env):
    wd, prober, *_ = env
    calls = {"n": 0}

    def boom():
        calls["n"] += 1
        raise RuntimeError("probe exploded")

    wd.run_cycle = boom
    fake_time = {"t": 0.0}

    def wait(seconds):
        fake_time["t"] += seconds

    run_loop(wd, 10, lambda: calls["n"] >= 2, wait, monotonic=lambda: fake_time["t"])
    assert calls["n"] == 2
