"""Where HubWatch keeps its files.

Everything is resolved at runtime from environment variables; nothing is hardcoded.
`HUBWATCH_HOME` overrides the location (used by the tests and for trying things out).
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

APP_DIR_NAME = "HubWatch"
HOME_ENV = "HUBWATCH_HOME"


def data_root() -> Path:
    override = os.environ.get(HOME_ENV)
    if override:
        return Path(override).expanduser()
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / APP_DIR_NAME
    if sys.platform == "win32":
        return Path.home() / "AppData" / "Local" / APP_DIR_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_DIR_NAME


@dataclass(frozen=True)
class Paths:
    root: Path

    @classmethod
    def resolve(cls) -> "Paths":
        return cls(data_root())

    @property
    def config(self) -> Path:
        return self.root / "config.toml"

    @property
    def registry(self) -> Path:
        return self.root / "apps.toml"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def log_file(self) -> Path:
        return self.logs / "hubwatch.log"

    @property
    def lock_file(self) -> Path:
        return self.root / "hubwatch.lock"

    @property
    def state_file(self) -> Path:
        return self.root / "state.json"

    @property
    def stop_file(self) -> Path:
        return self.root / "stop.request"

    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.logs.mkdir(parents=True, exist_ok=True)
