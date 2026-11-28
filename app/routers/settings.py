"""Administration settings: email notification defaults, the email language, and the test email."""

from typing import Annotated
from typing import Final
from typing import Optional

from fastapi import APIRouter
from fastapi import Depends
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
from app.context import get_app_context
from app.errors import EmailDeliveryFailed
from app.errors import EmailNotConfigured
from app.errors import InvalidNotificationSettings
from app.services.authentication import AdminDep
from app.services.authentication import require_admin
from app.services.authentication import set_preferred_language
from app.services.csrf import verify_csrf
from app.services.flash import FlashKind
from app.services.flash import add_flash
from app.services.localization import as_language
from app.services.localization import gettext as _
from app.services.localization import use_language
from app.services.notifications import NotificationDefaults
from app.services.notifications import global_overrides
from app.services.notifications import notification_defaults
from app.services.notifications import parse_notification_form
from app.services.notifications import parse_recipients
from app.services.notifications import send_test_email
from app.services.notifications import update_notification_settings
from app.templating import render

ROUTER = APIRouter(
    prefix="/admin/settings",
    dependencies=[Depends(require_admin), Depends(verify_csrf)],
    include_in_schema=False,
)

SETTINGS_PATH = "/admin/settings"
_NOTIFICATION_FIELDS = ("enabled", "interval_minutes", "recipients")


async def _form_data(request: Request) -> FormData:
    return await request.form()


FormDep = Annotated[FormData, Depends(_form_data)]


def _text(data: FormData, name: str) -> str:
    value: Final[object] = data.get(name)
    return value if isinstance(value, str) else ""


def _enabled_choices(defaults: NotificationDefaults) -> list[tuple[str, str]]:
    default_label: Final = _("Default (on)") if defaults.enabled else _("Default (off)")
    return [("default", default_label), ("on", _("On")), ("off", _("Off"))]


def _page(
    request: Request,
    session: Session,
    settings: SettingsDep,
    admin: AdminDep,
    fields: Optional[dict[str, str]] = None,
    errors: Optional[dict[str, str]] = None,
    status_code: int = 200,
) -> HTMLResponse:
    defaults: Final = notification_defaults(session, settings)
    overrides: Final = global_overrides(session)
    response: Final = render(
        request,
        "admin/settings.html",
        {
            "active_nav": "settings",
            "settings": settings,
            "defaults": defaults,
            "overridden": {
                "enabled": overrides.enabled is not None,
                "interval_minutes": overrides.interval_minutes is not None,
                "recipients": overrides.recipients is not None,
            },
            "notification_fields": fields or overrides.form_fields(),
            "notification_errors": errors or {},
            "notification_enabled_choices": _enabled_choices(defaults),
            "language_choices": [("en", "English"), ("de", "Deutsch")],
            "preferred_language": admin.preferred_language,
        },
        status_code,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def _redirect(request: Request, settings: SettingsDep, message: str, kind: FlashKind = "success") -> RedirectResponse:
    response: Final = RedirectResponse(SETTINGS_PATH, status_code=status.HTTP_303_SEE_OTHER)
    add_flash(response, request, settings, kind, message)
    return response


@ROUTER.get("", response_class=HTMLResponse)
def settings_page(request: Request, session: SessionDep, settings: SettingsDep, admin: AdminDep) -> HTMLResponse:
    return _page(request, session, settings, admin)


@ROUTER.post("/notifications", response_class=HTMLResponse)
def save_notifications(
    request: Request,
    session: SessionDep,
    clock: ClockDep,
    settings: SettingsDep,
    admin: AdminDep,
    data: FormDep,
) -> Response:
    fields: Final = {name: _text(data, name) for name in _NOTIFICATION_FIELDS}
    try:
        update_notification_settings(session, clock, parse_notification_form(fields))
    except InvalidNotificationSettings as error:
        return _page(
            request,
            session,
            settings,
            admin,
            fields,
            error.errors,
            status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return _redirect(request, settings, _("The notification settings were saved."))


@ROUTER.post("/language")
def save_language(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    admin: AdminDep,
    data: FormDep,
) -> Response:
    language: Final = as_language(_text(data, "language"))
    if language is None:
        return _redirect(request, settings, _("Choose one of the options."), "error")
    set_preferred_language(session, admin.id, language)
    return _redirect(request, settings, _("The email language was saved."))


@ROUTER.post("/test-email")
async def test_email(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    admin: AdminDep,
    data: FormDep,
) -> Response:
    if not settings.email_enabled:
        return _redirect(request, settings, _("Email is not configured for this application."), "warning")
    entered: Final = _text(data, "test_recipient").strip()
    try:
        recipients: Final = (
            parse_recipients(entered) if entered else notification_defaults(session, settings).recipients
        )
    except InvalidNotificationSettings as error:
        return _redirect(request, settings, error.errors["recipients"], "error")
    if not recipients:
        return _redirect(
            request, settings, _("There is no recipient. Enter an address or set up recipients."), "warning"
        )
    # The email is written in the language the administrator chose for emails.
    language: Final = as_language(admin.preferred_language) or settings.default_language
    try:
        with use_language(language):
            await send_test_email(get_app_context(request), recipients)
    except EmailNotConfigured:  # pragma: no cover - checked above
        return _redirect(request, settings, _("Email is not configured for this application."), "warning")
    except EmailDeliveryFailed as error:
        return _redirect(
            request,
            settings,
            _("The test email could not be sent: %(error)s") % {"error": error},
            "error",
        )
    return _redirect(request, settings, _("The test email was sent."))
