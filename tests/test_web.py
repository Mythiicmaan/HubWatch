import inspect
import json
import socket
import threading

import pytest

from hubwatch.web import StatusServer, render_html
from tests.helpers import http

NOW = 1_700_000_000.0

SNAPSHOT = {
    "service": {
        "version": "0.1.0",
        "started_at": NOW - 3600,
        "grace_until": NOW - 3300,
        "in_grace": False,
        "interval_seconds": 120,
        "last_cycle_at": NOW - 30,
        "cycles": 30,
        "registry_error": None,
        "email": {"enabled": True, "last_error": None},
    },
    "summary": {"apps": 2, "samples": 1, "up": 1, "down": 1, "starting": 0, "unknown": 0, "pending": 0},
    "apps": [
        {
            "name": "recipes",
            "kind": "web",
            "port": 8701,
            "sample": False,
            "status": "up",
            "down_since": None,
            "alert_sent": False,
            "checked_at": NOW - 30,
            "checks": [{"check": "port", "status": "up", "detail": "127.0.0.1:8701 accepting connections"}],
        },
        {
            "name": "photo-share",
            "kind": "web",
            "port": 8702,
            "sample": False,
            "status": "down",
            "down_since": NOW - 1500,
            "alert_sent": True,
            "checked_at": NOW - 30,
            "checks": [{"check": "health", "status": "down", "detail": "<script>alert('x')</script>"}],
        },
        {
            "name": "demo-x",
            "kind": "tray",
            "port": None,
            "sample": True,
            "status": "down",
            "down_since": NOW - 100,
            "alert_sent": False,
            "checked_at": NOW - 30,
            "checks": [],
        },
    ],
    "generated_at": NOW - 30,
}


@pytest.fixture
def server():
    health_state = {"ok": True}

    def health():
        return health_state["ok"], {"status": "ok" if health_state["ok"] else "stale"}

    srv = StatusServer(0, lambda: SNAPSHOT, health)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield srv, health_state
    srv.shutdown()
    srv.server_close()
    thread.join(5)


def url(srv, path):
    return f"http://127.0.0.1:{srv.port}{path}"


def test_binds_loopback_only_and_host_is_not_a_parameter(server):
    srv, _ = server
    assert srv.server_address[0] == "127.0.0.1"
    assert "host" not in inspect.signature(StatusServer).parameters


def test_port_cannot_be_shared(server):
    srv, _ = server
    with pytest.raises(OSError):
        StatusServer(srv.port, lambda: SNAPSHOT, lambda: (True, {}))


def test_index_html(server):
    srv, _ = server
    status, headers, body = http("GET", url(srv, "/"))
    assert status == 200
    assert headers["Content-Type"] == "text/html; charset=utf-8"
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cache-Control"] == "no-store"
    assert headers["Server"].startswith("HubWatch")
    assert "Python" not in headers["Server"]
    text = body.decode("utf-8")
    assert "recipes" in text and "photo-share" in text


def test_api_status_json(server):
    srv, _ = server
    status, headers, body = http("GET", url(srv, "/api/status"))
    assert status == 200 and headers["Content-Type"] == "application/json"
    assert json.loads(body) == SNAPSHOT


def test_health_ok_and_stale(server):
    srv, health_state = server
    status, _, body = http("GET", url(srv, "/health"))
    assert status == 200 and json.loads(body)["status"] == "ok"
    health_state["ok"] = False
    status, _, body = http("GET", url(srv, "/health"))
    assert status == 503 and json.loads(body)["status"] == "stale"


def test_head_has_no_body(server):
    srv, _ = server
    status, headers, body = http("HEAD", url(srv, "/"))
    assert status == 200 and body == b"" and int(headers["Content-Length"]) > 0


def test_unknown_path_404(server):
    srv, _ = server
    assert http("GET", url(srv, "/admin"))[0] == 404


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_read_only(server, method):
    srv, _ = server
    status, headers, _ = http(method, url(srv, "/"))
    assert status == 405 and headers["Allow"] == "GET, HEAD"


def test_render_escapes_everything():
    html = render_html(SNAPSHOT, now=NOW)
    assert "<script>" not in html
    assert "&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;" in html


def test_render_headline_and_order():
    html = render_html(SNAPSHOT, now=NOW)
    assert "1 of 2 down" in html
    assert '<meta name="viewport"' in html and 'http-equiv="refresh"' in html
    # Down apps first, samples last.
    assert html.index("photo-share") < html.index("recipes") < html.index("demo-x")
    assert "failing for 25 min" in html and "alert sent" in html
    assert "http://" not in html and "https://" not in html  # no external assets


@pytest.mark.parametrize(
    "service_patch, summary_patch, expected",
    [
        ({"in_grace": True}, {"down": 0, "starting": 1, "up": 1}, "Starting up"),
        ({"registry_error": "apps.toml: bad <x>"}, {}, "apps.toml: bad &lt;x&gt;"),
        ({"email": {"enabled": False, "last_error": None}}, {}, "Email alerts are disabled"),
        ({"email": {"enabled": True, "last_error": "no SMTP password in the keyring"}}, {}, "Email alerts are failing"),
        ({}, {"apps": 0, "samples": 0, "up": 0, "down": 0}, "No apps registered yet"),
        ({}, {"apps": 0, "samples": 2, "up": 0, "down": 0}, "Only sample apps so far"),
        ({}, {"down": 0, "up": 2}, "All 2 apps up"),
        ({}, {"down": 0, "unknown": 1, "up": 1}, "1 of 2 unknown"),
        ({"last_cycle_at": None}, {"apps": 0, "samples": 0}, "First check running..."),
        ({"last_cycle_at": None}, {"apps": 0, "samples": 0}, "Not checked yet"),
    ],
)
def test_render_banners_and_headlines(service_patch, summary_patch, expected):
    snap = json.loads(json.dumps(SNAPSHOT))
    snap["service"].update(service_patch)
    snap["summary"].update(summary_patch)
    assert expected in render_html(snap, now=NOW)
