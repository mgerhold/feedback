"""One-time messages that survive a redirect, kept in a signed cookie.

A route that redirects after a successful POST calls `add_flash()` on the
redirect response. The next page rendered with `render()` shows the messages
(the template variable `flashes`) and deletes the cookie. The cookie is
signed with the session secret, so a visitor cannot make the application
show text of their choice.
"""

import base64
import binascii
import hashlib
import hmac
import json
from typing import Final
from typing import Literal
from typing import cast

from starlette.requests import Request
from starlette.responses import Response

from app.config import Settings

type FlashKind = Literal["info", "success", "warning", "error"]
type Flash = tuple[str, str]

_MAX_MESSAGES = 5
_MAX_AGE_SECONDS = 300
_KINDS: Final = frozenset({"info", "success", "warning", "error"})


def flash_cookie_name(settings: Settings) -> str:
    return "__Host-flash" if settings.secure_cookies else "flash"


def _sign(settings: Settings, payload: str) -> str:
    key: Final = hashlib.sha256(b"flash\x00" + settings.session_secret.get_secret_value().encode()).digest()
    return hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()


def _decode(settings: Settings, value: str) -> list[Flash]:
    payload, _separator, signature = value.rpartition(".")
    if not hmac.compare_digest(signature.encode(), _sign(settings, payload).encode()):
        return []
    try:
        data: Final[object] = json.loads(base64.urlsafe_b64decode(payload.encode()))
    except (binascii.Error, ValueError):
        return []
    if not isinstance(data, list):
        return []
    result: Final[list[Flash]] = []
    for entry in cast(list[object], data):
        if isinstance(entry, list) and all(isinstance(part, str) for part in cast(list[object], entry)):
            parts = cast(list[str], entry)
            if len(parts) == 2 and parts[0] in _KINDS:  # noqa: PLR2004
                result.append((parts[0], parts[1]))
    return result[:_MAX_MESSAGES]


def read_flashes(request: Request, settings: Settings) -> list[Flash]:
    """Return the `(kind, text)` messages in the request's flash cookie; empty when it is missing or forged."""
    value: Final = request.cookies.get(flash_cookie_name(settings))
    return _decode(settings, value) if value else []


def add_flash(response: Response, request: Request, settings: Settings, kind: FlashKind, message: str) -> None:
    """Show `message` on the next page. Call it on a redirect response, with the message already translated."""
    messages: Final = [*read_flashes(request, settings), (kind, message)][-_MAX_MESSAGES:]
    payload: Final = base64.urlsafe_b64encode(json.dumps(messages).encode()).decode()
    response.set_cookie(
        flash_cookie_name(settings),
        f"{payload}.{_sign(settings, payload)}",
        max_age=_MAX_AGE_SECONDS,
        path="/",
        secure=settings.secure_cookies,
        httponly=True,
        samesite="lax",
    )


def clear_flashes(request: Request, response: Response, settings: Settings) -> None:
    """Delete the flash cookie after its messages were shown."""
    name: Final = flash_cookie_name(settings)
    if name in request.cookies:
        response.delete_cookie(name, path="/", secure=settings.secure_cookies, httponly=True, samesite="lax")
