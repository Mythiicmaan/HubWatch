"""Read-only status page for phones.

Routes: `/` (HTML), `/api/status` (JSON), `/health` (HubWatch's own liveness).
Bound to 127.0.0.1 only; reach it from a phone with `tailscale serve`. GET/HEAD only,
no scripts, no external assets, every value HTML-escaped.
"""

from __future__ import annotations

import json
import logging
import socket
import socketserver
import time
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import urlsplit

from hubwatch import __version__

log = logging.getLogger(__name__)

BIND_HOST = "127.0.0.1"

SnapshotProvider = Callable[[], dict[str, Any]]
HealthProvider = Callable[[], tuple[bool, dict[str, Any]]]

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}

STATUS_ORDER = {"down": 0, "starting": 1, "unknown": 2, "pending": 3, "up": 4}
STATUS_LABEL = {"down": "DOWN", "starting": "STARTING", "unknown": "UNKNOWN", "pending": "PENDING", "up": "UP"}


class StatusServer(ThreadingHTTPServer):
    daemon_threads = True
    # http.server enables SO_REUSEADDR, which on Windows lets another socket bind the same
    # port. Use exclusive binding instead.
    allow_reuse_address = False

    def __init__(self, port: int, snapshot: SnapshotProvider, health: HealthProvider):
        self.snapshot_provider = snapshot
        self.health_provider = health
        # The host is not a parameter: binding anything but loopback is not possible.
        super().__init__((BIND_HOST, port), StatusHandler)

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # Skip HTTPServer.server_bind: it does a reverse-DNS lookup we don't need.
        socketserver.TCPServer.server_bind(self)
        self.server_name = BIND_HOST
        self.server_port = self.server_address[1]

    @property
    def port(self) -> int:
        return self.server_address[1]


class StatusHandler(BaseHTTPRequestHandler):
    server: StatusServer
    server_version = "HubWatch"
    sys_version = ""

    def do_GET(self) -> None:
        self._dispatch(head=False)

    def do_HEAD(self) -> None:
        self._dispatch(head=True)

    def _not_allowed(self) -> None:
        self._send(HTTPStatus.METHOD_NOT_ALLOWED, "text/plain; charset=utf-8", b"read-only\n", extra={"Allow": "GET, HEAD"})

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_allowed

    def _dispatch(self, head: bool) -> None:
        path = urlsplit(self.path).path
        try:
            if path in ("/", "/index.html"):
                body = render_html(self.server.snapshot_provider()).encode("utf-8")
                self._send(HTTPStatus.OK, "text/html; charset=utf-8", body, head)
            elif path == "/api/status":
                body = json.dumps(self.server.snapshot_provider(), indent=1).encode("utf-8")
                self._send(HTTPStatus.OK, "application/json", body, head)
            elif path == "/health":
                ok, payload = self.server.health_provider()
                code = HTTPStatus.OK if ok else HTTPStatus.SERVICE_UNAVAILABLE
                self._send(code, "application/json", json.dumps(payload).encode("utf-8"), head)
            else:
                self._send(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"not found\n", head)
        except Exception:
            log.exception("status page error")
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, "text/plain; charset=utf-8", b"internal error\n", head)

    def _send(
        self,
        code: HTTPStatus,
        ctype: str,
        body: bytes,
        head: bool = False,
        extra: dict[str, str] | None = None,
    ) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for key, value in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(key, value)
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        log.debug("%s %s", self.client_address[0], format % args)


# --------------------------------------------------------------------------- HTML


def _clock(ts: float | None, now: float) -> str:
    if not ts:
        return "-"
    t, n = time.localtime(ts), time.localtime(now)
    if (t.tm_year, t.tm_yday) == (n.tm_year, n.tm_yday):
        return time.strftime("%H:%M", t)
    return time.strftime("%d %b %H:%M", t)


def _ago(ts: float | None, now: float) -> str:
    if not ts:
        return ""
    minutes = int(max(0, now - ts) // 60)
    if minutes < 1:
        return "just now"
    if minutes < 120:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min"


def _headline(summary: dict[str, int]) -> tuple[str, str]:
    total = summary.get("apps", 0)
    if total == 0:
        if summary.get("samples"):
            return "neutral", "Only sample apps so far"
        return "neutral", "No apps registered yet"
    if summary.get("down"):
        return "bad", f"{summary['down']} of {total} down"
    if summary.get("starting"):
        return "warn", f"{summary['starting']} of {total} still starting"
    if summary.get("unknown"):
        return "warn", f"{summary['unknown']} of {total} unknown"
    if summary.get("pending"):
        return "neutral", "First check running..."
    return "good", f"All {total} apps up" if total != 1 else "1 app up"


CSS = """
:root{color-scheme:light dark;--bg:#f6f7f9;--card:#fff;--fg:#1d2329;--muted:#5d6873;--line:#dde2e7;
--up:#17703a;--up-bg:#e3f4e8;--down:#b42318;--down-bg:#fde8e6;--warn:#8a5a00;--warn-bg:#fff1d6;--na:#4b5563;--na-bg:#eceff2}
@media (prefers-color-scheme:dark){:root{--bg:#111418;--card:#1b2027;--fg:#e8edf2;--muted:#9aa6b2;--line:#2c333c;
--up:#6fd394;--up-bg:#173823;--down:#ff8f84;--down-bg:#47201c;--warn:#f5c46b;--warn-bg:#3d2f12;--na:#b8c2cc;--na-bg:#2a3038}}
*{box-sizing:border-box}body{margin:0;font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--fg)}
header{padding:18px 16px 8px;max-width:640px;margin:auto}h1{font-size:20px;margin:0 0 6px}
.headline{font-size:22px;font-weight:650;margin:0}.headline.good{color:var(--up)}.headline.bad{color:var(--down)}.headline.warn{color:var(--warn)}
.meta{color:var(--muted);font-size:14px;margin:4px 0 0}
.banner{margin:10px 0 0;padding:10px 12px;border-radius:10px;background:var(--warn-bg);color:var(--warn);font-size:14px}
main{max-width:640px;margin:auto;padding:4px 12px 12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px 14px;margin:10px 0}
.card.down{border-color:var(--down)}
.row{display:flex;align-items:center;justify-content:space-between;gap:10px}
.name{font-weight:650;font-size:17px;overflow-wrap:anywhere}
.pill{font-size:12px;font-weight:700;letter-spacing:.04em;padding:3px 9px;border-radius:999px;white-space:nowrap}
.pill.up{color:var(--up);background:var(--up-bg)}.pill.down{color:var(--down);background:var(--down-bg)}
.pill.starting,.pill.unknown{color:var(--warn);background:var(--warn-bg)}.pill.pending{color:var(--na);background:var(--na-bg)}
.sub{color:var(--muted);font-size:14px;margin-top:2px}
ul{list-style:none;margin:8px 0 0;padding:0}li{font-size:14px;padding:3px 0;border-top:1px dashed var(--line);overflow-wrap:anywhere}
li b{display:inline-block;min-width:62px;font-weight:600}li .s-down{color:var(--down)}li .s-unknown{color:var(--warn)}
footer{max-width:640px;margin:auto;padding:4px 16px 24px;color:var(--muted);font-size:13px}
""".strip()


def _app_card(app: dict[str, Any], now: float) -> str:
    status = app.get("status", "pending")
    label = STATUS_LABEL.get(status, status.upper())
    bits = [escape(app.get("kind", ""))]
    if app.get("port") is not None:
        bits.append(f"port {int(app['port'])}")
    if app.get("sample"):
        bits.append("sample")
    if status in ("down", "starting") and app.get("down_since"):
        bits.append(f"failing for {escape(_ago(app['down_since'], now))}")
    if app.get("alert_sent"):
        bits.append("alert sent")
    checks = "".join(
        f'<li><b>{escape(c.get("check", ""))}</b> '
        f'<span class="s-{escape(c.get("status", ""))}">{escape(c.get("detail", ""))}</span></li>'
        for c in app.get("checks", [])
    )
    return (
        f'<section class="card {escape(status)}">'
        f'<div class="row"><span class="name">{escape(app.get("name", ""))}</span>'
        f'<span class="pill {escape(status)}">{escape(label)}</span></div>'
        f'<div class="sub">{" &middot; ".join(bits)}</div>'
        f'{"<ul>" + checks + "</ul>" if checks else ""}'
        "</section>"
    )


def render_html(snapshot: dict[str, Any], now: float | None = None) -> str:
    now = time.time() if now is None else now
    service = snapshot.get("service", {})
    summary = snapshot.get("summary", {})
    first_check_pending = not service.get("last_cycle_at")
    if first_check_pending:
        cls, headline = "neutral", "First check running..."
    else:
        cls, headline = _headline(summary)
    apps = sorted(
        snapshot.get("apps", []),
        key=lambda a: (bool(a.get("sample")), STATUS_ORDER.get(a.get("status"), 9), a.get("name", "")),
    )
    interval = int(service.get("interval_seconds") or 120)
    checked = "Not checked yet" if first_check_pending else f"Checked {_clock(service.get('last_cycle_at'), now)}"
    meta = [escape(checked), f"every {max(1, interval // 60)} min"]
    banners = []
    if service.get("in_grace"):
        banners.append(
            f"Starting up: failures are ignored until {escape(_clock(service.get('grace_until'), now))}."
        )
    if service.get("registry_error"):
        banners.append(f"apps.toml has an error; showing the last good list. {escape(service['registry_error'])}")
    email = service.get("email") or {}
    if email.get("enabled") is False:
        banners.append("Email alerts are disabled in config.toml.")
    elif email.get("last_error"):
        banners.append(f"Email alerts are failing: {escape(email['last_error'])}.")
    empty = "Refresh in a moment." if first_check_pending else "Nothing to show yet."
    cards = "".join(_app_card(a, now) for a in apps) or f'<p class="meta">{empty}</p>'
    title = f"HubWatch - {headline}"
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="refresh" content="60">'
        '<meta name="robots" content="noindex">'
        f"<title>{escape(title)}</title><style>{CSS}</style></head><body>"
        f'<header><h1>HubWatch</h1><p class="headline {cls}">{escape(headline)}</p>'
        f'<p class="meta">{" &middot; ".join(meta)}</p>'
        + "".join(f'<p class="banner">{b}</p>' for b in banners)
        + f"</header><main>{cards}</main>"
        f"<footer>Read-only &middot; refreshes every minute &middot; HubWatch {escape(__version__)}</footer>"
        "</body></html>"
    )
