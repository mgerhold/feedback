from typing import Final

import pytest
from fastapi.testclient import TestClient


def test_language_form_accepts_origin_of_public_base_url_despite_host(client: TestClient) -> None:
    # The Host header (testserver) differs from the authority of PUBLIC_BASE_URL; the app must not use it.
    response: Final = client.post(
        "/language/de",
        data={"next": "/"},
        headers={"Origin": "https://feedback.example.com", "Host": "testserver"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "language=de" in response.headers["set-cookie"]


def test_language_form_accepts_missing_origin(client: TestClient) -> None:
    assert client.post("/language/de", data={"next": "/"}, follow_redirects=False).status_code == 303


@pytest.mark.parametrize(
    "origin", ["https://evil.example", "http://feedback.example.com", "https://feedback.example.com:8443"]
)
def test_language_form_rejects_foreign_origin(client: TestClient, origin: str) -> None:
    response: Final = client.post(
        "/language/de",
        data={"next": "/"},
        headers={"Origin": origin, "Host": "testserver"},
        follow_redirects=False,
    )
    assert response.status_code != 303
    assert "language=" not in response.headers.get("set-cookie", "")


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "null", "Sec-Fetch-Site": "same-origin"},
        {"Origin": "https://feedback.example.com", "Sec-Fetch-Site": "same-origin"},
        {"Sec-Fetch-Site": "none"},
        {"Origin": "null"},
    ],
)
def test_language_form_accepts_real_browser_same_origin_posts(client: TestClient, headers: dict[str, str]) -> None:
    # Chromium sends `Origin: null` because of `Referrer-Policy: no-referrer`.
    response: Final = client.post("/language/de", data={"next": "/"}, headers=headers, follow_redirects=False)
    assert response.status_code == 303
    assert "language=de" in response.headers["set-cookie"]


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "null", "Sec-Fetch-Site": "cross-site"},
        {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        {"Origin": "https://sub.feedback.example.com", "Sec-Fetch-Site": "same-site"},
        {"Origin": "https://feedback.example.com", "Sec-Fetch-Site": "cross-site"},
    ],
)
def test_language_form_rejects_cross_site_fetch_metadata(client: TestClient, headers: dict[str, str]) -> None:
    response: Final = client.post("/language/de", data={"next": "/"}, headers=headers, follow_redirects=False)
    assert response.status_code == 403
    assert "language=" not in response.headers.get("set-cookie", "")


@pytest.mark.parametrize("path", ["/", "/privacy"])
def test_public_pages_link_to_admin_login(client: TestClient, path: str) -> None:
    assert 'href="/admin/login"' in client.get(path).text
