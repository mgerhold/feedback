"""Helpers shared by the tests."""

from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Final
from typing import final

from alembic import command

from app.config import Settings
from app.database import alembic_config
from app.errors import NaiveDatetime
from app.models import EventStatus
from app.models import FeedbackSubmission
from app.models import TrainingEvent
from app.services.tokens import generate_public_token
from app.services.tokens import slugify

TEST_SESSION_SECRET: Final = "test-session-secret-that-is-long-enough-0123456789"
TEST_BASE_URL: Final = "https://feedback.example.com"
TEST_START_TIME: Final = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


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
