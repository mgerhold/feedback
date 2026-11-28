"""A backup of a running application can be restored, and the application starts with the restored data."""

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Final

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cli import main
from app.context import app_context
from app.database import alembic_config
from app.database import create_database_engine
from app.database import write_transaction
from app.models import EventStatus
from app.models import FeedbackSubmission
from app.models import TrainingEvent
from tests.helpers import TEST_START_TIME
from tests.helpers import ManualClock
from tests.helpers import log_in
from tests.helpers import make_settings
from tests.helpers import migrate
from tests.helpers import new_admin
from tests.helpers import new_event
from tests.helpers import new_submission


def _store_data(session: Session, clock: ManualClock) -> None:
    _ = new_admin(session, clock)
    event: Final = new_event(
        TEST_START_TIME,
        status=EventStatus.PUBLISHED,
        published_questionnaire={"elements": []},
        published_at=TEST_START_TIME,
    )
    with write_transaction(session):
        session.add(event)
    with write_transaction(session):
        session.add(new_submission(event, TEST_START_TIME))


def _restore(backup: Path, target: Path) -> None:
    """Replace the database file and remove its -wal/-shm files, as `ops/restore.sh` does."""
    for suffix in ("-wal", "-shm"):
        Path(f"{target}{suffix}").unlink(missing_ok=True)
    _ = shutil.copyfile(backup, target)


def _current_revisions(database_path: Path) -> set[str]:
    engine: Final = create_database_engine(database_path)
    try:
        with engine.connect() as connection:
            return set(MigrationContext.configure(connection).get_current_heads())
    finally:
        engine.dispose()


def test_a_backup_of_the_running_app_can_be_restored(
    client: TestClient,
    session: Session,
    clock: ManualClock,
    database_path: Path,
    tmp_path: Path,
) -> None:
    _store_data(session, clock)
    assert client.get("/healthz").status_code == 200

    # Back up while the application is running and holds its connections.
    backup: Final = tmp_path / "backup" / "feedback.db"
    backup.parent.mkdir()
    assert main(["backup", str(backup), "--database", str(database_path)]) == 0
    with closing(sqlite3.connect(f"{backup.as_uri()}?mode=ro", uri=True)) as copy:
        assert copy.execute("PRAGMA integrity_check").fetchall() == [("ok",)]

    # Restore to a new place, over a stale database with leftover WAL files.
    restored: Final = tmp_path / "restored" / "feedback.db"
    restored.parent.mkdir()
    _ = restored.write_bytes(b"an older database")
    _ = Path(f"{restored}-wal").write_bytes(b"stale")
    _ = Path(f"{restored}-shm").write_bytes(b"stale")
    _restore(backup, restored)
    assert not Path(f"{restored}-wal").exists()
    assert not Path(f"{restored}-shm").exists()

    # The restore procedure applies the migrations; the backup is at head already.
    migrate(restored)
    heads: Final = set(ScriptDirectory.from_config(alembic_config(restored)).get_heads())
    assert _current_revisions(restored) == heads

    from app.main import create_app  # Imported here, after the test environment is set.

    restored_app: Final[FastAPI] = create_app(make_settings(restored), ManualClock())
    try:
        with TestClient(restored_app, base_url="https://testserver") as restored_client:
            assert restored_client.get("/healthz").json() == {"status": "ok"}
            assert log_in(restored_client).status_code == 303
            with app_context(restored_app).session_factory() as restored_session:
                assert restored_session.scalar(select(func.count()).select_from(TrainingEvent)) == 1
                assert restored_session.scalar(select(func.count()).select_from(FeedbackSubmission)) == 1
    finally:
        app_context(restored_app).engine.dispose()
