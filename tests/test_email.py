"""SMTP delivery with the configured encryption, and safe error descriptions."""

import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path
from types import TracebackType
from typing import Final
from typing import Optional
from typing import Self
from typing import final

import pytest

from app.config import Settings
from app.errors import EmailDeliveryFailed
from app.errors import EmailNotConfigured
from app.services.email import SmtpSender
from app.services.email import build_message
from app.services.email import describe_smtp_error
from tests.helpers import TEST_START_TIME
from tests.helpers import make_settings


@final
class FakeSmtp:
    """Stands in for `smtplib.SMTP` and `smtplib.SMTP_SSL` and records what the sender does."""

    instances: list["FakeSmtp"] = []
    fail_with: Optional[BaseException] = None
    refused: dict[str, tuple[int, bytes]] = {}

    def __init__(
        self,
        host: str,
        port: int,
        timeout: float,
        context: Optional[ssl.SSLContext] = None,
    ) -> None:
        self.host: Final = host
        self.port: Final = port
        self.timeout: Final = timeout
        self.implicit_tls: Final = context is not None
        self.calls: list[str] = []
        FakeSmtp.instances.append(self)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: Optional[type[BaseException]],
        exc: Optional[BaseException],
        traceback: Optional[TracebackType],
    ) -> None:
        self.calls.append("quit")

    def starttls(self, context: ssl.SSLContext) -> tuple[int, bytes]:
        del context
        self.calls.append("starttls")
        return (220, b"ready")

    def login(self, user: str, password: str) -> tuple[int, bytes]:
        self.calls.append(f"login:{user}:{password}")
        return (235, b"ok")

    def send_message(self, message: EmailMessage) -> dict[str, tuple[int, bytes]]:
        self.calls.append(f"send:{message['To']}")
        if FakeSmtp.fail_with is not None:
            raise FakeSmtp.fail_with
        return FakeSmtp.refused


@pytest.fixture(autouse=True)
def fake_smtp(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeSmtp.instances = []
    FakeSmtp.fail_with = None
    FakeSmtp.refused = {}
    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSmtp)


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    values: Final[dict[str, object]] = {
        "smtp_host": "smtp.example.com",
        "smtp_from": "feedback@example.com",
        **overrides,
    }
    return make_settings(tmp_path / "unused.db", **values)


def _message(settings: Settings) -> EmailMessage:
    return build_message(settings, ["a@example.com"], "Subject", "Text", TEST_START_TIME)


@pytest.mark.parametrize(
    ("encryption", "port", "implicit_tls", "calls"),
    [
        ("starttls", 587, False, ["starttls", "login:user:secret", "send:a@example.com", "quit"]),
        ("tls", 465, True, ["login:user:secret", "send:a@example.com", "quit"]),
    ],
)
def test_encrypted_connections_log_in(
    tmp_path: Path,
    encryption: str,
    port: int,
    implicit_tls: bool,
    calls: list[str],
) -> None:
    settings: Final = _settings(tmp_path, smtp_encryption=encryption, smtp_username="user", smtp_password="secret")
    SmtpSender(settings).send(_message(settings))
    [connection] = FakeSmtp.instances
    assert (connection.host, connection.port, connection.timeout) == ("smtp.example.com", port, 30)
    assert connection.implicit_tls is implicit_tls
    assert connection.calls == calls


def test_an_unencrypted_connection_without_login(tmp_path: Path) -> None:
    settings: Final = _settings(tmp_path, smtp_encryption="none", smtp_port=2525)
    SmtpSender(settings).send(_message(settings))
    [connection] = FakeSmtp.instances
    assert connection.port == 2525
    assert connection.calls == ["send:a@example.com", "quit"]


@pytest.mark.parametrize(
    ("error", "description"),
    [
        (
            smtplib.SMTPAuthenticationError(535, b"bad credentials for a@example.com"),
            "SMTPAuthenticationError (SMTP code 535)",
        ),
        (smtplib.SMTPRecipientsRefused({"a@example.com": (550, b"unknown")}), "SMTPRecipientsRefused"),
        (ConnectionRefusedError(111, "Connection refused"), "ConnectionRefusedError (errno 111)"),
        (TimeoutError(), "TimeoutError"),
    ],
)
def test_failures_are_described_without_addresses(tmp_path: Path, error: BaseException, description: str) -> None:
    FakeSmtp.fail_with = error
    settings: Final = _settings(tmp_path)
    with pytest.raises(EmailDeliveryFailed) as caught:
        SmtpSender(settings).send(_message(settings))
    assert str(caught.value) == description
    assert "@" not in describe_smtp_error(error)


def test_partly_refused_recipients_count_as_delivered(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    FakeSmtp.refused = {"b@example.com": (550, b"unknown")}
    settings: Final = _settings(tmp_path)
    SmtpSender(settings).send(_message(settings))
    assert "refused 1 of the recipients" in caplog.text
    assert "b@example.com" not in caplog.text


def test_sending_needs_configuration(tmp_path: Path) -> None:
    configured: Final = _settings(tmp_path)
    plain: Final = make_settings(tmp_path / "unused.db")
    with pytest.raises(EmailNotConfigured):
        SmtpSender(plain).send(_message(configured))
    with pytest.raises(EmailNotConfigured):
        _ = _message(plain)
    with pytest.raises(EmailNotConfigured):
        _ = build_message(configured, [], "Subject", "Text", TEST_START_TIME)


def test_the_message_has_one_line_headers_and_an_html_alternative(tmp_path: Path) -> None:
    settings: Final = _settings(tmp_path)
    message: Final = build_message(
        settings,
        ["a@example.com", "b@example.com"],
        "New\r\nBcc: evil@example.com",
        "Text",
        TEST_START_TIME,
        html="<p>HTML</p>",
        message_id="<id@example.com>",
    )
    assert message["Subject"] == "New Bcc: evil@example.com"
    assert message["Bcc"] is None
    assert message["To"] == "a@example.com, b@example.com"
    assert message["Message-ID"] == "<id@example.com>"
    assert message["Date"] == "Mon, 02 Mar 2026 09:00:00 +0000"
    assert message.get_content_type() == "multipart/alternative"
