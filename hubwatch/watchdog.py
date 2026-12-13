"""The watch loop: probe every app, track how long each has been down, send alerts.

Rules (see DECISIONS.md D8-D11):
- For `grace_seconds` after the service starts (it starts at logon), failures show as
  "starting" and the down clock does not run.
- An app must be down continuously for `alert_after_seconds` (after grace) before one
  email goes out. When it comes back, exactly one recovery email follows.
- "unknown" (a probe could not run) neither starts nor resets the down clock.
- Sample apps are shown but never alert.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from hubwatch import __version__
from hubwatch.alerts import Notifier
from hubwatch.config import WatchConfig
from hubwatch.probes import AppResult, Status
from hubwatch.registry import App, RegistryError

log = logging.getLogger(__name__)


class ProberLike:
    def probe(self, apps: Sequence[App]) -> dict[str, AppResult]: ...


@dataclass
class AppState:
    first_fail_at: float | None = None
    alert_sent: bool = False
    last: AppResult | None = None


def fmt_time(ts: float | None) -> str:
    if ts is None:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def fmt_duration(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 120:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min"


class Watchdog:
    def __init__(
        self,
        watch: WatchConfig,
        load_apps: Callable[[], list[App]],
        prober: ProberLike,
        notifier: Notifier,
        clock: Callable[[], float] = time.time,
        started_at: float | None = None,
        status_port: int | None = None,
        email_enabled: bool = True,
    ):
        self.watch = watch
        self.load_apps = load_apps
        self.prober = prober
        self.notifier = notifier
        self.clock = clock
        self.started_at = clock() if started_at is None else started_at
        self.grace_end = self.started_at + watch.grace_seconds
        self.status_port = status_port
        self.email_enabled = email_enabled
        self.cycles = 0
        self.last_cycle_at: float | None = None
        self.registry_error: str | None = None
        self._apps: list[App] = []
        self._states: dict[str, AppState] = {}
        self._lock = threading.Lock()
        self._snapshot = self._build_snapshot(self.started_at)

    # ------------------------------------------------------------------ cycle

    def _reload_apps(self) -> None:
        try:
            self._apps = list(self.load_apps())
            self.registry_error = None
        except RegistryError as exc:
            self.registry_error = str(exc)
            log.error("apps.toml is invalid; keeping the previous registry: %s", exc)

    def run_cycle(self) -> dict[str, Any]:
        self._reload_apps()
        apps = list(self._apps)
        results = self.prober.probe(apps)
        now = self.clock()

        live = {a.name for a in apps}
        for name in list(self._states):
            if name not in live:
                del self._states[name]

        to_alert: list[tuple[App, AppState]] = []
        to_recover: list[tuple[App, float | None]] = []
        for app in apps:
            st = self._states.setdefault(app.name, AppState())
            result = results.get(app.name)
            st.last = result
            if result is None:
                continue
            if result.status == Status.DOWN:
                if st.first_fail_at is None:
                    st.first_fail_at = now
                    log.info("%s is down: %s", app.name, result.summary)
                clock_start = max(st.first_fail_at, self.grace_end)
                if not app.sample and not st.alert_sent and now - clock_start >= self.watch.alert_after_seconds:
                    to_alert.append((app, st))
            elif result.status == Status.UP:
                if st.first_fail_at is not None:
                    log.info("%s is up again", app.name)
                if st.alert_sent:
                    to_recover.append((app, st.first_fail_at))
                st.first_fail_at = None

        if to_alert:
            subject, body = self._down_message(to_alert, now)
            if self.notifier.send(subject, body):
                for _app, st in to_alert:
                    st.alert_sent = True
        if to_recover:
            subject, body = self._recovery_message(to_recover, now)
            if self.notifier.send(subject, body):
                for app, _since in to_recover:
                    self._states[app.name].alert_sent = False

        self.cycles += 1
        self.last_cycle_at = now
        snapshot = self._build_snapshot(now)
        with self._lock:
            self._snapshot = snapshot
        return snapshot

    # ------------------------------------------------------------------ messages

    def _status_hint(self) -> str:
        if self.status_port is None:
            return ""
        return f"\nStatus page on the PC: http://127.0.0.1:{self.status_port}/\n"

    def _down_message(self, items: list[tuple[App, AppState]], now: float) -> tuple[str, str]:
        names = [app.name for app, _ in items]
        subject = "[HubWatch] DOWN: " + _join_names(names)
        lines = [f"HubWatch: {len(items)} app(s) have been down for at least {fmt_duration(self.watch.alert_after_seconds)}.", ""]
        for app, st in items:
            since = st.first_fail_at
            lines.append(f"{app.name} ({app.kind}) - down since {fmt_time(since)}")
            if st.last is not None:
                for check in st.last.checks:
                    lines.append(f"  {check.check}: {check.status} - {check.detail}")
            lines.append("")
        lines.append("You will get one more email when it recovers.")
        return subject, "\n".join(lines) + self._status_hint()

    def _recovery_message(self, items: list[tuple[App, float | None]], now: float) -> tuple[str, str]:
        subject = "[HubWatch] RECOVERED: " + _join_names([app.name for app, _ in items])
        lines = ["HubWatch: back up.", ""]
        for app, since in items:
            if since is not None:
                lines.append(f"{app.name} ({app.kind}) is up again after {fmt_duration(now - since)} down.")
            else:
                lines.append(f"{app.name} ({app.kind}) is up again.")
        return subject, "\n".join(lines) + "\n" + self._status_hint()

    # ------------------------------------------------------------------ snapshot

    def display_status(self, app: App, st: AppState | None, now: float) -> str:
        if st is None or st.last is None:
            return "pending"
        if st.last.status == Status.DOWN and now < self.grace_end:
            return "starting"
        return str(st.last.status)

    def _build_snapshot(self, now: float) -> dict[str, Any]:
        apps_out = []
        counts = {"up": 0, "down": 0, "starting": 0, "unknown": 0, "pending": 0}
        for app in self._apps:
            st = self._states.get(app.name)
            status = self.display_status(app, st, now)
            if not app.sample:
                counts[status] += 1
            apps_out.append(
                {
                    "name": app.name,
                    "kind": app.kind,
                    "port": app.port,
                    "sample": app.sample,
                    "status": status,
                    "down_since": st.first_fail_at if st else None,
                    "alert_sent": st.alert_sent if st else False,
                    "checked_at": st.last.checked_at if st and st.last else None,
                    "checks": [c.to_dict() for c in st.last.checks] if st and st.last else [],
                }
            )
        return {
            "service": {
                "version": __version__,
                "started_at": self.started_at,
                "grace_until": self.grace_end,
                "in_grace": now < self.grace_end,
                "interval_seconds": self.watch.interval_seconds,
                "last_cycle_at": self.last_cycle_at,
                "cycles": self.cycles,
                "registry_error": self.registry_error,
                "email": {"enabled": self.email_enabled, "last_error": self.notifier.last_error},
            },
            "summary": {"apps": sum(1 for a in self._apps if not a.sample), "samples": sum(1 for a in self._apps if a.sample), **counts},
            "apps": apps_out,
            "generated_at": now,
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot


def _join_names(names: list[str], limit: int = 4) -> str:
    if len(names) <= limit:
        return ", ".join(names)
    return ", ".join(names[:limit]) + f" (+{len(names) - limit} more)"


def run_loop(
    watchdog: Watchdog,
    interval: float,
    should_stop: Callable[[], bool],
    wait: Callable[[float], object],
    monotonic: Callable[[], float] = time.monotonic,
    step: float = 1.0,
) -> None:
    """Run a cycle every `interval` seconds until `should_stop()`; checks it every `step` s."""
    while not should_stop():
        started = monotonic()
        try:
            watchdog.run_cycle()
        except Exception:  # keep the service alive; the next cycle may succeed
            log.exception("watch cycle failed; retrying next interval")
        deadline = started + interval
        while not should_stop():
            left = deadline - monotonic()
            if left <= 0:
                break
            wait(min(step, left))
