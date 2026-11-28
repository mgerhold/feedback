"""Downloads of an event’s feedback as CSV and JSON (formats in `app/services/exports.py`)."""

import json
from typing import Final

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import status
from fastapi.responses import Response

from app.context import ClockDep
from app.context import SessionDep
from app.models import EventStatus
from app.models import TrainingEvent
from app.schemas.questionnaire import Questionnaire
from app.services.authentication import require_admin
from app.services.events import get_event
from app.services.events import published_snapshot
from app.services.exports import export_csv
from app.services.exports import export_filename
from app.services.exports import export_json

ROUTER: Final = APIRouter(
    prefix="/admin/events",
    dependencies=[Depends(require_admin)],
    include_in_schema=False,
)


def _exported_event(session: SessionDep, event_id: int) -> tuple[TrainingEvent, Questionnaire]:
    """Return the event and its snapshot; drafts have no feedback, so they are not found."""
    event: Final = get_event(session, event_id)
    snapshot: Final = published_snapshot(event) if event is not None else None
    if event is None or event.status == EventStatus.DRAFT or snapshot is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return event, snapshot


def _download(content: str, media_type: str, filename: str) -> Response:
    response: Final = Response(content.encode("utf-8"), media_type=media_type)
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@ROUTER.get("/{event_id:int}/export.csv")
def export_event_csv(session: SessionDep, clock: ClockDep, event_id: int) -> Response:
    event, snapshot = _exported_event(session, event_id)
    return _download(
        export_csv(session, event, snapshot),
        "text/csv; charset=utf-8",
        export_filename(event, clock.now(), "csv"),
    )


@ROUTER.get("/{event_id:int}/export.json")
def export_event_json(session: SessionDep, clock: ClockDep, event_id: int) -> Response:
    event, snapshot = _exported_event(session, event_id)
    now: Final = clock.now()
    content: Final = json.dumps(export_json(session, event, snapshot, now), ensure_ascii=False, indent=2)
    return _download(content, "application/json", export_filename(event, now, "json"))
