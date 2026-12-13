"""Stretch S2: alert state survives service restarts."""

import json

from hubwatch.config import WatchConfig
from hubwatch.probes import Status
from hubwatch.registry import App
from hubwatch.watchdog import Watchdog
from tests.test_watchdog import FakeClock, FakeNotifier, FakeProber

WATCH = WatchConfig(interval_seconds=120, grace_seconds=300, alert_after_seconds=600)
APPS = [App("web", "web", port=8701), App("job", "task", task="J")]


def make(state_path, clock, prober, notifier, started_offset=0.0):
    return Watchdog(
        WATCH,
        lambda: list(APPS),
        prober,
        notifier,
        clock=clock,
        started_at=clock.t + started_offset,
        state_path=state_path,
    )


def test_restart_during_outage_does_not_repeat_down_email(tmp_path):
    state = tmp_path / "state.json"
    clock, prober, notifier = FakeClock(), FakeProber(), FakeNotifier()
    t0 = clock.t
    prober.status["web"] = Status.DOWN
    wd = make(state, clock, prober, notifier)
    clock.t = t0 + 400
    wd.run_cycle()
    clock.t = t0 + 1000
    wd.run_cycle()
    assert [s for s, _ in notifier.sent] == ["[HubWatch] DOWN: web"]
    saved = json.loads(state.read_text(encoding="utf-8"))
    assert saved["apps"]["web"] == {"first_fail_at": t0 + 400, "alert_sent": True}
    assert "job" not in saved["apps"]  # nothing to remember for healthy apps

    # Service restarts (crash, upgrade or reboot) while the app is still down.
    clock.t = t0 + 2000
    wd2 = make(state, clock, prober, notifier)
    for offset in (2000, 2500, 3000, 4000):
        clock.t = t0 + offset
        wd2.run_cycle()
    assert len(notifier.sent) == 1  # no duplicate DOWN

    # It recovers: the recovery email still goes out, with the original outage length.
    prober.status["web"] = Status.UP
    clock.t = t0 + 4400
    wd2.run_cycle()
    assert [s for s, _ in notifier.sent] == ["[HubWatch] DOWN: web", "[HubWatch] RECOVERED: web"]
    assert "after 66 min down" in notifier.sent[1][1]
    assert json.loads(state.read_text(encoding="utf-8"))["apps"] == {}


def test_restored_first_failure_still_respects_grace(tmp_path):
    state = tmp_path / "state.json"
    clock, prober, notifier = FakeClock(), FakeProber(), FakeNotifier()
    state.write_text(json.dumps({"version": 1, "apps": {"web": {"first_fail_at": clock.t - 86400, "alert_sent": False}}}))
    prober.status["web"] = Status.DOWN
    wd = make(state, clock, prober, notifier)
    t0 = clock.t
    for offset in (0, 120, 299, 600, 899):
        clock.t = t0 + offset
        snap = wd.run_cycle()
    assert notifier.sent == []  # grace ends at 300, alert not before 900
    assert [a["status"] for a in snap["apps"] if a["name"] == "web"] == ["down"]
    clock.t = t0 + 900
    wd.run_cycle()
    assert len(notifier.sent) == 1


def test_unreadable_or_odd_state_is_ignored(tmp_path, caplog):
    clock, prober, notifier = FakeClock(), FakeProber(), FakeNotifier()
    state = tmp_path / "state.json"
    for content in ("{not json", '["list"]', json.dumps({"apps": {"web": "x", "job": {"first_fail_at": True}}})):
        state.write_text(content, encoding="utf-8")
        wd = make(state, clock, prober, notifier)
        wd.run_cycle()
    assert notifier.sent == []
    assert "state file" in caplog.text


def test_state_for_removed_apps_is_dropped(tmp_path):
    clock, prober, notifier = FakeClock(), FakeProber(), FakeNotifier()
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"version": 1, "apps": {"gone": {"first_fail_at": 1.0, "alert_sent": True}}}))
    wd = make(state, clock, prober, notifier)
    wd.run_cycle()
    assert json.loads(state.read_text(encoding="utf-8"))["apps"] == {}
    assert notifier.sent == []  # no recovery mail for an app that was unregistered


def test_no_state_path_means_no_file(tmp_path):
    clock, prober, notifier = FakeClock(), FakeProber(), FakeNotifier()
    wd = Watchdog(WATCH, lambda: list(APPS), prober, notifier, clock=clock)
    wd.run_cycle()
    assert list(tmp_path.iterdir()) == []
