"""Questionnaire templates: listing, creating, renaming, duplicating, and deleting.

The elements of a template are changed with `questionnaire_builder`, through
`TemplateElements`. Events copy a template's elements, so none of these
operations reaches a questionnaire that an event has published.
"""

from datetime import datetime
from typing import Final
from typing import Optional
from typing import final

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clock import Clock
from app.database import write_transaction
from app.errors import BuiltinQuestionnaireTemplate
from app.errors import InvalidQuestionnaireTitle
from app.errors import QuestionnaireTemplateInUse
from app.errors import QuestionnaireTemplateNotFound
from app.models import JsonValue
from app.models import QuestionnaireTemplate
from app.models import TrainingEvent
from app.services.localization import Language
from app.services.localization import gettext as _
from app.services.localization import pick_localized
from app.services.localization import use_language

MAX_TITLE_LENGTH = 200


def template_title(template: QuestionnaireTemplate) -> str:
    """The title in the current language, falling back to the other one."""
    return pick_localized(template.title_en, template.title_de)


def normalize_title(title_en: str, title_de: str) -> tuple[Optional[str], Optional[str]]:
    """Trim both titles; an empty one becomes `None`.

    Raises `InvalidQuestionnaireTitle` when none is left or one is too long.
    """
    english: Final = title_en.strip() or None
    german: Final = title_de.strip() or None
    if english is None and german is None:
        raise InvalidQuestionnaireTitle(_("Enter a title in at least one language."))
    if any(title is not None and len(title) > MAX_TITLE_LENGTH for title in (english, german)):
        raise InvalidQuestionnaireTitle(
            _("The title may be at most %(max)d characters long.") % {"max": MAX_TITLE_LENGTH}
        )
    return english, german


def list_templates(session: Session) -> list[QuestionnaireTemplate]:
    """Return all questionnaire templates, ordered by their title in the current language."""
    templates: Final = list(session.scalars(select(QuestionnaireTemplate)))
    return sorted(templates, key=lambda template: (template_title(template).casefold(), template.id))


def get_template(session: Session, template_id: int) -> Optional[QuestionnaireTemplate]:
    return session.get(QuestionnaireTemplate, template_id)


def event_counts(session: Session) -> dict[int, int]:
    """Return, per template id, how many events refer to the template."""
    rows: Final = session.execute(
        select(TrainingEvent.questionnaire_template_id, func.count())
        .where(TrainingEvent.questionnaire_template_id.is_not(None))
        .group_by(TrainingEvent.questionnaire_template_id),
    )
    return {template_id: count for template_id, count in rows if template_id is not None}


def create_template(session: Session, clock: Clock, title_en: str, title_de: str) -> QuestionnaireTemplate:
    """Store a new, empty custom template. Raises `InvalidQuestionnaireTitle`."""
    english, german = normalize_title(title_en, title_de)
    now: Final = clock.now()
    with write_transaction(session):
        template: Final = QuestionnaireTemplate(
            title_en=english,
            title_de=german,
            elements=[],
            is_builtin=False,
            builtin_key=None,
            created_at=now,
            updated_at=now,
        )
        session.add(template)
    return template


def rename_template(session: Session, clock: Clock, template_id: int, title_en: str, title_de: str) -> None:
    """Change the titles. Raises `InvalidQuestionnaireTitle` and `QuestionnaireTemplateNotFound`."""
    english, german = normalize_title(title_en, title_de)
    now: Final = clock.now()
    with write_transaction(session):
        template: Final = get_template(session, template_id)
        if template is None:
            raise QuestionnaireTemplateNotFound(str(template_id))
        template.title_en = english
        template.title_de = german
        template.updated_at = now


def _copy_title(title: Optional[str], language: Language) -> Optional[str]:
    if title is None:
        return None
    with use_language(language):
        suffix: Final = _("(copy)")
    return f"{title[: MAX_TITLE_LENGTH - len(suffix) - 1]} {suffix}"


def duplicate_template(session: Session, clock: Clock, template_id: int) -> QuestionnaireTemplate:
    """Store a copy of a template (built-in or not) as a custom template with “(copy)” in its titles.

    Raises `QuestionnaireTemplateNotFound`.
    """
    now: Final = clock.now()
    with write_transaction(session):
        original: Final = get_template(session, template_id)
        if original is None:
            raise QuestionnaireTemplateNotFound(str(template_id))
        copy: Final = QuestionnaireTemplate(
            title_en=_copy_title(original.title_en, "en"),
            title_de=_copy_title(original.title_de, "de"),
            elements=[*original.elements],
            is_builtin=False,
            builtin_key=None,
            created_at=now,
            updated_at=now,
        )
        session.add(copy)
    return copy


def delete_template(session: Session, template_id: int) -> None:
    """Delete a custom template that no event refers to.

    Raises `QuestionnaireTemplateNotFound`, `BuiltinQuestionnaireTemplate`, and
    `QuestionnaireTemplateInUse`.
    """
    with write_transaction(session):
        template: Final = get_template(session, template_id)
        if template is None:
            raise QuestionnaireTemplateNotFound(str(template_id))
        if template.is_builtin:
            raise BuiltinQuestionnaireTemplate(str(template_id))
        used: Final = session.scalar(
            select(func.count())
            .select_from(TrainingEvent)
            .where(TrainingEvent.questionnaire_template_id == template_id),
        )
        if used:
            raise QuestionnaireTemplateInUse(used)
        session.delete(template)


@final
class TemplateElements:
    """The `ElementContainer` for the elements of a questionnaire template."""

    def __init__(self, template_id: int) -> None:
        self.template_id: Final = template_id

    def _template(self, session: Session) -> QuestionnaireTemplate:
        template: Final = session.get(QuestionnaireTemplate, self.template_id, populate_existing=True)
        if template is None:
            raise QuestionnaireTemplateNotFound(str(self.template_id))
        return template

    def read_elements(self, session: Session) -> list[JsonValue]:
        return list(self._template(session).elements)

    def write_elements(self, session: Session, elements: list[JsonValue], now: datetime) -> None:
        template: Final = self._template(session)
        template.elements = elements
        template.updated_at = now
