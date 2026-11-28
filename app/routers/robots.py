"""The `robots.txt`.

Crawlers may fetch the public pages, so that they see the `X-Robots-Tag: noindex` header and the robots meta tag
and leave a publicly posted feedback link out of their index. A disallowed URL could still be listed without them.
"""

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse

ROUTER = APIRouter()

_ROBOTS_TXT = "User-agent: *\nDisallow: /admin\n"


@ROUTER.get("/robots.txt", response_class=PlainTextResponse, include_in_schema=False)
def robots_txt() -> PlainTextResponse:
    return PlainTextResponse(_ROBOTS_TXT)
