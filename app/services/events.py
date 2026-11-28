"""Training events: creating, editing, duplicating, deleting, listing, and their lifecycle.

An event starts as a draft whose questionnaire can be edited with the
questionnaire builder (through `EventDraftElements`). Publishing validates
the draft and stores an immutable snapshot of it together with one
`PublishedQuestion` row per question. A published event can be closed and
reopened; it keeps its snapshot and its public token for good. Metadata stays
editable in every status.
"""

import re
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from datetime import datetime
from typing import Final
from typing import Optional
from typing import cast
from typing import final

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clock import Clock
from app.database import write_transaction
from app.errors import ElementsLocked
from app.errors import EventNotFound
from app.errors import InvalidEventDetails
from app.errors import InvalidEventTransition
from app.errors import QuestionnaireNotPublishable
from app.errors import QuestionnaireTemplateNotFound
from app.models import EventStatus
from app.models import FeedbackSubmission
from app.models import JsonObject
from app.models import JsonValue
from app.models import PublishedQuestion
from app.models import QuestionnaireTemplate
from app.models import QuestionTemplate
from app.models import QuestionType
from app.models import TrainingEvent
from app.schemas.questionnaire import SCHEMA_VERSION
from app.schemas.questionnaire import InformationBlock
from app.schemas.questionnaire import Questionnaire
from app.schemas.questionnaire import Section
from app.schemas.questionnaire import load_questionnaire
from app.schemas.questionnaire import questionnaire_to_json
from app.schemas.questionnaire import validate_questionnaire
from app.services.localization import gettext as _
from app.services.tokens import generate_public_token
from app.services.tokens import slugify

MAX_TITLE_LENGTH = 200
MAX_CUSTOMER_LENGTH = 200
MAX_DESCRIPTION_LENGTH = 5000
MAX_NOTES_LENGTH = 10000
MAX_EXPECTED_PARTICIPANTS = 100000
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@final
@dataclass(frozen=True)
class EventDetails:
    """The metadata of an event that administrators edit: everything except questionnaire, token, and status."""

    title: str
    description: Optional[str] = None
    starts_on: Optional[date] = None
    ends_on: Optional[date] = None
    customer_name: Optional[str] = None
    expected_participants: Optional[int] = None
    internal_notes: Optional[str] = None

    @classmethod
    def of(cls, event: TrainingEvent) -> "EventDetails":
        return cls(
            title=event.title,
            description=event.description,
            starts_on=event.starts_on,
            ends_on=event.ends_on,
            customer_name=event.customer_name,
            expected_participants=event.expected_participants,
            internal_notes=event.internal_notes,
        )


def _optional_text(
    fields: Mapping[str, str],
    name: str,
    max_length: int,
    errors: dict[str, str],
) -> Optional[str]:
    value: Final = fields.get(name, "").strip()
    if len(value) > max_length:
        errors[name] = _("At most %(max)d characters are allowed.") % {"max": max_length}
    return value or None


def _optional_date(fields: Mapping[str, str], name: str, errors: dict[str, str]) -> Optional[date]:
    value: Final = fields.get(name, "").strip()
    if not value:
        return None
    if _DATE_PATTERN.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    errors[name] = _("Enter a valid date.")
    return None


def _optional_count(fields: Mapping[str, str], name: str, errors: dict[str, str]) -> Optional[int]:
    value: Final = fields.get(name, "").strip()
    if not value:
        return None
    if value.isascii() and value.isdigit() and 1 <= int(value) <= MAX_EXPECTED_PARTICIPANTS:
        return int(value)
    errors[name] = _("Enter a whole number between 1 and %(max)d.") % {"max": MAX_EXPECTED_PARTICIPANTS}
    return None


def parse_event_details(fields: Mapping[str, str]) -> EventDetails:
    """Validate submitted form fields. Raises `InvalidEventDetails` with a message per field.

    Field names: `title`, `description`, `starts_on`, `ends_on` (YYYY-MM-DD),
    `customer_name`, `expected_participants`, `internal_notes`.
    """
    errors: Final[dict[str, str]] = {}
    title: Final = fields.get("title", "").strip()
    if not title:
        errors["title"] = _("Enter a title.")
    elif len(title) > MAX_TITLE_LENGTH:
        errors["title"] = _("At most %(max)d characters are allowed.") % {"max": MAX_TITLE_LENGTH}
    description: Final = _optional_text(fields, "description", MAX_DESCRIPTION_LENGTH, errors)
    customer: Final = _optional_text(fields, "customer_name", MAX_CUSTOMER_LENGTH, errors)
    notes: Final = _optional_text(fields, "internal_notes", MAX_NOTES_LENGTH, errors)
    starts_on: Final = _optional_date(fields, "starts_on", errors)
    ends_on: Final = _optional_date(fields, "ends_on", errors)
    if starts_on is not None and ends_on is not None and ends_on < starts_on:
        errors["ends_on"] = _("The end date cannot be before the start date.")
    expected: Final = _optional_count(fields, "expected_participants", errors)
    if errors:
        raise InvalidEventDetails(errors)
    return EventDetails(
        title=title,
        description=description,
        starts_on=starts_on,
        ends_on=ends_on,
        customer_name=customer,
        expected_participants=expected,
        internal_notes=notes,
    )


def _apply_details(event: TrainingEvent, details: EventDetails) -> None:
    event.title = details.title
    event.description = details.description
    event.starts_on = details.starts_on
    event.ends_on = details.ends_on
    event.customer_name = details.customer_name
    event.expected_participants = details.expected_participants
    event.internal_notes = details.internal_notes


def _questionnaire_json(elements: Sequence[JsonValue]) -> JsonObject:
    return {"schema_version": SCHEMA_VERSION, "elements": list(elements)}


def _locked_event(session: Session, event_id: int) -> TrainingEvent:
    """Read the event freshly; inside a write transaction the result stays valid until the commit."""
    event: Final = session.get(TrainingEvent, event_id, populate_existing=True)
    if event is None:
        raise EventNotFound(str(event_id))
    return event


def get_event(session: Session, event_id: int) -> Optional[TrainingEvent]:
    return session.get(TrainingEvent, event_id)


def create_event(
    session: Session,
    clock: Clock,
    details: EventDetails,
    template_id: Optional[int] = None,
) -> TrainingEvent:
    """Store a new draft event with a new public token.

    With `template_id`, the draft questionnaire is a copy of the template’s
    elements (later template changes do not reach it); without, it is empty.
    Raises `QuestionnaireTemplateNotFound`.
    """
    now: Final = clock.now()
    with write_transaction(session):
        elements: list[JsonValue] = []
        if template_id is not None:
            template: Final = session.get(QuestionnaireTemplate, template_id)
            if template is None:
                raise QuestionnaireTemplateNotFound(str(template_id))
            elements = [*template.elements]
        event: Final = TrainingEvent(
            title=details.title,
            slug=slugify(details.title),
            public_token=generate_public_token(),
            status=EventStatus.DRAFT,
            draft_questionnaire=_questionnaire_json(elements),
            questionnaire_template_id=template_id,
            created_at=now,
            updated_at=now,
        )
        _apply_details(event, details)
        session.add(event)
    return event


def update_event_details(session: Session, clock: Clock, event_id: int, details: EventDetails) -> None:
    """Change the metadata of an event in any status. Raises `EventNotFound`.

    The questionnaire, the snapshot, and the public token stay as they are.
    The slug follows the title only while the event is a draft, so that a
    published link keeps its exact form (the token alone identifies the event
    anyway).
    """
    now: Final = clock.now()
    with write_transaction(session):
        event: Final = _locked_event(session, event_id)
        _apply_details(event, details)
        if event.status == EventStatus.DRAFT:
            event.slug = slugify(details.title)
        event.updated_at = now


def _copy_title(title: str) -> str:
    suffix: Final = _("(copy)")
    return f"{title[: MAX_TITLE_LENGTH - len(suffix) - 1]} {suffix}"


def _elements_of(questionnaire: Optional[JsonObject]) -> list[JsonValue]:
    elements: Final = (questionnaire or {}).get("elements")
    return list(cast(list[JsonValue], elements)) if isinstance(elements, list) else []


def duplicate_event(session: Session, clock: Clock, event_id: int) -> TrainingEvent:
    """Store a draft copy of an event with a new token and without submissions. Raises `EventNotFound`.

    The copy takes the metadata, the notification settings, and the
    questionnaire: the published snapshot if there is one, else the draft.
    """
    now: Final = clock.now()
    with write_transaction(session):
        original: Final = _locked_event(session, event_id)
        source: Final = original.published_questionnaire or original.draft_questionnaire
        title: Final = _copy_title(original.title)
        copy: Final = TrainingEvent(
            title=title,
            slug=slugify(title),
            public_token=generate_public_token(),
            status=EventStatus.DRAFT,
            draft_questionnaire=_questionnaire_json(_elements_of(source)),
            questionnaire_template_id=original.questionnaire_template_id,
            created_at=now,
            updated_at=now,
            notifications_enabled=original.notifications_enabled,
            notification_interval_minutes=original.notification_interval_minutes,
            notification_recipients=(
                None if original.notification_recipients is None else [*original.notification_recipients]
            ),
        )
        _apply_details(copy, EventDetails.of(original))
        copy.title = title
        session.add(copy)
    return copy


def delete_event(session: Session, event_id: int) -> None:
    """Delete an event for good, with its submissions and published questions. Raises `EventNotFound`.

    The caller asks the administrator for an explicit confirmation first.
    """
    with write_transaction(session):
        session.delete(_locked_event(session, event_id))


def _require_status(event: TrainingEvent, expected: EventStatus, action: str) -> None:
    if event.status != expected:
        raise InvalidEventTransition(event.status.value, action)


def _publishable(draft: JsonObject) -> Questionnaire:
    result: Final = validate_questionnaire(draft)
    if isinstance(result, list):
        messages: Final = list(dict.fromkeys(issue.message for issue in result))
        raise QuestionnaireNotPublishable(" ".join(messages))
    if not result.questions:
        raise QuestionnaireNotPublishable(_("Add at least one question before publishing."))
    return result


def _template_ids(session: Session, questionnaire: Questionnaire) -> dict[tuple[str, int], int]:
    # Looking up by key and version is safe: `key_from_text()` never hands
    # out a key that a draft still refers to, so a template found here is the
    # one the question was copied from, not a later one that reused its key.
    references: Final = {
        (question.template.key, question.template.version)
        for question in questionnaire.questions
        if question.template is not None
    }
    if not references:
        return {}
    keys: Final = {key for key, _version in references}
    rows: Final = session.execute(
        select(QuestionTemplate.key, QuestionTemplate.version, QuestionTemplate.id).where(
            QuestionTemplate.key.in_(keys)
        ),
    )
    return {(key, version): template_id for key, version, template_id in rows if (key, version) in references}


def _published_questions(session: Session, event_id: int, questionnaire: Questionnaire) -> list[PublishedQuestion]:
    template_ids: Final = _template_ids(session, questionnaire)
    result: Final[list[PublishedQuestion]] = []
    for position, element in enumerate(questionnaire.elements):
        if isinstance(element, (Section, InformationBlock)):
            continue
        reference = element.template
        result.append(
            PublishedQuestion(
                event_id=event_id,
                element_id=element.id,
                question_type=QuestionType(element.type),
                position=position,
                question_key=reference.key if reference else None,
                question_version=reference.version if reference else None,
                question_template_id=template_ids.get((reference.key, reference.version)) if reference else None,
            ),
        )
    return result


def publish_event(session: Session, clock: Clock, event_id: int) -> TrainingEvent:
    """Validate the draft, store it as the immutable snapshot, and open the event for feedback.

    Raises `EventNotFound`, `InvalidEventTransition` (not a draft), and
    `QuestionnaireNotPublishable`.
    """
    now: Final = clock.now()
    with write_transaction(session):
        event: Final = _locked_event(session, event_id)
        _require_status(event, EventStatus.DRAFT, "publish")
        questionnaire: Final = _publishable(event.draft_questionnaire)
        event.published_questionnaire = questionnaire_to_json(questionnaire)
        event.published_at = now
        event.status = EventStatus.PUBLISHED
        event.updated_at = now
        session.add_all(_published_questions(session, event.id, questionnaire))
    return event


def close_event(session: Session, clock: Clock, event_id: int) -> None:
    """Stop accepting feedback. Raises `EventNotFound` and `InvalidEventTransition` (not published)."""
    now: Final = clock.now()
    with write_transaction(session):
        event: Final = _locked_event(session, event_id)
        _require_status(event, EventStatus.PUBLISHED, "close")
        event.status = EventStatus.CLOSED
        event.closed_at = now
        event.updated_at = now


def reopen_event(session: Session, clock: Clock, event_id: int) -> None:
    """Accept feedback again, with the same snapshot. Raises `EventNotFound` and `InvalidEventTransition`."""
    now: Final = clock.now()
    with write_transaction(session):
        event: Final = _locked_event(session, event_id)
        _require_status(event, EventStatus.CLOSED, "reopen")
        event.status = EventStatus.PUBLISHED
        event.closed_at = None
        event.updated_at = now


def published_snapshot(event: TrainingEvent) -> Optional[Questionnaire]:
    """The published questionnaire, or `None` for a draft."""
    if event.published_questionnaire is None:
        return None
    return load_questionnaire(event.published_questionnaire)


def response_count(session: Session, event_id: int) -> int:
    return (
        session.scalar(
            select(func.count()).select_from(FeedbackSubmission).where(FeedbackSubmission.event_id == event_id),
        )
        or 0
    )


def response_rate(responses: int, expected_participants: Optional[int]) -> Optional[float]:
    """Responses per expected participant (may exceed 1), or `None` without an expected number."""
    if not expected_participants:
        return None
    return responses / expected_participants


@final
@dataclass(frozen=True)
class EventRow:
    """One line of the event list."""

    event: TrainingEvent
    responses: int

    @property
    def response_rate(self) -> Optional[float]:
        return response_rate(self.responses, self.event.expected_participants)


def list_events(session: Session, search: str = "", status: Optional[EventStatus] = None) -> list[EventRow]:
    """Return the events with their response counts, newest first.

    The search ignores case and looks in the title and the customer name.
    """
    counts: Final = (
        select(FeedbackSubmission.event_id, func.count().label("responses"))
        .group_by(FeedbackSubmission.event_id)
        .subquery()
    )
    query = (
        select(TrainingEvent, func.coalesce(counts.c.responses, 0))
        .outerjoin(counts, counts.c.event_id == TrainingEvent.id)
        .order_by(TrainingEvent.created_at.desc(), TrainingEvent.id.desc())
    )
    if status is not None:
        query = query.where(TrainingEvent.status == status)
    needle: Final = search.strip().casefold()
    rows: Final[list[EventRow]] = []
    for event, responses in session.execute(query):
        haystack = f"{event.title} {event.customer_name or ''}".casefold()
        if needle and needle not in haystack:
            continue
        rows.append(EventRow(event=event, responses=int(responses)))
    return rows


@final
class EventDraftElements:
    """The `ElementContainer` for the draft questionnaire of an event; it allows changes only to drafts.

    The status is read inside the write transaction of `update_elements()`,
    so a draft cannot change after a concurrent publish.
    """

    def __init__(self, event_id: int) -> None:
        self.event_id: Final = event_id

    def _draft_event(self, session: Session) -> TrainingEvent:
        event: Final = session.get(TrainingEvent, self.event_id, populate_existing=True)
        if event is None:
            raise EventNotFound(str(self.event_id))
        if event.status != EventStatus.DRAFT:
            raise ElementsLocked(str(self.event_id))
        return event

    def read_elements(self, session: Session) -> list[JsonValue]:
        return _elements_of(self._draft_event(session).draft_questionnaire)

    def write_elements(self, session: Session, elements: list[JsonValue], now: datetime) -> None:
        event: Final = self._draft_event(session)
        event.draft_questionnaire = _questionnaire_json(elements)
        event.updated_at = now
