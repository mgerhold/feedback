"""Email notifications: fixed-window batching, delivery and retries, recovery, settings, and content."""

import asyncio
import threading
from collections.abc import Generator
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Final
from typing import Optional
from typing import final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.clock import Clock
from app.config import Settings
from app.config import is_valid_email_address
from app.context import AppContext
from app.context import app_context
from app.database import write_transaction
from app.errors import EmailDeliveryFailed
from app.errors import EmailNotConfigured
from app.errors import EventNotFound
from app.errors import InvalidNotificationSettings
from app.models import BatchStatus
from app.models import NotificationBatch
from app.models import TrainingEvent
from app.services import notifications
from app.services.authentication import create_admin
from app.services.notifications import ClaimedBatch
from app.services.notifications import NotificationOverrides
from app.services.notifications import claim_next_batch
from app.services.notifications import global_overrides
from app.services.notifications import lease_duration
from app.services.notifications import notification_defaults
from app.services.notifications import parse_notification_form
from app.services.notifications import parse_recipients
from app.services.notifications import process_notifications
from app.services.notifications import record_delivery
from app.services.notifications import record_failure
from app.services.notifications import retry_delay
from app.services.notifications import send_test_email
from app.services.notifications import update_event_notifications
from app.services.notifications import update_notification_settings
from app.services.submissions import CLIENT_SUBMISSION_ID_FIELD
from app.services.submissions import SubmissionResult
from app.services.submissions import parse_feedback_form
from app.services.submissions import submit_feedback
from tests.helpers import TEST_BASE_URL
from tests.helpers import ManualClock
from tests.helpers import csrf_token_in
from tests.helpers import log_in
from tests.helpers import make_settings
from tests.helpers import new_admin
from tests.submission_helpers import QUESTIONNAIRE
from tests.submission_helpers import REQUIRED_FIELDS
from tests.submission_helpers import published_event

_RECIPIENT = "trainer@example.com"
_DAY = datetime(2026, 3, 2, tzinfo=UTC)
_SECRET_COMMENT = "The trainer was SECRET-COMMENT-7731"


def _at(hour: int, minute: int = 0, second: int = 0) -> datetime:
    return _DAY.replace(hour=hour, minute=minute, second=second)


@final
class FakeSender:
    """Records messages instead of sending them; can fail a number of times or block until released."""

    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []
        self.attempted_ids: list[str] = []
        self.failures_left = 0
        self.block = False
        self.entered: Final = threading.Event()
        self.release: Final = threading.Event()
        self.sent: Final = threading.Event()

    def send(self, message: EmailMessage) -> None:
        self.entered.set()
        self.attempted_ids.append(str(message["Message-ID"]))
        if self.block:
            assert self.release.wait(10), "the test never released the sender"
        if self.failures_left:
            self.failures_left -= 1
            raise EmailDeliveryFailed("SMTPServerDisconnected")
        self.messages.append(message)
        self.sent.set()


def _email_settings(database_path: Path, **overrides: object) -> Settings:
    values: Final[dict[str, object]] = {
        "smtp_host": "smtp.example.com",
        "smtp_from": "feedback@example.com",
        "notification_recipients": (_RECIPIENT,),
        # The scheduler of a running test app only runs once at startup, unless a test asks for more.
        "notification_poll_seconds": 3600,
        **overrides,
    }
    return make_settings(database_path, **values)


@pytest.fixture
def settings(database_path: Path) -> Settings:
    return _email_settings(database_path)


@pytest.fixture
def sender() -> FakeSender:
    return FakeSender()


@pytest.fixture
def app(settings: Settings, clock: ManualClock, sender: FakeSender) -> Generator[FastAPI]:
    from app.main import create_app  # noqa: PLC0415 (after conftest has set the environment)

    application: Final = create_app(settings, clock, sender)
    yield application
    app_context(application).engine.dispose()


@pytest.fixture
def context(app: FastAPI) -> AppContext:
    return app_context(app)


@pytest.fixture
def event(session: Session, clock: ManualClock) -> TrainingEvent:
    return published_event(session, clock)


_client_ids = iter(range(10**6))


def _submit(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    event: TrainingEvent,
    at: Optional[datetime] = None,
    extra_fields: tuple[tuple[str, str], ...] = (),
) -> SubmissionResult:
    if at is not None:
        clock.set(at)
    client_id: Final = f"client-id-{next(_client_ids):08d}"
    form: Final = parse_feedback_form(
        QUESTIONNAIRE,
        [*REQUIRED_FIELDS, *extra_fields, (CLIENT_SUBMISSION_ID_FIELD, client_id)],
    )
    assert form.is_valid
    return submit_feedback(session, clock, event.id, client_id, form.answers, settings)


def _process(context: AppContext, at: Optional[datetime] = None) -> int:
    if at is not None:
        assert isinstance(context.clock, ManualClock)
        context.clock.set(at)
    return asyncio.run(process_notifications(context))


def _batches(session: Session) -> list[NotificationBatch]:
    session.rollback()
    return list(session.scalars(select(NotificationBatch).order_by(NotificationBatch.id)).all())


def _text_of(message: EmailMessage) -> str:
    body: Final = message.get_body(("plain",))
    assert isinstance(body, EmailMessage)
    return body.get_content()


def _html_of(message: EmailMessage) -> str:
    body: Final = message.get_body(("html",))
    assert isinstance(body, EmailMessage)
    return body.get_content()


# --- Batching ------------------------------------------------------------------------------------------------------


def test_the_example_from_the_specification_sends_one_email_at_the_deadline(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    for moment in (_at(14), _at(14, 15), _at(14, 30), _at(15, 15)):
        _ = _submit(session, clock, settings, event, moment)
    assert _process(context, _at(15, 59, 59)) == 0
    assert sender.messages == []
    assert _process(context, _at(16)) == 1
    assert len(sender.messages) == 1
    message: Final = sender.messages[0]
    assert "There are 4 new responses" in _text_of(message)
    assert message["Bcc"] == _RECIPIENT
    assert message["To"] == "feedback@example.com"
    assert message["From"] == "feedback@example.com"
    assert "Rust Embedded Linux" in message["Subject"]
    [batch] = _batches(session)
    assert batch.status == BatchStatus.DELIVERED
    assert batch.submission_count == 4
    assert batch.delivered_at == _at(16)
    assert _process(context, _at(18)) == 0


def test_later_submissions_do_not_postpone_the_deadline(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    event: TrainingEvent,
) -> None:
    for minutes in range(0, 120, 20):
        _ = _submit(session, clock, settings, event, _at(14) + timedelta(minutes=minutes))
    [batch] = _batches(session)
    assert batch.status == BatchStatus.OPEN
    assert batch.window_start == _at(14)
    assert batch.deadline == _at(16)
    assert batch.submission_count == 6


def test_submissions_after_the_cutoff_belong_to_the_next_batch(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    _ = _submit(session, clock, settings, event, _at(14))
    _ = _submit(session, clock, settings, event, _at(15, 59, 59))
    # At the deadline, before the scheduler has run.
    _ = _submit(session, clock, settings, event, _at(16))
    first, second = _batches(session)
    assert (first.status, first.submission_count) == (BatchStatus.QUEUED, 2)
    assert (second.status, second.submission_count, second.deadline) == (BatchStatus.OPEN, 1, _at(18))
    assert _process(context, _at(16, 0, 30)) == 1
    assert "There are 2 new responses" in _text_of(sender.messages[0])
    assert "Responses in total: 3" in _text_of(sender.messages[0])
    assert _process(context, _at(18)) == 1
    assert "There is 1 new response" in _text_of(sender.messages[1])


def test_a_new_window_starts_with_the_first_submission_after_a_delivery(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    event: TrainingEvent,
) -> None:
    _ = _submit(session, clock, settings, event, _at(9))
    assert _process(context, _at(11)) == 1
    _ = _submit(session, clock, settings, event, _at(15, 10))
    batch: Final = _batches(session)[-1]
    assert (batch.status, batch.window_start, batch.deadline) == (BatchStatus.OPEN, _at(15, 10), _at(17, 10))


# --- Delivery, retries, and recovery ------------------------------------------------------------------------------


def test_failed_deliveries_are_retried_with_backoff(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    sender.failures_left = 3
    _ = _submit(session, clock, settings, event, _at(14))
    assert _process(context, _at(16)) == 0
    [batch] = _batches(session)
    assert (batch.status, batch.attempts, batch.next_attempt_at) == (BatchStatus.QUEUED, 1, _at(16, 1))
    assert batch.last_error == "SMTPServerDisconnected"
    assert _process(context, _at(16, 0, 59)) == 0
    assert _batches(session)[0].attempts == 1
    assert _process(context, _at(16, 1)) == 0
    assert _batches(session)[0].next_attempt_at == _at(16, 6)
    assert _process(context, _at(16, 6)) == 0
    assert _batches(session)[0].next_attempt_at == _at(16, 21)
    assert _process(context, _at(16, 21)) == 1
    [delivered] = _batches(session)
    assert (delivered.status, delivered.attempts, delivered.last_error) == (BatchStatus.DELIVERED, 4, None)
    assert len(sender.messages) == 1


def test_the_retry_delay_is_capped() -> None:
    assert [retry_delay(attempt).total_seconds() / 60 for attempt in range(1, 8)] == [1, 5, 15, 60, 60, 60, 60]


def test_a_window_closing_during_an_outage_is_merged_into_the_waiting_batch(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    sender.failures_left = 5
    _ = _submit(session, clock, settings, event, _at(10))
    for moment in (_at(12), _at(12, 1), _at(12, 6), _at(12, 21)):
        assert _process(context, moment) == 0
    _ = _submit(session, clock, settings, event, _at(12, 30))
    _ = _submit(session, clock, settings, event, _at(12, 40))
    # The second window ends; it is merged into the waiting batch, whose next attempt fails again.
    assert _process(context, _at(14, 30)) == 0
    [waiting] = _batches(session)
    assert (waiting.status, waiting.submission_count, waiting.attempts) == (BatchStatus.QUEUED, 3, 5)
    assert _process(context, _at(15, 30)) == 1
    assert len(sender.messages) == 1
    assert "There are 3 new responses" in _text_of(sender.messages[0])
    assert [batch.status for batch in _batches(session)] == [BatchStatus.DELIVERED]
    # The merged content gets a new Message-ID, so that mail clients do not hide it as a duplicate.
    assert len(set(sender.attempted_ids)) == 2
    assert sender.attempted_ids[0] == sender.attempted_ids[3] != sender.attempted_ids[4] == sender.attempted_ids[5]


def test_a_merged_window_is_sent_at_its_deadline_when_smtp_recovers(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    sender.failures_left = 7
    _ = _submit(session, clock, settings, event, _at(10))
    for moment in (_at(12), _at(12, 1), _at(12, 6), _at(12, 21), _at(13, 21)):
        assert _process(context, moment) == 0
    _ = _submit(session, clock, settings, event, _at(13, 30))
    for moment in (_at(14, 21), _at(15, 21)):
        assert _process(context, moment) == 0
    # The waiting batch retries at 16:21; the merged window is still sent at its own deadline.
    assert _process(context, _at(15, 30)) == 1
    assert "There are 2 new responses" in _text_of(sender.messages[0])


def test_any_sender_error_leads_to_a_retry(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(message: EmailMessage) -> None:
        raise RuntimeError(message["To"])

    monkeypatch.setattr(sender, "send", broken)
    _ = _submit(session, clock, settings, event, _at(14))
    assert _process(context, _at(16)) == 0
    [batch] = _batches(session)
    assert (batch.status, batch.last_error) == (BatchStatus.QUEUED, "RuntimeError")


def test_pending_batches_survive_a_restart(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    app: FastAPI,
    event: TrainingEvent,
) -> None:
    from app.main import create_app  # noqa: PLC0415

    _ = _submit(session, clock, settings, event, _at(14))
    _ = _submit(session, clock, settings, event, _at(14, 10))
    session.close()
    app_context(app).engine.dispose()

    restarted_sender: Final = FakeSender()
    restarted: Final = create_app(settings, ManualClock(_at(16)), restarted_sender)
    try:
        assert _process(app_context(restarted)) == 1
    finally:
        app_context(restarted).engine.dispose()
    assert "There are 2 new responses" in _text_of(restarted_sender.messages[0])


def test_a_claim_of_a_stopped_application_is_retried_after_its_lease(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    _ = _submit(session, clock, settings, event, _at(14))
    clock.set(_at(16))
    claimed: Final = claim_next_batch(session, settings, clock)  # The application stops before sending.
    assert claimed is not None
    assert _batches(session)[0].status == BatchStatus.SENDING
    assert _process(context, _at(16) + lease_duration(settings) - timedelta(seconds=1)) == 0
    assert _process(context, _at(16) + lease_duration(settings)) == 1
    [batch] = _batches(session)
    assert (batch.status, batch.attempts) == (BatchStatus.DELIVERED, 2)
    assert len(sender.messages) == 1
    # A late failure report of the first claim changes nothing.
    record_failure(session, clock, claimed, "late")
    assert _batches(session)[0].status == BatchStatus.DELIVERED


def test_a_submission_during_delivery_goes_into_the_next_batch_and_no_transaction_is_open(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    _ = _submit(session, clock, settings, event, _at(14))
    _ = _submit(session, clock, settings, event, _at(15))
    clock.set(_at(16))
    sender.block = True
    delivered: list[int] = []
    worker: Final = threading.Thread(target=lambda: delivered.append(asyncio.run(process_notifications(context))))
    worker.start()
    try:
        assert sender.entered.wait(10)
        # While the sender is blocked, a write transaction succeeds at once: no lock is held.
        with context.session_factory() as own_session:
            result = _submit(own_session, clock, settings, event, _at(16, 0, 5))
        assert not result.already_accepted
    finally:
        sender.release.set()
        worker.join(10)
    assert delivered == [1]
    first, second = _batches(session)
    assert (first.status, first.submission_count) == (BatchStatus.DELIVERED, 2)
    assert (second.status, second.submission_count, second.deadline) == (BatchStatus.OPEN, 1, _at(18, 0, 5))
    sender.block = False
    assert _process(context, _at(18, 0, 5)) == 1
    assert "There is 1 new response" in _text_of(sender.messages[1])
    assert "Responses in total: 3" in _text_of(sender.messages[1])


# --- Settings ------------------------------------------------------------------------------------------------------


def test_without_smtp_nothing_is_recorded_and_no_scheduler_runs(
    database_path: Path,
    clock: ManualClock,
) -> None:
    from app.main import create_app  # noqa: PLC0415

    plain_settings: Final = make_settings(database_path)
    plain_app: Final = create_app(plain_settings, clock, FakeSender())
    try:
        with TestClient(plain_app):
            assert not plain_app.state.notification_scheduler.running
        with app_context(plain_app).session_factory() as own_session:
            own_event = published_event(own_session, clock)
            _ = _submit(own_session, clock, plain_settings, own_event, _at(14))
            assert _batches(own_session) == []
    finally:
        app_context(plain_app).engine.dispose()


def test_submissions_without_settings_are_not_batched(
    session: Session,
    clock: ManualClock,
    event: TrainingEvent,
) -> None:
    client_id: Final = "client-id-without-settings"
    answers: Final = parse_feedback_form(QUESTIONNAIRE, [*REQUIRED_FIELDS, (CLIENT_SUBMISSION_ID_FIELD, client_id)])
    _ = submit_feedback(session, clock, event.id, client_id, answers.answers)
    assert _batches(session) == []


def test_without_recipients_nothing_is_recorded(
    database_path: Path,
    session: Session,
    clock: ManualClock,
    event: TrainingEvent,
) -> None:
    no_recipients: Final = _email_settings(database_path, notification_recipients=())
    _ = _submit(session, clock, no_recipients, event, _at(14))
    assert _batches(session) == []


def test_an_event_can_switch_notifications_off(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    event: TrainingEvent,
) -> None:
    update_event_notifications(session, clock, event.id, NotificationOverrides(enabled=False))
    _ = _submit(session, clock, settings, event, _at(14))
    assert _batches(session) == []


def test_notifications_can_be_switched_off_globally_and_on_per_event(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    event: TrainingEvent,
) -> None:
    update_notification_settings(session, clock, NotificationOverrides(enabled=False))
    _ = _submit(session, clock, settings, event, _at(14))
    assert _batches(session) == []
    update_event_notifications(session, clock, event.id, NotificationOverrides(enabled=True))
    _ = _submit(session, clock, settings, event, _at(14, 5))
    assert len(_batches(session)) == 1


def test_a_batch_is_skipped_when_notifications_are_switched_off_before_its_deadline(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    _ = _submit(session, clock, settings, event, _at(14))
    update_event_notifications(session, clock, event.id, NotificationOverrides(enabled=False))
    assert _process(context, _at(16)) == 0
    assert sender.messages == []
    assert [batch.status for batch in _batches(session)] == [BatchStatus.SKIPPED]


def test_event_overrides_for_interval_and_recipients(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    update_event_notifications(
        session,
        clock,
        event.id,
        NotificationOverrides(interval_minutes=30, recipients=("a@example.com", "b@example.com")),
    )
    _ = _submit(session, clock, settings, event, _at(14))
    assert _batches(session)[0].deadline == _at(14, 30)
    assert _process(context, _at(14, 30)) == 1
    assert sender.messages[0]["Bcc"] == "a@example.com, b@example.com"


def test_global_settings_override_the_environment(session: Session, clock: ManualClock, settings: Settings) -> None:
    assert global_overrides(session) == NotificationOverrides()
    defaults = notification_defaults(session, settings)
    assert (defaults.enabled, defaults.interval_minutes, defaults.recipients) == (True, 120, (_RECIPIENT,))
    overrides: Final = NotificationOverrides(enabled=False, interval_minutes=45, recipients=("x@example.com",))
    update_notification_settings(session, clock, overrides)
    update_notification_settings(session, clock, overrides)
    assert global_overrides(session) == overrides
    defaults = notification_defaults(session, settings)
    assert (defaults.enabled, defaults.interval_minutes, defaults.recipients) == (False, 45, ("x@example.com",))


def test_updating_a_missing_event_fails(session: Session, clock: ManualClock) -> None:
    with pytest.raises(EventNotFound):
        update_event_notifications(session, clock, 9999, NotificationOverrides())


def test_the_notification_form_is_validated() -> None:
    assert parse_notification_form({}) == NotificationOverrides()
    assert parse_notification_form({
        "enabled": "off",
        "interval_minutes": " 90 ",
        "recipients": "a@example.com, b@example.com\na@example.com",
    }) == NotificationOverrides(enabled=False, interval_minutes=90, recipients=("a@example.com", "b@example.com"))
    with pytest.raises(InvalidNotificationSettings) as caught:
        _ = parse_notification_form({"enabled": "maybe", "interval_minutes": "0", "recipients": "not-an-address"})
    assert set(caught.value.errors) == {"enabled", "interval_minutes", "recipients"}
    with pytest.raises(InvalidNotificationSettings):
        _ = parse_recipients(" ".join(f"user{number}@example.com" for number in range(21)))


@pytest.mark.parametrize(
    "address",
    [
        "a(comment)@example.com",
        '"quoted"@example.com',
        "a:b@example.com",
        "jürgen@example.com",
        "a@exämple.com",
        "a@localhost",
        "a..b@example.com",
        "a@-example.com",
        "a@[127.0.0.1]",
        f"{'a' * 250}@example.com",
    ],
)
def test_addresses_that_would_break_the_header_are_refused(database_path: Path, address: str) -> None:
    assert not is_valid_email_address(address)
    with pytest.raises(InvalidNotificationSettings):
        _ = parse_recipients(f"ok@example.com {address}")
    with pytest.raises(ValidationError, match="NOTIFICATION_RECIPIENTS contains an invalid email address"):
        _ = _email_settings(database_path, notification_recipients=f"ok@example.com,{address}")


def test_plain_addresses_are_accepted() -> None:
    addresses: Final = ("first.last+tag@mail.example.com", "o'neil@example.co.uk", "x_y-z@a-b.example")
    assert parse_recipients(" ".join(addresses)) == addresses


def test_the_overrides_round_trip_through_the_form_fields() -> None:
    overrides: Final = NotificationOverrides(enabled=True, interval_minutes=15, recipients=("a@example.com",))
    assert parse_notification_form(overrides.form_fields()) == overrides
    assert NotificationOverrides().form_fields() == {"enabled": "default", "interval_minutes": "", "recipients": ""}


# --- Content and language ------------------------------------------------------------------------------------------


def test_the_email_reports_counts_and_a_link_but_no_answers(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    with write_transaction(session):
        stored = session.get(TrainingEvent, event.id)
        assert stored is not None
        stored.expected_participants = 4
    _ = _submit(session, clock, settings, event, _at(14), (("answer.long", _SECRET_COMMENT),))
    _ = _submit(session, clock, settings, event, _at(14, 1), (("comment.rating", _SECRET_COMMENT),))
    assert _process(context, _at(16)) == 1
    message: Final = sender.messages[0]
    text: Final = _text_of(message)
    html: Final = _html_of(message)
    for body in (text, html):
        assert "SECRET-COMMENT" not in body
        assert f"{TEST_BASE_URL}/admin/events/{event.id}/analytics" in body
        assert "Expected participants: 4" in body
        assert "Response rate: 50%" in body
    assert "SECRET-COMMENT" not in message.as_string()
    [batch] = _batches(session)
    assert message["Message-ID"] == f"<notification-batch-{batch.id}-{batch.last_submission_id}@feedback.example.com>"
    assert message["Auto-Submitted"] == "auto-generated"


def test_html_in_the_title_is_escaped(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    with write_transaction(session):
        stored = session.get(TrainingEvent, event.id)
        assert stored is not None
        stored.title = "<b>Rust</b>\nNext line"
    _ = _submit(session, clock, settings, event, _at(14))
    assert _process(context, _at(16)) == 1
    message: Final = sender.messages[0]
    assert "<b>Rust</b>" not in _html_of(message)
    assert "&lt;b&gt;Rust&lt;/b&gt;" in _html_of(message)
    assert "\n" not in message["Subject"]


def test_the_email_uses_the_language_of_the_first_administrator(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    _ = create_admin(session, clock, "erste", "correct horse battery staple", "de")
    _ = new_admin(session, clock)
    with write_transaction(session):
        stored = session.get(TrainingEvent, event.id)
        assert stored is not None
        stored.expected_participants = 2
    _ = _submit(session, clock, settings, event, _at(14))
    assert _process(context, _at(16)) == 1
    html: Final = _html_of(sender.messages[0])
    assert '<html lang="de">' in html
    assert "50\xa0%" in html  # German percent format


def test_without_administrators_the_default_language_is_used(
    session: Session,
    clock: ManualClock,
    database_path: Path,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    from app.main import create_app  # noqa: PLC0415

    german_settings: Final = _email_settings(database_path, default_language="de")
    german_app: Final = create_app(german_settings, clock, sender)
    try:
        _ = _submit(session, clock, german_settings, event, _at(14))
        assert _process(app_context(german_app), _at(16)) == 1
    finally:
        app_context(german_app).engine.dispose()
    assert '<html lang="de">' in _html_of(sender.messages[0])


# --- Test email ----------------------------------------------------------------------------------------------------


def test_send_test_email(context: AppContext, sender: FakeSender) -> None:
    asyncio.run(send_test_email(context, ["admin@example.com"]))
    [message] = sender.messages
    assert message["Bcc"] == "admin@example.com"
    assert "test email" in _text_of(message)


def test_send_test_email_needs_configuration_and_recipients(
    database_path: Path,
    clock: ManualClock,
    context: AppContext,
) -> None:
    from app.main import create_app  # noqa: PLC0415

    with pytest.raises(EmailNotConfigured):
        asyncio.run(send_test_email(context, []))
    plain_app: Final = create_app(make_settings(database_path), clock, FakeSender())
    try:
        with pytest.raises(EmailNotConfigured):
            asyncio.run(send_test_email(app_context(plain_app), ["admin@example.com"]))
    finally:
        app_context(plain_app).engine.dispose()


def test_send_test_email_reports_delivery_failures(context: AppContext, sender: FakeSender) -> None:
    sender.failures_left = 1
    with pytest.raises(EmailDeliveryFailed):
        asyncio.run(send_test_email(context, ["admin@example.com"]))


# --- Scheduler -----------------------------------------------------------------------------------------------------


def test_the_scheduler_runs_in_the_lifespan_and_stops_cleanly(
    database_path: Path,
    clock: ManualClock,
    sender: FakeSender,
) -> None:
    from app.main import create_app  # noqa: PLC0415

    scheduled_settings: Final = _email_settings(database_path, notification_poll_seconds=1)
    scheduled_app: Final = create_app(scheduled_settings, clock, sender)
    try:
        with app_context(scheduled_app).session_factory() as own_session:
            own_event = published_event(own_session, clock)
            _ = _submit(own_session, clock, scheduled_settings, own_event, _at(14))
        clock.set(_at(16))
        with TestClient(scheduled_app):
            scheduler = scheduled_app.state.notification_scheduler
            assert scheduler.running
            assert sender.sent.wait(10)
        assert not scheduler.running
        with app_context(scheduled_app).session_factory() as own_session:
            assert [batch.status for batch in _batches(own_session)] == [BatchStatus.DELIVERED]
    finally:
        app_context(scheduled_app).engine.dispose()


def test_stopping_cancels_a_delivery_that_does_not_finish(
    database_path: Path,
    clock: ManualClock,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.main import create_app  # noqa: PLC0415
    from app.services import notifications  # noqa: PLC0415

    monkeypatch.setattr(notifications, "_STOP_TIMEOUT_SECONDS", 0.1)
    scheduled_settings: Final = _email_settings(database_path, notification_poll_seconds=1)
    scheduled_app: Final = create_app(scheduled_settings, clock, sender)
    sender.block = True
    try:
        with app_context(scheduled_app).session_factory() as own_session:
            own_event = published_event(own_session, clock)
            _ = _submit(own_session, clock, scheduled_settings, own_event, _at(14))
        clock.set(_at(16))
        with TestClient(scheduled_app):
            assert sender.entered.wait(10)
            # Shutdown waits for the worker thread, which is still blocked in the SMTP call.
            threading.Timer(0.5, sender.release.set).start()
        assert not scheduled_app.state.notification_scheduler.running
        with app_context(scheduled_app).session_factory() as own_session:
            # The claim stays until its lease runs out; then the batch is sent again.
            assert [batch.status for batch in _batches(own_session)] == [BatchStatus.SENDING]
    finally:
        sender.release.set()
        app_context(scheduled_app).engine.dispose()


def test_a_failing_run_does_not_stop_the_scheduler(
    database_path: Path,
    clock: ManualClock,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.main import create_app  # noqa: PLC0415
    from app.services import notifications  # noqa: PLC0415

    calls: list[int] = []
    second_call: Final = threading.Event()

    async def failing(context: AppContext, stopping: Optional[asyncio.Event] = None) -> int:
        del context, stopping
        calls.append(1)
        if len(calls) > 1:
            second_call.set()
        raise RuntimeError("broken")

    monkeypatch.setattr(notifications, "process_notifications", failing)
    scheduled_app: Final = create_app(_email_settings(database_path, notification_poll_seconds=1), clock, sender)
    try:
        with TestClient(scheduled_app):
            assert second_call.wait(10)
            assert scheduled_app.state.notification_scheduler.running
    finally:
        app_context(scheduled_app).engine.dispose()


# --- Event page ----------------------------------------------------------------------------------------------------


@pytest.fixture
def signed_in(client: TestClient, session: Session, clock: ManualClock) -> TestClient:
    _ = new_admin(session, clock)
    assert log_in(client).status_code == 303
    return client


def test_the_event_page_shows_the_notification_settings(
    signed_in: TestClient,
    session: Session,
    clock: ManualClock,
    settings: Settings,
    event: TrainingEvent,
) -> None:
    page: Final = signed_in.get(f"/admin/events/{event.id}")
    assert "Email notifications" in page.text
    assert "at most every 120 minutes, to trainer@example.com" in page.text
    _ = _submit(session, clock, settings, event, _at(14))
    assert "1 new response will be reported" in signed_in.get(f"/admin/events/{event.id}").text


def test_the_event_page_shows_a_failed_delivery(
    signed_in: TestClient,
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    sender.failures_left = 1
    _ = _submit(session, clock, settings, event, _at(14))
    assert _process(context, _at(16)) == 0
    assert "Sending the notification failed (SMTPServerDisconnected)" in signed_in.get(f"/admin/events/{event.id}").text
    assert _process(context, _at(16, 1)) == 1
    assert "Last notification sent" in signed_in.get(f"/admin/events/{event.id}").text


def test_the_event_form_saves_overrides(
    signed_in: TestClient,
    session: Session,
    event: TrainingEvent,
) -> None:
    path: Final = f"/admin/events/{event.id}"
    token: Final = csrf_token_in(signed_in.get(path).text)
    response: Final = signed_in.post(
        f"{path}/notifications",
        data={"csrf_token": token, "enabled": "off", "interval_minutes": "30", "recipients": "x@example.com"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    session.rollback()
    stored: Final = session.get(TrainingEvent, event.id, populate_existing=True)
    assert stored is not None
    assert (stored.notifications_enabled, stored.notification_interval_minutes) == (False, 30)
    assert stored.notification_recipients == ["x@example.com"]
    page: Final = signed_in.get(path).text
    assert "The notification settings were saved." in page
    assert "Notifications are switched off for this event." in page


def test_the_event_form_shows_errors(signed_in: TestClient, event: TrainingEvent) -> None:
    path: Final = f"/admin/events/{event.id}"
    token: Final = csrf_token_in(signed_in.get(path).text)
    response: Final = signed_in.post(
        f"{path}/notifications",
        data={"csrf_token": token, "enabled": "on", "interval_minutes": "soon", "recipients": ""},
    )
    assert response.status_code == 422
    assert "Enter a whole number of minutes" in response.text
    assert 'value="soon"' in response.text


def test_the_event_form_needs_a_csrf_token(signed_in: TestClient, event: TrainingEvent) -> None:
    response: Final = signed_in.post(f"/admin/events/{event.id}/notifications", data={"enabled": "off"})
    assert response.status_code == 403


def test_the_event_form_of_a_missing_event_is_not_found(signed_in: TestClient) -> None:
    token: Final = csrf_token_in(signed_in.get("/admin/events").text)
    response: Final = signed_in.post("/admin/events/9999/notifications", data={"csrf_token": token})
    assert response.status_code == 404


def test_a_failed_batch_takes_over_a_batch_that_was_closed_while_it_was_sent(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    event: TrainingEvent,
) -> None:
    _ = _submit(session, clock, settings, event, _at(14))
    clock.set(_at(16))
    claimed: Final = claim_next_batch(session, settings, clock)
    assert claimed is not None
    _ = _submit(session, clock, settings, event, _at(16, 1))
    _ = _submit(session, clock, settings, event, _at(18, 1))  # Closes the second window while the first is sent.
    assert [batch.status for batch in _batches(session)] == [BatchStatus.SENDING, BatchStatus.QUEUED, BatchStatus.OPEN]
    record_failure(session, clock, claimed, "SMTPServerDisconnected")
    failed, still_open = _batches(session)
    assert (failed.status, failed.submission_count, failed.next_attempt_at) == (BatchStatus.QUEUED, 2, _at(18, 2))
    assert still_open.status == BatchStatus.OPEN
    record_delivery(session, clock, claimed)
    record_delivery(session, clock, claimed)
    assert _batches(session)[0].status == BatchStatus.DELIVERED


def test_processing_stops_when_asked(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    _ = _submit(session, clock, settings, event, _at(14))
    clock.set(_at(16))
    stopping: Final = asyncio.Event()
    stopping.set()
    assert asyncio.run(process_notifications(context, stopping)) == 0
    assert sender.messages == []


# --- Robustness ----------------------------------------------------------------------------------------------------


def test_only_the_first_unexpected_failure_is_logged_with_a_traceback(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(message: EmailMessage) -> None:
        del message
        raise RuntimeError

    monkeypatch.setattr(sender, "send", broken)
    _ = _submit(session, clock, settings, event, _at(14))
    assert _process(context, _at(16)) == 0
    assert [record.exc_info is not None for record in caplog.records] == [True]
    caplog.clear()
    assert _process(context, _at(16, 1)) == 0
    assert [(record.exc_info, record.levelname) for record in caplog.records] == [(None, "WARNING")]
    assert "failed again: RuntimeError" in caplog.text


def test_marking_a_batch_delivered_is_retried(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: Final[list[int]] = []

    def busy_once(session: Session, clock: Clock, claimed: ClaimedBatch) -> None:
        calls.append(claimed.batch_id)
        if len(calls) == 1:
            raise OperationalError("UPDATE", {}, Exception("database is locked"))
        record_delivery(session, clock, claimed)

    monkeypatch.setattr(notifications, "record_delivery", busy_once)
    monkeypatch.setattr(notifications, "_RECORD_DELIVERY_PAUSE_SECONDS", 0.0)
    _ = _submit(session, clock, settings, event, _at(14))
    assert _process(context, _at(16)) == 1
    assert len(calls) == 2
    assert [batch.status for batch in _batches(session)] == [BatchStatus.DELIVERED]


def test_a_batch_that_cannot_be_marked_delivered_is_logged_once(
    session: Session,
    clock: ManualClock,
    settings: Settings,
    context: AppContext,
    sender: FakeSender,
    event: TrainingEvent,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def always_busy(session: Session, clock: Clock, claimed: ClaimedBatch) -> None:
        del session, clock, claimed
        raise OperationalError("UPDATE", {}, Exception("database is locked"))

    monkeypatch.setattr(notifications, "record_delivery", always_busy)
    monkeypatch.setattr(notifications, "_RECORD_DELIVERY_PAUSE_SECONDS", 0.0)
    _ = _submit(session, clock, settings, event, _at(14))
    _ = _process(context, _at(16))
    assert len(sender.messages) == 1
    [record] = [record for record in caplog.records if "marking" in record.getMessage()]
    assert record.exc_info is None
    assert [batch.status for batch in _batches(session)] == [BatchStatus.SENDING]


def test_without_email_the_event_page_does_not_promise_a_report(
    session: Session,
    clock: ManualClock,
    database_path: Path,
    sender: FakeSender,
    event: TrainingEvent,
) -> None:
    from app.main import create_app  # noqa: PLC0415

    with write_transaction(session):
        session.add(
            NotificationBatch(
                event_id=event.id,
                status=BatchStatus.OPEN,
                window_start=_at(14),
                deadline=_at(16),
                first_submission_id=1,
                last_submission_id=1,
                submission_count=1,
                created_at=_at(14),
            ),
        )
    plain_app: Final = create_app(make_settings(database_path), clock, sender)
    try:
        with TestClient(plain_app, base_url=TEST_BASE_URL) as client:
            _ = new_admin(session, clock)
            assert log_in(client).status_code == 303
            page: Final = client.get(f"/admin/events/{event.id}")
            assert "Email is not configured" in page.text
            assert "will be reported" not in page.text
    finally:
        app_context(plain_app).engine.dispose()
