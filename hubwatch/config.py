"""config.toml: loading, defaults and validation.

The status page always binds to 127.0.0.1; only its port is configurable.
Secrets never live here: the SMTP password comes from the OS keyring.
"""

from __future__ import annotations

import logging
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_CONFIG_TEXT = """\
# HubWatch configuration (created on first run; edit freely).
# Location: %LOCALAPPDATA%\\HubWatch\\config.toml

[watch]
interval_seconds = 120        # how often every app is checked
grace_seconds = 300           # after the service starts (at logon), failures show as "starting"
alert_after_seconds = 600     # an app must be down this long before an email goes out
probe_timeout_seconds = 3     # TCP and HTTP health-check timeout

[status_page]
# Always bound to 127.0.0.1. Reach it from your phone with `tailscale serve` only.
port = 8712

[email]
enabled = true
smtp_host = "smtp.gmail.com"
smtp_port = 587
sender = "you@example.com"
recipient = "you@example.com"
# The password is read with keyring.get_password(keyring_service, sender); it is never stored here.
keyring_service = "homeapps-smtp"
"""


class ConfigError(Exception):
    """config.toml is unreadable or has an invalid value."""


@dataclass(frozen=True)
class WatchConfig:
    interval_seconds: int = 120
    grace_seconds: int = 300
    alert_after_seconds: int = 600
    probe_timeout_seconds: float = 3.0


@dataclass(frozen=True)
class StatusPageConfig:
    port: int = 8712

    @property
    def host(self) -> str:
        # Not configurable on purpose: phone access goes through `tailscale serve` only.
        return "127.0.0.1"


@dataclass(frozen=True)
class EmailConfig:
    enabled: bool = True
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    sender: str = "you@example.com"
    recipient: str = "you@example.com"
    keyring_service: str = "homeapps-smtp"


@dataclass(frozen=True)
class Config:
    watch: WatchConfig = field(default_factory=WatchConfig)
    status_page: StatusPageConfig = field(default_factory=StatusPageConfig)
    email: EmailConfig = field(default_factory=EmailConfig)


def _section(data: dict[str, Any], name: str) -> dict[str, Any]:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] must be a table")
    return value


def _int(sec: dict[str, Any], sec_name: str, key: str, default: int, lo: int, hi: int) -> int:
    value = sec.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"[{sec_name}] {key} must be an integer")
    if not lo <= value <= hi:
        raise ConfigError(f"[{sec_name}] {key} must be between {lo} and {hi}")
    return value


def _float(sec: dict[str, Any], sec_name: str, key: str, default: float, lo: float, hi: float) -> float:
    value = sec.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"[{sec_name}] {key} must be a number")
    if not lo <= value <= hi:
        raise ConfigError(f"[{sec_name}] {key} must be between {lo} and {hi}")
    return float(value)


def _str(sec: dict[str, Any], sec_name: str, key: str, default: str) -> str:
    value = sec.get(key, default)
    if not isinstance(value, str):
        raise ConfigError(f"[{sec_name}] {key} must be a string")
    return value.strip()


def _bool(sec: dict[str, Any], sec_name: str, key: str, default: bool) -> bool:
    value = sec.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"[{sec_name}] {key} must be true or false")
    return value


def parse_config(data: dict[str, Any]) -> Config:
    w = _section(data, "watch")
    s = _section(data, "status_page")
    e = _section(data, "email")
    for name, sec, known in (
        ("watch", w, {"interval_seconds", "grace_seconds", "alert_after_seconds", "probe_timeout_seconds"}),
        ("status_page", s, {"port"}),
        ("email", e, {"enabled", "smtp_host", "smtp_port", "sender", "recipient", "keyring_service"}),
    ):
        for key in sorted(set(sec) - known):
            log.warning("config.toml: ignoring unknown key [%s] %s", name, key)
    if "host" in s:
        # Already warned above; repeat the reason because this one matters.
        log.warning("config.toml: [status_page] host is ignored; HubWatch only binds 127.0.0.1")

    d_w, d_s, d_e = WatchConfig(), StatusPageConfig(), EmailConfig()
    watch = WatchConfig(
        interval_seconds=_int(w, "watch", "interval_seconds", d_w.interval_seconds, 5, 86_400),
        grace_seconds=_int(w, "watch", "grace_seconds", d_w.grace_seconds, 0, 86_400),
        alert_after_seconds=_int(w, "watch", "alert_after_seconds", d_w.alert_after_seconds, 0, 86_400),
        probe_timeout_seconds=_float(w, "watch", "probe_timeout_seconds", d_w.probe_timeout_seconds, 0.5, 60),
    )
    status = StatusPageConfig(port=_int(s, "status_page", "port", d_s.port, 1, 65_535))
    email = EmailConfig(
        enabled=_bool(e, "email", "enabled", d_e.enabled),
        smtp_host=_str(e, "email", "smtp_host", d_e.smtp_host),
        smtp_port=_int(e, "email", "smtp_port", d_e.smtp_port, 1, 65_535),
        sender=_str(e, "email", "sender", d_e.sender),
        recipient=_str(e, "email", "recipient", d_e.recipient),
        keyring_service=_str(e, "email", "keyring_service", d_e.keyring_service),
    )
    if email.enabled:
        for key in ("smtp_host", "sender", "recipient", "keyring_service"):
            if not getattr(email, key):
                raise ConfigError(f"[email] {key} must not be empty while email is enabled")
    return Config(watch=watch, status_page=status, email=email)


def write_default_config(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(DEFAULT_CONFIG_TEXT, encoding="utf-8")


def load_config(path: Path, create: bool = True) -> Config:
    if not path.exists():
        if not create:
            return Config()
        write_default_config(path)
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path.name}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"cannot read {path.name}: {exc}") from exc
    return parse_config(data)
