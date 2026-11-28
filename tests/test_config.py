from pathlib import Path
from typing import Final

import pytest

from app.config import Settings
from app.config import load_settings
from app.errors import ConfigurationError

_SESSION_SECRET = "config-test-secret-that-is-long-enough-0123456789"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every setting from the environment, so each test sets exactly what it needs."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture
def required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://feedback.example.com/")
    monkeypatch.setenv("SESSION_SECRET", _SESSION_SECRET)


def _error_message(monkeypatch: pytest.MonkeyPatch, **variables: str) -> str:
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ConfigurationError) as error:
        _ = load_settings(env_file=None)
    return str(error.value)


def test_missing_required_settings_are_named() -> None:
    with pytest.raises(ConfigurationError) as error:
        _ = load_settings(env_file=None)
    message: Final = str(error.value)
    assert "PUBLIC_BASE_URL: this required setting is missing" in message
    assert "SESSION_SECRET: this required setting is missing" in message


@pytest.mark.usefixtures("required")
def test_defaults() -> None:
    settings: Final = load_settings(env_file=None)
    assert settings.public_base_url == "https://feedback.example.com"
    assert settings.app_name == "Training Feedback"
    assert settings.default_language == "en"
    assert settings.display_timezone == "UTC"
    assert settings.database_path == Path("data/feedback.db")
    assert settings.notification_interval_minutes == 120
    assert settings.trusted_proxy_count == 0
    assert settings.secure_cookies
    assert not settings.email_enabled
    assert settings.notification_recipients == ()


@pytest.mark.usefixtures("required")
def test_reads_env_file(tmp_path: Path) -> None:
    env_file: Final = tmp_path / ".env"
    _ = env_file.write_text("APP_NAME=Feedback Demo\nDISPLAY_TIMEZONE=Europe/Berlin\n", encoding="utf-8")
    settings: Final = load_settings(env_file=env_file)
    assert settings.app_name == "Feedback Demo"
    assert settings.timezone.key == "Europe/Berlin"


@pytest.mark.usefixtures("required")
def test_normalizes_choices_and_blank_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("DEFAULT_LANGUAGE", "DE")
    monkeypatch.setenv("SMTP_HOST", "  ")
    monkeypatch.setenv("SMTP_PORT", "")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://localhost:8080")
    settings: Final = load_settings(env_file=None)
    assert settings.log_level == "DEBUG"
    assert settings.default_language == "de"
    assert settings.smtp_host is None
    assert settings.smtp_port is None
    assert not settings.secure_cookies


@pytest.mark.usefixtures("required")
@pytest.mark.parametrize(
    ("variables", "expected"),
    [
        ({"SESSION_SECRET": "too-short"}, "SESSION_SECRET must be at least 32 characters long"),
        ({"PUBLIC_BASE_URL": "feedback.example.com"}, "PUBLIC_BASE_URL must be an absolute http or https URL"),
        ({"PUBLIC_BASE_URL": "ftp://example.com"}, "PUBLIC_BASE_URL must be an absolute http or https URL"),
        ({"PUBLIC_BASE_URL": "https://example.com/?a=b"}, "PUBLIC_BASE_URL must not contain a query"),
        ({"DISPLAY_TIMEZONE": "Mars/Olympus"}, "DISPLAY_TIMEZONE is not a known IANA time zone"),
        ({"DEFAULT_LANGUAGE": "fr"}, "DEFAULT_LANGUAGE:"),
        ({"LOG_LEVEL": "loud"}, "LOG_LEVEL:"),
        ({"APP_NAME": "   "}, "APP_NAME must not be empty"),
        ({"TRUSTED_PROXY_COUNT": "-1"}, "TRUSTED_PROXY_COUNT:"),
        ({"NOTIFICATION_INTERVAL_MINUTES": "0"}, "NOTIFICATION_INTERVAL_MINUTES:"),
        ({"SMTP_PORT": "70000"}, "SMTP_PORT:"),
        ({"SMTP_ENCRYPTION": "ssl"}, "SMTP_ENCRYPTION:"),
        ({"SMTP_HOST": "smtp.example.com"}, "SMTP_FROM is required when SMTP_HOST is set"),
        (
            {"SMTP_HOST": "smtp.example.com", "SMTP_FROM": "feedback@example.com", "SMTP_USERNAME": "user"},
            "SMTP_USERNAME and SMTP_PASSWORD must be set together",
        ),
        ({"SMTP_FROM": "not-an-address"}, "SMTP_FROM contains an invalid email address"),
        ({"NOTIFICATION_RECIPIENTS": "a@example.com, nope"}, "NOTIFICATION_RECIPIENTS contains an invalid email"),
        (
            {"NOTIFICATION_RECIPIENTS": "a@example.com", "SMTP_FROM": "f@example.com"},
            "SMTP_FROM, NOTIFICATION_RECIPIENTS only take effect with email, but SMTP_HOST is empty",
        ),
        ({"SMTP_USERNAME": "user", "SMTP_PASSWORD": "pw"}, "SMTP_USERNAME, SMTP_PASSWORD only take effect"),
        (
            {
                "SMTP_HOST": "smtp.example.com",
                "SMTP_FROM": "feedback@example.com",
                "SMTP_USERNAME": "user",
                "SMTP_PASSWORD": "pw",
                "SMTP_ENCRYPTION": "none",
            },
            "SMTP_ENCRYPTION=none would send SMTP_PASSWORD unencrypted",
        ),
        ({"PRIVACY_TEXT_FILE_EN": "/does/not/exist.txt"}, "privacy text file does not exist"),
    ],
)
def test_invalid_values_are_reported_clearly(
    monkeypatch: pytest.MonkeyPatch,
    variables: dict[str, str],
    expected: str,
) -> None:
    message: Final = _error_message(monkeypatch, **variables)
    assert message.startswith("Invalid configuration")
    assert expected in message


@pytest.mark.usefixtures("required")
def test_blank_values_use_the_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SMTP_ENCRYPTION", "DEFAULT_LANGUAGE", "LOG_LEVEL", "NOTIFICATION_INTERVAL_MINUTES", "APP_NAME"):
        monkeypatch.setenv(name, "")
    settings: Final = load_settings(env_file=None)
    assert settings.smtp_encryption == "starttls"
    assert settings.default_language == "en"
    assert settings.notification_interval_minutes == 120


def test_blank_required_setting_counts_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    message: Final = _error_message(monkeypatch, PUBLIC_BASE_URL="https://example.com", SESSION_SECRET="")
    assert "SESSION_SECRET: this required setting is missing" in message


@pytest.mark.usefixtures("required")
def test_email_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    privacy_file: Final = tmp_path / "privacy.txt"
    _ = privacy_file.write_text("We store little.", encoding="utf-8")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_ENCRYPTION", "TLS")
    monkeypatch.setenv("SMTP_USERNAME", "mailer")
    monkeypatch.setenv("SMTP_PASSWORD", "hunter2-password")
    monkeypatch.setenv("SMTP_FROM", "feedback@example.com")
    monkeypatch.setenv("NOTIFICATION_RECIPIENTS", " trainer@example.com,, office@example.org ")
    monkeypatch.setenv("PRIVACY_TEXT_FILE_DE", str(privacy_file))
    settings: Final = load_settings(env_file=None)
    assert settings.email_enabled
    assert settings.effective_smtp_port == 465
    assert settings.smtp_password is not None
    assert settings.smtp_password.get_secret_value() == "hunter2-password"
    assert "hunter2" not in repr(settings)
    assert settings.notification_recipients == ("trainer@example.com", "office@example.org")
    assert settings.privacy_text_file_de == privacy_file


@pytest.mark.usefixtures("required")
@pytest.mark.parametrize(("encryption", "port"), [("starttls", 587), ("none", 25)])
def test_default_smtp_ports(monkeypatch: pytest.MonkeyPatch, encryption: str, port: int) -> None:
    monkeypatch.setenv("SMTP_ENCRYPTION", encryption)
    assert load_settings(env_file=None).effective_smtp_port == port
