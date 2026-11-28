"""Protection against cross-site request forgery for the forms of the application."""

import hashlib
import hmac
import re
import secrets
from collections.abc import Callable
from typing import Final
from typing import Optional
from typing import TypeIs
from typing import cast

from jinja2 import Environment
from jinja2 import pass_context
from jinja2.runtime import Context
from markupsafe import Markup
from starlette.requests import HTTPConnection
from starlette.requests import Request
from starlette.responses import Response

from app.config import Settings
from app.context import SettingsDep
from app.context import get_app_context
from app.errors import CsrfTokenInvalid
from app.services.authentication import session_cookie_name

CSRF_FIELD: Final = "csrf_token"
CSRF_HEADER: Final = "x-csrf-token"

_SAFE_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
_COOKIE_PATTERN: Final = re.compile(r"^[A-Za-z0-9_-]{43}$")
_STATE_COOKIE: Final = "csrf_cookie"
_STATE_COOKIE_IS_NEW: Final = "csrf_cookie_is_new"


def csrf_cookie_name(settings: Settings) -> str:
    """The `__Host-` prefix, possible only over HTTPS, keeps subdomains from setting the cookie."""
    return "__Host-csrf" if settings.secure_cookies else "csrf"


def _cookie_from_request(connection: HTTPConnection, settings: Settings) -> Optional[str]:
    value: Final = connection.cookies.get(csrf_cookie_name(settings))
    return value if value is not None and _COOKIE_PATTERN.fullmatch(value) else None


def _expected_token(connection: HTTPConnection, settings: Settings, cookie: str) -> str:
    """Return the HMAC of the CSRF cookie and the admin session cookie, keyed with the session secret.

    A forged cross-site request can neither read the cookie nor compute the
    token. Binding the token to the session means that a CSRF cookie planted
    by someone else is of no use against a signed-in administrator.
    """
    key: Final = hashlib.sha256(b"csrf\x00" + settings.session_secret.get_secret_value().encode()).digest()
    session_cookie: Final = connection.cookies.get(session_cookie_name(settings), "")
    message: Final = f"{cookie}\x00{session_cookie}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def csrf_token(request: Request) -> str:
    """Return the token for the forms of this response, creating the CSRF cookie when it is missing.

    `render()` sends a newly created cookie with the response.
    """
    settings: Final = get_app_context(request).settings
    stored: Final[object] = getattr(request.state, _STATE_COOKIE, None)
    cookie: str
    if isinstance(stored, str):
        cookie = stored
    else:
        from_request: Final = _cookie_from_request(request, settings)
        cookie = from_request if from_request is not None else secrets.token_urlsafe(32)
        setattr(request.state, _STATE_COOKIE, cookie)
        setattr(request.state, _STATE_COOKIE_IS_NEW, from_request is None)
    return _expected_token(request, settings, cookie)


def set_new_csrf_cookie(request: Request, response: Response) -> None:
    """Send the CSRF cookie if `csrf_token()` created it while rendering this response."""
    if getattr(request.state, _STATE_COOKIE_IS_NEW, False) is not True:
        return
    settings: Final = get_app_context(request).settings
    response.set_cookie(
        csrf_cookie_name(settings),
        str(getattr(request.state, _STATE_COOKIE)),
        path="/",
        secure=settings.secure_cookies,
        httponly=True,
        samesite="lax",
    )


async def verify_csrf(request: Request, settings: SettingsDep) -> None:
    """Reject a state-changing request without a valid CSRF token. Safe methods pass unchecked.

    Use it as a route or router dependency: `dependencies=[Depends(verify_csrf)]`.
    """
    if request.method in _SAFE_METHODS:
        return
    cookie: Final = _cookie_from_request(request, settings)
    if cookie is None:
        raise CsrfTokenInvalid("the CSRF cookie is missing")
    submitted: Optional[object] = request.headers.get(CSRF_HEADER)
    if submitted is None and request.headers.get("content-type", "").startswith((
        "application/x-www-form-urlencoded",
        "multipart/form-data",
    )):
        submitted = (await request.form()).get(CSRF_FIELD)
    if not isinstance(submitted, str) or not hmac.compare_digest(
        submitted.encode(),
        _expected_token(request, settings, cookie).encode(),
    ):
        raise CsrfTokenInvalid("the CSRF token is missing or wrong")


def _is_request(value: object) -> TypeIs[Request]:
    return isinstance(value, Request)


def install_csrf(environment: Environment) -> None:
    """Add the template functions `csrf_token()` and `csrf_input()`, the hidden field for a form."""

    @pass_context
    def token_function(context: Context) -> str:
        request: Final[object] = context["request"]
        if not _is_request(request):
            raise TypeError("csrf_token() needs the request in the template context")
        return csrf_token(request)

    @pass_context
    def input_function(context: Context) -> Markup:
        return Markup('<input type="hidden" name="{}" value="{}">').format(CSRF_FIELD, token_function(context))

    # Jinja leaves `globals` unannotated, so its type is inferred from the
    # built-in globals alone and does not admit new ones.
    functions: Final = cast(dict[str, Callable[..., str]], environment.globals)
    functions.update({"csrf_token": token_function, "csrf_input": input_function})
