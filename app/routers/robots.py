"""The `robots.txt` that asks search engines to stay away from the whole site."""

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse

ROUTER = APIRouter()

_ROBOTS_TXT = "User-agent: *\nDisallow: /\n"


@ROUTER.get("/robots.txt", response_class=PlainTextResponse, include_in_schema=False)
def robots_txt() -> PlainTextResponse:
    return PlainTextResponse(_ROBOTS_TXT)
