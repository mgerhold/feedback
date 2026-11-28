"""The questions of published questionnaire snapshots, as relational rows."""

from typing import Optional
from typing import final

from sqlalchemy import CheckConstraint
from sqlalchemy import Enum
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import String
from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from app.models.base import Base
from app.models.base import enum_values
from app.models.templates import QuestionType


@final
class PublishedQuestion(Base):
    """One question of the questionnaire snapshot of an event, written once when the event is published.

    The snapshot JSON stays the source of truth for texts and options; these
    rows make the questions of all events queryable, for example every
    published use of `overall_satisfaction` version 1. `question_key` and
    `question_version` are null for questions that were not taken from the
    library. `question_template_id` points to the library version the
    question came from while that version exists. `position` is the index of
    the element in the snapshot’s element list. A database trigger makes the
    rows immutable, except that deleting the library question clears
    `question_template_id`.
    """

    __tablename__ = "published_questions"
    __table_args__ = (
        UniqueConstraint("event_id", "element_id"),
        Index("ix_published_questions_question_key_question_version", "question_key", "question_version"),
        CheckConstraint(
            "(question_key IS NULL) = (question_version IS NULL)",
            name="key_and_version_together",
        ),
        CheckConstraint("question_version IS NULL OR question_version >= 1", name="version_positive"),
        CheckConstraint("position >= 0", name="position_not_negative"),
        CheckConstraint(
            f"question_type IN ({', '.join(repr(t.value) for t in QuestionType)})",
            name="question_type_valid",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    event_id: Mapped[int] = mapped_column(ForeignKey("training_events.id", ondelete="CASCADE"))
    element_id: Mapped[str] = mapped_column(String(32))
    question_type: Mapped[QuestionType] = mapped_column(
        Enum(QuestionType, native_enum=False, values_callable=enum_values, length=32),
    )
    position: Mapped[int]
    question_key: Mapped[Optional[str]] = mapped_column(String(64), default=None)
    question_version: Mapped[Optional[int]] = mapped_column(default=None)
    question_template_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("question_templates.id", ondelete="SET NULL"),
        default=None,
        index=True,
    )
