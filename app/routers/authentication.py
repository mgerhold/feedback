"""Login and logout of administrators."""

import logging
from typing import Annotated
from typing import Final
from typing import Optional

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import Request
from fastapi import status
from fastapi.responses import HTMLResponse
from fastapi.responses import RedirectResponse
from fastapi.responses import Response

from app.context import ClockDep
from app.context import LoginRateLimiterDep
from app.context import SessionDep
from app.context import SettingsDep
from app.errors import LoginRateLimited
from app.services.authentication import LOGIN_PATH
from app.services.authentication import MAX_PASSWORD_LENGTH
from app.services.authentication import MAX_USERNAME_LENGTH
from app.services.authentication import OptionalAdminDep
from app.services.authentication import delete_session_cookie
from app.services.authentication import log_in
from app.services.authentication import log_out
from app.services.authentication import safe_next_path
from app.services.authentication import session_token
from app.services.authentication import set_session_cookie
from app.services.csrf import verify_csrf
from app.services.localization import gettext as _
from app.services.localization import ngettext
from app.services.rate_limiting import client_address
from app.templating import render

ROUTER: Final = APIRouter(dependencies=[Depends(verify_csrf)])

_LOGGER: Final = logging.getLogger(__name__)


def _login_page(
    request: Request,
    next_path: str,
    username: str = "",
    error: Optional[str] = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    response: Final = render(
        request,
        "admin/login.html",
        {
            "next_path": next_path,
            "username": username,
            "error": error,
            "max_username_length": MAX_USERNAME_LENGTH,
            "max_password_length": MAX_PASSWORD_LENGTH,
        },
        status_code=status_code,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@ROUTER.get(LOGIN_PATH, response_class=HTMLResponse, include_in_schema=False)
def login_form(request: Request, admin: OptionalAdminDep, next: Optional[str] = None) -> Response:
    next_path: Final = safe_next_path(next)
    if admin is not None:
        return RedirectResponse(next_path, status_code=status.HTTP_303_SEE_OTHER)
    return _login_page(request, next_path)


@ROUTER.post(LOGIN_PATH, response_class=HTMLResponse, include_in_schema=False)
def login(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    clock: ClockDep,
    limiter: LoginRateLimiterDep,
    username: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    next: Annotated[str, Form()] = "",
) -> Response:
    next_path: Final = safe_next_path(next)
    address: Final = client_address(request, settings.trusted_proxy_count)
    shown_username: Final = username.strip()[:MAX_USERNAME_LENGTH]
    try:
        limiter.check(address, username)
    except LoginRateLimited as error:
        _LOGGER.warning("refused a login attempt after too many failed attempts")
        minutes: Final = -(-error.retry_after_seconds // 60)
        message: Final = ngettext(
            "Too many failed sign-in attempts. Please try again in %(minutes)d minute.",
            "Too many failed sign-in attempts. Please try again in %(minutes)d minutes.",
            minutes,
        ) % {"minutes": minutes}
        response: Final = _login_page(request, next_path, shown_username, message, status.HTTP_429_TOO_MANY_REQUESTS)
        response.headers["Retry-After"] = str(error.retry_after_seconds)
        return response
    token: Final = log_in(session, clock, settings, username, password, session_token(request, settings))
    if token is None:
        limiter.record_failure(address, username)
        return _login_page(
            request,
            next_path,
            shown_username,
            _("The username or the password is wrong."),
            status.HTTP_400_BAD_REQUEST,
        )
    limiter.record_success(address, username)
    _LOGGER.info("an administrator signed in")
    redirect: Final = RedirectResponse(next_path, status_code=status.HTTP_303_SEE_OTHER)
    set_session_cookie(redirect, settings, token)
    return redirect


@ROUTER.post("/admin/logout", include_in_schema=False)
def logout(request: Request, session: SessionDep, settings: SettingsDep) -> Response:
    token: Final = session_token(request, settings)
    if token is not None:
        log_out(session, token)
    response: Final = RedirectResponse(LOGIN_PATH, status_code=status.HTTP_303_SEE_OTHER)
    delete_session_cookie(response, settings)
    return response
