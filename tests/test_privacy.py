from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from fastapi.testclient import TestClient

from app.context import app_context
from app.services.localization import LANGUAGE_COOKIE
from tests.helpers import ManualClock
from tests.helpers import make_settings


def _client(database_path: Path, clock: ManualClock, **overrides: object) -> Iterator[TestClient]:
    from app.main import create_app  # Imported late, as in `conftest.py`.

    application: Final = create_app(make_settings(database_path, **overrides), clock)
    with TestClient(application) as client:
        yield client
    app_context(application).engine.dispose()


@pytest.fixture
def privacy_files(tmp_path: Path) -> tuple[Path, Path]:
    english: Final = tmp_path / "privacy-en.txt"
    german: Final = tmp_path / "privacy-de.txt"
    _ = english.write_text(
        "Operated by Example Ltd.\r\nContact: a@example.com\n\n  \n<b>Second</b> paragraph.\n", "utf-8"
    )
    _ = german.write_text("Betrieben von Beispiel GmbH.\n", encoding="utf-8")
    return english, german


def test_default_privacy_text(client: TestClient) -> None:
    response: Final = client.get("/privacy")
    assert response.status_code == 200
    assert 'class="layout-public"' in response.text
    assert "<h1>Privacy information</h1>" in response.text
    assert "does not store your IP address" in response.text
    assert "local storage" in response.text
    assert "anonymity cannot be guaranteed" in response.text
    assert "not the content of any answers" in response.text


def test_footer_links_privacy_page(client: TestClient) -> None:
    assert '<a href="/privacy">Privacy information</a>' in client.get("/").text
    assert '<a href="/privacy" aria-current="page">' in client.get("/privacy").text


def test_configured_privacy_text_is_escaped_and_split(
    database_path: Path,
    clock: ManualClock,
    privacy_files: tuple[Path, Path],
) -> None:
    english, german = privacy_files
    for client in _client(database_path, clock, privacy_text_file_en=english, privacy_text_file_de=german):
        text = client.get("/privacy").text
        assert '<p class="privacy-paragraph">Operated by Example Ltd.\nContact: a@example.com</p>' in text
        assert '<p class="privacy-paragraph">&lt;b&gt;Second&lt;/b&gt; paragraph.</p>' in text
        assert "does not store your IP address" not in text
        client.cookies.set(LANGUAGE_COOKIE, "de")
        assert "Betrieben von Beispiel GmbH." in client.get("/privacy").text


def test_privacy_text_of_other_language_is_used(
    database_path: Path,
    clock: ManualClock,
    privacy_files: tuple[Path, Path],
) -> None:
    _english, german = privacy_files
    for client in _client(database_path, clock, privacy_text_file_de=german):
        assert "Betrieben von Beispiel GmbH." in client.get("/privacy", headers={"Accept-Language": "en"}).text
