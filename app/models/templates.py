"""Reusable question templates and questionnaire templates."""

from datetime import datetime
from enum import StrEnum
from typing import Optional
from typing import final

from sqlalchemy import JSON
from sqlalchemy import CheckConstraint
from sqlalchemy import Enum
from sqlalchemy import String
from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from app.models.base import Base
from app.models.base import JsonObject
from app.models.base import JsonValue
from app.models.base import UtcDateTime
from app.models.base import enum_values


@final
class QuestionType(StrEnum):
    """The kind of answer a question asks for."""

    RATING_SCALE = "rating_scale"
    BIPOLAR_SCALE = "bipolar_scale"
    SINGLE_CHOICE = "single_choice"
    MULTIPLE_CHOICE = "multiple_choice"
    FREE_TEXT = "free_text"
    RATING_MATRIX = "rating_matrix"


@final
class QuestionTemplate(Base):
    """One version of a reusable question.

    `key` is the stable semantic identity of the question across events, for
    example `overall_satisfaction`. A change that alters the meaning or the
    answer scale gets a new `version` with the same key, because answers to
    two versions are not directly comparable. `config` holds the texts in
    both languages, the answer options, and the scale.
    """

    __tablename__ = "question_templates"
    __table_args__ = (
        UniqueConstraint("key", "version"),
        CheckConstraint("key <> '' AND key NOT GLOB '*[^a-z0-9_]*'", name="key_format"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(f"type IN ({', '.join(repr(t.value) for t in QuestionType)})", name="type_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    key: Mapped[str] = mapped_column(String(64))
    version: Mapped[int]
    type: Mapped[QuestionType] = mapped_column(
        Enum(QuestionType, native_enum=False, values_callable=enum_values, length=32),
    )
    config: Mapped[JsonObject] = mapped_column(JSON)
    is_builtin: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime())


@final
class QuestionnaireTemplate(Base):
    """A reusable questionnaire: an ordered list of questions, sections, and information blocks.

    Events copy the elements when they use the template, so later changes
    here never reach an event. `builtin_key` identifies a template that ships
    with the application, so that it is created only once.
    """

    __tablename__ = "questionnaire_templates"
    __table_args__ = (
        CheckConstraint(
            "length(trim(coalesce(title_en, ''))) > 0 OR length(trim(coalesce(title_de, ''))) > 0",
            name="title_present",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    title_en: Mapped[Optional[str]] = mapped_column(String(200))
    title_de: Mapped[Optional[str]] = mapped_column(String(200))
    elements: Mapped[list[JsonValue]] = mapped_column(JSON)
    is_builtin: Mapped[bool]
    builtin_key: Mapped[Optional[str]] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime())
