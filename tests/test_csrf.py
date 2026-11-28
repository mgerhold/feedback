from typing import Final

import pytest
from fastapi import APIRouter
from fastapi import Depends
from fastapi import FastAPI
from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.services.csrf import CSRF_HEADER
from app.services.csrf import verify_csrf
from app.templating import render
from tests.helpers import ManualClock
from tests.helpers import csrf_token_in
from tests.helpers import log_in
from tests.helpers import new_admin

CSRF_COOKIE: Final = "__Host-csrf"
_LOGIN_CONTEXT: Final = {
    "next_path": "/admin",
    "username": "",
    "error": None,
    "max_username_length": 64,
    "max_password_length": 1024,
}


@pytest.fixture(autouse=True)
def public_form(app: FastAPI) -> None:
    """Add an anonymous form like the public feedback form."""
    router: Final = APIRouter(dependencies=[Depends(verify_csrf)])

    @router.get("/form", response_class=HTMLResponse)
    def show_form(request: Request) -> HTMLResponse:  # pyright: ignore[reportUnusedFunction]
        # Any template with a form will do.
        return render(request, "admin/login.html", _LOGIN_CONTEXT)

    @router.post("/form")
    def submit_form() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"status": "accepted"}

    app.include_router(router)


def test_rendering_a_form_sets_the_csrf_cookie(client: TestClient) -> None:
    response: Final = client.get("/form")
    cookie: Final = response.headers["set-cookie"]
    assert cookie.startswith(f"{CSRF_COOKIE}=")
    assert "HttpOnly" in cookie
    assert "Secure" in cookie
    assert "SameSite=lax" in cookie
    assert "Path=/" in cookie
    assert '<input type="hidden" name="csrf_token" value="' in response.text


def test_the_cookie_is_set_only_once(client: TestClient) -> None:
    first: Final = csrf_token_in(client.get("/form").text)
    second: Final = client.get("/form")
    assert "set-cookie" not in second.headers
    assert csrf_token_in(second.text) == first


def test_pages_without_forms_set_no_cookie(client: TestClient) -> None:
    assert "set-cookie" not in client.get("/").headers


def test_valid_token_is_accepted(client: TestClient) -> None:
    token: Final = csrf_token_in(client.get("/form").text)
    response: Final = client.post("/form", data={"csrf_token": token})
    assert response.status_code == 200
    assert response.json() == {"status": "accepted"}


def test_token_in_the_header_is_accepted(client: TestClient) -> None:
    token: Final = csrf_token_in(client.get("/form").text)
    assert client.post("/form", headers={CSRF_HEADER: token}).status_code == 200


def test_multipart_form_is_accepted(client: TestClient) -> None:
    token: Final = csrf_token_in(client.get("/form").text)
    response: Final = client.post("/form", data={"csrf_token": token}, files={"upload": ("a.txt", b"text")})
    assert response.status_code == 200


def test_missing_token_is_rejected(client: TestClient) -> None:
    _ = client.get("/form")
    response: Final = client.post("/form", data={"other": "value"})
    assert response.status_code == 403
    assert "Form expired" in response.text


def test_wrong_token_is_rejected(client: TestClient) -> None:
    token: Final = csrf_token_in(client.get("/form").text)
    assert client.post("/form", data={"csrf_token": token[:-1] + ("1" if token[-1] == "0" else "0")}).status_code == 403


def test_json_body_without_header_is_rejected(client: TestClient) -> None:
    _ = client.get("/form")
    assert client.post("/form", json={"csrf_token": "x"}).status_code == 403


def test_token_without_its_cookie_is_rejected(client: TestClient) -> None:
    token: Final = csrf_token_in(client.get("/form").text)
    client.cookies.clear()
    assert client.post("/form", data={"csrf_token": token}).status_code == 403


def test_token_of_another_visitor_is_rejected(client: TestClient, app: FastAPI) -> None:
    with TestClient(app, base_url="https://testserver") as attacker:
        attacker_token: Final = csrf_token_in(attacker.get("/form").text)
    _ = client.get("/form")
    assert client.post("/form", data={"csrf_token": attacker_token}).status_code == 403


def test_a_planted_cookie_and_token_do_not_work_for_a_signed_in_admin(
    client: TestClient,
    app: FastAPI,
    session: Session,
    clock: ManualClock,
) -> None:
    """Someone who sets a known CSRF cookie in the admin’s browser still cannot forge the admin’s requests."""
    _ = new_admin(session, clock)
    with TestClient(app, base_url="https://testserver") as attacker:
        attacker_token: Final = csrf_token_in(attacker.get("/form").text)
        planted_cookie: Final = attacker.cookies[CSRF_COOKIE]
    client.cookies.set(CSRF_COOKIE, planted_cookie)
    _ = log_in(client)
    assert client.post("/form", data={"csrf_token": attacker_token}).status_code == 403


def test_malformed_cookie_is_replaced(client: TestClient) -> None:
    client.cookies.set(CSRF_COOKIE, "short")
    response: Final = client.get("/form")
    assert response.headers["set-cookie"].startswith(f"{CSRF_COOKIE}=")
    token: Final = csrf_token_in(response.text)
    client.cookies.clear()
    client.cookies.set(CSRF_COOKIE, response.cookies[CSRF_COOKIE])
    assert client.post("/form", data={"csrf_token": token}).status_code == 200


def test_login_requires_a_csrf_token(client: TestClient, session: Session, clock: ManualClock) -> None:
    _ = new_admin(session, clock)
    _ = client.get("/admin/login")
    response: Final = client.post(
        "/admin/login",
        data={"username": "admin", "password": "correct horse battery staple"},
        follow_redirects=False,
    )
    assert response.status_code == 403
