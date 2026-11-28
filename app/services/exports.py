"""Exports of an event’s feedback as CSV and JSON.

Both formats use the stable ids of the published snapshot, never its texts,
so an export means the same in every interface language.

JSON (`export_json`)::

    {
      "format": "training-feedback-export", "format_version": 1,
      "exported_at": "2026-05-04T12:00:00+00:00",
      "event": {"id", "title", "slug", "description", "customer_name", "starts_on", "ends_on",
                "expected_participants", "status", "created_at", "updated_at", "published_at",
                "closed_at"},
      "questionnaire": {"schema_version": 1, "elements": [...]},   the full published snapshot
      "submissions": [{"id": 7, "submitted_at": "...", "answers": {"<element_id>": ...}}]
    }

The event’s public token and internal notes are left out on purpose: the
token would let anyone who receives the file submit feedback, and the notes
are for the administrators only. Every submission lists every question of
the snapshot in snapshot order: `null` means the participant skipped it
(missing), `{"not_applicable": true}` is an explicit “Not applicable”, and
otherwise the stored answer object (see `app/schemas/answers.py`). Matrix
answers list every item likewise, with `null` for a skipped item.
Submissions are ordered by submission time and id. A submission whose stored
answers cannot be read (analytics counts it as unreadable) is still listed,
with `"unreadable": true` and `null` for every question; readable submissions
have no `unreadable` key.

CSV (`export_csv`): UTF-8 with a byte order mark (for Excel), CRLF line
endings, one header row and one row per submission. A header cell is the
readable label in the current language followed by the stable column id in
brackets, for example `How satisfied are you? [rating]`. Columns per
question type:

- rating scale: `<id>` with the number
- bipolar scale, single choice: `<id>` with the option id
- multiple choice: `<id>.<option_id>` per option with 1 (chosen) or 0
- free text: `<id>` with the text
- rating matrix: `<id>.<item_id>` per item with the number
- `<id>.comment` for questions that allow a comment

`N/A` marks “Not applicable” (in every column of the question, or of the
matrix item); an empty cell means missing. An unreadable submission has a row
with its id and time and empty answer cells. Scale values stay numbers. Every
text cell that a spreadsheet could read as a formula gets a leading `'`.
"""

import csv
import io
from collections.abc import Iterable
from collections.abc import Sequence
from datetime import date
from datetime import datetime
from typing import Final
from typing import Optional

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import FeedbackSubmission
from app.models import JsonObject
from app.models import JsonValue
from app.models import TrainingEvent
from app.schemas.answers import Answer
from app.schemas.answers import load_answers
from app.schemas.questionnaire import FreeTextQuestion
from app.schemas.questionnaire import MultipleChoiceQuestion
from app.schemas.questionnaire import Question
from app.schemas.questionnaire import Questionnaire
from app.schemas.questionnaire import RatingMatrixQuestion
from app.schemas.questionnaire import RatingScaleQuestion
from app.schemas.questionnaire import questionnaire_to_json
from app.services.localization import gettext as _

EXPORT_FORMAT = "training-feedback-export"
EXPORT_FORMAT_VERSION = 1
NOT_APPLICABLE = "N/A"
BYTE_ORDER_MARK = "﻿"

# Leading characters that make a spreadsheet treat a cell as a formula,
# including their full-width forms, which some spreadsheets normalize.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n", "＝", "＋", "－", "＠")

type Cell = str | int


def neutralize_formula(value: str) -> str:
    """Prefix a text that a spreadsheet could read as a formula with a single quote."""
    return f"'{value}" if value.startswith(_FORMULA_PREFIXES) else value


def _submissions(session: Session, event_id: int) -> Sequence[FeedbackSubmission]:
    return session.scalars(
        select(FeedbackSubmission)
        .where(FeedbackSubmission.event_id == event_id)
        .order_by(FeedbackSubmission.submitted_at, FeedbackSubmission.id),
    ).all()


def _answers(submission: FeedbackSubmission) -> Optional[dict[str, Answer]]:
    """The submission’s answers, or `None` when the stored JSON cannot be read."""
    try:
        return load_answers(submission.answers)
    except ValidationError:
        return None


def _timestamp(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def _day(value: Optional[date]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def _event_json(event: TrainingEvent) -> JsonObject:
    return {
        "id": event.id,
        "title": event.title,
        "slug": event.slug,
        "description": event.description,
        "customer_name": event.customer_name,
        "starts_on": _day(event.starts_on),
        "ends_on": _day(event.ends_on),
        "expected_participants": event.expected_participants,
        "status": event.status.value,
        "created_at": _timestamp(event.created_at),
        "updated_at": _timestamp(event.updated_at),
        "published_at": _timestamp(event.published_at),
        "closed_at": _timestamp(event.closed_at),
    }


def _answer_json(question: Question, answer: Optional[Answer]) -> JsonValue:
    if answer is None:
        return None
    result: Final[JsonObject] = answer.model_dump(mode="json", exclude_none=True)
    if isinstance(question, RatingMatrixQuestion) and answer.items is not None:
        result["items"] = {
            item.id: (
                answer.items[item.id].model_dump(mode="json", exclude_none=True) if item.id in answer.items else None
            )
            for item in question.items
        }
    return result


def export_json(
    session: Session,
    event: TrainingEvent,
    snapshot: Questionnaire,
    now: datetime,
) -> JsonObject:
    """Return the JSON export of a published or closed event."""
    submissions: Final[list[JsonValue]] = []
    for submission in _submissions(session, event.id):
        answers = _answers(submission)
        entry: JsonObject = {
            "id": submission.id,
            "submitted_at": submission.submitted_at.isoformat(),
            "answers": {
                question.id: _answer_json(question, answers.get(question.id) if answers is not None else None)
                for question in snapshot.questions
            },
        }
        if answers is None:
            entry["unreadable"] = True
        submissions.append(entry)
    return {
        "format": EXPORT_FORMAT,
        "format_version": EXPORT_FORMAT_VERSION,
        "exported_at": now.isoformat(),
        "event": _event_json(event),
        "questionnaire": questionnaire_to_json(snapshot),
        "submissions": submissions,
    }


def _header(label: str, column_id: str) -> str:
    return neutralize_formula(f"{label} [{column_id}]")


def _question_headers(question: Question) -> list[str]:
    text: Final = question.text.text()
    headers: Final[list[str]] = []
    match question:
        case MultipleChoiceQuestion():
            headers.extend(
                _header(f"{text} – {option.label.text()}", f"{question.id}.{option.id}") for option in question.options
            )
        case RatingMatrixQuestion():
            headers.extend(
                _header(f"{text} – {item.label.text()}", f"{question.id}.{item.id}") for item in question.items
            )
        case _:
            headers.append(_header(text, question.id))
    if not isinstance(question, FreeTextQuestion) and question.allow_comment:
        headers.append(_header(f"{text} – {_('Comment')}", f"{question.id}.comment"))
    return headers


def _answer_cells(question: Question, answer: Optional[Answer]) -> list[Cell]:  # noqa: C901
    cells: Final[list[Cell]] = []
    not_applicable: Final = answer is not None and answer.not_applicable is True
    match question:
        case MultipleChoiceQuestion():
            for option in question.options:
                if not_applicable:
                    cells.append(NOT_APPLICABLE)
                elif answer is None or answer.options is None:
                    cells.append("")
                else:
                    cells.append(1 if option.id in answer.options else 0)
        case RatingMatrixQuestion():
            for item in question.items:
                item_answer = answer.items.get(item.id) if answer is not None and answer.items else None
                if not_applicable or (item_answer is not None and item_answer.not_applicable):
                    cells.append(NOT_APPLICABLE)
                elif item_answer is not None and item_answer.value is not None:
                    cells.append(item_answer.value)
                else:
                    cells.append("")
        case RatingScaleQuestion():
            cells.append(NOT_APPLICABLE if not_applicable else _value(answer))
        case FreeTextQuestion():
            cells.append(neutralize_formula(answer.text) if answer is not None and answer.text else "")
        case _:
            option = answer.option if answer is not None else None
            cells.append(NOT_APPLICABLE if not_applicable else neutralize_formula(option or ""))
    if not isinstance(question, FreeTextQuestion) and question.allow_comment:
        comment = answer.comment if answer is not None else None
        cells.append(neutralize_formula(comment or ""))
    return cells


def _value(answer: Optional[Answer]) -> Cell:
    return answer.value if answer is not None and answer.value is not None else ""


def _rows(session: Session, event: TrainingEvent, snapshot: Questionnaire) -> Iterable[list[Cell]]:
    yield [
        _header(_("Submission"), "submission_id"),
        _header(_("Submitted at (UTC)"), "submitted_at"),
        *(header for question in snapshot.questions for header in _question_headers(question)),
    ]
    for submission in _submissions(session, event.id):
        answers = _answers(submission) or {}
        yield [
            submission.id,
            submission.submitted_at.isoformat(),
            *(cell for question in snapshot.questions for cell in _answer_cells(question, answers.get(question.id))),
        ]


def export_csv(session: Session, event: TrainingEvent, snapshot: Questionnaire) -> str:
    """Return the CSV export of a published or closed event, starting with a byte order mark."""
    buffer: Final = io.StringIO()
    _ = buffer.write(BYTE_ORDER_MARK)
    writer: Final = csv.writer(buffer, lineterminator="\r\n")
    writer.writerows(_rows(session, event, snapshot))
    return buffer.getvalue()


def export_filename(event: TrainingEvent, now: datetime, extension: str) -> str:
    """Return the download file name: slug and export date (UTC)."""
    return f"feedback-{event.slug}-{now.date().isoformat()}.{extension}"
