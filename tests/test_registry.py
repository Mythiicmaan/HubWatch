import tomllib

import pytest

from hubwatch.registry import (
    SAMPLE_APPS,
    App,
    RegistryError,
    dumps_registry,
    find_app,
    load_registry,
    loads_registry,
    save_registry,
    validate_app,
    validate_registry,
)


def test_first_load_seeds_only_fake_sample_apps(home):
    apps = load_registry(home.registry)
    assert home.registry.exists()
    assert apps == list(SAMPLE_APPS)
    assert all(a.sample for a in apps)
    assert all(a.name.startswith("demo-") for a in apps)
    assert {a.kind for a in apps} == {"web", "task", "tray"}


def test_missing_without_create_is_empty(home):
    assert load_registry(home.registry, create=False) == []
    assert not home.registry.exists()


def test_round_trip_with_awkward_strings(home):
    apps = [
        App(name="recipes", kind="web", port=8705, health_url="http://127.0.0.1:8705/health?deep=1&x=\"y\""),
        App(name="backup.check", kind="task", task='\\My Apps\\Nightly "Backup" Verifier \u00e9\u00fc'),
        App(name="clip_tray", kind="tray", process="ClipTray.exe", task="\\Tray\\Clip"),
    ]
    save_registry(home.registry, apps)
    text = home.registry.read_text(encoding="utf-8")
    tomllib.loads(text)  # the hand-rolled writer must produce valid TOML
    assert load_registry(home.registry) == apps
    assert list(home.root.glob(".apps-*")) == []  # atomic write leaves no temp files


def test_dumps_omits_unset_fields():
    text = dumps_registry([App(name="a", kind="tray", process="A.exe")])
    body = text.split("[[app]]", 1)[1]
    assert "port" not in body and "sample" not in body and "health_url" not in body


@pytest.mark.parametrize(
    "app, message",
    [
        (App(name="", kind="web", port=1), "invalid name"),
        (App(name="has space", kind="web", port=1), "invalid name"),
        (App(name="-dash", kind="web", port=1), "invalid name"),
        (App(name="x" * 41, kind="web", port=1), "invalid name"),
        (App(name="a", kind="service", port=1), "kind"),
        (App(name="a", kind="web"), "port and/or a health_url"),
        (App(name="a", kind="task"), "scheduled task"),
        (App(name="a", kind="tray"), "process name"),
        (App(name="a", kind="tray", process="C:\\apps\\a.exe"), "not a path"),
        (App(name="a", kind="web", port=0), "port"),
        (App(name="a", kind="web", port=65536), "port"),
        (App(name="a", kind="web", port=True), "port"),
        (App(name="a", kind="web", health_url="ftp://127.0.0.1/x"), "http"),
        (App(name="a", kind="web", health_url="http:///nohost"), "http"),
        (App(name="a", kind="task", task="bad\nname"), "control"),
        (App(name="a", kind="task", task="x\x7f"), "control"),
        (App(name="a", kind="web", port=1, sample="yes"), "sample"),
    ],
)
def test_invalid_apps_are_rejected(app, message):
    with pytest.raises(RegistryError, match=message):
        validate_app(app)


def test_blank_optional_strings_become_none():
    app = validate_app(App(name="a", kind="web", port=8700, task="  ", process=""))
    assert app.task is None and app.process is None


def test_duplicate_names_are_case_insensitive():
    with pytest.raises(RegistryError, match="duplicate"):
        validate_registry([App(name="Recipes", kind="web", port=1), App(name="recipes", kind="web", port=2)])


def test_port_clash_is_rejected():
    with pytest.raises(RegistryError, match="port 8700 is used by both"):
        validate_registry([App(name="a", kind="web", port=8700), App(name="b", kind="web", port=8700)])


def test_unknown_field_is_rejected():
    with pytest.raises(RegistryError, match="unknown field"):
        loads_registry('[[app]]\nname = "a"\nkind = "web"\nport = 8700\nhelth_url = "x"\n')


def test_missing_kind_is_rejected():
    with pytest.raises(RegistryError, match="required"):
        loads_registry('[[app]]\nname = "a"\n')


def test_malformed_file_is_a_registry_error():
    with pytest.raises(RegistryError):
        loads_registry("[[app]\n")


def test_find_app_is_case_insensitive():
    apps = [App(name="Recipes", kind="web", port=8700)]
    assert find_app(apps, "RECIPES") is apps[0]
    assert find_app(apps, "other") is None
