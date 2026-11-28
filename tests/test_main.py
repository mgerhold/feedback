from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.context import app_context
from app.errors import DatabaseNotMigrated
from app.main import APP
from app.main import create_app
from app.services.localization import LANGUAGE_COOKIE
from tests.helpers import make_settings


def test_module_level_app_exists() -> None:
    assert isinstance(APP, FastAPI)


def test_healthz(client: TestClient) -> None:
    response: Final = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_healthz_reports_an_unusable_database(app: FastAPI, client: TestClient, database_path: Path) -> None:
    app_context(app).engine.dispose()
    database_path.unlink()
    database_path.mkdir()  # A directory cannot be opened as a database.
    response: Final = client.get("/healthz")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


def test_index_page_in_english_by_default(client: TestClient) -> None:
    response: Final = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert '<html lang="en">' in response.text
    assert "Training Feedback" in response.text
    assert "anonymous feedback" in response.text


def test_index_page_follows_the_browser_language(client: TestClient) -> None:
    response: Final = client.get("/", headers={"Accept-Language": "de-CH,en;q=0.5"})
    assert '<html lang="de">' in response.text
    assert "anonymes Feedback" in response.text


def test_language_cookie_wins(client: TestClient) -> None:
    client.cookies.set(LANGUAGE_COOKIE, "en")
    response: Final = client.get("/", headers={"Accept-Language": "de"})
    assert '<html lang="en">' in response.text


def test_not_found_page(client: TestClient) -> None:
    response: Final = client.get("/does-not-exist", headers={"Accept-Language": "de"})
    assert response.status_code == 404
    assert "Seite nicht gefunden" in response.text


def test_other_http_errors_get_a_generic_page(client: TestClient) -> None:
    response: Final = client.post("/")
    assert response.status_code == 405
    assert "Error 405" in response.text
    assert response.headers["allow"] == "GET"


def test_unexpected_errors_get_the_500_page(app: FastAPI) -> None:
    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError

    with TestClient(app, raise_server_exceptions=False) as client:
        response: Final = client.get("/boom")
    assert response.status_code == 500
    assert "Something went wrong" in response.text
    assert "RuntimeError" not in response.text


def test_500_page_uses_the_request_language(app: FastAPI) -> None:
    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError

    with TestClient(app, raise_server_exceptions=False) as client:
        response: Final = client.get("/boom", headers={"Accept-Language": "de-DE"})
    assert response.status_code == 500
    assert '<html lang="de">' in response.text
    assert "Etwas ist schiefgelaufen" in response.text


def test_static_files_are_served(client: TestClient) -> None:
    response: Final = client.get("/static/css/base.css")
    assert response.status_code == 200
    assert "text/css" in response.headers["content-type"]


def test_templates_autoescape(app: FastAPI) -> None:
    template: Final = app_context(app).templates.env.from_string("{{ value }}")
    assert template.render(value="<script>") == "&lt;script&gt;"


def test_startup_fails_on_an_unmigrated_database(tmp_path: Path) -> None:
    app: Final = create_app(make_settings(tmp_path / "empty.db"))
    with pytest.raises(DatabaseNotMigrated), TestClient(app):
        pass
    app_context(app).engine.dispose()


def test_static_url_is_versioned_by_content() -> None:
    from app.templating import static_url

    assert static_url("css/base.css").startswith("/static/css/base.css?v=")
    assert static_url("css/does-not-exist.css") == "/static/css/does-not-exist.css"
