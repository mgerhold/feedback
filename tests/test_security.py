import re
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient
from starlette.types import Receive
from starlette.types import Scope
from starlette.types import Send

from app.config import Settings
from app.context import app_context
from app.security import CONTENT_SECURITY_POLICY
from app.security import RequestBodyLimitMiddleware
from app.services.localization import use_language
from app.templating import render
from tests.helpers import ManualClock
from tests.helpers import make_settings

_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "app" / "templates"
_LIMIT = 16 * 1024


def _create_app(settings: Settings, clock: ManualClock) -> FastAPI:
    from app.main import create_app  # Imported late, as in `conftest.py`.

    return create_app(settings, clock)


@pytest.fixture
def limited_app(database_path: Path, clock: ManualClock) -> Iterator[FastAPI]:
    application: Final = _create_app(make_settings(database_path, max_request_body_bytes=_LIMIT), clock)

    @application.post("/echo-length")
    async def echo_length(request: Request) -> PlainTextResponse:
        return PlainTextResponse(str(len(await request.body())))

    yield application
    app_context(application).engine.dispose()


def test_security_headers_on_every_response(client: TestClient) -> None:
    for path in ("/", "/does-not-exist", "/static/css/base.css", "/healthz"):
        headers = client.get(path).headers
        assert headers["content-security-policy"] == CONTENT_SECURITY_POLICY
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert headers["referrer-policy"] == "no-referrer"
        assert "camera=()" in headers["permissions-policy"]
        assert headers["cross-origin-opener-policy"] == "same-origin"
        assert headers["cross-origin-resource-policy"] == "same-origin"
        assert headers["x-robots-tag"] == "noindex, nofollow"


def test_content_security_policy_is_restrictive() -> None:
    directives: Final[dict[str, str]] = {}
    for part in CONTENT_SECURITY_POLICY.split(";"):
        name, _, value = part.strip().partition(" ")
        directives[name] = value
    assert directives["default-src"] == "'none'"
    assert directives["script-src"] == "'self'"
    assert directives["style-src"] == "'self'"
    assert directives["img-src"] == "'self' data:"
    assert directives["connect-src"] == "'self'"
    assert directives["form-action"] == "'self'"
    assert directives["frame-ancestors"] == "'none'"
    assert directives["base-uri"] == "'none'"
    assert "unsafe" not in CONTENT_SECURITY_POLICY


def test_hsts_only_with_https_base_url(client: TestClient, database_path: Path, clock: ManualClock) -> None:
    assert client.get("/").headers["strict-transport-security"] == "max-age=31536000"
    application: Final = _create_app(make_settings(database_path, public_base_url="http://localhost:8080"), clock)
    with TestClient(application) as http_client:
        assert "strict-transport-security" not in http_client.get("/").headers
    app_context(application).engine.dispose()


def test_no_store_for_admin_and_public_form_pages(app: FastAPI) -> None:
    @app.get("/admin/events")
    def admin_page(request: Request) -> HTMLResponse:
        return render(request, "admin/layout.html")

    with TestClient(app) as client:
        assert client.get("/admin/events").headers["cache-control"] == "no-store"
        assert client.get("/e/some-event/abcd-efgh").headers["cache-control"] == "no-store"
        assert "cache-control" not in client.get("/").headers
        assert "cache-control" not in client.get("/administrator").headers


def test_route_headers_take_precedence(app: FastAPI) -> None:
    @app.get("/framed")
    def framed() -> PlainTextResponse:
        return PlainTextResponse("ok", headers={"X-Frame-Options": "SAMEORIGIN"})

    with TestClient(app) as client:
        assert client.get("/framed").headers["x-frame-options"] == "SAMEORIGIN"


def test_robots_txt_lets_crawlers_see_the_noindex_header(client: TestClient) -> None:
    response: Final = client.get("/robots.txt")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text == "User-agent: *\nDisallow: /admin\n"
    assert client.get("/").headers["x-robots-tag"] == "noindex, nofollow"


def test_robots_meta_tag(client: TestClient) -> None:
    assert '<meta name="robots" content="noindex, nofollow">' in client.get("/").text


def test_body_within_limit_is_accepted(limited_app: FastAPI) -> None:
    with TestClient(limited_app) as client:
        response: Final = client.post("/echo-length", content=b"x" * _LIMIT)
    assert response.status_code == 200
    assert response.text == str(_LIMIT)


def test_body_over_declared_content_length_is_rejected(limited_app: FastAPI) -> None:
    with TestClient(limited_app) as client:
        response: Final = client.post("/echo-length", content=b"x" * (_LIMIT + 1), headers={"Accept-Language": "de"})
    assert response.status_code == 413
    assert 'class="layout-public"' in response.text
    assert '<html lang="de">' in response.text
    assert response.headers["x-robots-tag"] == "noindex, nofollow"


def test_body_over_limit_is_rejected_before_routing(limited_app: FastAPI) -> None:
    """Also an unknown path answers 413, as the body is never read."""
    with TestClient(limited_app) as client:
        response: Final = client.post("/no-such-route", content=b"x" * (_LIMIT + 1))
    assert response.status_code == 413


def test_chunked_body_over_limit_is_rejected(limited_app: FastAPI) -> None:
    def chunks() -> Iterator[bytes]:
        for _ in range(4):
            yield b"x" * (_LIMIT // 2)

    with TestClient(limited_app) as client:
        response: Final = client.post("/echo-length", content=chunks())
    assert response.status_code == 413
    assert "content-length" not in response.request.headers
    assert response.headers["connection"] == "close"
    assert 'class="layout-public"' in response.text


def test_chunked_body_within_limit_is_accepted(limited_app: FastAPI) -> None:
    def chunks() -> Iterator[bytes]:
        yield b"x" * 100
        yield b"y" * 100

    with TestClient(limited_app) as client:
        response: Final = client.post("/echo-length", content=chunks())
    assert response.status_code == 200
    assert response.text == "200"


def test_body_read_outside_error_handlers_is_rejected(app: FastAPI) -> None:
    """A body read where the exception handlers do not reach still gets the error page."""

    async def read_body(scope: Scope, receive: Receive, send: Send) -> None:
        _ = await Request(scope, receive).body()
        await PlainTextResponse("unreachable")(scope, receive, send)

    limited: Final = RequestBodyLimitMiddleware(read_body, max_body_bytes=_LIMIT)

    async def with_app(scope: Scope, receive: Receive, send: Send) -> None:
        scope["app"] = app
        with use_language("en"):
            await limited(scope, receive, send)

    def chunks() -> Iterator[bytes]:
        for _ in range(4):
            yield b"x" * (_LIMIT // 2)

    with TestClient(app):
        response: Final = TestClient(with_app).post("/", content=chunks())
    assert response.status_code == 413
    assert "unreachable" not in response.text


def _template_files() -> list[Path]:
    return sorted(_TEMPLATES_DIR.rglob("*.html"))


@pytest.mark.parametrize("template", _template_files(), ids=lambda path: str(path.relative_to(_TEMPLATES_DIR)))
def test_templates_have_no_inline_scripts_or_styles(template: Path) -> None:
    """The Content Security Policy blocks inline scripts, styles, and event handlers."""
    source: Final = template.read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", source), "inline <script>"
    assert not re.search(r"<style\b", source), "<style> element"
    assert not re.search(r"\sstyle\s*=", source), "style attribute"
    assert not re.search(r"\son[a-z]+\s*=", source), "inline event handler"
    assert "javascript:" not in source
