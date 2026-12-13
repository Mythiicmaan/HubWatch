import logging
import smtplib
import ssl

import keyring
import pytest
from keyring.errors import KeyringError

from hubwatch.alerts import EmailNotifier
from hubwatch.cli import main
from hubwatch.config import EmailConfig

FAKE_PASSWORD = "fake-app-password-123"


class FakeSMTP:
    instances: list["FakeSMTP"] = []
    fail_login = False
    fail_connect: Exception | None = None

    def __init__(self, host, port, timeout=None):
        if FakeSMTP.fail_connect:
            raise FakeSMTP.fail_connect
        self.host, self.port, self.timeout = host, port, timeout
        self.calls: list = []
        self.sent: list = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.calls.append("quit")
        return False

    def ehlo(self):
        self.calls.append("ehlo")

    def starttls(self, context=None):
        self.calls.append(("starttls", context))

    def login(self, user, password):
        self.calls.append(("login", user, password))
        if FakeSMTP.fail_login:
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")

    def send_message(self, msg):
        self.sent.append(msg)


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.instances = []
    FakeSMTP.fail_login = False
    FakeSMTP.fail_connect = None
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    return FakeSMTP


@pytest.fixture
def fake_keyring(monkeypatch):
    calls = []
    store = {("homeapps-smtp", "sender@example.com"): FAKE_PASSWORD}

    def get_password(service, user):
        calls.append((service, user))
        return store.get((service, user))

    monkeypatch.setattr(keyring, "get_password", get_password)
    return store, calls


def cfg(**overrides) -> EmailConfig:
    base = dict(enabled=True, sender="sender@example.com", recipient="me@example.com")
    base.update(overrides)
    return EmailConfig(**base)


def test_disabled_never_touches_keyring_or_smtp(caplog):
    # The autouse guard makes keyring.get_password and smtplib.SMTP raise if called.
    caplog.set_level(logging.INFO)
    notifier = EmailNotifier(cfg(enabled=False))
    assert notifier.send("[HubWatch] DOWN: x", "body") is True
    assert notifier.last_error is None
    assert "email disabled" in caplog.text


def test_sends_via_starttls_with_keyring_password(fake_smtp, fake_keyring, caplog):
    caplog.set_level(logging.DEBUG)
    _store, calls = fake_keyring
    notifier = EmailNotifier(cfg())
    assert notifier.send("[HubWatch] DOWN: demo", "demo is down") is True
    assert calls == [("homeapps-smtp", "sender@example.com")]
    (smtp,) = fake_smtp.instances
    assert (smtp.host, smtp.port) == ("smtp.gmail.com", 587)
    assert smtp.timeout and smtp.timeout > 0
    starttls = [c for c in smtp.calls if isinstance(c, tuple) and c[0] == "starttls"]
    assert len(starttls) == 1 and isinstance(starttls[0][1], ssl.SSLContext)
    assert starttls[0][1].verify_mode == ssl.CERT_REQUIRED
    # STARTTLS happens before login.
    order = [c if isinstance(c, str) else c[0] for c in smtp.calls]
    assert order.index("starttls") < order.index("login")
    assert ("login", "sender@example.com", FAKE_PASSWORD) in smtp.calls
    (msg,) = smtp.sent
    assert msg["Subject"] == "[HubWatch] DOWN: demo"
    assert msg["From"] == "sender@example.com" and msg["To"] == "me@example.com"
    assert msg["Message-ID"].endswith("@hubwatch.invalid>")
    assert "demo is down" in msg.get_content()
    assert FAKE_PASSWORD not in caplog.text


def test_missing_password_does_not_send(fake_smtp, fake_keyring, caplog):
    notifier = EmailNotifier(cfg(sender="other@example.com"))
    assert notifier.send("s", "b") is False
    assert fake_smtp.instances == []
    assert "no SMTP password" in notifier.last_error
    assert "HUMAN-STEPS" in caplog.text


def test_login_rejected_is_reported_without_password(fake_smtp, fake_keyring, caplog):
    fake_smtp.fail_login = True
    notifier = EmailNotifier(cfg())
    assert notifier.send("s", "b") is False
    assert "535" in notifier.last_error
    assert FAKE_PASSWORD not in caplog.text
    assert FAKE_PASSWORD not in notifier.last_error


@pytest.mark.parametrize("exc", [OSError("network down"), smtplib.SMTPServerDisconnected("bye")])
def test_network_errors_return_false(fake_smtp, fake_keyring, exc):
    fake_smtp.fail_connect = exc
    notifier = EmailNotifier(cfg())
    assert notifier.send("s", "b") is False
    assert type(exc).__name__ in notifier.last_error


def test_keyring_error_returns_false(monkeypatch, fake_smtp):
    def broken(service, user):
        raise KeyringError("backend unavailable")

    monkeypatch.setattr(keyring, "get_password", broken)
    assert EmailNotifier(cfg()).send("s", "b") is False
    assert fake_smtp.instances == []


# --------------------------------------------------------------------------- CLI test-email


def write_email_config(home, enabled: bool):
    home.root.mkdir(parents=True, exist_ok=True)
    home.config.write_text(
        "[email]\n"
        f"enabled = {'true' if enabled else 'false'}\n"
        'sender = "sender@example.com"\nrecipient = "me@example.com"\n',
        encoding="utf-8",
    )


def test_cli_test_email_disabled(home, capsys):
    write_email_config(home, enabled=False)
    assert main(["test-email"]) == 0
    assert "disabled" in capsys.readouterr().out


def test_cli_test_email_sends(home, capsys, fake_smtp, fake_keyring):
    write_email_config(home, enabled=True)
    assert main(["test-email"]) == 0
    assert len(fake_smtp.instances) == 1
    assert "Test email sent" in capsys.readouterr().out


def test_cli_test_email_failure_exit_1(home, capsys, fake_smtp, fake_keyring):
    write_email_config(home, enabled=True)
    fake_smtp.fail_login = True
    assert main(["test-email"]) == 1
    err = capsys.readouterr().err
    assert "not sent" in err and FAKE_PASSWORD not in err
