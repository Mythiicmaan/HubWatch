import pytest

from hubwatch.config import Config, ConfigError, load_config, parse_config


def test_first_run_writes_documented_defaults(home):
    cfg = load_config(home.config)
    assert home.config.exists()
    assert cfg == Config()
    assert cfg.watch.interval_seconds == 120
    assert cfg.watch.grace_seconds == 300
    assert cfg.watch.alert_after_seconds == 600
    assert cfg.watch.probe_timeout_seconds == 3.0
    assert cfg.status_page.port == 8712
    assert cfg.status_page.host == "127.0.0.1"


def test_email_section_matches_spec(home):
    cfg = load_config(home.config)
    text = home.config.read_text(encoding="utf-8")
    assert "[email]" in text
    assert cfg.email.enabled is True
    assert cfg.email.smtp_host == "smtp.gmail.com"
    assert cfg.email.smtp_port == 587
    assert cfg.email.keyring_service == "homeapps-smtp"
    assert cfg.email.sender.endswith("@example.com")
    assert cfg.email.recipient.endswith("@example.com")
    assert "password" not in {k.lower() for k in vars(cfg.email)}


def test_missing_file_without_create_returns_defaults(home):
    assert load_config(home.config, create=False) == Config()
    assert not home.config.exists()


def test_overrides_are_applied(home):
    home.root.mkdir(parents=True)
    home.config.write_text(
        "[watch]\ninterval_seconds = 60\n[status_page]\nport = 9001\n"
        "[email]\nenabled = false\nsender = \"a@example.org\"\n",
        encoding="utf-8",
    )
    cfg = load_config(home.config)
    assert cfg.watch.interval_seconds == 60
    assert cfg.status_page.port == 9001
    assert cfg.email.enabled is False
    assert cfg.email.sender == "a@example.org"
    assert cfg.email.smtp_host == "smtp.gmail.com"


def test_host_cannot_be_changed():
    cfg = parse_config({"status_page": {"port": 8712, "host": "0.0.0.0"}})
    assert cfg.status_page.host == "127.0.0.1"


@pytest.mark.parametrize(
    "data",
    [
        {"watch": {"interval_seconds": "120"}},
        {"watch": {"interval_seconds": 1}},
        {"watch": {"grace_seconds": True}},
        {"watch": {"probe_timeout_seconds": 0}},
        {"status_page": {"port": 70000}},
        {"status_page": "8712"},
        {"email": {"enabled": "yes"}},
        {"email": {"smtp_port": 0}},
        {"email": {"sender": ""}},
    ],
)
def test_invalid_values_are_rejected(data):
    with pytest.raises(ConfigError):
        parse_config(data)


def test_empty_sender_allowed_when_email_disabled():
    cfg = parse_config({"email": {"enabled": False, "sender": ""}})
    assert cfg.email.enabled is False


def test_malformed_toml_is_a_config_error(home):
    home.root.mkdir(parents=True)
    home.config.write_text("[watch\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(home.config)
