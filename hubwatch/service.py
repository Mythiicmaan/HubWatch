"""`hubwatch serve` (the long-running watchdog) and `hubwatch demo`."""

from __future__ import annotations

import logging
import signal
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from typing import Any

from hubwatch import __version__
from hubwatch.alerts import EmailNotifier, LogOnlyNotifier
from hubwatch.config import Config, WatchConfig
from hubwatch.lock import AlreadyRunning, SingleInstanceLock
from hubwatch.paths import Paths
from hubwatch.probes import AppResult, CheckResult, Prober, Status
from hubwatch.registry import App, load_registry
from hubwatch.watchdog import Watchdog, run_loop
from hubwatch.web import StatusServer

log = logging.getLogger("hubwatch.service")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_ALREADY_RUNNING = 3

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup_logging(paths: Paths, console: bool = True) -> None:
    paths.ensure()
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in list(root.handlers):
        if getattr(handler, "_hubwatch", False):
            root.removeHandler(handler)
            handler.close()
    file_handler = RotatingFileHandler(paths.log_file, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter(LOG_FORMAT))
    file_handler._hubwatch = True  # type: ignore[attr-defined]
    root.addHandler(file_handler)
    if console and sys.stderr is not None:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(logging.Formatter(LOG_FORMAT))
        stream._hubwatch = True  # type: ignore[attr-defined]
        root.addHandler(stream)


def _install_signal_handlers(stop: threading.Event) -> None:
    if threading.current_thread() is not threading.main_thread():
        return

    def handler(signum, _frame):
        log.info("signal %s received; stopping", signum)
        stop.set()

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, handler)
            except (OSError, ValueError):
                pass


class _StatusPage:
    """Owns the HTTP server; if the port is busy, keeps watching and retries each cycle."""

    def __init__(self, port: int, snapshot, health):
        self.port = port
        self.snapshot = snapshot
        self.health = health
        self.server: StatusServer | None = None
        self.thread: threading.Thread | None = None
        self._warned = False

    def ensure(self) -> None:
        if self.server is not None:
            return
        try:
            self.server = StatusServer(self.port, self.snapshot, self.health)
        except OSError as exc:
            if not self._warned:
                log.error("status page cannot bind 127.0.0.1:%d (%s); will retry every cycle", self.port, exc)
                self._warned = True
            return
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.5}, name="status-page", daemon=True
        )
        self.thread.start()
        log.info("status page on http://127.0.0.1:%d/", self.server.port)

    def close(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)
        self.server = self.thread = None


def make_health(watchdog: Watchdog, interval: int, clock=time.time):
    stale_after = 3 * interval + 60

    def health() -> tuple[bool, dict[str, Any]]:
        now = clock()
        reference = watchdog.last_cycle_at or watchdog.started_at
        ok = now - reference < stale_after
        return ok, {
            "status": "ok" if ok else "stale",
            "version": __version__,
            "cycles": watchdog.cycles,
            "last_cycle_at": watchdog.last_cycle_at,
        }

    return health


def serve(paths: Paths, cfg: Config, prober=None, notifier=None, console: bool = True) -> int:
    setup_logging(paths, console=console)
    lock = SingleInstanceLock(paths.lock_file)
    try:
        lock.acquire()
    except AlreadyRunning as exc:
        log.error("%s; exiting", exc)
        return EXIT_ALREADY_RUNNING
    stop = threading.Event()
    page: _StatusPage | None = None
    try:
        paths.stop_file.unlink(missing_ok=True)
        _install_signal_handlers(stop)
        watchdog = Watchdog(
            cfg.watch,
            lambda: load_registry(paths.registry),
            prober or Prober(timeout=cfg.watch.probe_timeout_seconds),
            notifier or EmailNotifier(cfg.email),
            status_port=cfg.status_page.port,
            email_enabled=cfg.email.enabled,
            state_path=paths.state_file,
        )
        page = _StatusPage(cfg.status_page.port, watchdog.snapshot, make_health(watchdog, cfg.watch.interval_seconds))
        log.info(
            "HubWatch %s started (check every %ds, grace %ds, alert after %ds, email %s)",
            __version__,
            cfg.watch.interval_seconds,
            cfg.watch.grace_seconds,
            cfg.watch.alert_after_seconds,
            "on" if cfg.email.enabled else "off",
        )

        class _Cycle:
            def run_cycle(self_inner):
                page.ensure()
                return watchdog.run_cycle()

        def should_stop() -> bool:
            if stop.is_set():
                return True
            if paths.stop_file.exists():
                log.info("stop requested (hubwatch stop)")
                stop.set()
                return True
            return False

        page.ensure()  # serve /health right away, before the first (slower) probe cycle
        try:
            run_loop(_Cycle(), cfg.watch.interval_seconds, should_stop, stop.wait)  # type: ignore[arg-type]
        except KeyboardInterrupt:
            log.info("interrupted; stopping")
        return EXIT_OK
    finally:
        if page is not None:
            page.close()
        try:
            paths.stop_file.unlink(missing_ok=True)
        except OSError:
            pass
        lock.release()
        log.info("HubWatch stopped")


# --------------------------------------------------------------------------- demo

DEMO_APPS: tuple[App, ...] = (
    App("recipes", "web", port=8701, task="\\HomeApps\\Recipes", health_url="http://127.0.0.1:8701/health"),
    App("photo-share", "web", port=8702, health_url="http://127.0.0.1:8702/healthz"),
    App("backup-verifier", "task", task="\\HomeApps\\NightlyBackupVerifier"),
    App("clipboard-tray", "tray", process="ClipTray.exe"),
    App("media-indexer", "task", task="\\HomeApps\\MediaIndexer"),
)


class DemoProber:
    """Scripted fake results; touches nothing on the machine."""

    def __init__(self, clock=time.time):
        self.clock = clock

    def probe(self, apps):
        now = self.clock()
        canned = {
            "recipes": (
                CheckResult("task", Status.UP, "Running; running now"),
                CheckResult("port", Status.UP, "127.0.0.1:8701 accepting connections"),
                CheckResult("health", Status.UP, "HTTP 200 in 14 ms"),
            ),
            "photo-share": (
                CheckResult("port", Status.DOWN, "127.0.0.1:8702 refused the connection"),
                CheckResult("health", Status.DOWN, "connection refused"),
            ),
            "backup-verifier": (CheckResult("task", Status.UP, "Ready; last run succeeded (03:00)"),),
            "clipboard-tray": (CheckResult("process", Status.UP, "ClipTray.exe is running"),),
            "media-indexer": (CheckResult("task", Status.UNKNOWN, "cannot read task: Access is denied."),),
        }
        out = {}
        for app in apps:
            checks = canned.get(app.name, (CheckResult("port", Status.UP, "fake"),))
            status = Status.DOWN if any(c.status == Status.DOWN for c in checks) else (
                Status.UNKNOWN if any(c.status == Status.UNKNOWN for c in checks) else Status.UP
            )
            out[app.name] = AppResult(app.name, status, checks, now)
        return out


def build_demo_watchdog(now: float | None = None) -> Watchdog:
    """A watchdog full of fake data: one app down for 25 minutes (alert 'sent' to nobody)."""
    now = time.time() if now is None else now
    t = {"now": now - 25 * 60}
    clock = lambda: t["now"]  # noqa: E731
    watch = WatchConfig(interval_seconds=120, grace_seconds=300, alert_after_seconds=600)
    wd = Watchdog(
        watch,
        lambda: list(DEMO_APPS),
        DemoProber(clock),
        LogOnlyNotifier(),
        clock=clock,
        started_at=now - 3600,
        status_port=None,
        email_enabled=True,
    )
    wd.run_cycle()  # first failure 25 min ago
    t["now"] = now
    wd.run_cycle()  # now: down long enough to have "alerted"
    wd.clock = time.time
    wd.prober = DemoProber()
    return wd


def run_demo(port: int = 0, seconds: float | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    wd = build_demo_watchdog()
    server = StatusServer(port, wd.snapshot, lambda: (True, {"status": "ok", "demo": True}))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True)
    thread.start()
    print(f"HubWatch demo (fake data) on http://127.0.0.1:{server.port}/  - Ctrl+C to stop", flush=True)
    stop = threading.Event()
    _install_signal_handlers(stop)
    deadline = None if seconds is None else time.monotonic() + seconds
    try:
        while not stop.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                break
            stop.wait(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    return EXIT_OK
