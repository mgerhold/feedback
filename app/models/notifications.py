"""Notification batches and the global notification settings."""

from datetime import datetime
from enum import StrEnum
from typing import Optional
from typing import final

from sqlalchemy import JSON
from sqlalchemy import CheckConstraint
from sqlalchemy import Enum
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import String
from sqlalchemy import text
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from app.models.base import Base
from app.models.base import UtcDateTime
from app.models.base import enum_values


@final
class BatchStatus(StrEnum):
    """The state of a notification batch.

    `open` collects new submissions until its deadline. `queued` waits for
    (another) delivery attempt at `next_attempt_at`. `sending` is claimed by
    the scheduler until `lease_expires_at`; a claim that outlives its lease
    (the application stopped during delivery) is taken up again. `delivered`
    is final. `skipped` is final, too: notifications were switched off before
    the batch was due.
    """

    OPEN = "open"
    QUEUED = "queued"
    SENDING = "sending"
    DELIVERED = "delivered"
    SKIPPED = "skipped"


@final
class NotificationBatch(Base):
    """New submissions of one event that one notification email reports.

    A batch is opened by the first submission after the previous batch was
    closed, with `deadline` = `window_start` + the notification interval.
    Later submissions join it without moving the deadline; `submission_count`
    and the id range say which submissions it reports. Each event has at most
    one open batch (a partial unique index).
    """

    __tablename__ = "notification_batches"
    __table_args__ = (
        Index(
            "uq_notification_batches_open_event",
            "event_id",
            unique=True,
            sqlite_where=text("status = 'open'"),
        ),
        Index("ix_notification_batches_status_next_attempt_at", "status", "next_attempt_at"),
        CheckConstraint(
            f"status IN ({', '.join(repr(status.value) for status in BatchStatus)})",
            name="status_valid",
        ),
        CheckConstraint("deadline >= window_start", name="deadline_after_start"),
        CheckConstraint("submission_count > 0", name="count_positive"),
        CheckConstraint("last_submission_id >= first_submission_id", name="id_range_ordered"),
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
        CheckConstraint("status <> 'queued' OR next_attempt_at IS NOT NULL", name="queued_has_next_attempt"),
        CheckConstraint("status <> 'sending' OR lease_expires_at IS NOT NULL", name="sending_has_lease"),
        CheckConstraint("status <> 'delivered' OR delivered_at IS NOT NULL", name="delivered_has_timestamp"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    event_id: Mapped[int] = mapped_column(ForeignKey("training_events.id", ondelete="CASCADE"), index=True)
    status: Mapped[BatchStatus] = mapped_column(
        Enum(BatchStatus, native_enum=False, values_callable=enum_values, length=16),
    )
    window_start: Mapped[datetime] = mapped_column(UtcDateTime())
    deadline: Mapped[datetime] = mapped_column(UtcDateTime())
    first_submission_id: Mapped[int]
    last_submission_id: Mapped[int]
    submission_count: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(UtcDateTime(), default=None)
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(UtcDateTime(), default=None)
    # A short technical description without addresses or other personal data.
    last_error: Mapped[Optional[str]] = mapped_column(String(300), default=None)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(UtcDateTime(), default=None)


@final
class NotificationSettings(Base):
    """Global notification defaults edited in the application; there is at most one row (id 1).

    Each column overrides the matching environment setting when it is not
    null: `enabled` (otherwise on whenever email is configured),
    `interval_minutes` (`NOTIFICATION_INTERVAL_MINUTES`), and `recipients`
    (`NOTIFICATION_RECIPIENTS`). The SMTP connection itself is configured in
    the environment only.
    """

    __tablename__ = "notification_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        CheckConstraint("interval_minutes IS NULL OR interval_minutes > 0", name="interval_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime())
    enabled: Mapped[Optional[bool]] = mapped_column(default=None)
    interval_minutes: Mapped[Optional[int]] = mapped_column(default=None)
    recipients: Mapped[Optional[list[str]]] = mapped_column(JSON, default=None)
