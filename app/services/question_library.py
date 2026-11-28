"""The question library: listing, creating, changing, and deleting question templates.

The library shows the current (highest) version of every key. A change
creates a new version and leaves the older ones as they are, because answers
to two versions are not necessarily comparable.
"""

from collections.abc import Mapping
from typing import Final
from typing import Optional
from typing import cast

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.clock import Clock
from app.database import write_transaction
from app.errors import BuiltinQuestionTemplate
from app.errors import QuestionTemplateNotFound
from app.models import PublishedQuestion
from app.models import QuestionTemplate
from app.models import QuestionType
from app.schemas.questionnaire import Question
from app.schemas.questionnaire import question_config_to_json
from app.schemas.questionnaire import validate_question_config
from app.services.builtin_content import builtin_question_keys
from app.services.localization import gettext as _
from app.services.localization import localized
from app.services.tokens import slugify

_MAX_KEY_LENGTH = 64
_BASE_KEY_LENGTH = 56


def question_type_label(question_type: QuestionType) -> str:
    """The name of a question type in the current language."""
    match question_type:
        case QuestionType.RATING_SCALE:
            return _("Rating scale")
        case QuestionType.BIPOLAR_SCALE:
            return _("Bipolar scale")
        case QuestionType.SINGLE_CHOICE:
            return _("Single choice")
        case QuestionType.MULTIPLE_CHOICE:
            return _("Multiple choice")
        case QuestionType.FREE_TEXT:
            return _("Free text")
        case QuestionType.RATING_MATRIX:
            return _("Rating matrix")


def question_type_choices() -> list[tuple[str, str]]:
    """`(value, label)` pairs of all question types, for a select field."""
    return [(question_type.value, question_type_label(question_type)) for question_type in QuestionType]


def _text_variants(template: QuestionTemplate) -> Mapping[str, object]:
    text: Final[object] = template.config.get("text")
    return cast(Mapping[str, object], text) if isinstance(text, dict) else {}


def template_text(template: QuestionTemplate) -> str:
    """The question text in the current language, falling back to the other one."""
    return localized(_text_variants(template))


def template_search_text(template: QuestionTemplate) -> str:
    """The key and the texts in all languages, lower-cased, for searching in the browser."""
    return " ".join([template.key, *(str(value) for value in _text_variants(template).values())]).casefold()


def _current_versions(session: Session) -> list[QuestionTemplate]:
    newest: Final = (
        select(QuestionTemplate.key, func.max(QuestionTemplate.version).label("version"))
        .group_by(QuestionTemplate.key)
        .subquery()
    )
    rows: Final = session.scalars(
        select(QuestionTemplate)
        .join(newest, (QuestionTemplate.key == newest.c.key) & (QuestionTemplate.version == newest.c.version))
        .order_by(QuestionTemplate.key),
    )
    return list(rows)


def list_current_questions(
    session: Session,
    search: str = "",
    question_type: Optional[QuestionType] = None,
) -> list[QuestionTemplate]:
    """Return the current version of each question template, optionally filtered, ordered by key.

    The search ignores case and looks in the key and in both texts.
    """
    needle: Final = search.strip().casefold()
    result: Final[list[QuestionTemplate]] = []
    for template in _current_versions(session):
        if question_type is not None and template.type != question_type:
            continue
        if needle:
            variants = _text_variants(template)
            haystack = " ".join([template.key, *(str(value) for value in variants.values())]).casefold()
            if needle not in haystack:
                continue
        result.append(template)
    return result


def builtin_keys(session: Session) -> set[str]:
    """The keys that have a built-in version; they cannot be deleted."""
    return set(session.scalars(select(QuestionTemplate.key).where(QuestionTemplate.is_builtin.is_(True)).distinct()))


def get_current_question(session: Session, key: str) -> Optional[QuestionTemplate]:
    """Return the highest version of the question template with the key."""
    return session.scalars(
        select(QuestionTemplate).where(QuestionTemplate.key == key).order_by(QuestionTemplate.version.desc()).limit(1),
    ).first()


def parse_template(template: QuestionTemplate) -> Optional[Question]:
    """Return the stored configuration of a template as a validated question, or `None` if it is invalid."""
    result: Final = validate_question_config(template.type, template.config)
    return None if isinstance(result, list) else result


# Keys that questionnaires refer to: in questionnaire templates, event drafts, and published snapshots.
_REFERENCED_KEYS = text(
    """
    SELECT json_extract(element.value, '$.template.key')
    FROM questionnaire_templates, json_each(questionnaire_templates.elements) AS element
    WHERE element.type = 'object'
    UNION
    SELECT json_extract(element.value, '$.template.key')
    FROM training_events, json_each(training_events.draft_questionnaire, '$.elements') AS element
    WHERE element.type = 'object'
    UNION
    SELECT json_extract(element.value, '$.template.key')
    FROM training_events, json_each(training_events.published_questionnaire, '$.elements') AS element
    WHERE element.type = 'object'
    """,
)


def _taken_keys(session: Session, base: str) -> set[str]:
    """Keys starting with `base` that are or were in use.

    A deleted question template’s key stays taken while anything still
    refers to it, so a new, unrelated question never gets the key of answers
    or questionnaires that belong to the deleted one. Built-in keys are taken
    even before they are seeded.
    """
    pattern: Final = f"{base}%"
    library: Final = session.scalars(select(QuestionTemplate.key).where(QuestionTemplate.key.like(pattern)))
    published: Final = session.scalars(
        select(PublishedQuestion.question_key).where(PublishedQuestion.question_key.like(pattern)),
    )
    referenced: Final = session.scalars(_REFERENCED_KEYS)
    candidates: Final = [*library, *published, *referenced, *builtin_question_keys()]
    return {key for key in candidates if isinstance(key, str) and key.startswith(base)}


def key_from_text(session: Session, text: str) -> str:
    """Derive a key (`[a-z0-9_]`) from a question text that no template, questionnaire, or answer uses."""
    base: Final = slugify(text, _BASE_KEY_LENGTH).replace("-", "_")[:_BASE_KEY_LENGTH] or "question"
    taken: Final = _taken_keys(session, base)
    key = base
    number = 1
    while key in taken:
        number += 1
        key = f"{base}_{number}"
    return key[:_MAX_KEY_LENGTH]


def create_question(session: Session, clock: Clock, question: Question) -> QuestionTemplate:
    """Store a new custom question template, version 1, with a key derived from its text."""
    now: Final = clock.now()
    with write_transaction(session):
        template: Final = QuestionTemplate(
            key=key_from_text(session, question.text.en or question.text.de or ""),
            version=1,
            type=QuestionType(question.type),
            config=question_config_to_json(question),
            is_builtin=False,
            created_at=now,
            updated_at=now,
        )
        session.add(template)
    return template


def update_question(session: Session, clock: Clock, key: str, question: Question) -> Optional[QuestionTemplate]:
    """Store the changed question as the next version of the key.

    Returns the new version, or `None` when nothing changed. Raises
    `QuestionTemplateNotFound` for an unknown key. The new version is never
    built-in, not even for a built-in key: `is_builtin` marks only the content
    that the application ships, so seeding can tell it apart from edits.
    """
    now: Final = clock.now()
    with write_transaction(session):
        current: Final = get_current_question(session, key)
        if current is None:
            raise QuestionTemplateNotFound(key)
        config: Final = question_config_to_json(question)
        stored: Final = parse_template(current)
        if stored is not None and question_config_to_json(stored) == config:
            return None
        template: Final = QuestionTemplate(
            key=key,
            version=current.version + 1,
            type=current.type,
            config=config,
            is_builtin=False,
            created_at=now,
            updated_at=now,
        )
        session.add(template)
    return template


def delete_question(session: Session, key: str) -> None:
    """Delete all versions of a custom question template.

    Raises `QuestionTemplateNotFound` for an unknown key and
    `BuiltinQuestionTemplate` for a built-in one. Questionnaires hold copies,
    so they are not affected.
    """
    with write_transaction(session):
        versions: Final = list(session.scalars(select(QuestionTemplate).where(QuestionTemplate.key == key)))
        if not versions:
            raise QuestionTemplateNotFound(key)
        if any(version.is_builtin for version in versions):  # an edited built-in, too
            raise BuiltinQuestionTemplate(key)
        for version in versions:
            session.delete(version)
