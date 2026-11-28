"""Shared fixtures: an isolated, migrated database per test, the app with a manual clock, and a client."""

import os
import tempfile
from collections.abc import Generator
from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.cli import backup_database
from app.config import Settings
from app.context import app_context
from tests.helpers import ManualClock
from tests.helpers import make_settings
from tests.helpers import migrate

# Importing `app.main` creates the module-level application from the
# environment. These values take precedence over a developer’s `.env` file,
# so that the import never touches a real database. Tests build their own
# application with `create_app()`.
os.environ.update({
    "PUBLIC_BASE_URL": "http://localhost:8080",
    "SESSION_SECRET": "import-time-secret-that-is-long-enough-0123456789",
    "DATABASE_PATH": str(Path(tempfile.mkdtemp(prefix="feedback-import-")) / "unused.db"),
})


@pytest.fixture(scope="session")
def migrated_database_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Migrate one database per test run; each test gets a copy of it."""
    path: Final = tmp_path_factory.mktemp("template") / "template.db"
    migrate(path)
    return path


@pytest.fixture
def database_path(tmp_path: Path, migrated_database_template: Path) -> Path:
    path: Final = tmp_path / "feedback.db"
    backup_database(migrated_database_template, path)
    return path


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock()


@pytest.fixture
def settings(database_path: Path) -> Settings:
    return make_settings(database_path)


@pytest.fixture
def app(settings: Settings, clock: ManualClock) -> Generator[FastAPI]:
    from app.main import create_app  # Imported here, after the environment above is set.

    application: Final = create_app(settings, clock)
    yield application
    app_context(application).engine.dispose()


@pytest.fixture
def client(app: FastAPI) -> Generator[TestClient]:
    """A client for the app with its lifespan running.

    It uses HTTPS like `TEST_BASE_URL`, so that it sends back the `Secure`
    cookies of the app.
    """
    with TestClient(app, base_url="https://testserver") as test_client:
        yield test_client


@pytest.fixture
def session(app: FastAPI) -> Generator[Session]:
    with app_context(app).session_factory() as database_session:
        yield database_session
