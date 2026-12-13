"""Email alerts through Gmail SMTP with STARTTLS.

The password comes from the OS keyring: keyring.get_password(keyring_service, sender).
It is never logged, never stored in config, and keyring is not even imported while
email is disabled.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Protocol

from hubwatch.config import EmailConfig

log = logging.getLogger(__name__)


class Notifier(Protocol):
    last_error: str | None

    def send(self, subject: str, body: str) -> bool:
        """Deliver a message; True when delivered (or intentionally not sent)."""
        ...


class LogOnlyNotifier:
    """Used by the demo: records messages, sends nothing."""

    def __init__(self) -> None:
        self.last_error: str | None = None
        self.sent: list[tuple[str, str]] = []

    def send(self, subject: str, body: str) -> bool:
        self.sent.append((subject, body))
        log.info("(not sent) %s", subject)
        return True


class EmailNotifier:
    def __init__(self, cfg: EmailConfig, timeout: float = 20.0):
        self.cfg = cfg
        self.timeout = timeout
        self.last_error: str | None = None

    @property
    def enabled(self) -> bool:
        return self.cfg.enabled

    def _password(self) -> str | None:
        import keyring  # imported lazily: never touched while email is disabled
        from keyring.errors import KeyringError

        try:
            return keyring.get_password(self.cfg.keyring_service, self.cfg.sender)
        except KeyringError as exc:
            log.warning("keyring lookup failed (%s)", type(exc).__name__)
            return None

    def build_message(self, subject: str, body: str) -> EmailMessage:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = self.cfg.sender
        msg["To"] = self.cfg.recipient
        msg["Date"] = formatdate(localtime=True)
        # Fixed domain: the default would put this PC's hostname in every message.
        msg["Message-ID"] = make_msgid(domain="hubwatch.invalid")
        msg.set_content(body)
        return msg

    def send(self, subject: str, body: str) -> bool:
        if not self.cfg.enabled:
            log.info("email disabled in config.toml; not sent: %s", subject)
            self.last_error = None
            return True
        password = self._password()
        if not password:
            self.last_error = "no SMTP password in the keyring"
            log.warning(
                "no SMTP password in the keyring for service %r (see README HUMAN-STEPS); not sent: %s",
                self.cfg.keyring_service,
                subject,
            )
            return False
        try:
            msg = self.build_message(subject, body)
            with smtplib.SMTP(self.cfg.smtp_host, self.cfg.smtp_port, timeout=self.timeout) as smtp:
                smtp.ehlo()
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
                smtp.login(self.cfg.sender, password)
                smtp.send_message(msg)
        except smtplib.SMTPAuthenticationError as exc:
            self.last_error = f"SMTP login rejected (code {exc.smtp_code})"
            log.warning("%s; check the app password in the keyring. Not sent: %s", self.last_error, subject)
            return False
        except (smtplib.SMTPException, OSError, ValueError) as exc:
            # Exception text never contains the password, but keep it terse anyway.
            self.last_error = f"send failed ({type(exc).__name__})"
            log.warning("%s; not sent: %s", self.last_error, subject)
            return False
        finally:
            password = None  # noqa: F841 - drop the reference promptly
        self.last_error = None
        log.info("email sent: %s", subject)
        return True
