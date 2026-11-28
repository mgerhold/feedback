from datetime import timedelta
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Final

import pytest
from fastapi import APIRouter
from fastapi import Depends
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy.orm import Session

from app.config import Settings
from app.context import app_context
from app.main import create_app
from app.services.authentication import AdminDep
from app.services.authentication import require_admin
from app.services.csrf import verify_csrf
from tests.helpers import TEST_ADMIN_PASSWORD
from tests.helpers import TEST_ADMIN_USERNAME
from tests.helpers import ManualClock
from tests.helpers import csrf_token_in
from tests.helpers import log_in
from tests.helpers import make_settings
from tests.helpers import new_admin

SESSION_COOKIE: Final = "__Host-admin_session"


def _set_cookie_header(response: Response, name: str) -> str:
    return next(header for header in response.headers.get_list("set-cookie") if header.startswith(f"{name}="))


def _session_cookie_value(response: Response) -> str:
    cookie: Final = SimpleCookie()
    cookie.load(_set_cookie_header(response, SESSION_COOKIE))
    return cookie[SESSION_COOKIE].value


def _replace_session_cookie(client: TestClient, value: str) -> None:
    for domain in {cookie.domain for cookie in client.cookies.jar if cookie.name == SESSION_COOKIE}:
        client.cookies.delete(SESSION_COOKIE, domain=domain)
    client.cookies.set(SESSION_COOKIE, value)


@pytest.fixture(autouse=True)
def admin(session: Session, clock: ManualClock) -> None:
    _ = new_admin(session, clock)


@pytest.fixture
def protected_routes(app: FastAPI) -> None:
    """Add admin routes guarded like those of `app.routers.admin`."""
    router: Final = APIRouter(dependencies=[Depends(require_admin), Depends(verify_csrf)])

    @router.get("/admin/reports")
    def show_reports(admin: AdminDep) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"admin": admin.username}

    @router.post("/admin/reports")
    def save_report() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"saved": "yes"}

    app.include_router(router)


def test_login_page(client: TestClient) -> None:
    response: Final = client.get("/admin/login")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert 'name="password"' in response.text
    assert 'type="password"' in response.text


def test_login_page_in_german(client: TestClient) -> None:
    response: Final = client.get("/admin/login", headers={"Accept-Language": "de"})
    assert '<html lang="de">' in response.text


def test_successful_login_sets_a_secure_session_cookie(client: TestClient, settings: Settings) -> None:
    response: Final = log_in(client)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin"
    cookie: Final = _set_cookie_header(response, SESSION_COOKIE)
    assert "HttpOnly" in cookie
    assert "Secure" in cookie
    assert "SameSite=lax" in cookie
    assert "Path=/" in cookie
    assert f"Max-Age={settings.session_lifetime_hours * 3600}" in cookie
    page: Final = client.get("/admin")
    assert page.status_code == 200
    assert f"Signed in as {TEST_ADMIN_USERNAME}." in page.text
    assert page.headers["cache-control"] == "no-store"


def test_successful_login_marks_the_browser_as_a_known_device(client: TestClient) -> None:
    cookie: Final = _set_cookie_header(log_in(client), "__Host-login_device")
    assert "HttpOnly" in cookie
    assert "Secure" in cookie
    assert "SameSite=strict" in cookie
    assert "Path=/" in cookie
    assert f"Max-Age={180 * 24 * 3600}" in cookie


def test_failed_login_sets_no_device_cookie(client: TestClient) -> None:
    response: Final = log_in(client, password="wrong password")
    assert "login_device" not in response.headers.get("set-cookie", "")


def test_username_is_not_case_sensitive(client: TestClient) -> None:
    assert log_in(client, username=f" {TEST_ADMIN_USERNAME.upper()} ").status_code == 303
    assert f"Signed in as {TEST_ADMIN_USERNAME}." in client.get("/admin").text


def test_cookies_are_not_secure_over_http(database_path: Path, clock: ManualClock) -> None:
    settings: Final = make_settings(database_path, public_base_url="http://localhost:8080")
    application: Final = create_app(settings, clock)
    try:
        with TestClient(application, base_url="http://testserver") as client:
            response: Final = log_in(client)
            assert response.status_code == 303
            cookie: Final = _set_cookie_header(response, "admin_session")
            assert "Secure" not in cookie
            assert "Secure" not in _set_cookie_header(response, "login_device")
            assert client.get("/admin").status_code == 200
    finally:
        app_context(application).engine.dispose()


@pytest.mark.parametrize(
    ("username", "password"),
    [(TEST_ADMIN_USERNAME, "wrong password"), ("nobody", TEST_ADMIN_PASSWORD)],
)
def test_failed_login(client: TestClient, username: str, password: str) -> None:
    response: Final = log_in(client, username, password)
    assert response.status_code == 400
    assert "The username or the password is wrong." in response.text
    assert SESSION_COOKIE not in response.headers.get("set-cookie", "")
    assert f'value="{username}"' in response.text
    assert client.get("/admin", follow_redirects=False).status_code == 303


def test_login_redirects_to_the_next_page(client: TestClient) -> None:
    response: Final = log_in(client, next_path="/admin/events?status=draft")
    assert response.headers["location"] == "/admin/events?status=draft"


@pytest.mark.parametrize("next_path", ["https://evil.example/", "//evil.example/admin", "/\\evil.example", "/events"])
def test_login_never_redirects_to_another_site(client: TestClient, next_path: str) -> None:
    response: Final = log_in(client, next_path=next_path)
    assert response.headers["location"] == "/admin"


def test_login_form_keeps_only_a_safe_next_path(client: TestClient) -> None:
    assert 'name="next" value="/admin/events"' in client.get("/admin/login?next=/admin/events").text
    assert 'name="next" value="/admin"' in client.get("/admin/login?next=https://evil.example").text


def test_login_page_redirects_a_signed_in_admin(client: TestClient) -> None:
    _ = log_in(client)
    response: Final = client.get("/admin/login?next=/admin/events", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/events"


def test_unauthenticated_admin_page_redirects_to_the_login(client: TestClient) -> None:
    response: Final = client.get("/admin", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login"


def test_redirect_to_the_login_remembers_the_page(client: TestClient, protected_routes: None) -> None:
    response: Final = client.get("/admin/reports?year=2026", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login?next=%2Fadmin%2Freports%3Fyear%3D2026"
    login: Final = log_in(client, next_path="/admin/reports?year=2026")
    assert login.headers["location"] == "/admin/reports?year=2026"
    assert client.get("/admin/reports?year=2026").json() == {"admin": TEST_ADMIN_USERNAME}


def test_logout_ends_the_session(client: TestClient) -> None:
    old_cookie: Final = _session_cookie_value(log_in(client))
    page: Final = client.get("/admin")
    response: Final = client.post(
        "/admin/logout", data={"csrf_token": csrf_token_in(page.text)}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login"
    assert f'{SESSION_COOKIE}=""' in response.headers["set-cookie"]
    assert client.get("/admin", follow_redirects=False).status_code == 303
    # The old cookie is worthless even if someone kept a copy.
    _replace_session_cookie(client, old_cookie)
    assert client.get("/admin", follow_redirects=False).status_code == 303


def test_logout_requires_a_csrf_token(client: TestClient) -> None:
    _ = log_in(client)
    _ = client.get("/admin")
    response: Final = client.post("/admin/logout", follow_redirects=False)
    assert response.status_code == 403
    assert client.get("/admin").status_code == 200


def test_logout_without_a_session(client: TestClient) -> None:
    token: Final = csrf_token_in(client.get("/admin/login").text)
    response: Final = client.post("/admin/logout", data={"csrf_token": token}, follow_redirects=False)
    assert response.status_code == 303


def test_session_expires(client: TestClient, clock: ManualClock, settings: Settings) -> None:
    _ = log_in(client)
    _ = clock.advance(timedelta(hours=settings.session_lifetime_hours) - timedelta(seconds=1))
    assert client.get("/admin").status_code == 200
    _ = clock.advance(timedelta(seconds=1))
    response: Final = client.get("/admin", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login"
    # The stale cookie is removed.
    assert f'{SESSION_COOKIE}=""' in response.headers["set-cookie"]


def test_login_issues_a_new_session_id(client: TestClient) -> None:
    """A session id known before the login (session fixation) is never accepted afterwards."""
    first: Final = _session_cookie_value(log_in(client))
    second: Final = _session_cookie_value(log_in(client))
    assert second != first
    _replace_session_cookie(client, first)
    assert client.get("/admin", follow_redirects=False).status_code == 303
    _replace_session_cookie(client, second)
    assert client.get("/admin").status_code == 200


def test_a_planted_session_id_is_not_adopted(client: TestClient) -> None:
    _replace_session_cookie(client, "planted-by-an-attacker")
    assert _session_cookie_value(log_in(client)) != "planted-by-an-attacker"
    _replace_session_cookie(client, "planted-by-an-attacker")
    assert client.get("/admin", follow_redirects=False).status_code == 303


def test_post_to_an_admin_page_without_a_session_redirects_without_next(
    client: TestClient,
    protected_routes: None,
) -> None:
    token: Final = csrf_token_in(client.get("/admin/login").text)
    response: Final = client.post("/admin/reports", data={"csrf_token": token}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login"


def test_expired_session_on_post_leads_to_the_login_not_to_a_csrf_error(
    client: TestClient,
    clock: ManualClock,
    settings: Settings,
    protected_routes: None,
) -> None:
    _ = log_in(client)
    token: Final = csrf_token_in(client.get("/admin").text)
    _ = clock.advance(timedelta(hours=settings.session_lifetime_hours))
    response: Final = client.post("/admin/reports", data={"csrf_token": token}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login"


def test_protected_post_with_session_and_token(client: TestClient, protected_routes: None) -> None:
    _ = log_in(client)
    token: Final = csrf_token_in(client.get("/admin").text)
    assert client.post("/admin/reports", data={"csrf_token": token}).json() == {"saved": "yes"}
    assert client.post("/admin/reports", data={"csrf_token": "wrong"}).status_code == 403
