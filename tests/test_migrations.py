import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect
from sqlalchemy.exc import OperationalError

from app.database import alembic_config
from app.database import create_database_engine
from app.database import create_session_factory
from app.database import write_transaction
from app.errors import ForeignKeyViolation
from app.models import Base
from app.models import EventStatus
from app.models import JsonObject
from app.models import PublishedQuestion
from app.models import QuestionType
from migrations.triggers import ALL_TRIGGERS
from migrations.triggers import trigger_name
from tests.helpers import IMMUTABILITY_TRIGGERS
from tests.helpers import TEST_START_TIME
from tests.helpers import immutability_triggers
from tests.helpers import migrate
from tests.helpers import new_event
from tests.helpers import new_submission

_MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
_BATCH_REBUILD = """
    with rebuilding_training_events(op):
        with op.batch_alter_table("training_events", recreate="always") as batch_op:
            batch_op.add_column(sa.Column("extra", sa.Integer(), nullable=True))
"""
_BATCH_REBUILD_WITHOUT_HELPER = """
    with op.batch_alter_table("training_events", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("extra", sa.Integer(), nullable=True))
"""
_PUBLISHED_QUESTIONS_REBUILD = """
    with rebuilding_published_questions(op):
        with op.batch_alter_table("published_questions", recreate="always") as batch_op:
            batch_op.add_column(sa.Column("extra", sa.Integer(), nullable=True))
"""
_RENAME_AND_BACK = """
    op.rename_table("training_events", "renamed_events")
    op.rename_table("renamed_events", "training_events")
"""
_SNAPSHOT: Final[JsonObject] = {"elements": [{"id": "q1", "type": "free_text"}]}
_ORPHAN_SUBMISSION = """
    op.execute(
        "INSERT INTO feedback_submissions (event_id, client_submission_id, submitted_at, answers) "
        + "VALUES (999, '0123456789abcdef', '2026-03-02 09:00:00.000000', '{}')"
    )
"""


def _differences(database_path: Path) -> list[object]:
    engine: Final = create_database_engine(database_path)
    try:
        with engine.connect() as connection:
            context: Final = MigrationContext.configure(connection, opts={"render_as_batch": True})
            return list(compare_metadata(context, Base.metadata))
    finally:
        engine.dispose()


def test_migrations_create_exactly_the_model_schema(tmp_path: Path) -> None:
    path: Final = tmp_path / "fresh.db"
    migrate(path)
    assert _differences(path) == []


def test_there_is_a_single_head() -> None:
    script: Final = ScriptDirectory.from_config(alembic_config(Path("unused.db")))
    assert len(script.get_heads()) == 1


def test_downgrade_to_base_and_upgrade_again(tmp_path: Path) -> None:
    path: Final = tmp_path / "roundtrip.db"
    migrate(path)
    config: Final = alembic_config(path)
    config.attributes["configure_logging"] = False
    command.downgrade(config, "base")
    engine: Final = create_database_engine(path)
    try:
        assert set(inspect(engine).get_table_names()) == {"alembic_version"}
    finally:
        engine.dispose()
    migrate(path)
    assert _differences(path) == []


def test_immutability_triggers_exist(database_path: Path) -> None:
    assert immutability_triggers(database_path) == IMMUTABILITY_TRIGGERS


def _normalized(sql: str) -> str:
    return " ".join(sql.split())


def test_trigger_sql_matches_the_migrated_schema(database_path: Path) -> None:
    """`migrations/triggers.py` holds the SQL that the migrations created, so its helpers recreate them as they are."""
    with closing(sqlite3.connect(database_path)) as connection:
        stored: Final = {
            str(name): _normalized(str(sql))
            for name, sql in connection.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")
        }
    assert stored == {trigger_name(sql): _normalized(sql) for sql in ALL_TRIGGERS}


def _store_event_with_submission(database_path: Path) -> None:
    engine: Final = create_database_engine(database_path)
    try:
        with create_session_factory(engine)() as session:
            event: Final = new_event(TEST_START_TIME)
            with write_transaction(session):
                session.add(event)
            with write_transaction(session):
                event.status = EventStatus.PUBLISHED
                event.published_questionnaire = _SNAPSHOT
                event.published_at = TEST_START_TIME
                session.add(new_submission(event, TEST_START_TIME))
                session.add(
                    PublishedQuestion(
                        event_id=event.id, element_id="q1", question_type=QuestionType.FREE_TEXT, position=0
                    ),
                )
    finally:
        engine.dispose()


def _upgrade_with_extra_revision(tmp_path: Path, database_path: Path, upgrade_body: str) -> None:
    """Run the real migrations plus one more test revision through the real `env.py`."""
    script_dir: Final = tmp_path / "migrations"
    _ = shutil.copytree(_MIGRATIONS_DIR, script_dir, ignore=shutil.ignore_patterns("__pycache__"))
    config: Final = alembic_config(database_path)
    config.attributes["configure_logging"] = False
    config.set_main_option("script_location", str(script_dir))
    head: Final = ScriptDirectory.from_config(config).get_current_head()
    _ = (script_dir / "versions" / "99999999_test_extra.py").write_text(
        f"""import sqlalchemy as sa
from alembic import op

from migrations.triggers import rebuilding_published_questions
from migrations.triggers import rebuilding_training_events

revision = "test_extra"
down_revision = {head!r}
branch_labels = None
depends_on = None


def upgrade():
{upgrade_body}
""",
        encoding="utf-8",
    )
    command.upgrade(config, "head")


def _count(database_path: Path, table: str) -> int:
    with closing(sqlite3.connect(database_path)) as connection:
        row: Final = connection.execute(f"SELECT count(*) FROM {table}").fetchone()  # noqa: S608 (fixed table names)
    return int(row[0])


def _rejected(database_path: Path, sql: str) -> str:
    """Run the statement with foreign keys on and return the error message it fails with."""
    with closing(sqlite3.connect(database_path)) as connection:
        _ = connection.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError) as error:
            _ = connection.execute(sql)
    return str(error.value)


def _assert_all_triggers_work(database_path: Path) -> None:
    assert immutability_triggers(database_path) == IMMUTABILITY_TRIGGERS
    assert "cannot be changed" in _rejected(database_path, "UPDATE training_events SET published_questionnaire = '{}'")
    assert "cannot be changed" in _rejected(database_path, "UPDATE training_events SET public_token = NULL")
    assert "cannot be changed" in _rejected(database_path, "UPDATE published_questions SET position = 9")
    assert "only with their event" in _rejected(database_path, "DELETE FROM published_questions")
    assert "must match" in _rejected(
        database_path,
        """
        INSERT INTO published_questions (event_id, element_id, question_type, position)
        VALUES ((SELECT id FROM training_events), 'q2', 'free_text', 1)
        """,
    )
    with closing(sqlite3.connect(database_path)) as connection, connection:
        _ = connection.execute("UPDATE training_events SET status = 'closed', closed_at = '2026-03-02 09:00:00.000000'")
    assert "only for published events" in _rejected(
        database_path,
        """
        INSERT INTO feedback_submissions (event_id, client_submission_id, submitted_at, answers)
        VALUES ((SELECT id FROM training_events), 'fedcba9876543210', '2026-03-02 09:00:00.000000', '{}')
        """,
    )


def _assert_rows_kept(database_path: Path) -> None:
    assert _count(database_path, "training_events") == 1
    assert _count(database_path, "feedback_submissions") == 1
    assert _count(database_path, "published_questions") == 1
    with closing(sqlite3.connect(database_path)) as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_rebuilding_events_in_batch_mode_keeps_rows_and_triggers(tmp_path: Path) -> None:
    path: Final = tmp_path / "rebuild.db"
    migrate(path)
    _store_event_with_submission(path)
    _upgrade_with_extra_revision(tmp_path, path, _BATCH_REBUILD)
    _assert_rows_kept(path)
    _assert_all_triggers_work(path)


def test_rebuilding_published_questions_in_batch_mode_keeps_rows_and_triggers(tmp_path: Path) -> None:
    path: Final = tmp_path / "rebuild_questions.db"
    migrate(path)
    _store_event_with_submission(path)
    _upgrade_with_extra_revision(tmp_path, path, _PUBLISHED_QUESTIONS_REBUILD)
    _assert_rows_kept(path)
    _assert_all_triggers_work(path)


def test_rebuilding_events_without_the_helper_fails_and_is_rolled_back(tmp_path: Path) -> None:
    """The batch rename fails on the triggers of other tables that refer to `training_events`."""
    path: Final = tmp_path / "unprotected.db"
    migrate(path)
    _store_event_with_submission(path)
    with pytest.raises(OperationalError, match="training_events"):
        _upgrade_with_extra_revision(tmp_path, path, _BATCH_REBUILD_WITHOUT_HELPER)
    _assert_rows_kept(path)
    _assert_all_triggers_work(path)


def test_renaming_a_table_updates_the_triggers_of_other_tables(tmp_path: Path) -> None:
    """Without `legacy_alter_table`, a rename rewrites the references in the triggers of other tables."""
    path: Final = tmp_path / "rename.db"
    migrate(path)
    _store_event_with_submission(path)
    _upgrade_with_extra_revision(tmp_path, path, _RENAME_AND_BACK)
    _assert_rows_kept(path)
    _assert_all_triggers_work(path)


def test_migration_leaving_broken_foreign_keys_is_rolled_back(tmp_path: Path) -> None:
    path: Final = tmp_path / "orphan.db"
    migrate(path)
    with pytest.raises(ForeignKeyViolation):
        _upgrade_with_extra_revision(tmp_path, path, _ORPHAN_SUBMISSION)
    assert _count(path, "feedback_submissions") == 0
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone() != ("test_extra",)
