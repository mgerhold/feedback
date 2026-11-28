import sqlite3
import threading
from contextlib import closing
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Final

import pytest
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import BEGIN_MODE_OPTION
from app.database import BUSY_TIMEOUT_MILLISECONDS
from app.database import create_database_engine
from app.database import create_session_factory
from app.database import ensure_database_is_migrated
from app.database import write_transaction
from app.errors import DatabaseNotMigrated
from app.errors import InvalidBeginMode
from app.errors import NaiveDatetime
from app.errors import NestedWriteTransaction
from app.errors import PendingChangesBeforeWrite
from app.errors import WriteOutsideTransaction
from app.models import EventStatus
from app.models import FeedbackSubmission
from app.models import TrainingEvent
from tests.helpers import ManualClock
from tests.helpers import new_event
from tests.helpers import new_submission


def _store_event(session: Session, clock: ManualClock, **overrides: object) -> TrainingEvent:
    event: Final = new_event(clock.now(), **overrides)
    with write_transaction(session):
        session.add(event)
    return event


def _publish(session: Session, event: TrainingEvent, now: datetime) -> None:
    with write_transaction(session):
        event.status = EventStatus.PUBLISHED
        event.published_questionnaire = {"elements": [{"id": "q1"}]}
        event.published_at = now


def test_every_connection_gets_the_pragmas(database_path: Path) -> None:
    engine: Final = create_database_engine(database_path)
    try:
        for _ in range(2):
            with engine.connect() as connection:
                assert connection.execute(text("PRAGMA journal_mode")).scalar_one() == "wal"
                assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
                assert connection.execute(text("PRAGMA busy_timeout")).scalar_one() == BUSY_TIMEOUT_MILLISECONDS
                connection.invalidate()  # The next round opens a new DBAPI connection.
    finally:
        engine.dispose()


def test_engine_creates_the_database_directory(tmp_path: Path) -> None:
    path: Final = tmp_path / "nested" / "dir" / "feedback.db"
    engine: Final = create_database_engine(path)
    with engine.connect() as connection:
        _ = connection.execute(text("SELECT 1"))
    engine.dispose()
    assert path.is_file()


def test_unmigrated_database_is_detected(tmp_path: Path) -> None:
    path: Final = tmp_path / "empty.db"
    engine: Final = create_database_engine(path)
    with pytest.raises(DatabaseNotMigrated, match="just migrate"):
        ensure_database_is_migrated(engine, path)
    engine.dispose()


def test_migrated_database_passes_the_check(settings: Settings) -> None:
    engine: Final = create_database_engine(settings.database_path)
    ensure_database_is_migrated(engine, settings.database_path)
    engine.dispose()


def test_writes_outside_a_write_transaction_are_rejected(session: Session, clock: ManualClock) -> None:
    session.add(new_event(clock.now()))
    with pytest.raises(WriteOutsideTransaction):
        session.flush()


def test_core_writes_outside_a_write_transaction_are_rejected(session: Session, clock: ManualClock) -> None:
    event: Final = _store_event(session, clock)
    with pytest.raises(OperationalError, match="readonly"):
        _ = session.execute(update(TrainingEvent).where(TrainingEvent.id == event.id).values(title="Sneaky"))
    session.rollback()
    with write_transaction(session):
        _ = session.execute(update(TrainingEvent).where(TrainingEvent.id == event.id).values(title="Allowed"))
    assert session.scalars(select(TrainingEvent.title)).one() == "Allowed"


def test_unknown_begin_mode_is_rejected(database_path: Path) -> None:
    engine: Final = create_database_engine(database_path)
    try:
        with (
            engine.connect().execution_options(**{BEGIN_MODE_OPTION: "EXCLUSIVE; DROP TABLE x"}) as connection,
            pytest.raises(InvalidBeginMode),
        ):
            _ = connection.execute(text("SELECT 1"))
    finally:
        engine.dispose()


def test_pool_allows_one_connection_per_worker_thread(database_path: Path) -> None:
    engine: Final = create_database_engine(database_path)
    try:
        connections: Final = [engine.connect() for _ in range(40)]
        for connection in connections:
            connection.close()
    finally:
        engine.dispose()


def test_write_transaction_commits(session: Session, clock: ManualClock, settings: Settings) -> None:
    event: Final = _store_event(session, clock)
    assert not session.in_transaction()
    with closing(sqlite3.connect(settings.database_path)) as other:
        assert other.execute("SELECT title FROM training_events WHERE id = ?", (event.id,)).fetchone() == (
            "Rust Embedded Linux",
        )


def test_write_transaction_rolls_back_on_error(session: Session, clock: ManualClock) -> None:
    with pytest.raises(RuntimeError), write_transaction(session):
        session.add(new_event(clock.now()))
        session.flush()
        raise RuntimeError
    assert session.scalars(select(TrainingEvent)).all() == []


def test_write_transaction_ends_an_open_read_transaction(session: Session, clock: ManualClock) -> None:
    event: Final = _store_event(session, clock)
    assert session.scalars(select(TrainingEvent)).one() is event
    assert session.in_transaction()
    with write_transaction(session):
        event.title = "Renamed"
    session.expire_all()
    assert session.scalars(select(TrainingEvent.title)).one() == "Renamed"


def test_unsaved_changes_before_a_write_transaction_are_rejected(session: Session, clock: ManualClock) -> None:
    event: Final = _store_event(session, clock)
    event.title = "Changed too early"
    with pytest.raises(PendingChangesBeforeWrite), write_transaction(session):
        pass


def test_write_transactions_cannot_be_nested(session: Session) -> None:
    with pytest.raises(NestedWriteTransaction), write_transaction(session), write_transaction(session):
        pass


def test_write_transaction_holds_the_write_lock_from_the_start(session: Session, settings: Settings) -> None:
    with write_transaction(session):
        # No statement has run in the block yet, but the lock is already taken.
        other: Final = sqlite3.connect(settings.database_path, timeout=0.05, isolation_level=None)
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                _ = other.execute("BEGIN IMMEDIATE")
            # Readers are not blocked in WAL mode.
            assert other.execute("SELECT count(*) FROM training_events").fetchone() == (0,)
        finally:
            other.close()


def test_check_and_insert_is_atomic_against_concurrent_closing(
    settings: Settings,
    session: Session,
    clock: ManualClock,
) -> None:
    """A submission that saw a published event is stored before a concurrent close can commit."""
    event: Final = _store_event(session, clock)
    _publish(session, event, clock.now())
    engine: Final = create_database_engine(settings.database_path)
    factory: Final = create_session_factory(engine)
    checked: Final = threading.Event()
    order: Final[list[str]] = []

    def close_event() -> None:
        _ = checked.wait(timeout=5)
        with factory() as closing_session, write_transaction(closing_session):
            _ = closing_session.execute(
                update(TrainingEvent)
                .where(TrainingEvent.id == event.id)
                .values(status=EventStatus.CLOSED, closed_at=clock.now())
            )
            order.append("closed")

    closer: Final = threading.Thread(target=close_event)
    closer.start()
    with factory() as submit_session, write_transaction(submit_session):
        status: Final = submit_session.scalars(select(TrainingEvent.status).where(TrainingEvent.id == event.id)).one()
        assert status is EventStatus.PUBLISHED
        checked.set()
        # Give the closer time to try; it has to wait for this transaction.
        closer.join(timeout=0.3)
        assert closer.is_alive()
        submit_session.add(new_submission(event, clock.now()))
        order.append("submitted")
    closer.join(timeout=BUSY_TIMEOUT_MILLISECONDS / 1000)
    engine.dispose()
    assert order == ["submitted", "closed"]


def test_timestamps_are_stored_in_utc_and_read_back_aware(session: Session, clock: ManualClock) -> None:
    berlin_time: Final = datetime.fromisoformat("2026-03-02T10:00:00+01:00")
    event: Final = _store_event(session, clock, created_at=berlin_time)
    session.expire_all()
    stored: Final = session.get(TrainingEvent, event.id)
    assert stored is not None
    assert stored.created_at == berlin_time
    assert stored.created_at.utcoffset() == timedelta(0)
    raw: Final = session.execute(text("SELECT created_at FROM training_events")).scalar_one()
    assert str(raw).startswith("2026-03-02 09:00:00")


def test_naive_timestamps_are_rejected(session: Session, clock: ManualClock) -> None:
    with pytest.raises(Exception) as error, write_transaction(session):  # noqa: PT011 (wrapped by SQLAlchemy)
        session.add(new_event(clock.now(), created_at=datetime(2026, 3, 2, 9, 0)))  # noqa: DTZ001
    assert isinstance(error.value, NaiveDatetime) or isinstance(error.value.__cause__, NaiveDatetime)


def test_foreign_keys_are_enforced(session: Session, clock: ManualClock) -> None:
    with pytest.raises(IntegrityError), write_transaction(session):
        session.add(
            FeedbackSubmission(
                event_id=999, client_submission_id="0123456789abcdef", submitted_at=clock.now(), answers={}
            ),
        )


def test_deleting_an_event_deletes_its_submissions(session: Session, clock: ManualClock) -> None:
    event: Final = _store_event(session, clock)
    _publish(session, event, clock.now())
    with write_transaction(session):
        session.add(new_submission(event, clock.now()))
    with write_transaction(session):
        session.delete(event)
    assert session.scalars(select(FeedbackSubmission)).all() == []


def test_client_submission_id_is_unique_per_event(session: Session, clock: ManualClock) -> None:
    first: Final = _store_event(session, clock)
    second: Final = _store_event(session, clock)
    _publish(session, first, clock.now())
    _publish(session, second, clock.now())
    with write_transaction(session):
        session.add(new_submission(first, clock.now()))
        session.add(new_submission(second, clock.now()))
    with pytest.raises(IntegrityError), write_transaction(session):
        session.add(new_submission(first, clock.now()))


def test_public_tokens_are_unique(session: Session, clock: ManualClock) -> None:
    first: Final = _store_event(session, clock)
    with pytest.raises(IntegrityError):
        _ = _store_event(session, clock, public_token=first.public_token)


@pytest.mark.parametrize(
    "overrides",
    [
        {"title": "  "},
        {"slug": "Not A Slug"},
        {"public_token": "ABCDEFGHJKMNPQRSTVWX"},
        {"public_token": "0123"},
        {"status": EventStatus.PUBLISHED},
        {"expected_participants": 0},
        {"notification_interval_minutes": 0},
        {
            "starts_on": datetime(2026, 3, 3, tzinfo=None).date(),  # noqa: DTZ001
            "ends_on": datetime(2026, 3, 2, tzinfo=None).date(),  # noqa: DTZ001
        },
    ],
)
def test_event_check_constraints(session: Session, clock: ManualClock, overrides: dict[str, object]) -> None:
    with pytest.raises(IntegrityError):
        _ = _store_event(session, clock, **overrides)


def test_published_questionnaire_cannot_change(session: Session, clock: ManualClock) -> None:
    event: Final = _store_event(session, clock)
    _publish(session, event, clock.now())
    with pytest.raises(IntegrityError, match="published questionnaire"), write_transaction(session):
        event.published_questionnaire = {"elements": []}
    session.rollback()
    with write_transaction(session):  # Other columns stay editable.
        event.status = EventStatus.CLOSED
        event.closed_at = clock.now()
        event.internal_notes = "Went well."


def test_public_token_cannot_change(session: Session, clock: ManualClock) -> None:
    event: Final = _store_event(session, clock)
    with pytest.raises(IntegrityError, match="public token"), write_transaction(session):
        event.public_token = "0123456789abcdefghjk"
