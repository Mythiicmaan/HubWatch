"""apps.toml: the registry of apps HubWatch watches.

Each entry is a `[[app]]` table with: name, kind (web | task | tray), and optionally
port, task (scheduled task name, may include its folder, e.g. "\\MyApps\\Backup"),
health_url, process (for tray apps) and sample (fake demo entries that never alert).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

KINDS = ("web", "task", "tray")
FIELDS = ("name", "kind", "port", "task", "health_url", "process", "sample")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

REGISTRY_HEADER = """\
# HubWatch app registry. Managed by `hubwatch add` / `hubwatch remove`.
# Hand edits are fine, but comments other than this header are not preserved.
# Fields: name, kind (web|task|tray), port, task, health_url, process, sample.
# Entries with sample = true are fake demo apps: shown, but they never send alerts.
"""


class RegistryError(Exception):
    """apps.toml is unreadable, or an entry is invalid."""


@dataclass(frozen=True)
class App:
    name: str
    kind: str
    port: int | None = None
    task: str | None = None
    health_url: str | None = None
    process: str | None = None
    sample: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "kind": self.kind}
        for key in ("port", "task", "health_url", "process"):
            value = getattr(self, key)
            if value is not None:
                out[key] = value
        if self.sample:
            out["sample"] = True
        return out


SAMPLE_APPS: tuple[App, ...] = (
    App(
        name="demo-recipes",
        kind="web",
        port=8701,
        task="\\HubWatchDemo\\DemoRecipes",
        health_url="http://127.0.0.1:8701/health",
        sample=True,
    ),
    App(name="demo-dashboard", kind="web", port=8702, sample=True),
    App(name="demo-backup-verifier", kind="task", task="\\HubWatchDemo\\DemoBackupVerifier", sample=True),
    App(name="demo-clipboard-tray", kind="tray", process="DemoClipTray.exe", sample=True),
)


def _clean_str(value: Any, field_name: str, app_name: str, max_len: int = 260) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise RegistryError(f"app {app_name!r}: {field_name} must be a string")
    value = value.strip()
    if not value:
        return None
    if len(value) > max_len:
        raise RegistryError(f"app {app_name!r}: {field_name} is longer than {max_len} characters")
    if _CONTROL_RE.search(value):
        raise RegistryError(f"app {app_name!r}: {field_name} contains control characters")
    return value


def validate_app(app: App) -> App:
    """Return a normalised copy of `app` or raise RegistryError."""
    name = app.name
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise RegistryError(
            f"invalid name {name!r}: use 1-40 letters, digits, '.', '_' or '-', starting with a letter or digit"
        )
    if app.kind not in KINDS:
        raise RegistryError(f"app {name!r}: kind must be one of {', '.join(KINDS)}")

    port = app.port
    if port is not None:
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65_535:
            raise RegistryError(f"app {name!r}: port must be an integer between 1 and 65535")

    task = _clean_str(app.task, "task", name)
    process = _clean_str(app.process, "process", name)
    if process is not None and ("/" in process or "\\" in process):
        raise RegistryError(f"app {name!r}: process is a process name like 'MyTray.exe', not a path")

    health_url = _clean_str(app.health_url, "health_url", name, max_len=2048)
    if health_url is not None:
        parts = urlsplit(health_url)
        if parts.scheme not in ("http", "https") or not parts.hostname or " " in health_url:
            raise RegistryError(f"app {name!r}: health_url must be an http:// or https:// URL")

    if not isinstance(app.sample, bool):
        raise RegistryError(f"app {name!r}: sample must be true or false")

    if app.kind == "web" and port is None and health_url is None:
        raise RegistryError(f"app {name!r}: a web app needs a port and/or a health_url")
    if app.kind == "task" and task is None:
        raise RegistryError(f"app {name!r}: a task app needs a scheduled task name")
    if app.kind == "tray" and process is None:
        raise RegistryError(f"app {name!r}: a tray app needs a process name")

    return replace(app, task=task, process=process, health_url=health_url)


def validate_registry(apps: Iterable[App]) -> list[App]:
    seen_names: dict[str, str] = {}
    seen_ports: dict[int, str] = {}
    out: list[App] = []
    for app in apps:
        app = validate_app(app)
        key = app.name.casefold()
        if key in seen_names:
            raise RegistryError(f"duplicate app name {app.name!r}")
        seen_names[key] = app.name
        if app.port is not None:
            if app.port in seen_ports:
                raise RegistryError(
                    f"port {app.port} is used by both {seen_ports[app.port]!r} and {app.name!r}"
                )
            seen_ports[app.port] = app.name
        out.append(app)
    return out


def app_from_dict(data: Any, index: int) -> App:
    if not isinstance(data, dict):
        raise RegistryError(f"[[app]] entry #{index + 1} is not a table")
    label = data.get("name", f"#{index + 1}")
    unknown = sorted(set(data) - set(FIELDS))
    if unknown:
        raise RegistryError(f"app {label!r}: unknown field(s) {', '.join(unknown)}")
    if "name" not in data or "kind" not in data:
        raise RegistryError(f"app {label!r}: name and kind are required")
    return App(
        name=data["name"],
        kind=data["kind"],
        port=data.get("port"),
        task=data.get("task"),
        health_url=data.get("health_url"),
        process=data.get("process"),
        sample=data.get("sample", False),
    )


def loads_registry(text: str) -> list[App]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise RegistryError(f"apps.toml: {exc}") from exc
    entries = data.get("app", [])
    if not isinstance(entries, list):
        raise RegistryError("apps.toml: 'app' must be an array of tables ([[app]])")
    return validate_registry(app_from_dict(entry, i) for i, entry in enumerate(entries))


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        # JSON string escapes (\" \\ \n \uXXXX ...) are valid TOML basic-string escapes.
        # Control characters are rejected by validation, so no surrogate/DEL edge cases.
        return json.dumps(value, ensure_ascii=False)
    raise TypeError(f"unsupported TOML value: {value!r}")


def dumps_registry(apps: Iterable[App]) -> str:
    lines = [REGISTRY_HEADER]
    for app in apps:
        lines.append("[[app]]")
        for key, value in app.to_dict().items():
            lines.append(f"{key} = {_toml_value(value)}")
        lines.append("")
    return "\n".join(lines)


def save_registry(path: Path, apps: Iterable[App]) -> None:
    apps = validate_registry(apps)
    text = dumps_registry(apps)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".apps-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_registry(path: Path, create: bool = True) -> list[App]:
    """Load apps.toml. On first run, seed it with fake sample apps."""
    if not path.exists():
        if not create:
            return []
        save_registry(path, SAMPLE_APPS)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RegistryError(f"cannot read apps.toml: {exc}") from exc
    return loads_registry(text)


def find_app(apps: Iterable[App], name: str) -> App | None:
    key = name.casefold()
    for app in apps:
        if app.name.casefold() == key:
            return app
    return None
