"""Helpers shared by the tests."""

import re
import sqlite3
from contextlib import closing
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Final
from typing import final

from alembic import command
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy.orm import Session

from app.clock import Clock
from app.config import Settings
from app.database import alembic_config
from app.errors import NaiveDatetime
from app.models import AdminUser
from app.models import EventStatus
from app.models import FeedbackSubmission
from app.models import TrainingEvent
from app.services.authentication import create_admin
from app.services.tokens import generate_public_token
from app.services.tokens import slugify

TEST_SESSION_SECRET = "test-session-secret-that-is-long-enough-0123456789"
TEST_BASE_URL = "https://feedback.example.com"
TEST_START_TIME = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
TEST_ADMIN_USERNAME = "admin"
TEST_ADMIN_PASSWORD = "correct horse battery staple"

_CSRF_INPUT_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')


@final
class ManualClock:
    """A clock that stands still until a test moves it."""

    def __init__(self, start: datetime = TEST_START_TIME) -> None:
        if start.tzinfo is None:
            raise NaiveDatetime("the clock needs an aware start time")
        self.current = start.astimezone(UTC)

    def now(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> datetime:
        self.current += delta
        return self.current

    def set(self, moment: datetime) -> None:
        self.current = moment.astimezone(UTC)


# All triggers that the migrations create. A migration that recreates a table
# must create its triggers again (see `migrations/triggers.py`).
IMMUTABILITY_TRIGGERS = frozenset({
    "trg_training_events_published_questionnaire_immutable",
    "trg_training_events_public_token_immutable",
    "trg_published_questions_immutable",
    "trg_published_questions_not_deletable",
    "trg_published_questions_match_snapshot",
    "trg_feedback_submissions_event_published",
})


def immutability_triggers(database_path: Path) -> set[str]:
    """Return the names of the immutability triggers that exist in the database."""
    with closing(sqlite3.connect(database_path)) as connection:
        names: Final = {
            str(row[0]) for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        }
    return names & IMMUTABILITY_TRIGGERS


def migrate(database_path: Path) -> None:
    """Apply all migrations to the database file, as `alembic upgrade head` does."""
    config: Final = alembic_config(database_path)
    config.attributes["configure_logging"] = False
    command.upgrade(config, "head")


def make_settings(database_path: Path, **overrides: object) -> Settings:
    """Build settings for a test without reading the developer’s `.env` file."""
    values: Final[dict[str, object]] = {
        "public_base_url": TEST_BASE_URL,
        "session_secret": TEST_SESSION_SECRET,
        "database_path": database_path,
        **overrides,
    }
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue, reportArgumentType]


def new_event(now: datetime, **overrides: object) -> TrainingEvent:
    """Build an unsaved draft event with a fresh token. Any column can be overridden."""
    title: Final = "Rust Embedded Linux"
    event: Final = TrainingEvent(
        title=title,
        slug=slugify(title),
        public_token=generate_public_token(),
        status=EventStatus.DRAFT,
        draft_questionnaire={"elements": []},
        created_at=now,
        updated_at=now,
    )
    for name, value in overrides.items():
        setattr(event, name, value)
    return event


def new_submission(
    event: TrainingEvent, now: datetime, client_submission_id: str = "0123456789abcdef"
) -> FeedbackSubmission:
    return FeedbackSubmission(
        event_id=event.id,
        client_submission_id=client_submission_id,
        submitted_at=now,
        answers={},
    )


def new_admin(
    session: Session,
    clock: Clock,
    username: str = TEST_ADMIN_USERNAME,
    password: str = TEST_ADMIN_PASSWORD,
) -> AdminUser:
    """Store an administrator account."""
    return create_admin(session, clock, username, password, "en")


def csrf_token_in(html: str) -> str:
    """Return the CSRF token of the first form in a page."""
    match: Final = _CSRF_INPUT_PATTERN.search(html)
    assert match is not None, "the page has no CSRF token"
    return match.group(1)


def log_in(
    client: TestClient,
    username: str = TEST_ADMIN_USERNAME,
    password: str = TEST_ADMIN_PASSWORD,
    next_path: str = "",
) -> Response:
    """Sign in through the login form, without following the redirect."""
    token: Final = csrf_token_in(client.get("/admin/login").text)
    return client.post(
        "/admin/login",
        data={"username": username, "password": password, "next": next_path, "csrf_token": token},
        follow_redirects=False,
    )
