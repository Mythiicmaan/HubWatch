import json

import pytest

from hubwatch import probes
from hubwatch.cli import main
from hubwatch.probes import CheckResult, Status, TaskInfo


@pytest.fixture
def fake_probes(monkeypatch):
    """All registered apps' checks are faked; `down` holds names of apps whose port is closed."""
    state = {"down": set()}

    monkeypatch.setattr(
        probes,
        "query_tasks",
        lambda names, timeout=30.0, runner=None: {n: TaskInfo(n, True, "Ready", 0) for n in names},
    )
    port_owner = {8701: "demo-recipes", 8702: "demo-dashboard", 8750: "mine"}

    def check_port(port, timeout=3.0):
        if port_owner.get(port) in state["down"]:
            return CheckResult("port", Status.DOWN, "refused")
        return CheckResult("port", Status.UP, "open")

    monkeypatch.setattr(probes, "check_port", check_port)
    monkeypatch.setattr(probes, "check_http", lambda url, timeout=3.0: CheckResult("health", Status.UP, "HTTP 200"))
    monkeypatch.setattr(probes, "running_process_names", lambda: {"democliptray.exe"})
    return state


@pytest.fixture
def run(home, capsys):
    def _run(*argv):
        code = main(list(argv))
        out, err = capsys.readouterr()
        return code, out, err

    return _run


def test_check_all_up(run, fake_probes):
    code, out, _ = run("check")
    assert code == 0
    assert out.splitlines()[0].split() == ["NAME", "KIND", "STATUS", "DETAILS"]
    assert out.count("UP (sample)") == 4


def test_down_sample_does_not_fail_check(run, fake_probes):
    fake_probes["down"].add("demo-dashboard")
    code, out, _ = run("check")
    assert code == 0
    assert "DOWN (sample)" in out


def test_down_real_app_exits_1(run, fake_probes):
    run("add", "mine", "--kind", "web", "--port", "8750")
    fake_probes["down"].add("mine")
    code, out, _ = run("check")
    assert code == 1
    line = [l for l in out.splitlines() if l.startswith("mine")][0]
    assert "DOWN" in line and "refused" in line


def test_check_single_app_and_json(run, fake_probes):
    code, out, _ = run("check", "demo-clipboard-tray", "--json")
    assert code == 0
    data = json.loads(out)
    assert len(data) == 1
    assert data[0]["name"] == "demo-clipboard-tray" and data[0]["status"] == "up" and data[0]["sample"] is True
    assert data[0]["checks"][0]["check"] == "process"


def test_check_unknown_app(run, fake_probes):
    assert run("check", "nope")[0] == 2
