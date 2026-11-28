"""Training events."""

from datetime import date
from datetime import datetime
from enum import StrEnum
from typing import Optional
from typing import final

from sqlalchemy import JSON
from sqlalchemy import CheckConstraint
from sqlalchemy import Enum
from sqlalchemy import ForeignKey
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from app.models.base import Base
from app.models.base import JsonObject
from app.models.base import UtcDateTime
from app.models.base import enum_values


@final
class EventStatus(StrEnum):
    """The lifecycle state of a training event."""

    DRAFT = "draft"
    PUBLISHED = "published"
    CLOSED = "closed"


@final
class TrainingEvent(Base):
    """A training session for which feedback is collected.

    `draft_questionnaire` is the editable questionnaire while the event is a
    draft. Publishing copies it into `published_questionnaire`, a
    self-contained snapshot with all texts, options, and scales, which never
    changes afterwards (a database trigger enforces this) and against which
    all submissions are validated and evaluated.

    `public_token` is stored in its canonical form (20 lower-case Crockford
    Base32 characters without separators) and never changes. The slug only
    makes the URL readable and is not checked.

    The `notification_*` columns override the global defaults when they are
    not null.
    """

    __tablename__ = "training_events"
    __table_args__ = (
        CheckConstraint("length(trim(title)) > 0", name="title_not_blank"),
        CheckConstraint("slug <> '' AND slug NOT GLOB '*[^a-z0-9-]*'", name="slug_format"),
        CheckConstraint(
            "length(public_token) = 20 AND public_token NOT GLOB '*[^0-9abcdefghjkmnpqrstvwxyz]*'",
            name="public_token_format",
        ),
        CheckConstraint("status IN ('draft', 'published', 'closed')", name="status_valid"),
        CheckConstraint(
            "status = 'draft' OR (published_questionnaire IS NOT NULL AND published_at IS NOT NULL)",
            name="published_has_snapshot",
        ),
        CheckConstraint("status <> 'closed' OR closed_at IS NOT NULL", name="closed_has_timestamp"),
        CheckConstraint("ends_on IS NULL OR starts_on IS NULL OR ends_on >= starts_on", name="dates_ordered"),
        CheckConstraint("expected_participants IS NULL OR expected_participants > 0", name="expected_positive"),
        CheckConstraint(
            "notification_interval_minutes IS NULL OR notification_interval_minutes > 0",
            name="notification_interval_positive",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    title: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(80))
    public_token: Mapped[str] = mapped_column(String(20), unique=True)
    status: Mapped[EventStatus] = mapped_column(
        Enum(EventStatus, native_enum=False, values_callable=enum_values, length=16),
        index=True,
    )
    draft_questionnaire: Mapped[JsonObject] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), index=True)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime())
    description: Mapped[Optional[str]] = mapped_column(Text, default=None)
    starts_on: Mapped[Optional[date]] = mapped_column(default=None, index=True)
    ends_on: Mapped[Optional[date]] = mapped_column(default=None)
    customer_name: Mapped[Optional[str]] = mapped_column(String(200), default=None)
    expected_participants: Mapped[Optional[int]] = mapped_column(default=None)
    internal_notes: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # The questionnaire template the draft was created from, for information only.
    questionnaire_template_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("questionnaire_templates.id", ondelete="SET NULL"),
        default=None,
        index=True,
    )
    published_questionnaire: Mapped[Optional[JsonObject]] = mapped_column(JSON, default=None)
    published_at: Mapped[Optional[datetime]] = mapped_column(UtcDateTime(), default=None)
    closed_at: Mapped[Optional[datetime]] = mapped_column(UtcDateTime(), default=None)
    notifications_enabled: Mapped[Optional[bool]] = mapped_column(default=None)
    notification_interval_minutes: Mapped[Optional[int]] = mapped_column(default=None)
    notification_recipients: Mapped[Optional[list[str]]] = mapped_column(JSON, default=None)
