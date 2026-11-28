"""Building email messages and sending them over SMTP with the configured encryption.

Sending blocks on the network. Async code runs `EmailSender.send()` in a
worker thread (`asyncio.to_thread()`), and never inside a database
transaction.
"""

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

# Header values must be a single line.
_LINE_BREAKS_AND_CONTROLS = re.compile(r"[\x00-\x1f\x7f]+")
_MAX_SUBJECT_LENGTH = 200


class EmailSender(Protocol):
    """Delivers a complete message. Blocks; raises `EmailDeliveryFailed` when the server does not accept it."""

    def send(self, message: EmailMessage) -> None: ...


def _header_text(value: str) -> str:
    return _LINE_BREAKS_AND_CONTROLS.sub(" ", value).strip()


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

    Raises `EmailNotConfigured` without a sender address or recipients.
    """
    if settings.smtp_from is None or not recipients:
        raise EmailNotConfigured("email needs SMTP_FROM and at least one recipient")
    message: Final = EmailMessage()
    message["Subject"] = _header_text(subject)[:_MAX_SUBJECT_LENGTH]
    message["From"] = settings.smtp_from
    message["To"] = ", ".join(recipients)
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
        try:
            with self._connect(host) as connection:
                if self.settings.smtp_encryption == "starttls":
                    _ = connection.starttls(context=ssl.create_default_context())
                if self.settings.smtp_username is not None and self.settings.smtp_password is not None:
                    _ = connection.login(self.settings.smtp_username, self.settings.smtp_password.get_secret_value())
                refused: Final = connection.send_message(message)
        except (smtplib.SMTPException, OSError) as error:
            raise EmailDeliveryFailed(describe_smtp_error(error)) from error
        if refused:
            # Some recipients were refused, the others accepted the message.
            _LOGGER.warning("the SMTP server refused %d of the recipients", len(refused))
