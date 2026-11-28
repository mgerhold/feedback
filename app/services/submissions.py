"""Public feedback: finding an event by its token, validating the form, and storing a submission.

Submitted fields are validated only against the published questionnaire
snapshot of the event, never against templates or anything the client sends
about the questions. Field names are those of `components/questionnaire.html`:
`answer.<element_id>`, `answer.<element_id>.<item_id>` (rating matrix),
`comment.<element_id>`, and the value `na` for “Not applicable”. Fields the
snapshot does not ask for are ignored.

`client_submission_id` is a random id that the participant’s browser keeps
per event (or that the server put into the rendered form). Storing the same
id twice for an event is impossible (unique constraint), and
`submit_feedback()` answers a repeated id with “already accepted”, so retries
and double clicks never create a second submission.
"""

import hashlib
import re
import secrets
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from typing import Final
from typing import Optional
from typing import final

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clock import Clock
from app.config import Settings
from app.database import write_transaction
from app.errors import EventNotFound
from app.errors import FeedbackNotAccepted
from app.errors import InvalidPublicToken
from app.models import EventStatus
from app.models import FeedbackSubmission
from app.models import TrainingEvent
from app.schemas.answers import MAX_COMMENT_LENGTH
from app.schemas.answers import Answer
from app.schemas.answers import Answers
from app.schemas.answers import ItemAnswer
from app.schemas.answers import answers_to_json
from app.schemas.questionnaire import BipolarScaleQuestion
from app.schemas.questionnaire import FreeTextQuestion
from app.schemas.questionnaire import MultipleChoiceQuestion
from app.schemas.questionnaire import Question
from app.schemas.questionnaire import Questionnaire
from app.schemas.questionnaire import RatingMatrixQuestion
from app.schemas.questionnaire import RatingScaleQuestion
from app.schemas.questionnaire import Scale
from app.schemas.questionnaire import SingleChoiceQuestion
from app.services.localization import gettext as _
from app.services.notifications import record_submission
from app.services.tokens import normalize_public_token

CLIENT_SUBMISSION_ID_FIELD = "client_submission_id"
_NOT_APPLICABLE = "na"
_CLIENT_SUBMISSION_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{16,64}")
_INTEGER_PATTERN = re.compile(r"-?[0-9]{1,3}")
# Control characters other than tab and line feed are dropped from texts.


def find_public_event(session: Session, raw_token: str) -> Optional[TrainingEvent]:
    """Return the published or closed event with the token from a URL, else `None`.

    An invalid token, an unknown one, and the token of a draft all give
    `None`, so that a caller can answer them in exactly the same way.
    """
    try:
        token: Final = normalize_public_token(raw_token)
    except InvalidPublicToken:
        return None
    event: Final = session.scalars(select(TrainingEvent).where(TrainingEvent.public_token == token)).one_or_none()
    if event is None or event.status == EventStatus.DRAFT:
        return None
    return event


def form_storage_key(event: TrainingEvent) -> str:
    """Return the key under which the browser keeps its submission id for the event.

    It is derived from the token with a hash, so that local storage does not
    hold the token itself.
    """
    return hashlib.sha256(f"feedback-form:{event.public_token}".encode()).hexdigest()[:32]


def new_client_submission_id() -> str:
    """Return a random submission id for a form rendered by the server (32 URL-safe characters)."""
    return secrets.token_urlsafe(24)


def is_valid_client_submission_id(value: str) -> bool:
    return _CLIENT_SUBMISSION_ID_PATTERN.fullmatch(value) is not None


@final
@dataclass(frozen=True)
class FieldError:
    """A validation message for one input; `element_id` is the question it belongs to."""

    name: str
    element_id: str
    message: str


@final
@dataclass
class FeedbackForm:
    """The result of reading a submitted feedback form.

    `values` refills the form (input name to a string, or a list for multiple
    choice); `errors` holds the messages per input; `answers` holds the valid
    answers keyed by element id. `general_errors` concern the whole form.
    """

    client_submission_id: Optional[str] = None
    answers: dict[str, Answer] = field(default_factory=dict[str, Answer])
    values: dict[str, str | list[str]] = field(default_factory=dict[str, str | list[str]])
    field_errors: list[FieldError] = field(default_factory=list[FieldError])
    general_errors: list[str] = field(default_factory=list[str])

    @property
    def errors(self) -> dict[str, str]:
        return {error.name: error.message for error in self.field_errors}

    @property
    def is_valid(self) -> bool:
        return not self.field_errors and not self.general_errors


def _answer_name(question: Question) -> str:
    return f"answer.{question.id}"


def _comment_name(question: Question) -> str:
    return f"comment.{question.id}"


def _item_name(question: RatingMatrixQuestion, item_id: str) -> str:
    return f"answer.{question.id}.{item_id}"


def _field_names(questionnaire: Questionnaire) -> set[str]:
    names: Final[set[str]] = set()
    for question in questionnaire.questions:
        names.add(_answer_name(question))
        if not isinstance(question, FreeTextQuestion) and question.allow_comment:
            names.add(_comment_name(question))
        if isinstance(question, RatingMatrixQuestion):
            names.update(_item_name(question, item.id) for item in question.items)
    return names


def _is_kept(character: str) -> bool:
    """Drop control characters (C0, DEL, C1) except tab and line feed, and format characters such as bidi
    controls and zero-width characters, and the line and paragraph separators U+2028 and U+2029."""
    if character in "\t\n":
        return True
    return unicodedata.category(character) not in {"Cc", "Cf", "Zl", "Zp"}


def _clean_text(value: str) -> str:
    """Use line feeds only (browsers send CR LF, but count it as one character), drop invisible characters, strip."""
    normalized: Final = value.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(character for character in normalized if _is_kept(character)).strip()


@final
class _Reader:
    """Reads the answers of one form, collecting values for refilling and the errors."""

    def __init__(self, fields: dict[str, list[str]], form: FeedbackForm) -> None:
        self.fields: Final = fields
        self.form: Final = form

    def error(self, name: str, question: Question, message: str) -> None:
        self.form.field_errors.append(FieldError(name, question.id, message))

    def single(self, name: str, question: Question) -> Optional[str]:
        """The one non-empty value of an input, or `None`. Several values are an error."""
        values: Final = [value.strip() for value in self.fields.get(name, []) if value.strip()]
        if not values:
            return None
        self.form.values[name] = values[0]
        if len(values) > 1:
            self.error(name, question, _("Select only one answer."))
            return None
        return values[0]

    def scale_value(
        self, name: str, question: Question, scale: Scale, allow_not_applicable: bool
    ) -> Optional[ItemAnswer]:
        value: Final = self.single(name, question)
        if value is None:
            return None
        if value == _NOT_APPLICABLE and allow_not_applicable:
            return ItemAnswer(not_applicable=True)
        if _INTEGER_PATTERN.fullmatch(value) and int(value) in scale.values:
            return ItemAnswer(value=int(value))
        self.error(name, question, _("Select one of the given answers."))
        return None

    def rating_scale(self, question: RatingScaleQuestion) -> Optional[Answer]:
        answer: Final = self.scale_value(
            _answer_name(question), question, question.scale, question.allow_not_applicable
        )
        if answer is None:
            return None
        return Answer(value=answer.value, not_applicable=answer.not_applicable)

    def option(self, question: BipolarScaleQuestion | SingleChoiceQuestion) -> Optional[Answer]:
        name: Final = _answer_name(question)
        value: Final = self.single(name, question)
        if value is None:
            return None
        if value == _NOT_APPLICABLE and question.allow_not_applicable:
            return Answer(not_applicable=True)
        if value in {option.id for option in question.options}:
            return Answer(option=value)
        self.error(name, question, _("Select one of the given answers."))
        return None

    def options(self, question: MultipleChoiceQuestion) -> Optional[Answer]:
        name: Final = _answer_name(question)
        values: Final = list(dict.fromkeys(value.strip() for value in self.fields.get(name, []) if value.strip()))
        if not values:
            return None
        self.form.values[name] = values
        known: Final = [option.id for option in question.options]
        allowed: Final = {*known, _NOT_APPLICABLE} if question.allow_not_applicable else set(known)
        if any(value not in allowed for value in values):
            self.error(name, question, _("Select only the given answers."))
            return None
        if _NOT_APPLICABLE in values:
            if len(values) > 1:
                self.error(name, question, _("“Not applicable” cannot be combined with other answers."))
                return None
            return Answer(not_applicable=True)
        # In the order of the questionnaire, whatever order the browser sent.
        return Answer(options=[option_id for option_id in known if option_id in values])

    def free_text(self, question: FreeTextQuestion) -> Optional[Answer]:
        name: Final = _answer_name(question)
        values: Final = self.fields.get(name, [])
        if not values:
            return None
        self.form.values[name] = values[0]
        if len(values) > 1:
            self.error(name, question, _("This field was sent more than once."))
            return None
        text: Final = _clean_text(values[0])
        if len(text) > question.effective_max_length:
            self.error(
                name,
                question,
                _("The answer may be at most %(max)d characters long.") % {"max": question.effective_max_length},
            )
            return None
        return Answer(text=text) if text else None

    def matrix(self, question: RatingMatrixQuestion) -> Optional[Answer]:
        """Each item like a rating scale. A required matrix needs an answer for every item."""
        errors_before: Final = len(self.form.field_errors)
        items: Final[dict[str, ItemAnswer]] = {}
        unanswered: Final[list[str]] = []
        for item in question.items:
            name = _item_name(question, item.id)
            answer = self.scale_value(name, question, question.scale, question.allow_not_applicable)
            if answer is not None:
                items[item.id] = answer
            elif name not in self.form.values:
                unanswered.append(name)
        if not items:
            # Nothing answered: a required question gets one message for the whole matrix.
            return None
        if question.required:
            for name in unanswered:
                self.error(name, question, _("Rate this item."))
        if len(self.form.field_errors) != errors_before:
            return None
        return Answer(items=items)

    def comment(self, question: Question) -> Optional[str]:
        if isinstance(question, FreeTextQuestion) or not question.allow_comment:
            return None
        name: Final = _comment_name(question)
        values: Final = self.fields.get(name, [])
        if not values:
            return None
        self.form.values[name] = values[0]
        if len(values) > 1:
            self.error(name, question, _("This field was sent more than once."))
            return None
        text: Final = _clean_text(values[0])
        if len(text) > MAX_COMMENT_LENGTH:
            self.error(
                name,
                question,
                _("The comment may be at most %(max)d characters long.") % {"max": MAX_COMMENT_LENGTH},
            )
            return None
        return text or None

    def answer(self, question: Question) -> Optional[Answer]:
        match question:
            case RatingScaleQuestion():
                return self.rating_scale(question)
            case BipolarScaleQuestion() | SingleChoiceQuestion():
                return self.option(question)
            case MultipleChoiceQuestion():
                return self.options(question)
            case FreeTextQuestion():
                return self.free_text(question)
            case _:
                return self.matrix(question)


def parse_feedback_form(questionnaire: Questionnaire, fields: Iterable[tuple[str, str]]) -> FeedbackForm:
    """Validate submitted form fields against the published questionnaire.

    Every check is made here on the server: required questions, option ids
    and scale values that exist in the snapshot, “Not applicable” only where
    it is allowed and never together with another choice, text lengths, and
    a single value for single-value inputs. Unknown fields are ignored.
    """
    form: Final = FeedbackForm()
    known: Final = _field_names(questionnaire)
    collected: Final[dict[str, list[str]]] = {}
    client_ids: Final[list[str]] = []
    for name, value in fields:
        if name == CLIENT_SUBMISSION_ID_FIELD:
            client_ids.append(value)
        elif name in known:
            collected.setdefault(name, []).append(value)
    if len(client_ids) == 1 and is_valid_client_submission_id(client_ids[0]):
        form.client_submission_id = client_ids[0]
    else:
        form.general_errors.append(_("The form was incomplete. Please check your answers and submit it again."))

    reader: Final = _Reader(collected, form)
    for question in questionnaire.questions:
        errors_before = len(form.field_errors)
        answer = reader.answer(question)
        if answer is None and question.required and len(form.field_errors) == errors_before:
            reader.error(_answer_name(question), question, _("Please answer this question."))
        comment = reader.comment(question)
        if answer is not None and comment is not None:
            answer = answer.model_copy(update={"comment": comment})
        elif answer is None and comment is not None:
            answer = Answer(comment=comment)
        if answer is not None:
            form.answers[question.id] = answer
    if not form.is_valid:
        form.answers.clear()
    return form


@final
@dataclass(frozen=True)
class SubmissionResult:
    """A submission was accepted; `already_accepted` tells that the id had been accepted before."""

    client_submission_id: str
    already_accepted: bool


def _record_submission(
    session: Session,
    event: TrainingEvent,
    submission: FeedbackSubmission,
    settings: Optional[Settings],
) -> None:
    """Store a new submission. Runs inside the write transaction of `submit_feedback()`.

    Everything that has to change together with a new submission belongs
    here, in the same transaction: the submission joins the open
    notification batch of the event (the event row is already read and
    locked by the caller).
    """
    session.add(submission)
    session.flush()
    if settings is not None:
        record_submission(session, settings, event, submission)


def submit_feedback(
    session: Session,
    clock: Clock,
    event_id: int,
    client_submission_id: str,
    answers: Answers,
    settings: Optional[Settings] = None,
) -> SubmissionResult:
    """Store validated answers (from `parse_feedback_form()`) as a new submission of the event.

    `settings` provide the notification defaults; without them (as in some
    tests) the submission is not counted for an email notification.

    The status is checked inside the write transaction, so a concurrent close
    either waits for this submission or makes it fail; nothing is accepted
    after a close has committed. A repeated `client_submission_id` returns
    `already_accepted=True` without storing anything, even when the event was
    closed in between, because that feedback did arrive while it was open.

    Raises `EventNotFound` and `FeedbackNotAccepted` (draft or closed).
    """
    now: Final[datetime] = clock.now()
    with write_transaction(session):
        event: Final = session.get(TrainingEvent, event_id, populate_existing=True)
        if event is None:
            raise EventNotFound(str(event_id))
        if is_accepted(session, event_id, client_submission_id):
            return SubmissionResult(client_submission_id, already_accepted=True)
        if event.status != EventStatus.PUBLISHED:
            raise FeedbackNotAccepted(event.status.value)
        _record_submission(
            session,
            event,
            FeedbackSubmission(
                event_id=event_id,
                client_submission_id=client_submission_id,
                submitted_at=now,
                answers=answers_to_json(answers),
            ),
            settings,
        )
    return SubmissionResult(client_submission_id, already_accepted=False)


def is_accepted(session: Session, event_id: int, client_submission_id: str) -> bool:
    """Whether the event has a submission with this client id."""
    return (
        session.scalar(
            select(FeedbackSubmission.id).where(
                FeedbackSubmission.event_id == event_id,
                FeedbackSubmission.client_submission_id == client_submission_id,
            ),
        )
        is not None
    )


def error_summary(questionnaire: Questionnaire, form: FeedbackForm) -> list[tuple[str, str, str]]:
    """Return (anchor id, question text, message) for each error, in questionnaire order."""
    order: Final = {question.id: index for index, question in enumerate(questionnaire.questions)}
    result: Final[list[tuple[str, str, str]]] = []
    for error in sorted(form.field_errors, key=lambda error: order.get(error.element_id, len(order))):
        question = questionnaire.question(error.element_id)
        if question is None:  # pragma: no cover - errors are only made for questions of the snapshot
            continue
        anchor = f"comment-{question.id}" if error.name.startswith("comment.") else f"q-{question.id}"
        result.append((anchor, question.text.text(), error.message))
    return result
