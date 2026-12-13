"""Shared fixtures.

Safety net: every test runs with the real system probes blocked, so the build can never
query real scheduled tasks, ports, processes, keyring entries or SMTP servers. Tests that
need one of these replace it with a fake explicitly.
"""

from __future__ import annotations

import importlib
import smtplib
import subprocess
from types import SimpleNamespace

import keyring
import psutil
import pytest

from hubwatch.paths import Paths


class RealSystemAccessBlocked(AssertionError):
    """Raised when code under test tries to touch the real machine."""


def _blocked(*_args, **_kwargs):
    raise RealSystemAccessBlocked("tests must use fakes, not the real system")


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Even tests that don't ask for `home` can never touch the real data folder."""
    monkeypatch.setenv("HUBWATCH_HOME", str(tmp_path / "isolated-home"))


@pytest.fixture(autouse=True)
def _block_real_system(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _blocked)
    monkeypatch.setattr(psutil, "net_connections", _blocked)
    monkeypatch.setattr(psutil, "process_iter", _blocked)
    monkeypatch.setattr(keyring, "get_password", _blocked)
    monkeypatch.setattr(smtplib, "SMTP", _blocked)
    monkeypatch.setattr(smtplib, "SMTP_SSL", _blocked)
    for module_name in ("hubwatch.ports", "hubwatch.probes"):
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError:
            continue
        if hasattr(module, "_connect"):
            monkeypatch.setattr(module, "_connect", _blocked)
        if hasattr(module, "_open_url"):
            monkeypatch.setattr(module, "_open_url", _blocked)


@pytest.fixture
def home(tmp_path, monkeypatch) -> Paths:
    """A throwaway HubWatch data folder; LOCALAPPDATA is never used by tests."""
    root = tmp_path / "hubwatch-home"
    monkeypatch.setenv("HUBWATCH_HOME", str(root))
    return Paths(root)


def listen_conn(port: int, status: str = psutil.CONN_LISTEN) -> SimpleNamespace:
    return SimpleNamespace(status=status, laddr=SimpleNamespace(ip="127.0.0.1", port=port), pid=None)


@pytest.fixture
def fake_listeners(monkeypatch):
    """Make psutil.net_connections report the given ports as listening."""

    def install(*ports: int, established: tuple[int, ...] = ()) -> None:
        conns = [listen_conn(p) for p in ports]
        conns += [listen_conn(p, psutil.CONN_ESTABLISHED) for p in established]
        monkeypatch.setattr(psutil, "net_connections", lambda kind="inet": list(conns))

    install()
    return install
