from pathlib import Path
from typing import Final

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect

from app.database import alembic_config
from app.database import create_database_engine
from app.models import Base
from tests.helpers import migrate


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
    engine: Final = create_database_engine(database_path)
    try:
        with engine.connect() as connection:
            names: Final = set(
                connection.exec_driver_sql("SELECT name FROM sqlite_master WHERE type = 'trigger'").scalars(),
            )
    finally:
        engine.dispose()
    assert names == {
        "trg_training_events_published_questionnaire_immutable",
        "trg_training_events_public_token_immutable",
    }
