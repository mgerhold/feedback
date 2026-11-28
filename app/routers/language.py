"""Switching the interface language."""

from typing import Annotated
from typing import Final

from fastapi import APIRouter
from fastapi import HTTPException
from fastapi import Query
from fastapi import status
from fastapi.responses import RedirectResponse

from app.context import SettingsDep
from app.services.localization import LANGUAGE_COOKIE
from app.services.localization import as_language

ROUTER: Final = APIRouter()

_COOKIE_MAX_AGE_SECONDS: Final = 365 * 24 * 60 * 60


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


@ROUTER.get("/language/{code}", include_in_schema=False)
def switch_language(
    code: str,
    settings: SettingsDep,
    next_path: Annotated[str, Query(alias="next", max_length=2048)] = "/",
) -> RedirectResponse:
    language: Final = as_language(code)
    if language is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    response: Final = RedirectResponse(local_redirect_target(next_path), status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        LANGUAGE_COOKIE,
        language,
        max_age=_COOKIE_MAX_AGE_SECONDS,
        path="/",
        secure=settings.secure_cookies,
        httponly=True,
        samesite="lax",
    )
    return response
