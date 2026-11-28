"""Sharing of an event’s public link: QR code images and the presentation view."""

from typing import Annotated
from typing import Final

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import status
from fastapi.responses import HTMLResponse
from fastapi.responses import Response

from app.context import SessionDep
from app.context import SettingsDep
from app.models import EventStatus
from app.models import TrainingEvent
from app.services.authentication import require_admin
from app.services.events import get_event
from app.services.qr_codes import qr_png
from app.services.qr_codes import qr_svg
from app.services.tokens import format_public_token
from app.services.tokens import public_event_url
from app.templating import render

ROUTER = APIRouter(
    prefix="/admin/events",
    dependencies=[Depends(require_admin)],
    include_in_schema=False,
)


def _shared_event(session: SessionDep, event_id: int) -> TrainingEvent:
    """Return the event; drafts have no public URL, so they are not found."""
    event: Final = get_event(session, event_id)
    if event is None or event.status == EventStatus.DRAFT:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return event


def _image(content: str | bytes, media_type: str, event: TrainingEvent, extension: str, download: bool) -> Response:
    response: Final = Response(content, media_type=media_type)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if download:
        response.headers["Content-Disposition"] = f'attachment; filename="feedback-{event.slug}.{extension}"'
    return response


@ROUTER.get("/{event_id:int}/qr.svg")
def qr_svg_image(
    session: SessionDep,
    settings: SettingsDep,
    event_id: int,
    download: Annotated[bool, Query()] = False,
) -> Response:
    event: Final = _shared_event(session, event_id)
    url: Final = public_event_url(settings.public_base_url, event.slug, event.public_token)
    return _image(qr_svg(url), "image/svg+xml", event, "svg", download)


@ROUTER.get("/{event_id:int}/qr.png")
def qr_png_image(
    session: SessionDep,
    settings: SettingsDep,
    event_id: int,
    download: Annotated[bool, Query()] = False,
) -> Response:
    event: Final = _shared_event(session, event_id)
    url: Final = public_event_url(settings.public_base_url, event.slug, event.public_token)
    return _image(qr_png(url), "image/png", event, "png", download)


@ROUTER.get("/{event_id:int}/present")
def present(request: Request, session: SessionDep, settings: SettingsDep, event_id: int) -> HTMLResponse:
    event: Final = _shared_event(session, event_id)
    base: Final = settings.public_base_url.rstrip("/")
    response: Final = render(
        request,
        "admin/events/present.html",
        {
            "event": event,
            "url_prefix": f"{base}/e/{event.slug}/",
            "formatted_token": format_public_token(event.public_token),
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response
