import json

import pytest

from hubwatch.cli import main
from hubwatch.registry import load_registry


@pytest.fixture
def run(home, fake_listeners, capsys):
    def _run(*argv):
        code = main(list(argv))
        out, err = capsys.readouterr()
        return code, out, err

    return _run


def test_init_creates_files_and_reports_paths(run, home):
    code, out, _ = run("init")
    assert code == 0
    assert home.config.exists() and home.registry.exists() and home.logs.is_dir()
    assert str(home.root) in out
    assert "remove --samples" in out


def test_paths(run, home):
    code, out, _ = run("paths")
    assert code == 0 and str(home.registry) in out


def test_port_next_skips_samples_and_status_port(run, fake_listeners):
    # Samples use 8701 and 8702; the status page reserves 8712.
    fake_listeners(8700)
    code, out, _ = run("port", "next")
    assert (code, out.strip()) == (0, "8703")


def test_port_next_full_range_exits_1(run, fake_listeners):
    fake_listeners(*range(8700, 8800))
    code, _, err = run("port", "next")
    assert code == 1 and "no free port" in err


def test_add_with_port_next(run, home):
    code, out, _ = run(
        "add", "recipes", "--kind", "web", "--port", "next", "--health", "http://127.0.0.1:8700/health"
    )
    assert code == 0, out
    assert "Added recipes" in out and "port=8700" in out
    app = [a for a in load_registry(home.registry) if a.name == "recipes"][0]
    assert app.port == 8700 and app.sample is False


def test_add_task_and_tray_apps(run, home):
    assert run("add", "backup-verifier", "--kind", "task", "--task", r"\MyApps\BackupVerifier")[0] == 0
    assert run("add", "clip", "--kind", "tray", "--process", "ClipTray.exe")[0] == 0
    names = {a.name for a in load_registry(home.registry)}
    assert {"backup-verifier", "clip"} <= names


@pytest.mark.parametrize(
    "argv, message",
    [
        (("add", "demo-recipes", "--kind", "web", "--port", "8750"), "already registered"),
        (("add", "x", "--kind", "web", "--port", "8701"), "port 8701 is used by both"),
        (("add", "x", "--kind", "web", "--port", "8712"), "reserved for the HubWatch status page"),
        (("add", "x", "--kind", "task"), "scheduled task"),
        (("add", "x", "--kind", "tray", "--process", "C:/x.exe"), "not a path"),
    ],
)
def test_add_rejections(run, argv, message):
    run("init")
    code, _, err = run(*argv)
    assert code == 2 and message in err


def test_add_bad_port_is_usage_error(run):
    with pytest.raises(SystemExit) as exc:
        run("add", "x", "--kind", "web", "--port", "abc")
    assert exc.value.code == 2


def test_list_table_and_json(run):
    code, out, _ = run("list")
    assert code == 0
    assert out.splitlines()[0].split() == ["NAME", "KIND", "PORT", "TASK", "HEALTH", "PROCESS", "NOTE"]
    assert "demo-recipes" in out and "sample" in out
    code, out, _ = run("list", "--json")
    data = json.loads(out)
    assert {d["name"] for d in data} >= {"demo-recipes", "demo-clipboard-tray"}


def test_remove_one_and_samples(run, home):
    run("add", "keep-me", "--kind", "web", "--port", "8750")
    code, out, _ = run("remove", "DEMO-RECIPES")
    assert code == 0 and "Removed demo-recipes" in out
    code, out, _ = run("remove", "--samples")
    assert code == 0 and "Removed 3 sample" in out
    assert [a.name for a in load_registry(home.registry)] == ["keep-me"]
    code, out, _ = run("list")
    assert "keep-me" in out


def test_remove_errors(run):
    assert run("remove", "nope")[0] == 2
    assert run("remove")[0] == 2
    assert run("remove", "x", "--samples")[0] == 2


def test_broken_registry_is_reported_not_crashed(run, home):
    run("init")
    home.registry.write_text("[[app]\n", encoding="utf-8")
    code, _, err = run("list")
    assert code == 2 and "apps.toml" in err
