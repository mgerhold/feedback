"""Email notifications about new feedback: settings, fixed-window batches per event, and their delivery.

Batching. The first new submission of an event opens a batch (window) with
`deadline` = its submission time + the notification interval. Later
submissions join the open batch without moving the deadline. A submission at
or after the deadline closes the batch and opens the next one, and so does
the scheduler once the deadline has passed. The interval in effect when a
window opens fixes its deadline. A submission joins a batch in its own write
transaction, so each submission is counted in exactly one batch.

Delivery. The scheduler claims a due batch in a short write transaction
(status `sending`, with a lease), renders the message outside of any
transaction, sends it in a worker thread, and marks the batch delivered in
another short write transaction only after the SMTP server accepted it. A
failed attempt is retried after 1, 5, 15, and then every 60 minutes, without
end; the batch keeps its last (address-free) error. A claim whose lease ran
out, because the application stopped during delivery, is taken up again.
Submissions that arrive meanwhile open a new batch.

SMTP gives no exactly-once guarantee: when the application stops after the
server accepted a message but before the batch was marked delivered, the
message is sent again. Every attempt for a batch with the same content uses
the same `Message-ID`, so mail clients can recognise the duplicate; when
later windows were merged into a batch, its `Message-ID` changes with its
last submission. A failure to mark a batch delivered is retried a few times
for the same reason.
"""

import asyncio
import logging
import re
import time
from collections.abc import Mapping
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from email.message import EmailMessage
from typing import Final
from typing import Literal
from typing import Optional
from typing import final
from urllib.parse import urlsplit

from sqlalchemy import and_
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.clock import Clock
from app.config import Language
from app.config import Settings
from app.config import is_valid_email_address
from app.context import AppContext
from app.database import write_transaction
from app.errors import EmailDeliveryFailed
from app.errors import EmailNotConfigured
from app.errors import EventNotFound
from app.errors import InvalidNotificationSettings
from app.models import AdminUser
from app.models import BatchStatus
from app.models import FeedbackSubmission
from app.models import NotificationBatch
from app.models import NotificationSettings
from app.models import TrainingEvent
from app.services.email import build_message
from app.services.email import describe_smtp_error
from app.services.events import response_count
from app.services.events import response_rate
from app.services.localization import as_language
from app.services.localization import gettext as _
from app.services.localization import use_language

type EnabledChoice = Literal["default", "on", "off"]

RETRY_DELAYS: tuple[timedelta, ...] = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(minutes=60),
)
MAX_INTERVAL_MINUTES = 7 * 24 * 60
MAX_RECIPIENTS = 20
ENABLED_CHOICES: tuple[EnabledChoice, ...] = ("default", "on", "off")

_SETTINGS_ROW_ID = 1
_MIN_LEASE = timedelta(minutes=10)
# Each run handles at most this many batches; the next run continues.
_MAX_BATCHES_PER_RUN = 20
# How long shutdown waits for a delivery in progress before it cancels it.
_STOP_TIMEOUT_SECONDS = 5.0
_MAX_ERROR_LENGTH = 300
_RECIPIENT_SEPARATORS = re.compile(r"[\s,;]+")
_RECORD_DELIVERY_ATTEMPTS = 3
_RECORD_DELIVERY_PAUSE_SECONDS = 1.0

_LOGGER = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@final
@dataclass(frozen=True)
class NotificationDefaults:
    """The global settings in effect: the `notification_settings` row over the environment."""

    email_configured: bool
    enabled: bool
    interval_minutes: int
    recipients: tuple[str, ...]


@final
@dataclass(frozen=True)
class NotificationPolicy:
    """The settings in effect for one event: its overrides over the global defaults."""

    email_configured: bool
    enabled: bool
    interval_minutes: int
    recipients: tuple[str, ...]

    @property
    def active(self) -> bool:
        """Whether emails are sent: email is configured, notifications are on, and someone receives them."""
        return self.email_configured and self.enabled and bool(self.recipients)


@final
@dataclass(frozen=True)
class NotificationOverrides:
    """Values that override the next level of defaults; `None` means “use the default”."""

    enabled: Optional[bool] = None
    interval_minutes: Optional[int] = None
    recipients: Optional[tuple[str, ...]] = None

    def form_fields(self) -> dict[str, str]:
        """The values as the fields of the notification form."""
        return {
            "enabled": "default" if self.enabled is None else ("on" if self.enabled else "off"),
            "interval_minutes": "" if self.interval_minutes is None else str(self.interval_minutes),
            "recipients": "" if self.recipients is None else "\n".join(self.recipients),
        }


def get_notification_settings(session: Session) -> Optional[NotificationSettings]:
    """Return the row of global settings made in the application, or `None` if nothing was saved yet."""
    return session.get(NotificationSettings, _SETTINGS_ROW_ID)


def global_overrides(session: Session) -> NotificationOverrides:
    """Return the global settings made in the application, for a settings form."""
    row: Final = get_notification_settings(session)
    if row is None:
        return NotificationOverrides()
    return NotificationOverrides(
        enabled=row.enabled,
        interval_minutes=row.interval_minutes,
        recipients=None if row.recipients is None else tuple(row.recipients),
    )


def event_overrides(event: TrainingEvent) -> NotificationOverrides:
    return NotificationOverrides(
        enabled=event.notifications_enabled,
        interval_minutes=event.notification_interval_minutes,
        recipients=tuple(event.notification_recipients) if event.notification_recipients else None,
    )


def notification_defaults(session: Session, settings: Settings) -> NotificationDefaults:
    """Return the global defaults: saved settings where present, else the environment."""
    overrides: Final = global_overrides(session)
    return NotificationDefaults(
        email_configured=settings.email_enabled,
        enabled=True if overrides.enabled is None else overrides.enabled,
        interval_minutes=(
            settings.notification_interval_minutes if overrides.interval_minutes is None else overrides.interval_minutes
        ),
        recipients=settings.notification_recipients if overrides.recipients is None else overrides.recipients,
    )


def event_policy(event: TrainingEvent, defaults: NotificationDefaults) -> NotificationPolicy:
    """Return what applies to the event: each override that is set, else the default."""
    overrides: Final = event_overrides(event)
    return NotificationPolicy(
        email_configured=defaults.email_configured,
        enabled=defaults.enabled if overrides.enabled is None else overrides.enabled,
        interval_minutes=(
            defaults.interval_minutes if overrides.interval_minutes is None else overrides.interval_minutes
        ),
        recipients=defaults.recipients if overrides.recipients is None else overrides.recipients,
    )


def parse_recipients(text: str) -> tuple[str, ...]:
    """Read addresses separated by commas, semicolons, or white space; duplicates count once.

    Raises `InvalidNotificationSettings` (field `recipients`).
    """
    addresses: Final = list(dict.fromkeys(part for part in _RECIPIENT_SEPARATORS.split(text) if part))
    invalid: Final = [address for address in addresses if not is_valid_email_address(address)]
    if invalid:
        raise InvalidNotificationSettings({
            "recipients": _("This is not a valid email address: %(address)s") % {"address": invalid[0]},
        })
    if len(addresses) > MAX_RECIPIENTS:
        raise InvalidNotificationSettings({
            "recipients": _("Enter at most %(count)d addresses.") % {"count": MAX_RECIPIENTS},
        })
    return tuple(addresses)


def parse_notification_form(fields: Mapping[str, str]) -> NotificationOverrides:
    """Validate the fields `enabled` (default, on, off), `interval_minutes`, and `recipients`.

    Empty fields mean “use the default”. Raises `InvalidNotificationSettings`.
    """
    errors: Final[dict[str, str]] = {}
    enabled_choice: Final = fields.get("enabled", "default").strip() or "default"
    enabled: Optional[bool] = None
    if enabled_choice not in ENABLED_CHOICES:
        errors["enabled"] = _("Choose one of the options.")
    elif enabled_choice != "default":
        enabled = enabled_choice == "on"

    interval_text: Final = fields.get("interval_minutes", "").strip()
    interval: Optional[int] = None
    if interval_text:
        if interval_text.isascii() and interval_text.isdigit() and 1 <= int(interval_text) <= MAX_INTERVAL_MINUTES:
            interval = int(interval_text)
        else:
            errors["interval_minutes"] = _("Enter a whole number of minutes from 1 to %(max)d.") % {
                "max": MAX_INTERVAL_MINUTES,
            }

    recipients: Optional[tuple[str, ...]] = None
    recipients_text: Final = fields.get("recipients", "")
    if recipients_text.strip():
        try:
            recipients = parse_recipients(recipients_text)
        except InvalidNotificationSettings as error:
            errors.update(error.errors)
    if errors:
        raise InvalidNotificationSettings(errors)
    return NotificationOverrides(enabled=enabled, interval_minutes=interval, recipients=recipients)


def update_notification_settings(session: Session, clock: Clock, overrides: NotificationOverrides) -> None:
    """Save the global settings made in the application. They apply to windows opened from now on."""
    now: Final = clock.now()
    with write_transaction(session):
        row = session.get(NotificationSettings, _SETTINGS_ROW_ID, populate_existing=True)
        if row is None:
            row = NotificationSettings(id=_SETTINGS_ROW_ID, updated_at=now)
            session.add(row)
        row.enabled = overrides.enabled
        row.interval_minutes = overrides.interval_minutes
        row.recipients = None if overrides.recipients is None else list(overrides.recipients)
        row.updated_at = now


def update_event_notifications(
    session: Session,
    clock: Clock,
    event_id: int,
    overrides: NotificationOverrides,
) -> None:
    """Save the notification overrides of an event. Raises `EventNotFound`.

    An open window keeps its deadline; the new interval applies to the next one.
    """
    now: Final = clock.now()
    with write_transaction(session):
        event: Final = session.get(TrainingEvent, event_id, populate_existing=True)
        if event is None:
            raise EventNotFound(str(event_id))
        event.notifications_enabled = overrides.enabled
        event.notification_interval_minutes = overrides.interval_minutes
        event.notification_recipients = None if overrides.recipients is None else list(overrides.recipients)
        event.updated_at = now


def pending_batch(session: Session, event_id: int) -> Optional[NotificationBatch]:
    """Return the oldest batch of the event that is not delivered yet, or `None`."""
    return session.scalars(
        select(NotificationBatch)
        .where(
            NotificationBatch.event_id == event_id,
            NotificationBatch.status.in_((BatchStatus.OPEN, BatchStatus.QUEUED, BatchStatus.SENDING)),
        )
        .order_by(NotificationBatch.id)
        .limit(1),
    ).first()


def last_delivered_batch(session: Session, event_id: int) -> Optional[NotificationBatch]:
    return session.scalars(
        select(NotificationBatch)
        .where(NotificationBatch.event_id == event_id, NotificationBatch.status == BatchStatus.DELIVERED)
        .order_by(NotificationBatch.id.desc())
        .limit(1),
    ).first()


# ---------------------------------------------------------------------------
# Batching
# ---------------------------------------------------------------------------


def _open_batch(session: Session, event_id: int) -> Optional[NotificationBatch]:
    return session.scalars(
        select(NotificationBatch).where(
            NotificationBatch.event_id == event_id,
            NotificationBatch.status == BatchStatus.OPEN,
        ),
    ).one_or_none()


def _queued_batch(session: Session, event_id: int, other_than: int) -> Optional[NotificationBatch]:
    return session.scalars(
        select(NotificationBatch)
        .where(
            NotificationBatch.event_id == event_id,
            NotificationBatch.status == BatchStatus.QUEUED,
            NotificationBatch.id != other_than,
        )
        .order_by(NotificationBatch.id)
        .limit(1),
    ).first()


def _merge_into(target: NotificationBatch, source: NotificationBatch) -> None:
    target.submission_count += source.submission_count
    target.first_submission_id = min(target.first_submission_id, source.first_submission_id)
    target.last_submission_id = max(target.last_submission_id, source.last_submission_id)
    target.window_start = min(target.window_start, source.window_start)
    target.deadline = max(target.deadline, source.deadline)


def _close_window(session: Session, batch: NotificationBatch) -> None:
    """End the window of an open batch: it waits for delivery from its deadline on.

    If an earlier batch of the event still waits for a retry, the two are
    merged, so that a longer SMTP outage leads to one email, not one per
    window.
    """
    waiting: Final = _queued_batch(session, batch.event_id, batch.id)
    if waiting is not None:
        _merge_into(waiting, batch)
        # A recovered SMTP server should not delay the new window's email until the next retry.
        if waiting.next_attempt_at is None or batch.deadline < waiting.next_attempt_at:
            waiting.next_attempt_at = batch.deadline
        session.delete(batch)
    else:
        batch.status = BatchStatus.QUEUED
        batch.next_attempt_at = batch.deadline
    # Before a new open batch is added, so the partial unique index never sees two.
    session.flush()


def record_submission(
    session: Session,
    settings: Settings,
    event: TrainingEvent,
    submission: FeedbackSubmission,
) -> None:
    """Count a new, flushed submission in the open batch of its event, opening a batch if needed.

    Runs inside the write transaction that stores the submission. Nothing is
    recorded while notifications are inactive for the event.
    """
    policy: Final = event_policy(event, notification_defaults(session, settings))
    if not policy.active:
        return
    submitted_at: Final = submission.submitted_at
    current: Final = _open_batch(session, event.id)
    if current is not None and submitted_at < current.deadline:
        current.submission_count += 1
        current.last_submission_id = max(current.last_submission_id, submission.id)
        return
    if current is not None:
        _close_window(session, current)
    session.add(
        NotificationBatch(
            event_id=event.id,
            status=BatchStatus.OPEN,
            window_start=submitted_at,
            deadline=submitted_at + timedelta(minutes=policy.interval_minutes),
            first_submission_id=submission.id,
            last_submission_id=submission.id,
            submission_count=1,
            created_at=submitted_at,
        ),
    )


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------


@final
@dataclass(frozen=True)
class ClaimedBatch:
    """A batch claimed for one delivery attempt, with everything its email shows."""

    batch_id: int
    attempt: int
    event_id: int
    event_title: str
    new_submissions: int
    total_submissions: int
    expected_participants: Optional[int]
    window_start: datetime
    deadline: datetime
    last_submission_id: int
    recipients: tuple[str, ...]
    language: Language

    @property
    def response_rate(self) -> Optional[float]:
        return response_rate(self.total_submissions, self.expected_participants)


def retry_delay(attempts: int) -> timedelta:
    """The wait after the given number of failed attempts: 1, 5, 15, then always 60 minutes."""
    return RETRY_DELAYS[min(max(attempts, 1), len(RETRY_DELAYS)) - 1]


def lease_duration(settings: Settings) -> timedelta:
    """How long a claim lasts. Longer than an SMTP conversation can take with the configured timeout."""
    return max(_MIN_LEASE, timedelta(seconds=4 * settings.smtp_timeout_seconds))


def notification_language(session: Session, settings: Settings) -> Language:
    """The preferred language of the first administrator, else `DEFAULT_LANGUAGE`."""
    preferred: Final = session.scalars(select(AdminUser.preferred_language).order_by(AdminUser.id).limit(1)).first()
    return as_language(preferred) or settings.default_language


def _due_batch(session: Session, now: datetime) -> Optional[NotificationBatch]:
    return session.scalars(
        select(NotificationBatch)
        .where(
            or_(
                and_(NotificationBatch.status == BatchStatus.QUEUED, NotificationBatch.next_attempt_at <= now),
                and_(NotificationBatch.status == BatchStatus.SENDING, NotificationBatch.lease_expires_at <= now),
            ),
        )
        .order_by(NotificationBatch.id)
        .limit(1),
    ).first()


def claim_next_batch(session: Session, settings: Settings, clock: Clock) -> Optional[ClaimedBatch]:
    """Close the windows whose deadline has passed and claim the next batch that is due, if any.

    A batch whose event has notifications switched off (or no recipient, or
    email is no longer configured) is skipped instead of claimed.
    """
    now: Final = clock.now()
    with write_transaction(session):
        defaults: Final = notification_defaults(session, settings)
        expired: Final = session.scalars(
            select(NotificationBatch).where(
                NotificationBatch.status == BatchStatus.OPEN,
                NotificationBatch.deadline <= now,
            ),
        ).all()
        for batch in expired:
            _close_window(session, batch)
        while (batch := _due_batch(session, now)) is not None:
            event = session.get(TrainingEvent, batch.event_id)
            if event is None:  # pragma: no cover - the foreign key deletes the batches of a deleted event
                session.delete(batch)
                session.flush()
                continue
            policy = event_policy(event, defaults)
            if not policy.active:
                batch.status = BatchStatus.SKIPPED
                batch.next_attempt_at = None
                batch.lease_expires_at = None
                session.flush()
                continue
            batch.status = BatchStatus.SENDING
            batch.attempts += 1
            batch.lease_expires_at = now + lease_duration(settings)
            return ClaimedBatch(
                batch_id=batch.id,
                attempt=batch.attempts,
                event_id=event.id,
                event_title=event.title,
                new_submissions=batch.submission_count,
                total_submissions=response_count(session, event.id),
                expected_participants=event.expected_participants,
                window_start=batch.window_start,
                deadline=batch.deadline,
                last_submission_id=batch.last_submission_id,
                recipients=policy.recipients,
                language=notification_language(session, settings),
            )
    return None


def record_delivery(session: Session, clock: Clock, claimed: ClaimedBatch) -> None:
    """Mark the batch delivered after the SMTP server accepted its email."""
    now: Final = clock.now()
    with write_transaction(session):
        batch: Final = session.get(NotificationBatch, claimed.batch_id, populate_existing=True)
        if batch is None or batch.status == BatchStatus.DELIVERED:
            return
        batch.status = BatchStatus.DELIVERED
        batch.delivered_at = now
        batch.next_attempt_at = None
        batch.lease_expires_at = None
        batch.last_error = None


def record_failure(session: Session, clock: Clock, claimed: ClaimedBatch, error: str) -> None:
    """Schedule the next attempt after a failed delivery and keep the error.

    Nothing changes when the claim is no longer this attempt’s (its lease
    ran out and it was claimed again). Another batch of the event that waits
    meanwhile is merged into this one.
    """
    now: Final = clock.now()
    with write_transaction(session):
        batch: Final = session.get(NotificationBatch, claimed.batch_id, populate_existing=True)
        if batch is None or batch.status != BatchStatus.SENDING or batch.attempts != claimed.attempt:
            return
        while (waiting := _queued_batch(session, batch.event_id, batch.id)) is not None:
            _merge_into(batch, waiting)
            session.delete(waiting)
            session.flush()
        batch.status = BatchStatus.QUEUED
        batch.next_attempt_at = now + retry_delay(batch.attempts)
        batch.lease_expires_at = None
        batch.last_error = error[:_MAX_ERROR_LENGTH]


def event_analytics_url(settings: Settings, event_id: int) -> str:
    """The analytics page of the event; signing in is required to see it."""
    return f"{settings.public_base_url}/admin/events/{event_id}/analytics"


def _message_id(settings: Settings, claimed: ClaimedBatch) -> str:
    """The same for every attempt of a batch, until later windows are merged into it."""
    host: Final = urlsplit(settings.public_base_url).hostname or "localhost"
    return f"<notification-batch-{claimed.batch_id}-{claimed.last_submission_id}@{host}>"


def render_notification(context: AppContext, claimed: ClaimedBatch) -> EmailMessage:
    """Build the email of a claimed batch in the administrator’s language. It contains no answers."""
    settings: Final = context.settings
    environment: Final = context.templates.env
    with use_language(claimed.language):
        values: Final[dict[str, object]] = {
            "app_name": settings.app_name,
            "batch": claimed,
            "event_url": event_analytics_url(settings, claimed.event_id),
        }
        subject: Final = _("New feedback for “%(title)s”") % {"title": claimed.event_title}
        text: Final = environment.get_template("emails/notification.txt").render(values)
        html: Final = environment.get_template("emails/notification.html").render(values)
    return build_message(
        settings,
        claimed.recipients,
        subject,
        text,
        context.clock.now(),
        html=html,
        message_id=_message_id(settings, claimed),
    )


def _claim(context: AppContext) -> Optional[ClaimedBatch]:
    with context.session_factory() as session:
        return claim_next_batch(session, context.settings, context.clock)


def _deliver(context: AppContext, claimed: ClaimedBatch) -> None:
    """Mark the batch delivered, trying again a few times, for example when the database is busy.

    If it still fails, the batch is sent again once its lease has run out.
    """
    for attempt in range(1, _RECORD_DELIVERY_ATTEMPTS + 1):
        try:
            with context.session_factory() as session:
                record_delivery(session, context.clock, claimed)
        except SQLAlchemyError as error:
            if attempt == _RECORD_DELIVERY_ATTEMPTS:
                _LOGGER.warning(
                    "marking notification batch %d as delivered failed: %s",
                    claimed.batch_id,
                    type(error).__name__,
                )
                return
            time.sleep(_RECORD_DELIVERY_PAUSE_SECONDS)
        else:
            return


def _fail(context: AppContext, claimed: ClaimedBatch, error: str) -> None:
    with context.session_factory() as session:
        record_failure(session, context.clock, claimed, error)


async def process_notifications(context: AppContext, stopping: Optional[asyncio.Event] = None) -> int:
    """Deliver the batches that are due; return how many were delivered.

    Database work runs in worker threads in short transactions; the SMTP
    conversation runs in a worker thread outside of any transaction.
    """
    delivered = 0
    for _attempt in range(_MAX_BATCHES_PER_RUN):
        if stopping is not None and stopping.is_set():
            break
        claimed = await asyncio.to_thread(_claim, context)
        if claimed is None:
            break
        error: Optional[str] = None
        try:
            message = await asyncio.to_thread(render_notification, context, claimed)
            await asyncio.to_thread(context.email_sender.send, message)
        except EmailDeliveryFailed as failure:
            error = str(failure)
            _LOGGER.warning("sending notification batch %d failed: %s", claimed.batch_id, error)
        except Exception as failure:  # noqa: BLE001 (any failure must lead to a retry, not a stuck batch)
            error = describe_smtp_error(failure)
            if claimed.attempt == 1:
                _LOGGER.exception("sending notification batch %d failed", claimed.batch_id)
            else:
                # The traceback was logged with the first attempt; retries run every hour.
                _LOGGER.warning("sending notification batch %d failed again: %s", claimed.batch_id, error)
        if error is None:
            await asyncio.to_thread(_deliver, context, claimed)
            delivered += 1
        else:
            await asyncio.to_thread(_fail, context, claimed, error)
    return delivered


@final
class NotificationScheduler:
    """Runs `process_notifications()` at once and then every `NOTIFICATION_POLL_SECONDS`, until stopped."""

    def __init__(self, context: AppContext) -> None:
        self.context: Final = context
        self._stopping: Final = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="notification-scheduler")

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                _ = await process_notifications(self.context, self._stopping)
            except Exception:
                _LOGGER.exception("processing the notifications failed")
            with suppress(TimeoutError):
                _ = await asyncio.wait_for(self._stopping.wait(), self.context.settings.notification_poll_seconds)

    async def stop(self) -> None:
        """Let a delivery in progress finish for a few seconds, then cancel it.

        A cancelled delivery leaves its batch claimed; it is sent again when
        the lease has run out, possibly a second time if the server had
        accepted it already.
        """
        task: Final = self._task
        if task is None:
            return
        self._stopping.set()
        try:
            await asyncio.wait_for(asyncio.shield(task), _STOP_TIMEOUT_SECONDS)
        except TimeoutError:
            _ = task.cancel()
            with suppress(asyncio.CancelledError):
                await task


async def send_test_email(context: AppContext, recipients: Sequence[str]) -> None:
    """Send a short test email in the current language, to check the SMTP settings.

    Raises `EmailNotConfigured` without SMTP configuration or recipients, and
    `EmailDeliveryFailed` when the server does not accept the message.
    """
    settings: Final = context.settings
    if not settings.email_enabled:
        raise EmailNotConfigured("SMTP_HOST is empty")
    text: Final = "\n\n".join((
        _("This is a test email from %(app)s.") % {"app": settings.app_name},
        _("If you can read it, the email settings work and notifications about new feedback can be delivered."),
    ))
    message: Final = build_message(
        settings,
        recipients,
        _("Test email from %(app)s") % {"app": settings.app_name},
        text + "\n",
        context.clock.now(),
    )
    await asyncio.to_thread(context.email_sender.send, message)
