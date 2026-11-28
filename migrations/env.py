"""Alembic environment: migrates the SQLite database of the application."""

import sqlite3
from logging.config import fileConfig
from pathlib import Path
from typing import Final
from typing import Literal
from typing import Optional

from alembic import context
from alembic.autogenerate.api import AutogenContext
from sqlalchemy import Connection
from sqlalchemy import DateTime

from app.config import get_settings
from app.database import BEGIN_MODE_OPTION
from app.database import create_database_engine
from app.errors import ForeignKeyViolation
from app.models import Base
from app.models import UtcDateTime

_CONFIG = context.config
if _CONFIG.config_file_name is not None and _CONFIG.attributes.get("configure_logging", True):
    fileConfig(_CONFIG.config_file_name, disable_existing_loggers=False)


def _database_path() -> Path:
    """Use the path passed in by the caller (tests, the app), or the one from the settings."""
    path: Final[Optional[Path]] = _CONFIG.attributes.get("database_path")
    return path if path is not None else get_settings().database_path


def _render_item(type_: str, obj: object, _autogen_context: AutogenContext) -> str | Literal[False]:
    """Render application column types as plain SQLAlchemy types, so migrations never import app code."""
    if type_ == "type" and isinstance(obj, UtcDateTime):
        return f"sa.{DateTime()!r}"
    return False


def run_migrations_offline() -> None:
    context.configure(
        url=f"sqlite:///{_database_path()}",
        target_metadata=Base.metadata,
        literal_binds=True,
        render_as_batch=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _set_foreign_keys(connection: Connection, *, enforced: bool) -> None:
    """Switch foreign key enforcement on or off directly on the driver connection.

    SQLite ignores the foreign key pragma inside a transaction, and any
    statement sent through SQLAlchemy would start one first.
    """
    driver_connection: Final = connection.connection.driver_connection
    if not isinstance(driver_connection, sqlite3.Connection):
        raise TypeError("migrations need an sqlite3 connection")
    _ = driver_connection.execute(f"PRAGMA foreign_keys = {'ON' if enforced else 'OFF'}")


def _disable_foreign_keys(connection: Connection) -> None:
    _set_foreign_keys(connection, enforced=False)


def _enable_foreign_keys(connection: Connection) -> None:
    _set_foreign_keys(connection, enforced=True)


def _ensure_no_foreign_key_violations(connection: Connection) -> None:
    violations: Final = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        message: Final = f"the migration leaves rows with broken foreign keys: {violations[:10]}"
        raise ForeignKeyViolation(message)


def run_migrations_online() -> None:
    """Run the migrations in one write transaction with foreign keys switched off.

    A migration in batch mode recreates a table: it copies the rows, drops
    the old table, and renames the copy. With foreign keys on, dropping
    `training_events` would delete all submissions through `ON DELETE
    CASCADE`. So enforcement is off while the migrations run, and
    `PRAGMA foreign_key_check` verifies all references before the commit.

    `legacy_alter_table` stays off, so `op.rename_table` updates references
    in other tables' foreign keys, triggers, and views. A batch rebuild of a
    table that triggers of other tables refer to needs the helpers in
    `migrations/triggers.py` (see there).
    """
    engine: Final = create_database_engine(_database_path())
    try:
        with engine.connect() as plain_connection:
            _disable_foreign_keys(plain_connection)
            connection: Final = plain_connection.execution_options(**{BEGIN_MODE_OPTION: "IMMEDIATE"})
            context.configure(
                connection=connection,
                target_metadata=Base.metadata,
                render_as_batch=True,
                render_item=_render_item,
                # Our engine issues `BEGIN` itself, so DDL is transactional in
                # SQLite, too, and a failed migration leaves no half-done schema.
                transactional_ddl=True,
            )
            try:
                with context.begin_transaction():
                    context.run_migrations()
                    _ensure_no_foreign_key_violations(connection)
            finally:
                _enable_foreign_keys(plain_connection)
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
