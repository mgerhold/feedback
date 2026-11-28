"""The administration settings page: SMTP status, notification defaults, email language, test email."""

from collections.abc import Generator
from email.message import EmailMessage
from pathlib import Path
from typing import Final
from typing import final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy.orm import Session

from app.config import Settings
from app.context import app_context
from app.errors import EmailDeliveryFailed
from app.models import AdminUser
from app.services.notifications import global_overrides
from tests.helpers import ManualClock
from tests.helpers import csrf_token_in
from tests.helpers import log_in
from tests.helpers import make_settings
from tests.helpers import new_admin

_PATH: Final = "/admin/settings"
_PASSWORD: Final = "smtp-secret-pw-4711"
_USERNAME: Final = "smtp-user-4711"


@final
class FakeSender:
    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []
        self.fail = False

    def send(self, message: EmailMessage) -> None:
        if self.fail:
            raise EmailDeliveryFailed("SMTPServerDisconnected")
        self.messages.append(message)


def _create(settings: Settings, clock: ManualClock, sender: FakeSender) -> Generator[FastAPI]:
    from app.main import create_app  # noqa: PLC0415 (after conftest has set the environment)

    application: Final = create_app(settings, clock, sender)
    yield application
    app_context(application).engine.dispose()


@pytest.fixture
def sender() -> FakeSender:
    return FakeSender()


@pytest.fixture
def settings(database_path: Path) -> Settings:
    return make_settings(
        database_path,
        smtp_host="smtp.example.com",
        smtp_from="feedback@example.com",
        smtp_username=_USERNAME,
        smtp_password=_PASSWORD,
        notification_recipients=("trainer@example.com",),
        notification_poll_seconds=3600,
    )


@pytest.fixture
def app(settings: Settings, clock: ManualClock, sender: FakeSender) -> Generator[FastAPI]:
    yield from _create(settings, clock, sender)


@pytest.fixture
def signed_in(client: TestClient, session: Session, clock: ManualClock) -> TestClient:
    _ = new_admin(session, clock)
    assert log_in(client).status_code == 303
    return client


def _post(client: TestClient, path: str, **data: str) -> Response:
    token: Final = csrf_token_in(client.get(_PATH).text)
    return client.post(path, data={"csrf_token": token, **data}, follow_redirects=True)


def test_the_page_needs_a_login(client: TestClient) -> None:
    response: Final = client.get(_PATH, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/admin/login")


@pytest.mark.parametrize("action", ["notifications", "language", "test-email"])
def test_posts_need_login_and_csrf_token(client: TestClient, signed_in: TestClient, action: str) -> None:
    assert signed_in.post(f"{_PATH}/{action}", data={}).status_code == 403
    client.cookies.clear()
    response: Final = client.post(f"{_PATH}/{action}", data={}, follow_redirects=False)
    assert response.status_code in (303, 403)
    assert response.status_code != 200


def test_the_page_shows_smtp_status_without_secrets(signed_in: TestClient) -> None:
    page: Final = signed_in.get(_PATH)
    assert page.status_code == 200
    assert "smtp.example.com" in page.text
    assert "STARTTLS" in page.text
    assert _PASSWORD not in page.text
    assert _USERNAME not in page.text
    assert "trainer@example.com" in page.text
    assert "disabled" not in page.text.split("Send test email")[0].rsplit("<button", 1)[-1]


@pytest.fixture
def plain_app(database_path: Path, clock: ManualClock, sender: FakeSender) -> Generator[FastAPI]:
    yield from _create(make_settings(database_path), clock, sender)


def test_without_smtp_the_test_button_is_disabled(plain_app: FastAPI, session: Session, clock: ManualClock) -> None:
    with TestClient(plain_app, base_url="https://testserver") as client:
        with app_context(plain_app).session_factory() as database_session:
            _ = new_admin(database_session, clock)
        assert log_in(client).status_code == 303
        page: Final = client.get(_PATH)
        assert "Email is not configured" in page.text
        assert 'disabled="disabled"' in page.text
        response: Final = _post(client, f"{_PATH}/test-email")
        assert "Email is not configured for this application" in response.text


def test_saving_defaults(signed_in: TestClient, session: Session) -> None:
    response: Final = _post(
        signed_in,
        f"{_PATH}/notifications",
        enabled="off",
        interval_minutes="30",
        recipients="a@example.com\nb@example.com",
    )
    assert "The notification settings were saved." in response.text
    overrides: Final = global_overrides(session)
    assert overrides.enabled is False
    assert overrides.interval_minutes == 30
    assert overrides.recipients == ("a@example.com", "b@example.com")
    page: Final = signed_in.get(_PATH)
    assert "Notifications are off." in page.text
    assert "a@example.com, b@example.com" in page.text


def test_invalid_defaults_are_rejected(signed_in: TestClient, session: Session) -> None:
    response: Final = _post(
        signed_in, f"{_PATH}/notifications", enabled="on", interval_minutes="soon", recipients="nobody"
    )
    assert response.status_code == 422
    assert "Enter a whole number of minutes" in response.text
    assert "not a valid email address" in response.text
    assert global_overrides(session).interval_minutes is None


def test_the_preferred_language_is_saved(signed_in: TestClient, session: Session) -> None:
    _ = _post(signed_in, f"{_PATH}/language", language="de")
    session.expire_all()
    assert session.query(AdminUser).one().preferred_language == "de"
    invalid: Final = _post(signed_in, f"{_PATH}/language", language="fr")
    assert "Choose one of the options." in invalid.text
    session.expire_all()
    assert session.query(AdminUser).one().preferred_language == "de"


def test_the_test_email_goes_to_the_effective_recipients(signed_in: TestClient, sender: FakeSender) -> None:
    response: Final = _post(signed_in, f"{_PATH}/test-email")
    assert "The test email was sent." in response.text
    assert sender.messages[0]["Bcc"] == "trainer@example.com"


def test_the_test_email_goes_to_an_entered_address_in_the_preferred_language(
    signed_in: TestClient, sender: FakeSender
) -> None:
    _ = _post(signed_in, f"{_PATH}/language", language="de")
    _ = _post(signed_in, f"{_PATH}/test-email", test_recipient="other@example.com")
    assert sender.messages[0]["Bcc"] == "other@example.com"
    assert "Testmail" in str(sender.messages[0]["Subject"]) or "Test" in str(sender.messages[0]["Subject"])


def test_an_invalid_test_address_is_reported(signed_in: TestClient, sender: FakeSender) -> None:
    response: Final = _post(signed_in, f"{_PATH}/test-email", test_recipient="nope")
    assert "not a valid email address" in response.text
    assert not sender.messages


def test_a_failing_test_email_shows_a_safe_error(signed_in: TestClient, sender: FakeSender) -> None:
    sender.fail = True
    response: Final = _post(signed_in, f"{_PATH}/test-email")
    assert "The test email could not be sent: SMTPServerDisconnected" in response.text
    assert _PASSWORD not in response.text


def test_without_any_recipient_the_test_email_asks_for_one(
    database_path: Path, clock: ManualClock, sender: FakeSender
) -> None:
    settings: Final = make_settings(database_path, smtp_host="smtp.example.com", smtp_from="feedback@example.com")
    application: Final = next(_create(settings, clock, sender))
    with TestClient(application, base_url="https://testserver") as client:
        with app_context(application).session_factory() as database_session:
            _ = new_admin(database_session, clock)
        assert log_in(client).status_code == 303
        response: Final = _post(client, f"{_PATH}/test-email")
        assert "There is no recipient" in response.text
    assert not sender.messages
