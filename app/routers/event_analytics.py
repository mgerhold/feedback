"""Analytics of an event, its print view, and the individual submissions (administrators only)."""

from typing import Annotated
from typing import Final

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import status
from fastapi.responses import HTMLResponse

from app.context import ClockDep
from app.context import SessionDep
from app.models import EventStatus
from app.models import TrainingEvent
from app.schemas.questionnaire import Questionnaire
from app.services import analytics_view
from app.services.analytics import event_analytics
from app.services.authentication import require_admin
from app.services.events import get_event
from app.services.events import published_snapshot
from app.services.submission_browser import get_submission_detail
from app.services.submission_browser import list_submissions
from app.templating import render

ROUTER = APIRouter(
    prefix="/admin/events",
    dependencies=[Depends(require_admin)],
    include_in_schema=False,
)

_HELPERS = {
    "percent_text": analytics_view.percent_text,
    "mean_text": analytics_view.mean_text,
    "option_label": analytics_view.option_label,
    "scale_value_label": analytics_view.scale_value_label,
    "scale_chart": analytics_view.scale_chart,
    "options_chart": analytics_view.options_chart,
    "comparison_chart": analytics_view.comparison_chart,
    "bar_chart_svg": analytics_view.bar_chart_svg,
    "matrix_chart_svg": analytics_view.matrix_chart_svg,
}


def _feedback_event(session: SessionDep, event_id: int) -> tuple[TrainingEvent, Questionnaire]:
    """Return the event and its snapshot; drafts have no feedback, so they are not found."""
    event: Final = get_event(session, event_id)
    snapshot: Final = published_snapshot(event) if event is not None else None
    if event is None or event.status == EventStatus.DRAFT or snapshot is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return event, snapshot


def _page(request: Request, name: str, context: dict[str, object]) -> HTMLResponse:
    response: Final = render(request, name, {"active_nav": "events", **_HELPERS, **context})
    response.headers["Cache-Control"] = "no-store"
    return response


@ROUTER.get("/{event_id:int}/analytics", response_class=HTMLResponse)
def analytics_page(request: Request, session: SessionDep, event_id: int) -> HTMLResponse:
    event, _snapshot = _feedback_event(session, event_id)
    return _page(request, "admin/events/analytics.html", {"event": event, "analytics": event_analytics(session, event)})


@ROUTER.get("/{event_id:int}/analytics/print", response_class=HTMLResponse)
def analytics_print_page(request: Request, session: SessionDep, clock: ClockDep, event_id: int) -> HTMLResponse:
    event, _snapshot = _feedback_event(session, event_id)
    return _page(
        request,
        "admin/events/analytics_print.html",
        {"event": event, "analytics": event_analytics(session, event), "generated_at": clock.now()},
    )


@ROUTER.get("/{event_id:int}/submissions", response_class=HTMLResponse)
def submissions_page(
    request: Request,
    session: SessionDep,
    event_id: int,
    page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
) -> HTMLResponse:
    event, _snapshot = _feedback_event(session, event_id)
    return _page(
        request,
        "admin/events/submissions.html",
        {"event": event, "submissions": list_submissions(session, event.id, page)},
    )


@ROUTER.get("/{event_id:int}/submissions/{submission_id:int}", response_class=HTMLResponse)
def submission_page(request: Request, session: SessionDep, event_id: int, submission_id: int) -> HTMLResponse:
    event, snapshot = _feedback_event(session, event_id)
    submission: Final = get_submission_detail(session, event.id, submission_id)
    if submission is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return _page(
        request,
        "admin/events/submission.html",
        {"event": event, "snapshot": snapshot, "submission": submission},
    )
