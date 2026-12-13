"""Health probes: scheduled tasks, TCP ports, HTTP health URLs and processes.

Every probe returns a CheckResult with status up / down / unknown. "unknown" means the
probe itself could not run (e.g. PowerShell unavailable); it never triggers an alert.
Nothing here needs elevation.
"""

from __future__ import annotations

import base64
import html
import http.client
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Iterable, Sequence

import psutil

from hubwatch import __version__
from hubwatch.registry import App

log = logging.getLogger(__name__)


class Status(StrEnum):
    UP = "up"
    DOWN = "down"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class CheckResult:
    check: str  # "task" | "port" | "health" | "process"
    status: Status
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {"check": self.check, "status": str(self.status), "detail": self.detail}


@dataclass(frozen=True)
class AppResult:
    name: str
    status: Status
    checks: tuple[CheckResult, ...]
    checked_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": str(self.status),
            "checked_at": self.checked_at,
            "checks": [c.to_dict() for c in self.checks],
        }

    @property
    def summary(self) -> str:
        return "; ".join(f"{c.check}: {c.detail}" for c in self.checks)


def aggregate(checks: Iterable[CheckResult]) -> Status:
    statuses = [c.status for c in checks]
    if Status.DOWN in statuses:
        return Status.DOWN
    if not statuses or Status.UNKNOWN in statuses:
        return Status.UNKNOWN
    return Status.UP


# --------------------------------------------------------------------------- scheduled tasks

# Read-only query. Task names arrive as JSON in an environment variable, so nothing the
# user typed is ever spliced into the command text.
#
# The script never touches [Console] settings: run from the background service there may be
# no usable console, and setting OutputEncoding then throws. Instead the JSON is made pure
# ASCII (\uXXXX escapes), which reads the same in any console code page. A failure outside
# the per-task try/catch is reported as {"fatal": "..."} on stdout, because with
# -EncodedCommand PowerShell wraps stderr in CLIXML. Rows are plain hashtables, never cast
# to [pscustomobject]: in Windows PowerShell 5.1 casting a dictionary variable that way
# inside a loop failed with "Argument types do not match" on a real machine.
TASK_QUERY_PS1 = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
function ConvertTo-AsciiJson([string]$s) {
  $sb = New-Object System.Text.StringBuilder
  foreach ($c in $s.ToCharArray()) {
    if ([int]$c -gt 126) { [void]$sb.AppendFormat('\u{0:x4}', [int]$c) } else { [void]$sb.Append($c) }
  }
  $sb.ToString()
}
try {
  $names = ConvertFrom-Json -InputObject $env:HUBWATCH_TASKS
  $out = New-Object System.Collections.Generic.List[object]
  foreach ($n in $names) {
    $r = @{ name = [string]$n; found = $false; state = $null; last_result = $null; last_run = $null; error = $null }
    try {
      $p = @{ TaskName = $n }
      $i = $n.LastIndexOf('\')
      if ($i -ge 0) {
        $folder = $n.Substring(0, $i + 1)
        if (-not $folder.StartsWith('\')) { $folder = '\' + $folder }
        $p = @{ TaskName = $n.Substring($i + 1); TaskPath = $folder }
      }
      $t = @(Get-ScheduledTask @p -ErrorAction Stop)[0]
      $info = Get-ScheduledTaskInfo -InputObject $t -ErrorAction Stop
      $r.found = $true
      $r.state = [string]$t.State
      $r.last_result = [int64]$info.LastTaskResult
      if ($info.LastRunTime) { $r.last_run = $info.LastRunTime.ToString('s') }
    } catch {
      if ($_.CategoryInfo.Category -eq 'ObjectNotFound') { $r.error = 'not found' }
      else { $r.error = [string]$_.Exception.Message }
    }
    [void]$out.Add($r)
  }
  $json = ConvertTo-Json -InputObject $out.ToArray() -Compress -Depth 3
} catch {
  $msg = 'line {0}: {1}' -f $_.InvocationInfo.ScriptLineNumber, $_.Exception.Message
  $json = ConvertTo-Json -InputObject @{ fatal = $msg } -Compress
}
ConvertTo-AsciiJson $json
"""

ENCODED_TASK_QUERY = base64.b64encode(TASK_QUERY_PS1.encode("utf-16-le")).decode("ascii")

# LastTaskResult values that mean "fine". Everything else is a failure.
TASK_RESULT_OK = {
    0x0: "last run succeeded",
    0x41301: "running now",
    0x41303: "has not run yet",
    0x41325: "queued",
}
TASK_RESULT_NAMES = {
    0x1: "exit code 1",
    0x2: "file not found",
    0x41302: "task disabled",
    0x41306: "terminated (stopped or timed out)",
    0x8004131F: "an instance is already running",
    0x800710E0: "refused by the operator or policy",
    0xC000013A: "interrupted (Ctrl+C / shutdown)",
}


@dataclass(frozen=True)
class TaskInfo:
    name: str
    found: bool
    state: str | None = None
    last_result: int | None = None
    last_run: str | None = None
    error: str | None = None


class TaskQueryError(Exception):
    """PowerShell could not be run, or returned something unexpected."""


def powershell_exe() -> str | None:
    root = os.environ.get("SystemRoot") or os.environ.get("windir")
    if root:
        candidate = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        if os.path.isfile(candidate):
            return candidate
    return shutil.which("powershell.exe") or shutil.which("powershell")


def query_tasks(names: Iterable[str], timeout: float = 30.0, runner=None) -> dict[str, TaskInfo]:
    """Look up every task in ONE non-elevated PowerShell call."""
    unique = sorted(set(names))
    if not unique:
        return {}
    exe = powershell_exe()
    if not exe:
        raise TaskQueryError("powershell.exe not found")
    run = runner or subprocess.run
    env = dict(os.environ)
    env["HUBWATCH_TASKS"] = json.dumps(unique)
    argv = [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", ENCODED_TASK_QUERY]
    try:
        proc = run(
            argv,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise TaskQueryError(f"PowerShell timed out after {timeout:g}s") from None
    except OSError as exc:
        raise TaskQueryError(f"could not start PowerShell: {exc}") from None
    stdout = (proc.stdout or b"").decode("utf-8-sig", errors="replace").strip()
    if proc.returncode != 0:
        hint = _stderr_hint(proc.stderr or b"")
        raise TaskQueryError(f"PowerShell exited with code {proc.returncode}: {hint}")
    try:
        data = json.loads(stdout)
    except ValueError:
        raise TaskQueryError("PowerShell returned output that is not JSON") from None
    if isinstance(data, dict) and "fatal" in data and "name" not in data:
        raise TaskQueryError(_one_line(str(data["fatal"])) or "PowerShell reported an error")
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise TaskQueryError("PowerShell returned an unexpected JSON shape")
    out: dict[str, TaskInfo] = {}
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        last_result = item.get("last_result")
        out[item["name"]] = TaskInfo(
            name=item["name"],
            found=bool(item.get("found")),
            state=item.get("state") if isinstance(item.get("state"), str) else None,
            last_result=last_result if isinstance(last_result, int) and not isinstance(last_result, bool) else None,
            last_run=item.get("last_run") if isinstance(item.get("last_run"), str) else None,
            error=item.get("error") if isinstance(item.get("error"), str) else None,
        )
    return out


_CLIXML_ERROR = re.compile(r'<S S="Error">(.*?)</S>', re.DOTALL)
_CLIXML_ESCAPE = re.compile(r"_x([0-9A-Fa-f]{4})_")


def _one_line(text: str, limit: int = 200) -> str:
    return " ".join(text.split())[:limit]


def _stderr_hint(raw: bytes) -> str:
    """First useful line of PowerShell's stderr, unwrapping CLIXML if present."""
    text = raw.decode("utf-8", errors="replace").lstrip("﻿")
    if text.lstrip().startswith("#< CLIXML"):
        parts = [
            html.unescape(_CLIXML_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), chunk))
            for chunk in _CLIXML_ERROR.findall(text)
        ]
        hint = _one_line("".join(parts))
        return hint or "no readable error output"
    lines = [line for line in text.splitlines() if line.strip()]
    return _one_line(lines[0]) if lines else "no error output"


def describe_task_result(code: int) -> str:
    code &= 0xFFFFFFFF
    if code in TASK_RESULT_OK:
        return TASK_RESULT_OK[code]
    return TASK_RESULT_NAMES.get(code, "failed")


def evaluate_task(info: TaskInfo | None, query_error: str | None = None) -> CheckResult:
    if query_error is not None:
        return CheckResult("task", Status.UNKNOWN, f"could not query scheduled tasks ({query_error})")
    if info is None:
        return CheckResult("task", Status.UNKNOWN, "no result from the scheduled-task query")
    if not info.found:
        if info.error in (None, "not found"):
            return CheckResult("task", Status.DOWN, "task not found (or not readable by this user)")
        return CheckResult("task", Status.UNKNOWN, f"cannot read task: {info.error[:200]}")
    state = info.state or "Unknown"
    if state == "Disabled":
        return CheckResult("task", Status.DOWN, "task is disabled")
    if info.last_result is None:
        return CheckResult("task", Status.UNKNOWN, f"{state}; last result unavailable")
    code = info.last_result & 0xFFFFFFFF
    when = ""
    if info.last_run and code not in (0x41303,):
        when = f" ({info.last_run[:16].replace('T', ' ')})"
    if code in TASK_RESULT_OK:
        return CheckResult("task", Status.UP, f"{state}; {TASK_RESULT_OK[code]}{when}")
    return CheckResult("task", Status.DOWN, f"{state}; last result 0x{code:X} ({describe_task_result(code)}){when}")


# --------------------------------------------------------------------------- TCP / HTTP


def _connect(host: str, port: int, timeout: float) -> socket.socket:
    """Single seam for outbound TCP connects (tests replace it)."""
    return socket.create_connection((host, port), timeout=timeout)


def check_port(port: int, timeout: float = 3.0) -> CheckResult:
    target = f"127.0.0.1:{port}"
    try:
        sock = _connect("127.0.0.1", port, timeout)
    except ConnectionRefusedError:
        return CheckResult("port", Status.DOWN, f"{target} refused the connection")
    except (TimeoutError, socket.timeout):
        return CheckResult("port", Status.DOWN, f"{target} timed out after {timeout:g}s")
    except OSError as exc:
        return CheckResult("port", Status.DOWN, f"{target} unreachable ({exc.strerror or type(exc).__name__})")
    sock.close()
    return CheckResult("port", Status.UP, f"{target} accepting connections")


def _build_opener() -> urllib.request.OpenerDirector:
    # An explicit empty ProxyHandler replaces the default one, so system/environment
    # proxies are ignored: health URLs are local.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


_OPENER = _build_opener()


def _open_url(url: str, timeout: float):
    """Single seam for HTTP requests (tests replace it)."""
    request = urllib.request.Request(url, method="GET", headers={"User-Agent": f"HubWatch/{__version__}"})
    return _OPENER.open(request, timeout=timeout)


def check_http(url: str, timeout: float = 3.0) -> CheckResult:
    started = time.monotonic()
    try:
        with _open_url(url, timeout) as response:
            code = response.status
            response.read(1024)
    except urllib.error.HTTPError as exc:
        exc.close()
        return CheckResult("health", Status.DOWN, f"HTTP {exc.code}")
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return CheckResult("health", Status.DOWN, f"timed out after {timeout:g}s")
        if isinstance(reason, ConnectionRefusedError):
            return CheckResult("health", Status.DOWN, "connection refused")
        return CheckResult("health", Status.DOWN, f"unreachable ({str(reason)[:120]})")
    except (TimeoutError, socket.timeout):
        return CheckResult("health", Status.DOWN, f"timed out after {timeout:g}s")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return CheckResult("health", Status.DOWN, f"error ({type(exc).__name__})")
    elapsed_ms = int((time.monotonic() - started) * 1000)
    if 200 <= code < 400:
        return CheckResult("health", Status.UP, f"HTTP {code} in {elapsed_ms} ms")
    return CheckResult("health", Status.DOWN, f"HTTP {code}")


# --------------------------------------------------------------------------- processes


def running_process_names() -> set[str]:
    names: set[str] = set()
    for proc in psutil.process_iter(["name"]):
        name = proc.info.get("name")
        if name:
            names.add(name.casefold())
    return names


def check_process(process: str, running: set[str] | None, error: str | None = None) -> CheckResult:
    if running is None:
        return CheckResult("process", Status.UNKNOWN, f"could not list processes ({error or 'unknown error'})")
    target = process.casefold()
    candidates = {target} if target.endswith(".exe") else {target, target + ".exe"}
    if candidates & running:
        return CheckResult("process", Status.UP, f"{process} is running")
    return CheckResult("process", Status.DOWN, f"{process} is not running")


# --------------------------------------------------------------------------- orchestration


class Prober:
    """Runs every applicable check for a list of apps."""

    def __init__(self, timeout: float = 3.0, task_timeout: float = 30.0, max_workers: int = 8):
        self.timeout = timeout
        self.task_timeout = task_timeout
        self.max_workers = max_workers

    def probe(self, apps: Sequence[App]) -> dict[str, AppResult]:
        apps = list(apps)
        if not apps:
            return {}
        now = time.time()

        task_infos: dict[str, TaskInfo] = {}
        task_error: str | None = None
        task_names = [a.task for a in apps if a.task]
        if task_names:
            try:
                task_infos = query_tasks(task_names, timeout=self.task_timeout)
            except TaskQueryError as exc:
                task_error = str(exc)
                log.warning("scheduled-task query failed: %s", exc)

        running: set[str] | None = None
        proc_error: str | None = None
        if any(a.process for a in apps):
            try:
                running = running_process_names()
            except (psutil.Error, OSError) as exc:
                proc_error = type(exc).__name__
                log.warning("could not list processes: %s", exc)

        def probe_one(app: App) -> AppResult:
            checks: list[CheckResult] = []
            if app.task:
                checks.append(evaluate_task(task_infos.get(app.task), task_error))
            if app.port is not None:
                checks.append(check_port(app.port, self.timeout))
            if app.health_url:
                checks.append(check_http(app.health_url, self.timeout))
            if app.process:
                checks.append(check_process(app.process, running, proc_error))
            return AppResult(app.name, aggregate(checks), tuple(checks), now)

        workers = max(1, min(self.max_workers, len(apps)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="probe") as pool:
            results = list(pool.map(probe_one, apps))
        return {r.name: r for r in results}
