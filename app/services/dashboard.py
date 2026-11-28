"""The administration dashboard: counts and lists from a few aggregate queries. Never reads submission content."""

from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from typing import Final
from typing import Optional
from typing import final

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clock import Clock
from app.models import EventStatus
from app.models import FeedbackSubmission
from app.models import TrainingEvent
from app.services.events import EventRow

ACTIVITY_DAYS = 7
LIST_LIMIT = 5


@final
@dataclass(frozen=True)
class ActivityRow:
    """Submissions of one event within the activity window."""

    event: TrainingEvent
    recent_responses: int
    latest_submission_at: datetime


@final
@dataclass(frozen=True)
class Dashboard:
    total_events: int
    published_events: int
    total_submissions: int
    recent_submissions: int
    activity: list[ActivityRow]
    awaiting: list[EventRow]
    recent_events: list[EventRow]


def _row(event: TrainingEvent, responses: Optional[int]) -> EventRow:
    return EventRow(event=event, responses=int(responses or 0))


def load_dashboard(session: Session, clock: Clock) -> Dashboard:
    since: Final = clock.now() - timedelta(days=ACTIVITY_DAYS)
    total_events: Final = session.scalar(select(func.count()).select_from(TrainingEvent)) or 0
    published: Final = (
        session.scalar(
            select(func.count()).select_from(TrainingEvent).where(TrainingEvent.status == EventStatus.PUBLISHED),
        )
        or 0
    )
    total_submissions: Final = session.scalar(select(func.count()).select_from(FeedbackSubmission)) or 0

    window: Final = (
        select(
            FeedbackSubmission.event_id,
            func.count().label("recent"),
            func.max(FeedbackSubmission.submitted_at).label("latest"),
        )
        .where(FeedbackSubmission.submitted_at >= since)
        .group_by(FeedbackSubmission.event_id)
        .subquery()
    )
    activity: Final = [
        ActivityRow(event=event, recent_responses=int(recent), latest_submission_at=latest)
        for event, recent, latest in session.execute(
            select(TrainingEvent, window.c.recent, window.c.latest)
            .join(window, window.c.event_id == TrainingEvent.id)
            .order_by(window.c.latest.desc(), TrainingEvent.id.desc())
            .limit(LIST_LIMIT),
        )
    ]
    recent_submissions: Final = session.scalar(select(func.coalesce(func.sum(window.c.recent), 0))) or 0

    totals: Final = (
        select(FeedbackSubmission.event_id, func.count().label("responses"))
        .group_by(FeedbackSubmission.event_id)
        .subquery()
    )
    responses: Final = func.coalesce(totals.c.responses, 0)
    # Without an expected number, a published event counts as awaiting only while it has no response.
    awaiting_filter: Final = (TrainingEvent.status == EventStatus.PUBLISHED) & (
        (responses == 0)
        | (TrainingEvent.expected_participants.is_not(None) & (responses < TrainingEvent.expected_participants))
    )
    awaiting: Final = [
        _row(event, count)
        for event, count in session.execute(
            select(TrainingEvent, responses)
            .outerjoin(totals, totals.c.event_id == TrainingEvent.id)
            .where(awaiting_filter)
            .order_by(responses.asc(), TrainingEvent.published_at.asc(), TrainingEvent.id.asc())
            .limit(LIST_LIMIT),
        )
    ]
    recent: Final = [
        _row(event, count)
        for event, count in session.execute(
            select(TrainingEvent, responses)
            .outerjoin(totals, totals.c.event_id == TrainingEvent.id)
            .order_by(TrainingEvent.updated_at.desc(), TrainingEvent.id.desc())
            .limit(LIST_LIMIT),
        )
    ]
    return Dashboard(
        total_events=total_events,
        published_events=published,
        total_submissions=total_submissions,
        recent_submissions=int(recent_submissions),
        activity=activity,
        awaiting=awaiting,
        recent_events=recent,
    )
