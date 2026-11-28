"""Browsing the individual submissions of an event: pages of a list, one submission, its neighbors."""

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from typing import Optional
from typing import final

from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import tuple_
from sqlalchemy.orm import Session

from app.models import FeedbackSubmission
from app.schemas.answers import Answer
from app.schemas.answers import load_answers

PAGE_SIZE: Final = 50


@final
@dataclass(frozen=True)
class SubmissionRow:
    id: int
    number: int  # position among all submissions of the event, oldest first, starting at 1
    submitted_at: datetime
    answer_count: Optional[int]  # `None` when the stored answers cannot be read


@final
@dataclass(frozen=True)
class SubmissionPage:
    rows: tuple[SubmissionRow, ...]
    page: int
    pages: int
    total: int


@final
@dataclass(frozen=True)
class SubmissionDetail:
    id: int
    number: int
    total: int
    submitted_at: datetime
    answers: Optional[dict[str, Answer]]  # `None` when the stored answers cannot be read
    previous_id: Optional[int]
    next_id: Optional[int]


def _read_answers(data: object) -> Optional[dict[str, Answer]]:
    try:
        return load_answers(data)
    except ValidationError:
        return None


def _total(session: Session, event_id: int) -> int:
    return (
        session.scalar(
            select(func.count()).select_from(FeedbackSubmission).where(FeedbackSubmission.event_id == event_id),
        )
        or 0
    )


def list_submissions(session: Session, event_id: int, page: int) -> SubmissionPage:
    """One page of the submissions, oldest first. A page number out of range is moved into range."""
    total: Final = _total(session, event_id)
    pages: Final = max(1, -(-total // PAGE_SIZE))
    current: Final = min(max(page, 1), pages)
    offset: Final = (current - 1) * PAGE_SIZE
    found: Final = session.execute(
        select(FeedbackSubmission.id, FeedbackSubmission.submitted_at, FeedbackSubmission.answers)
        .where(FeedbackSubmission.event_id == event_id)
        .order_by(FeedbackSubmission.submitted_at, FeedbackSubmission.id)
        .limit(PAGE_SIZE)
        .offset(offset),
    ).all()
    rows: Final = tuple(
        SubmissionRow(
            id=submission_id,
            number=offset + index + 1,
            submitted_at=submitted_at,
            answer_count=None if (answers := _read_answers(data)) is None else len(answers),
        )
        for index, (submission_id, submitted_at, data) in enumerate(found)
    )
    return SubmissionPage(rows, current, pages, total)


def _neighbor(session: Session, event_id: int, submission: FeedbackSubmission, newer: bool) -> Optional[int]:
    key: Final = tuple_(FeedbackSubmission.submitted_at, FeedbackSubmission.id)
    current: Final = (submission.submitted_at, submission.id)
    return session.scalar(
        select(FeedbackSubmission.id)
        .where(FeedbackSubmission.event_id == event_id, key > current if newer else key < current)
        .order_by(
            *(
                (FeedbackSubmission.submitted_at, FeedbackSubmission.id)
                if newer
                else (FeedbackSubmission.submitted_at.desc(), FeedbackSubmission.id.desc())
            ),
        )
        .limit(1),
    )


def get_submission_detail(session: Session, event_id: int, submission_id: int) -> Optional[SubmissionDetail]:
    """The submission with its position and neighbors, or `None` if it is not one of the event."""
    submission: Final = session.get(FeedbackSubmission, submission_id)
    if submission is None or submission.event_id != event_id:
        return None
    key: Final = tuple_(FeedbackSubmission.submitted_at, FeedbackSubmission.id)
    before: Final = (
        session.scalar(
            select(func.count())
            .select_from(FeedbackSubmission)
            .where(FeedbackSubmission.event_id == event_id, key < (submission.submitted_at, submission.id)),
        )
        or 0
    )
    return SubmissionDetail(
        id=submission.id,
        number=before + 1,
        total=_total(session, event_id),
        submitted_at=submission.submitted_at,
        answers=_read_answers(submission.answers),
        previous_id=_neighbor(session, event_id, submission, newer=False),
        next_id=_neighbor(session, event_id, submission, newer=True),
    )
