"""Switching the interface language."""

from typing import Annotated
from typing import Final
from urllib.parse import urlsplit

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import status
from fastapi.responses import RedirectResponse

from app.context import SettingsDep
from app.errors import CsrfTokenInvalid
from app.services.localization import LANGUAGE_COOKIE
from app.services.localization import as_language

ROUTER = APIRouter()

_COOKIE_MAX_AGE_SECONDS = 365 * 24 * 60 * 60


def local_redirect_target(value: str) -> str:
    """Return the value if it is a path on this site, otherwise `/`.

    Anything that a browser could resolve to another host is rejected: absolute URLs,
    protocol-relative URLs (`//host`), backslashes, and control characters.
    """
    if not value.startswith("/") or value.startswith("//"):
        return "/"
    if "\\" in value or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        return "/"
    return value


def _language_response(code: str, next_path: str, secure: bool) -> RedirectResponse:
    language: Final = as_language(code)
    if language is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    response: Final = RedirectResponse(local_redirect_target(next_path), status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        LANGUAGE_COOKIE,
        language,
        max_age=_COOKIE_MAX_AGE_SECONDS,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )
    return response


@ROUTER.get("/language/{code}", include_in_schema=False)
def switch_language(
    code: str,
    settings: SettingsDep,
    next_path: Annotated[str, Query(alias="next", max_length=2048)] = "/",
) -> RedirectResponse:
    return _language_response(code, next_path, settings.secure_cookies)


def _origin_of(url: str) -> tuple[str, str]:
    parts: Final = urlsplit(url)
    return parts.scheme.lower(), parts.netloc.lower()


def _same_origin(request: Request, settings: SettingsDep) -> None:
    """Reject a cross-site form post by its `Sec-Fetch-Site` and `Origin` headers.

    `Origin` is compared with the origin of `PUBLIC_BASE_URL`; the `Host` header is not trusted, because behind the
    bundled Nginx it has no port.

    Because the app sends `Referrer-Policy: no-referrer`, Chromium sends `Origin: null` with these posts, so
    `Sec-Fetch-Site` decides first: `same-origin` and `none` (typed by the user) are accepted, `same-site` and
    `cross-site` are rejected. Without `Sec-Fetch-Site` (older browsers, scripts), a missing or `null` origin is
    accepted and any other origin must match.

    The header form has no CSRF token, so that pages without other forms set no CSRF cookie and identical pages
    stay identical. The worst a forged switch could do is change the display language.
    """
    fetch_site: Final = request.headers.get("sec-fetch-site")
    if fetch_site is not None:
        if fetch_site.lower() not in {"same-origin", "none"}:
            raise CsrfTokenInvalid("the language form was posted from another site")
        return
    origin: Final = request.headers.get("origin")
    if origin is None or origin.strip().lower() == "null":
        return
    if _origin_of(origin) != _origin_of(settings.public_base_url):
        raise CsrfTokenInvalid("the language form was posted from another site")


@ROUTER.post("/language/{code}", include_in_schema=False, dependencies=[Depends(_same_origin)])
def switch_language_by_form(
    code: str,
    settings: SettingsDep,
    next_path: Annotated[str, Form(alias="next", max_length=2048)] = "/",
) -> RedirectResponse:
    """Switch the language from the header form. The return path is in the body, so that the access token
    of a public feedback page does not end up in the query of another URL and in its logs."""
    return _language_response(code, next_path, settings.secure_cookies)
