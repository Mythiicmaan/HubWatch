"""Smoke test: launch the real service process with mocked probes, hit it, shut it down.

The process runs against a temp HUBWATCH_HOME, binds a free port on 127.0.0.1, has email
disabled, and is always killed in `finally` so no process is left running.
"""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hubwatch.cli import main
from tests.helpers import free_port, get_json, http, wait_for

REPO = Path(__file__).resolve().parents[1]
SAMPLE_NAMES = {"demo-recipes", "demo-dashboard", "demo-backup-verifier", "demo-clipboard-tray"}


def test_service_smoke(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    port = free_port()
    (home / "config.toml").write_text(
        f"[status_page]\nport = {port}\n\n[email]\nenabled = false\n", encoding="utf-8"
    )
    env = dict(os.environ, HUBWATCH_HOME=str(home), PYTHONDONTWRITEBYTECODE="1")
    env.pop("LOCALAPPDATA", None)  # belt and braces: the child must use HUBWATCH_HOME
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    out_path = tmp_path / "service-output.txt"
    started = time.monotonic()
    with open(out_path, "wb") as out:
        proc = subprocess.Popen(
            [sys.executable, str(REPO / "tests" / "smoke_runner.py")],
            cwd=str(REPO),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            wait_for(lambda: proc.poll() is None and http("GET", base + "/health")[0] == 200, 30, what="/health")
            status, health = get_json(base + "/health")
            assert status == 200 and health["status"] == "ok"

            snap = wait_for(
                lambda: (s := get_json(base + "/api/status")[1])["service"]["cycles"] >= 1 and s,
                30,
                what="first watch cycle",
            )
            apps = {a["name"]: a for a in snap["apps"]}
            assert set(apps) == SAMPLE_NAMES
            # Mocked probes report everything up, but the service is in its grace period.
            assert all(a["status"] == "up" for a in apps.values())
            assert snap["service"]["in_grace"] is True
            assert snap["service"]["email"]["enabled"] is False

            code, _headers, body = http("GET", base + "/")
            assert code == 200 and b"HubWatch" in body

            # Graceful shutdown through the real CLI command.
            monkeypatch.setenv("HUBWATCH_HOME", str(home))
            assert main(["stop", "--timeout", "20"]) == 0
            assert proc.wait(timeout=20) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
    output = out_path.read_text(encoding="utf-8", errors="replace")
    assert proc.returncode == 0, output
    assert "HubWatch stopped" in output
    assert "Traceback" not in output, output
    assert time.monotonic() - started < 90
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
    assert not (home / "stop.request").exists()
