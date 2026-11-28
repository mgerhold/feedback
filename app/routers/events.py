"""Administration of training events: list, create, details, edit, lifecycle, duplicate, delete, notifications.

The draft questionnaire is edited with the shared questionnaire builder below
`/admin/events/{id}/questionnaire`.
"""

from typing import Annotated
from typing import Final
from typing import Optional

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import status
from fastapi.responses import HTMLResponse
from fastapi.responses import RedirectResponse
from fastapi.responses import Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.context import ClockDep
from app.context import SessionDep
from app.context import SettingsDep
from app.errors import EventNotFound
from app.errors import InvalidEventDetails
from app.errors import InvalidEventTransition
from app.errors import InvalidNotificationSettings
from app.errors import QuestionnaireNotPublishable
from app.errors import QuestionnaireTemplateNotFound
from app.models import EventStatus
from app.models import TrainingEvent
from app.routers.questionnaire_builder import BuilderTarget
from app.routers.questionnaire_builder import create_builder_router
from app.services.authentication import require_admin
from app.services.csrf import verify_csrf
from app.services.events import EventDetails
from app.services.events import EventDraftElements
from app.services.events import close_event
from app.services.events import create_event
from app.services.events import delete_event
from app.services.events import duplicate_event
from app.services.events import get_event
from app.services.events import list_events
from app.services.events import parse_event_details
from app.services.events import publish_event
from app.services.events import published_snapshot
from app.services.events import reopen_event
from app.services.events import response_count
from app.services.events import response_rate
from app.services.events import update_event_details
from app.services.flash import FlashKind
from app.services.flash import add_flash
from app.services.localization import gettext as _
from app.services.notifications import NotificationDefaults
from app.services.notifications import event_overrides
from app.services.notifications import event_policy
from app.services.notifications import last_delivered_batch
from app.services.notifications import notification_defaults
from app.services.notifications import parse_notification_form
from app.services.notifications import pending_batch
from app.services.notifications import update_event_notifications
from app.services.questionnaire_templates import list_templates
from app.services.questionnaire_templates import template_title
from app.services.tokens import format_public_token
from app.services.tokens import public_event_url
from app.templating import render

# The login check comes first, so that an expired session leads to the login
# page instead of a CSRF error.
ROUTER = APIRouter(
    prefix="/admin/events",
    dependencies=[Depends(require_admin), Depends(verify_csrf)],
    include_in_schema=False,
)

EVENTS_PATH = "/admin/events"
_DETAIL_FIELDS = (
    "title",
    "description",
    "starts_on",
    "ends_on",
    "customer_name",
    "expected_participants",
    "internal_notes",
)
_BLANK = "blank"
_NOTIFICATION_FIELDS = ("enabled", "interval_minutes", "recipients")


async def _form_data(request: Request) -> FormData:
    return await request.form()


FormDep = Annotated[FormData, Depends(_form_data)]


def _text(data: FormData, name: str) -> str:
    value: Final[object] = data.get(name)
    return value if isinstance(value, str) else ""


def _detail_fields(data: FormData) -> dict[str, str]:
    return {name: _text(data, name) for name in _DETAIL_FIELDS}


def _fields_of(details: EventDetails) -> dict[str, str]:
    return {
        "title": details.title,
        "description": details.description or "",
        "starts_on": details.starts_on.isoformat() if details.starts_on else "",
        "ends_on": details.ends_on.isoformat() if details.ends_on else "",
        "customer_name": details.customer_name or "",
        "expected_participants": str(details.expected_participants or ""),
        "internal_notes": details.internal_notes or "",
    }


def _event_path(event_id: int) -> str:
    return f"{EVENTS_PATH}/{event_id}"


def _page(request: Request, name: str, context: dict[str, object], status_code: int = 200) -> HTMLResponse:
    response: Final = render(request, name, {"active_nav": "events", **context}, status_code=status_code)
    response.headers["Cache-Control"] = "no-store"
    return response


def _redirect(
    request: Request,
    settings: SettingsDep,
    message: str,
    kind: FlashKind = "success",
    path: str = EVENTS_PATH,
) -> RedirectResponse:
    response: Final = RedirectResponse(path, status_code=status.HTTP_303_SEE_OTHER)
    add_flash(response, request, settings, kind, message)
    return response


def _event_or_404(session: Session, event_id: int) -> TrainingEvent:
    event: Final = get_event(session, event_id)
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return event


def _status_choices() -> list[tuple[str, str]]:
    return [
        (EventStatus.DRAFT.value, _("Draft")),
        (EventStatus.PUBLISHED.value, _("Published")),
        (EventStatus.CLOSED.value, _("Closed")),
    ]


def _template_choices(session: Session) -> list[tuple[str, str]]:
    return [
        (_BLANK, _("Empty questionnaire")),
        *((str(template.id), template_title(template)) for template in list_templates(session)),
    ]


def _transition_error(error: InvalidEventTransition) -> str:
    messages: Final = {
        "publish": _("Only a draft can be published."),
        "close": _("Only a published event can be closed."),
        "reopen": _("Only a closed event can be reopened."),
    }
    return messages.get(error.action, _("This change is not possible in the current status."))


def _resolve_builder(session: Session, event_id: int) -> Optional[BuilderTarget]:
    event: Final = get_event(session, event_id)
    if event is None:
        return None
    return BuilderTarget(
        container=EventDraftElements(event.id),
        path=f"{_event_path(event.id)}/questionnaire",
        title=event.title,
        back_path=_event_path(event.id),
        back_label=_("Event details"),
        active_nav="events",
        updated_at=event.updated_at,
        preview_back_label=_("Back to the event"),
        page_template="admin/events/questionnaire.html",
        locked=event.status != EventStatus.DRAFT,
        snapshot_path=f"{_event_path(event.id)}/published-questionnaire",
        context={"event": event},
    )


@ROUTER.get("", response_class=HTMLResponse)
def event_list(
    request: Request,
    session: SessionDep,
    q: str = "",
    status_filter: Annotated[str, Query(alias="status")] = "",
) -> HTMLResponse:
    selected: Final = next((value for value in EventStatus if value.value == status_filter), None)
    return _page(
        request,
        "admin/events/list.html",
        {
            "rows": list_events(session, q, selected),
            "search": q.strip(),
            "selected_status": selected.value if selected else "",
            "status_choices": _status_choices(),
            "filtered": bool(q.strip() or selected),
        },
    )


def _new_page(
    request: Request,
    session: Session,
    fields: dict[str, str],
    template: str,
    errors: dict[str, str],
    status_code: int = 200,
) -> HTMLResponse:
    return _page(
        request,
        "admin/events/new.html",
        {
            "fields": fields,
            "errors": errors,
            "template_choices": _template_choices(session),
            "selected_template": template,
        },
        status_code,
    )


@ROUTER.get("/new", response_class=HTMLResponse)
def new_event_form(request: Request, session: SessionDep, template: str = "") -> HTMLResponse:
    return _new_page(request, session, dict.fromkeys(_DETAIL_FIELDS, ""), template or _BLANK, {})


@ROUTER.post("/new", response_class=HTMLResponse)
def create_training_event(
    request: Request,
    session: SessionDep,
    clock: ClockDep,
    settings: SettingsDep,
    data: FormDep,
) -> Response:
    fields: Final = _detail_fields(data)
    template: Final = _text(data, "template") or _BLANK
    errors: Final[dict[str, str]] = {}
    template_id: Optional[int] = None
    if template != _BLANK:
        if template.isascii() and template.isdigit():
            template_id = int(template)
        else:
            errors["template"] = _("Choose a questionnaire template.")
    details: Optional[EventDetails] = None
    try:
        details = parse_event_details(fields)
    except InvalidEventDetails as error:
        errors.update(error.errors)
    if details is None or errors:
        return _new_page(request, session, fields, template, errors, status.HTTP_422_UNPROCESSABLE_CONTENT)
    try:
        event: Final = create_event(session, clock, details, template_id)
    except QuestionnaireTemplateNotFound:
        errors["template"] = _("Choose a questionnaire template.")
        return _new_page(request, session, fields, template, errors, status.HTTP_422_UNPROCESSABLE_CONTENT)
    return _redirect(request, settings, _("The event was created."), path=_event_path(event.id))


def _enabled_choices(defaults: NotificationDefaults) -> list[tuple[str, str]]:
    default_label: Final = _("Default (on)") if defaults.enabled else _("Default (off)")
    return [("default", default_label), ("on", _("On")), ("off", _("Off"))]


def _detail_page(
    request: Request,
    session: Session,
    settings: SettingsDep,
    event: TrainingEvent,
    notification_fields: Optional[dict[str, str]] = None,
    notification_errors: Optional[dict[str, str]] = None,
    status_code: int = 200,
) -> HTMLResponse:
    responses: Final = response_count(session, event.id)
    snapshot: Final = published_snapshot(event)
    defaults: Final = notification_defaults(session, settings)
    return _page(
        request,
        "admin/events/detail.html",
        {
            "event": event,
            "responses": responses,
            "rate": response_rate(responses, event.expected_participants),
            "question_count": len(snapshot.questions) if snapshot else None,
            "public_url": (
                public_event_url(settings.public_base_url, event.slug, event.public_token)
                if event.status != EventStatus.DRAFT
                else None
            ),
            "formatted_token": format_public_token(event.public_token),
            "notification_defaults": defaults,
            "notification_policy": event_policy(event, defaults),
            "notification_fields": notification_fields or event_overrides(event).form_fields(),
            "notification_errors": notification_errors or {},
            "notification_enabled_choices": _enabled_choices(defaults),
            "pending_notification": pending_batch(session, event.id),
            "last_notification": last_delivered_batch(session, event.id),
        },
        status_code,
    )


@ROUTER.get("/{event_id:int}", response_class=HTMLResponse)
def event_detail(request: Request, session: SessionDep, settings: SettingsDep, event_id: int) -> HTMLResponse:
    return _detail_page(request, session, settings, _event_or_404(session, event_id))


@ROUTER.post("/{event_id:int}/notifications", response_class=HTMLResponse)
def update_notifications(
    request: Request,
    session: SessionDep,
    clock: ClockDep,
    settings: SettingsDep,
    event_id: int,
    data: FormDep,
) -> Response:
    event: Final = _event_or_404(session, event_id)
    fields: Final = {name: _text(data, name) for name in _NOTIFICATION_FIELDS}
    try:
        update_event_notifications(session, clock, event_id, parse_notification_form(fields))
    except InvalidNotificationSettings as error:
        return _detail_page(
            request,
            session,
            settings,
            event,
            fields,
            error.errors,
            status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except EventNotFound:  # pragma: no cover - deleted after the check above
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    return _redirect(request, settings, _("The notification settings were saved."), path=_event_path(event_id))


def _edit_page(
    request: Request,
    event: TrainingEvent,
    fields: dict[str, str],
    errors: dict[str, str],
    status_code: int = 200,
) -> HTMLResponse:
    return _page(request, "admin/events/edit.html", {"event": event, "fields": fields, "errors": errors}, status_code)


@ROUTER.get("/{event_id:int}/edit", response_class=HTMLResponse)
def edit_event_form(request: Request, session: SessionDep, event_id: int) -> HTMLResponse:
    event: Final = _event_or_404(session, event_id)
    return _edit_page(request, event, _fields_of(EventDetails.of(event)), {})


@ROUTER.post("/{event_id:int}/edit", response_class=HTMLResponse)
def update_training_event(
    request: Request,
    session: SessionDep,
    clock: ClockDep,
    settings: SettingsDep,
    event_id: int,
    data: FormDep,
) -> Response:
    event: Final = _event_or_404(session, event_id)
    fields: Final = _detail_fields(data)
    try:
        update_event_details(session, clock, event_id, parse_event_details(fields))
    except InvalidEventDetails as error:
        return _edit_page(request, event, fields, error.errors, status.HTTP_422_UNPROCESSABLE_CONTENT)
    except EventNotFound:  # pragma: no cover - deleted after the check above
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    return _redirect(request, settings, _("The event details were saved."), path=_event_path(event_id))


@ROUTER.get("/{event_id:int}/publish", response_class=HTMLResponse)
def publish_form(request: Request, session: SessionDep, settings: SettingsDep, event_id: int) -> Response:
    event: Final = _event_or_404(session, event_id)
    if event.status != EventStatus.DRAFT:
        return _redirect(request, settings, _("Only a draft can be published."), "warning", _event_path(event_id))
    return _page(request, "admin/events/publish.html", {"event": event})


@ROUTER.post("/{event_id:int}/publish")
def publish(request: Request, session: SessionDep, clock: ClockDep, settings: SettingsDep, event_id: int) -> Response:
    path: Final = _event_path(event_id)
    try:
        _published = publish_event(session, clock, event_id)
    except EventNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    except InvalidEventTransition as error:
        return _redirect(request, settings, _transition_error(error), "warning", path)
    except QuestionnaireNotPublishable as error:
        return _redirect(request, settings, str(error), "error", path)
    return _redirect(request, settings, _("The event was published. Participants can now give feedback."), path=path)


@ROUTER.post("/{event_id:int}/close")
def close(request: Request, session: SessionDep, clock: ClockDep, settings: SettingsDep, event_id: int) -> Response:
    path: Final = _event_path(event_id)
    try:
        close_event(session, clock, event_id)
    except EventNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    except InvalidEventTransition as error:
        return _redirect(request, settings, _transition_error(error), "warning", path)
    return _redirect(request, settings, _("The event was closed. New feedback is no longer accepted."), path=path)


@ROUTER.post("/{event_id:int}/reopen")
def reopen(request: Request, session: SessionDep, clock: ClockDep, settings: SettingsDep, event_id: int) -> Response:
    path: Final = _event_path(event_id)
    try:
        reopen_event(session, clock, event_id)
    except EventNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    except InvalidEventTransition as error:
        return _redirect(request, settings, _transition_error(error), "warning", path)
    return _redirect(request, settings, _("The event was reopened. Participants can give feedback again."), path=path)


@ROUTER.post("/{event_id:int}/duplicate")
def duplicate(request: Request, session: SessionDep, clock: ClockDep, settings: SettingsDep, event_id: int) -> Response:
    try:
        copy: Final = duplicate_event(session, clock, event_id)
    except EventNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    return _redirect(
        request,
        settings,
        _("The event was duplicated. The copy is a draft with a new public link and no feedback."),
        path=_event_path(copy.id),
    )


def _delete_page(
    request: Request,
    session: Session,
    event: TrainingEvent,
    error: Optional[str],
    status_code: int = 200,
) -> HTMLResponse:
    return _page(
        request,
        "admin/events/delete.html",
        {"event": event, "responses": response_count(session, event.id), "error": error},
        status_code,
    )


@ROUTER.get("/{event_id:int}/delete", response_class=HTMLResponse)
def delete_event_form(request: Request, session: SessionDep, event_id: int) -> HTMLResponse:
    return _delete_page(request, session, _event_or_404(session, event_id), None)


@ROUTER.post("/{event_id:int}/delete", response_class=HTMLResponse)
def delete_training_event(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    event_id: int,
    data: FormDep,
) -> Response:
    event: Final = _event_or_404(session, event_id)
    if _text(data, "confirm") != "yes":
        return _delete_page(
            request,
            session,
            event,
            _("Confirm that the event and all its feedback will be deleted permanently."),
            status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    try:
        delete_event(session, event_id)
    except EventNotFound:  # pragma: no cover - deleted after the check above
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    return _redirect(request, settings, _("The event and its feedback were deleted."))


@ROUTER.get("/{event_id:int}/published-questionnaire", response_class=HTMLResponse)
def published_questionnaire(request: Request, session: SessionDep, event_id: int) -> HTMLResponse:
    event: Final = _event_or_404(session, event_id)
    snapshot: Final = published_snapshot(event)
    if snapshot is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return _page(request, "admin/events/snapshot.html", {"event": event, "elements": snapshot.elements})


# The builder routes for drafts: /admin/events/{container_id}/questionnaire, .../add, .../preview, and so on.
ROUTER.include_router(create_builder_router("/{container_id:int}/questionnaire", _resolve_builder))
