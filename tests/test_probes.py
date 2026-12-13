import base64
import json
import socket
import subprocess
import urllib.error
from types import SimpleNamespace

import psutil
import pytest

from hubwatch import probes
from hubwatch.probes import (
    CheckResult,
    Prober,
    TASK_QUERY_PS1,
    Status,
    TaskInfo,
    TaskQueryError,
    aggregate,
    check_http,
    check_port,
    check_process,
    evaluate_task,
    query_tasks,
)
from hubwatch.registry import App

FAKE_PS = "C:/fake/powershell.exe"


@pytest.fixture
def fake_powershell(monkeypatch):
    monkeypatch.setattr(probes, "powershell_exe", lambda: FAKE_PS)


def completed(stdout: str | bytes, returncode: int = 0, stderr: bytes = b""):
    if isinstance(stdout, str):
        stdout = stdout.encode("utf-8")
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


# --------------------------------------------------------------------------- task query


def test_task_query_is_one_readonly_noninteractive_call(fake_powershell):
    calls = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        names = json.loads(kwargs["env"]["HUBWATCH_TASKS"])
        return completed(json.dumps([{"name": n, "found": True, "state": "Ready", "last_result": 0} for n in names]))

    out = query_tasks([r"\Apps\A", "B", r"\Apps\A"], runner=runner)
    assert set(out) == {r"\Apps\A", "B"}
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv[0] == FAKE_PS
    assert {"-NoProfile", "-NonInteractive", "-EncodedCommand"} <= set(argv)
    # Task names travel via the environment, never on the command line.
    assert not any("Apps" in a for a in argv)
    assert sorted(json.loads(kwargs["env"]["HUBWATCH_TASKS"])) == sorted([r"\Apps\A", "B"])
    assert kwargs["timeout"] == 30.0
    script = base64.b64decode(argv[-1]).decode("utf-16-le")
    assert "Get-ScheduledTask" in script and "Get-ScheduledTaskInfo" in script
    for verb in ("Register-", "Set-", "Start-", "Stop-", "Enable-", "Disable-", "Unregister-", "RunAs", "-Verb"):
        assert verb not in script


def test_task_query_accepts_single_object_and_bom(fake_powershell):
    payload = "\ufeff" + json.dumps({"name": "A", "found": True, "state": "Running", "last_result": 267009})
    out = query_tasks(["A"], runner=lambda argv, **kw: completed(payload))
    assert out["A"] == TaskInfo(name="A", found=True, state="Running", last_result=267009)


def test_no_tasks_means_no_powershell(fake_powershell):
    def runner(*a, **k):
        raise AssertionError("should not run")

    assert query_tasks([], runner=runner) == {}


@pytest.mark.parametrize(
    "runner, message",
    [
        (lambda argv, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(argv, 30)), "timed out"),
        (lambda argv, **kw: (_ for _ in ()).throw(FileNotFoundError(2, "missing")), "could not start"),
        (lambda argv, **kw: completed("", returncode=1, stderr=b"Access is denied.\r\n"), "Access is denied"),
        (lambda argv, **kw: completed("this is not json"), "not JSON"),
        (lambda argv, **kw: completed('"just a string"'), "unexpected JSON"),
    ],
)
def test_task_query_failures_raise_task_query_error(fake_powershell, runner, message):
    with pytest.raises(TaskQueryError, match=message):
        query_tasks(["A"], runner=runner)


CLIXML_STDERR = (
    b"#< CLIXML\r\n"
    b'<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
    b'<Obj S="progress" RefId="0"><TN RefId="0"><T>System.Management.Automation.PSCustomObject</T></TN>'
    b"<MS><I64 N=\"SourceId\">1</I64></MS></Obj>"
    b'<S S="Error">Exception setting "OutputEncoding": "The handle is invalid."_x000D__x000A_</S>'
    b'<S S="Error">At line:4 char:1 &amp; more_x000D__x000A_</S></Objs>'
)


def test_clixml_stderr_is_unwrapped(fake_powershell):
    runner = lambda argv, **kw: completed("", returncode=1, stderr=CLIXML_STDERR)  # noqa: E731
    with pytest.raises(TaskQueryError) as exc:
        query_tasks(["A"], runner=runner)
    message = str(exc.value)
    assert "CLIXML" not in message and "<" not in message
    assert 'Exception setting "OutputEncoding": "The handle is invalid." At line:4 char:1 & more' in message


def test_fatal_json_from_script_raises(fake_powershell):
    payload = json.dumps({"fatal": "Invalid JSON primitive:\r\n  bad"})
    with pytest.raises(TaskQueryError, match="Invalid JSON primitive: bad"):
        query_tasks(["A"], runner=lambda argv, **kw: completed(payload))


def test_ascii_escaped_names_round_trip(fake_powershell):
    # The script escapes non-ASCII as \uXXXX so any console code page reads it the same.
    payload = '[{"name":"\\\\Caf\\u00e9\\\\Sauvegarde","found":true,"state":"Ready","last_result":0}]'
    out = query_tasks(["\\Café\\Sauvegarde"], runner=lambda argv, **kw: completed(payload.encode("ascii")))
    assert out["\\Café\\Sauvegarde"].found is True


def test_task_script_avoids_console_settings():
    assert "[Console]" not in TASK_QUERY_PS1
    assert "fatal" in TASK_QUERY_PS1 and "ConvertTo-AsciiJson" in TASK_QUERY_PS1
    # Casting a dictionary variable to [pscustomobject] in a loop broke on PowerShell 5.1.
    assert "pscustomobject" not in TASK_QUERY_PS1.lower()


def test_missing_powershell(monkeypatch):
    monkeypatch.setattr(probes, "powershell_exe", lambda: None)
    with pytest.raises(TaskQueryError, match="not found"):
        query_tasks(["A"], runner=lambda *a, **k: None)


@pytest.mark.parametrize(
    "info, status, fragment",
    [
        (TaskInfo("A", True, "Ready", 0, "2026-01-02T03:04:05"), Status.UP, "last run succeeded (2026-01-02 03:04)"),
        (TaskInfo("A", True, "Running", 0x41301), Status.UP, "running now"),
        (TaskInfo("A", True, "Ready", 0x41303, "1999-11-30T00:00:00"), Status.UP, "has not run yet"),
        (TaskInfo("A", True, "Queued", 0x41325), Status.UP, "queued"),
        (TaskInfo("A", True, "Ready", 1), Status.DOWN, "0x1 (exit code 1)"),
        (TaskInfo("A", True, "Ready", 0x41306), Status.DOWN, "terminated"),
        (TaskInfo("A", True, "Ready", -2147020576), Status.DOWN, "0x800710E0"),
        (TaskInfo("A", True, "Ready", 0xDEAD), Status.DOWN, "(failed)"),
        (TaskInfo("A", True, "Disabled", 0), Status.DOWN, "disabled"),
        (TaskInfo("A", True, "Ready", None), Status.UNKNOWN, "unavailable"),
        (TaskInfo("A", False, error="not found"), Status.DOWN, "not found"),
        (TaskInfo("A", False, error="Access is denied."), Status.UNKNOWN, "Access is denied"),
        (None, Status.UNKNOWN, "no result"),
    ],
)
def test_evaluate_task(info, status, fragment):
    result = evaluate_task(info)
    assert result.status == status
    assert fragment in result.detail


def test_evaluate_task_query_error_is_unknown():
    result = evaluate_task(None, "PowerShell timed out after 30s")
    assert result.status == Status.UNKNOWN and "timed out" in result.detail


# --------------------------------------------------------------------------- TCP / HTTP


class FakeSock:
    closed = False

    def close(self):
        self.closed = True


def test_check_port_up(monkeypatch):
    seen = []
    sock = FakeSock()
    monkeypatch.setattr(probes, "_connect", lambda h, p, t: seen.append((h, p, t)) or sock)
    result = check_port(8701, timeout=3)
    assert result.status == Status.UP
    assert seen == [("127.0.0.1", 8701, 3)] and sock.closed


@pytest.mark.parametrize(
    "exc, fragment",
    [
        (ConnectionRefusedError(), "refused"),
        (socket.timeout(), "timed out"),
        (TimeoutError(), "timed out"),
        (OSError(10065, "No route"), "unreachable"),
    ],
)
def test_check_port_down(monkeypatch, exc, fragment):
    def boom(h, p, t):
        raise exc

    monkeypatch.setattr(probes, "_connect", boom)
    result = check_port(8701)
    assert result.status == Status.DOWN and fragment in result.detail


class FakeResponse:
    def __init__(self, status):
        self.status = status

    def read(self, n=-1):
        return b"ok"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.mark.parametrize("code, status", [(200, Status.UP), (204, Status.UP), (302, Status.UP), (100, Status.DOWN)])
def test_check_http_status_codes(monkeypatch, code, status):
    seen = []
    monkeypatch.setattr(probes, "_open_url", lambda url, timeout: seen.append((url, timeout)) or FakeResponse(code))
    result = check_http("http://127.0.0.1:8701/health", timeout=3)
    assert result.status == status
    assert seen == [("http://127.0.0.1:8701/health", 3)]


@pytest.mark.parametrize(
    "exc, fragment",
    [
        (urllib.error.HTTPError("u", 503, "Service Unavailable", {}, None), "HTTP 503"),
        (urllib.error.URLError(socket.timeout("timed out")), "timed out"),
        (urllib.error.URLError(ConnectionRefusedError()), "connection refused"),
        (urllib.error.URLError("name lookup failed"), "unreachable"),
        (socket.timeout(), "timed out"),
        (ConnectionResetError(), "ConnectionResetError"),
    ],
)
def test_check_http_failures(monkeypatch, exc, fragment):
    def boom(url, timeout):
        raise exc

    monkeypatch.setattr(probes, "_open_url", boom)
    result = check_http("http://127.0.0.1:8701/health")
    assert result.status == Status.DOWN and fragment in result.detail


def test_http_opener_ignores_proxies(monkeypatch):
    import urllib.request

    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    default = urllib.request.build_opener()
    assert any(getattr(h, "proxies", None) for h in default.handlers)  # what we avoid
    ours = probes._build_opener()
    assert not any(getattr(h, "proxies", None) for h in ours.handlers)


# --------------------------------------------------------------------------- processes


def fake_processes(monkeypatch, *names):
    calls = []

    def process_iter(attrs=None):
        calls.append(attrs)
        return [SimpleNamespace(info={"name": n}) for n in names]

    monkeypatch.setattr(psutil, "process_iter", process_iter)
    return calls


def test_process_presence(monkeypatch):
    fake_processes(monkeypatch, "ClipTray.exe", "System", None)
    running = probes.running_process_names()
    assert check_process("cliptray.exe", running).status == Status.UP
    assert check_process("ClipTray", running).status == Status.UP
    assert check_process("Other.exe", running).status == Status.DOWN
    assert check_process("X.exe", None, "AccessDenied").status == Status.UNKNOWN


def test_aggregate():
    up = CheckResult("port", Status.UP, "")
    down = CheckResult("port", Status.DOWN, "")
    unknown = CheckResult("task", Status.UNKNOWN, "")
    assert aggregate([up, up]) == Status.UP
    assert aggregate([up, unknown]) == Status.UNKNOWN
    assert aggregate([unknown, down, up]) == Status.DOWN
    assert aggregate([]) == Status.UNKNOWN


# --------------------------------------------------------------------------- Prober


def test_prober_runs_each_applicable_check_once(monkeypatch):
    task_calls, port_calls, http_calls = [], [], []

    def fake_query(names, timeout=30.0, runner=None):
        task_calls.append(sorted(names))
        return {
            r"\Apps\Web": TaskInfo(r"\Apps\Web", True, "Running", 0x41301),
            r"\Apps\Nightly": TaskInfo(r"\Apps\Nightly", True, "Ready", 1),
        }

    monkeypatch.setattr(probes, "query_tasks", fake_query)
    monkeypatch.setattr(
        probes,
        "check_port",
        lambda port, timeout=3.0: port_calls.append(port) or CheckResult("port", Status.UP, "open"),
    )
    monkeypatch.setattr(
        probes,
        "check_http",
        lambda url, timeout=3.0: http_calls.append(url) or CheckResult("health", Status.DOWN, "HTTP 500"),
    )
    proc_calls = fake_processes(monkeypatch, "Tray.exe")

    apps = [
        App("web", "web", port=8701, task=r"\Apps\Web", health_url="http://127.0.0.1:8701/health"),
        App("nightly", "task", task=r"\Apps\Nightly"),
        App("tray", "tray", process="Tray.exe"),
        App("plain", "web", port=8702),
    ]
    results = Prober(timeout=3).probe(apps)
    assert task_calls == [[r"\Apps\Nightly", r"\Apps\Web"]]
    assert sorted(port_calls) == [8701, 8702]
    assert http_calls == ["http://127.0.0.1:8701/health"]
    assert len(proc_calls) == 1
    assert results["web"].status == Status.DOWN  # health failed even though port is open
    assert [c.check for c in results["web"].checks] == ["task", "port", "health"]
    assert results["nightly"].status == Status.DOWN
    assert results["tray"].status == Status.UP
    assert results["plain"].status == Status.UP


def test_prober_task_failure_only_affects_task_checks(monkeypatch):
    def failing_query(names, timeout=30.0, runner=None):
        raise TaskQueryError("powershell.exe not found")

    monkeypatch.setattr(probes, "query_tasks", failing_query)
    monkeypatch.setattr(probes, "check_port", lambda port, timeout=3.0: CheckResult("port", Status.UP, "open"))
    results = Prober().probe(
        [App("web", "web", port=8701, task="T"), App("job", "task", task="J"), App("p", "web", port=8702)]
    )
    assert results["web"].status == Status.UNKNOWN
    assert results["job"].status == Status.UNKNOWN
    assert results["p"].status == Status.UP


def test_prober_process_listing_failure_is_unknown(monkeypatch):
    def denied(attrs=None):
        raise psutil.AccessDenied()

    monkeypatch.setattr(psutil, "process_iter", denied)
    results = Prober().probe([App("tray", "tray", process="Tray.exe")])
    assert results["tray"].status == Status.UNKNOWN


def test_prober_empty():
    assert Prober().probe([]) == {}
