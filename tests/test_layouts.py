from typing import Final

import pytest
from fastapi import FastAPI
from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

from app.routers.language import local_redirect_target
from app.services.localization import LANGUAGE_COOKIE
from app.templating import render


def test_switch_language_sets_cookie_and_redirects(client: TestClient) -> None:
    response: Final = client.get("/language/de?next=/healthz", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/healthz"
    assert "language=de" in response.headers["set-cookie"]
    assert "SameSite=lax" in response.headers["set-cookie"]
    assert "Secure" in response.headers["set-cookie"]  # The test base URL is HTTPS.
    client.cookies.set(LANGUAGE_COOKIE, "de")
    assert '<html lang="de">' in client.get("/").text


def test_switch_language_defaults_to_start_page(client: TestClient) -> None:
    response: Final = client.get("/language/en", follow_redirects=False)
    assert response.headers["location"] == "/"


def test_switch_language_rejects_unknown_code(client: TestClient) -> None:
    response: Final = client.get("/language/fr", follow_redirects=False)
    assert response.status_code == 404
    assert LANGUAGE_COOKIE not in response.cookies


@pytest.mark.parametrize(
    "target",
    ["https://evil.example/", "//evil.example", "/\\evil.example", "evil", "/a\r\nb", "javascript:alert(1)"],
)
def test_switch_language_blocks_open_redirects(client: TestClient, target: str) -> None:
    response: Final = client.get("/language/en", params={"next": target}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_local_redirect_target_keeps_query() -> None:
    assert local_redirect_target("/events?page=2") == "/events?page=2"


def test_public_layout_lang_and_switcher(client: TestClient) -> None:
    response: Final = client.get("/", headers={"Accept-Language": "de"})
    assert '<html lang="de">' in response.text
    assert '<form method="post" action="/language/en">' in response.text
    assert '<input type="hidden" name="next" value="/">' in response.text
    assert "js/theme.js" in response.text
    assert "<script>" not in response.text
    assert 'style="' not in response.text


def test_error_pages_use_the_layout(client: TestClient) -> None:
    response: Final = client.get("/does-not-exist")
    assert 'class="layout-public"' in response.text
    assert '<input type="hidden" name="next" value="/does-not-exist">' in response.text


def test_admin_layout(app: FastAPI) -> None:
    @app.get("/admin/events/layout-test")
    def admin_page(request: Request) -> HTMLResponse:
        return render(request, "admin/layout.html")

    with TestClient(app) as client:
        response: Final = client.get("/admin/events/layout-test?page=2", headers={"Accept-Language": "de"})
    assert '<html lang="de">' in response.text
    assert 'class="layout-admin"' in response.text
    assert '<input type="hidden" name="next" value="/admin/events/layout-test?page=2">' in response.text
    assert '<a href="/admin/events" aria-current="page">' in response.text
    assert '<a href="/admin" aria-current' not in response.text


def test_switch_language_by_form_keeps_the_path_out_of_the_url(client: TestClient) -> None:
    response: Final = client.post(
        "/language/de",
        data={"next": "/e/slug/secret"},
        headers={"Origin": "https://feedback.example.com"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/e/slug/secret"
    assert "language=de" in response.headers["set-cookie"]


def test_switch_language_by_form_rejects_other_sites(client: TestClient) -> None:
    response: Final = client.post(
        "/language/de", data={"next": "/"}, headers={"Origin": "https://evil.example"}, follow_redirects=False
    )
    assert response.status_code == 403
    assert LANGUAGE_COOKIE not in response.cookies


def test_switch_language_by_form_blocks_open_redirects(client: TestClient) -> None:
    response: Final = client.post("/language/en", data={"next": "//evil.example"}, follow_redirects=False)
    assert response.headers["location"] == "/"
