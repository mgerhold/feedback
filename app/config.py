"""Configuration of the application from environment variables."""

import re
import zoneinfo
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from typing import Final
from typing import Literal
from typing import Optional
from typing import Self
from typing import final
from urllib.parse import urlsplit

from pydantic import Field
from pydantic import SecretStr
from pydantic import ValidationError
from pydantic import field_validator
from pydantic import model_validator
from pydantic_settings import BaseSettings
from pydantic_settings import NoDecode
from pydantic_settings import SettingsConfigDict

from app.errors import ConfigurationError

type Language = Literal["en", "de"]
type LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
type SmtpEncryption = Literal["none", "starttls", "tls"]

SUPPORTED_LANGUAGES: tuple[Language, ...] = ("en", "de")

# A plain ASCII address that can go into an email header unquoted: a dot-atom local part
# (RFC 5322 atext) and a domain of at least two DNS labels.
_ATEXT = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
_DOMAIN_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_EMAIL_ADDRESS_PATTERN = re.compile(rf"{_ATEXT}(?:\.{_ATEXT})*@{_DOMAIN_LABEL}(?:\.{_DOMAIN_LABEL})+")
_MAX_EMAIL_ADDRESS_LENGTH = 254
_MIN_SESSION_SECRET_LENGTH = 32
_DEFAULT_SMTP_PORTS: dict[SmtpEncryption, int] = {"none": 25, "starttls": 587, "tls": 465}


def _blank_to_none(value: object) -> object:
    """Treat an empty or blank environment variable like an unset one."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


def is_valid_email_address(address: str) -> bool:
    """Whether the text is a single plain ASCII address that is safe in the `To` and `Bcc` headers.

    Quoted local parts, comments, IP literals, and international addresses are refused.
    """
    return len(address) <= _MAX_EMAIL_ADDRESS_LENGTH and _EMAIL_ADDRESS_PATTERN.fullmatch(address) is not None


def _validate_email_address(value: str, variable: str) -> str:
    address: Final = value.strip()
    if not is_valid_email_address(address):
        message: Final = f"{variable} contains an invalid email address: {address!r}"
        raise ValueError(message)
    return address


@final
class Settings(BaseSettings):
    """All deployment-specific settings. Each field is read from the upper-case environment variable of its name."""

    # An empty variable counts as unset, so the default applies.
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
    )

    app_name: str = "Training Feedback"
    public_base_url: str
    session_secret: SecretStr
    database_path: Path = Path("data/feedback.db")
    default_language: Language = "en"
    display_timezone: str = "UTC"
    session_lifetime_hours: int = Field(default=12, ge=1, le=24 * 30)
    log_level: LogLevel = "INFO"

    # How many proxies in front of the application append to
    # `X-Forwarded-For`. The client address is read that many entries from the
    # right of the header, so an entry that a client sent itself is never
    # trusted. Zero uses the address of the peer and ignores the header.
    trusted_proxy_count: int = Field(default=0, ge=0, le=10)
    max_request_body_bytes: int = Field(default=1024 * 1024, ge=16 * 1024)

    # Optional plain-text files with the operator’s own privacy information.
    # The file of the other language is shown when one of them is missing.
    privacy_text_file_en: Optional[Path] = None
    privacy_text_file_de: Optional[Path] = None

    smtp_host: Optional[str] = None
    smtp_port: Optional[int] = Field(default=None, ge=1, le=65535)
    smtp_username: Optional[str] = None
    smtp_password: Optional[SecretStr] = None
    smtp_encryption: SmtpEncryption = "starttls"
    smtp_timeout_seconds: int = Field(default=30, ge=1, le=600)
    smtp_from: Optional[str] = None
    notification_recipients: Annotated[tuple[str, ...], NoDecode] = ()
    notification_interval_minutes: int = Field(default=120, ge=1, le=7 * 24 * 60)
    # How often the background task looks for notification batches that are due.
    notification_poll_seconds: int = Field(default=30, ge=1, le=3600)

    @field_validator(
        "smtp_host",
        "smtp_port",
        "smtp_username",
        "smtp_password",
        "smtp_from",
        "privacy_text_file_en",
        "privacy_text_file_de",
        mode="before",
    )
    @classmethod
    def _blank_optional_to_none(cls, value: object) -> object:
        return _blank_to_none(value)

    @field_validator("app_name")
    @classmethod
    def _validate_app_name(cls, value: str) -> str:
        name: Final = value.strip()
        if not name:
            raise ValueError("APP_NAME must not be empty")
        return name

    @field_validator("public_base_url")
    @classmethod
    def _validate_public_base_url(cls, value: str) -> str:
        url: Final = value.strip().rstrip("/")
        parts: Final = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            message: Final = f"PUBLIC_BASE_URL must be an absolute http or https URL, got {value!r}"
            raise ValueError(message)
        if parts.query or parts.fragment:
            raise ValueError("PUBLIC_BASE_URL must not contain a query or a fragment")
        return url

    @field_validator("session_secret")
    @classmethod
    def _validate_session_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < _MIN_SESSION_SECRET_LENGTH:
            message: Final = (
                f"SESSION_SECRET must be at least {_MIN_SESSION_SECRET_LENGTH} characters long; "
                + "generate one with: python3 -c 'import secrets; print(secrets.token_urlsafe(48))'"
            )
            raise ValueError(message)
        return value

    @field_validator("display_timezone")
    @classmethod
    def _validate_display_timezone(cls, value: str) -> str:
        name: Final = value.strip()
        try:
            _ = zoneinfo.ZoneInfo(name)
        except (zoneinfo.ZoneInfoNotFoundError, ValueError):
            message: Final = f"DISPLAY_TIMEZONE is not a known IANA time zone: {value!r}"
            raise ValueError(message) from None
        return name

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_case_log_level(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("default_language", "smtp_encryption", mode="before")
    @classmethod
    def _lower_case_choice(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("privacy_text_file_en", "privacy_text_file_de")
    @classmethod
    def _validate_privacy_text_file(cls, value: Optional[Path]) -> Optional[Path]:
        if value is not None and not value.is_file():
            message: Final = f"privacy text file does not exist: {value}"
            raise ValueError(message)
        return value

    @field_validator("smtp_from")
    @classmethod
    def _validate_smtp_from(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _validate_email_address(value, "SMTP_FROM")

    @field_validator("notification_recipients", mode="before")
    @classmethod
    def _split_recipients(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(
                _validate_email_address(part, "NOTIFICATION_RECIPIENTS") for part in value.split(",") if part.strip()
            )
        return value

    @model_validator(mode="after")
    def _validate_email_settings(self) -> Self:
        if self.smtp_host is None:
            only_with_email: Final = {
                "SMTP_USERNAME": self.smtp_username,
                "SMTP_PASSWORD": self.smtp_password,
                "SMTP_FROM": self.smtp_from,
                "NOTIFICATION_RECIPIENTS": self.notification_recipients or None,
            }
            names: Final = [name for name, value in only_with_email.items() if value is not None]
            if names:
                message: Final = (
                    f"{', '.join(names)} only take effect with email, but SMTP_HOST is empty; "
                    + "set SMTP_HOST or remove them"
                )
                raise ValueError(message)
            return self
        if self.smtp_from is None:
            raise ValueError("SMTP_FROM is required when SMTP_HOST is set")
        if (self.smtp_username is None) != (self.smtp_password is None):
            raise ValueError("SMTP_USERNAME and SMTP_PASSWORD must be set together")
        if self.smtp_username is not None and self.smtp_encryption == "none":
            raise ValueError("SMTP_ENCRYPTION=none would send SMTP_PASSWORD unencrypted; use starttls or tls")
        return self

    @property
    def secure_cookies(self) -> bool:
        """Whether cookies get the `Secure` flag, which browsers only send back over HTTPS."""
        return self.public_base_url.startswith("https://")

    @property
    def email_enabled(self) -> bool:
        return self.smtp_host is not None

    @property
    def effective_smtp_port(self) -> int:
        return self.smtp_port if self.smtp_port is not None else _DEFAULT_SMTP_PORTS[self.smtp_encryption]

    @property
    def timezone(self) -> zoneinfo.ZoneInfo:
        return zoneinfo.ZoneInfo(self.display_timezone)


def _describe_validation_error(error: ValidationError) -> str:
    lines: Final = ["Invalid configuration (environment variables or .env file):"]
    for detail in error.errors():
        location: str = "_".join(str(part) for part in detail["loc"]).upper()
        message: str = detail["msg"].removeprefix("Value error, ")
        if detail["type"] == "missing":
            message = "this required setting is missing"
        lines.append(f"  - {location}: {message}" if location else f"  - {message}")
    return "\n".join(lines)


def load_settings(env_file: Optional[Path] = Path(".env")) -> Settings:
    """Read and validate the settings, raising `ConfigurationError` with a readable message on failure."""
    try:
        return Settings(_env_file=env_file)  # pyright: ignore[reportCallIssue]
    except ValidationError as error:
        raise ConfigurationError(_describe_validation_error(error)) from None


@lru_cache
def get_settings() -> Settings:
    """Return the settings of the running process, read once from the environment."""
    return load_settings()
