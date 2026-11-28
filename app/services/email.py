"""Building email messages and sending them over SMTP with the configured encryption.

Sending blocks on the network. Async code runs `EmailSender.send()` in a
worker thread (`asyncio.to_thread()`), and never inside a database
transaction.
"""

import contextlib
import logging
import re
import smtplib
import ssl
from collections.abc import Sequence
from datetime import datetime
from email.message import EmailMessage
from email.utils import format_datetime
from typing import Final
from typing import Optional
from typing import Protocol
from typing import final

from app.config import Settings
from app.errors import EmailDeliveryFailed
from app.errors import EmailNotConfigured

_LOGGER = logging.getLogger(__name__)

# Header values must be a single line: control characters (C0, DEL, C1) become spaces, and
# `str.split()` then also removes Unicode line and paragraph separators.
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
_MAX_SUBJECT_LENGTH = 200


class EmailSender(Protocol):
    """Delivers a complete message. Blocks; raises `EmailDeliveryFailed` when the server does not accept it."""

    def send(self, message: EmailMessage) -> None: ...


def _header_text(value: str) -> str:
    return " ".join(_CONTROLS.sub(" ", value).split())


def build_message(
    settings: Settings,
    recipients: Sequence[str],
    subject: str,
    text: str,
    sent_at: datetime,
    html: Optional[str] = None,
    message_id: Optional[str] = None,
) -> EmailMessage:
    """Return a message from `SMTP_FROM` to the recipients, as plain text with an optional HTML alternative.

    The recipients are in `Bcc`, so that they do not see each other’s addresses; `To` is the sender.

    Raises `EmailNotConfigured` without a sender address or recipients.
    """
    if settings.smtp_from is None or not recipients:
        raise EmailNotConfigured("email needs SMTP_FROM and at least one recipient")
    message: Final = EmailMessage()
    message["Subject"] = _header_text(subject)[:_MAX_SUBJECT_LENGTH]
    message["From"] = settings.smtp_from
    message["To"] = settings.smtp_from
    message["Bcc"] = ", ".join(recipients)
    message["Date"] = format_datetime(sent_at)
    # Marks the message as sent by a program, so that mail servers do not answer it automatically.
    message["Auto-Submitted"] = "auto-generated"
    if message_id is not None:
        message["Message-ID"] = message_id
    message.set_content(text)
    if html is not None:
        message.add_alternative(html, subtype="html")
    return message


def describe_smtp_error(error: BaseException) -> str:
    """Describe a delivery error without its message text, which may contain addresses."""
    if isinstance(error, smtplib.SMTPResponseException):
        return f"{type(error).__name__} (SMTP code {error.smtp_code})"
    if isinstance(error, OSError) and error.errno is not None:
        return f"{type(error).__name__} (errno {error.errno})"
    return type(error).__name__


def _close_quietly(connection: Optional[smtplib.SMTP]) -> None:
    if connection is None:
        return
    try:
        _ = connection.quit()
    except (smtplib.SMTPException, OSError):
        with contextlib.suppress(OSError):
            connection.close()


@final
class SmtpSender:
    """Sends messages through the SMTP server from the settings: plain, STARTTLS, or implicit TLS.

    TLS connections verify the server certificate and host name.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings: Final = settings

    def _connect(self, host: str) -> smtplib.SMTP:
        timeout: Final = self.settings.smtp_timeout_seconds
        port: Final = self.settings.effective_smtp_port
        if self.settings.smtp_encryption == "tls":
            return smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl.create_default_context())
        return smtplib.SMTP(host, port, timeout=timeout)

    def send(self, message: EmailMessage) -> None:
        host: Final = self.settings.smtp_host
        if host is None:
            raise EmailNotConfigured("SMTP_HOST is empty")
        recipients: Final = [address.addr_spec for address in message["Bcc"].addresses] if "Bcc" in message else []
        if not recipients:
            raise EmailNotConfigured("the message has no recipients in Bcc")
        connection: Optional[smtplib.SMTP] = None
        try:
            connection = self._connect(host)
            if self.settings.smtp_encryption == "starttls":
                _ = connection.starttls(context=ssl.create_default_context())
            if self.settings.smtp_username is not None and self.settings.smtp_password is not None:
                _ = connection.login(self.settings.smtp_username, self.settings.smtp_password.get_secret_value())
            # `send_message()` removes the `Bcc` header before it transmits the message.
            refused: Final = connection.send_message(message, to_addrs=recipients)
        except (smtplib.SMTPException, OSError) as error:
            _close_quietly(connection)
            raise EmailDeliveryFailed(describe_smtp_error(error)) from error
        # The server accepted the message; a failing QUIT must not make it count as failed.
        _close_quietly(connection)
        if refused:
            # Some recipients were refused, the others accepted the message.
            _LOGGER.warning("the SMTP server refused %d of the recipients", len(refused))
