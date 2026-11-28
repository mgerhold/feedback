"""The SQLite engine, its connection settings, sessions, and write transactions."""

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Final
from typing import Literal

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection
from sqlalchemy import Engine
from sqlalchemy import create_engine
from sqlalchemy import event
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import ConnectionPoolEntry

from app.errors import DatabaseNotMigrated
from app.errors import InvalidBeginMode
from app.errors import NestedWriteTransaction
from app.errors import PendingChangesBeforeWrite
from app.errors import WriteOutsideTransaction

type BeginMode = Literal["DEFERRED", "IMMEDIATE"]

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_ALEMBIC_INI = _PROJECT_ROOT / "alembic.ini"

# How long a connection waits for a lock held by another connection before
# it gives up with "database is locked".
BUSY_TIMEOUT_MILLISECONDS = 5000

# AnyIO runs sync route handlers in up to 40 threads by default. Each may
# hold one connection, so the pool allows as many, and no request waits for
# a free connection while a thread is available.
_MAX_CONNECTIONS = 40
_POOL_SIZE = 10

BEGIN_MODE_OPTION = "sqlite_begin_mode"
_BEGIN_MODES: tuple[BeginMode, ...] = ("DEFERRED", "IMMEDIATE")
_IN_WRITE_TRANSACTION = "in_write_transaction"


def _configure_connection(dbapi_connection: sqlite3.Connection, _connection_record: ConnectionPoolEntry) -> None:
    """Apply the connection settings that SQLite does not store in the database file itself.

    The driver’s own transaction handling is switched off, so that
    `_begin()` can issue the `BEGIN` statement with the wanted locking mode.
    """
    dbapi_connection.isolation_level = None
    cursor: Final = dbapi_connection.cursor()
    try:
        _ = cursor.execute("PRAGMA journal_mode = WAL")
        _ = cursor.execute("PRAGMA foreign_keys = ON")
        _ = cursor.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MILLISECONDS}")
        _ = cursor.execute("PRAGMA synchronous = NORMAL")
        # Reads only until `_begin()` starts a write transaction.
        _ = cursor.execute("PRAGMA query_only = 1")
    finally:
        cursor.close()


def _begin(connection: Connection) -> None:
    """Start a transaction: `IMMEDIATE` ones may write, all others are read-only.

    A write in a deferred transaction would only take the lock at its first
    write and could then fail at once with `SQLITE_BUSY_SNAPSHOT`, ignoring
    the busy timeout. `query_only` makes SQLite reject such writes, so every
    write has to go through `write_transaction()` (or another connection with
    the `IMMEDIATE` begin mode, such as the migrations).
    """
    requested: Final[object] = connection.get_execution_options().get(BEGIN_MODE_OPTION, "DEFERRED")
    mode: Final = next((mode for mode in _BEGIN_MODES if mode == requested), None)
    if mode is None:
        message: Final = f"unknown SQLite begin mode: {requested!r}"
        raise InvalidBeginMode(message)
    _ = connection.exec_driver_sql(f"PRAGMA query_only = {int(mode == 'DEFERRED')}")
    _ = connection.exec_driver_sql(f"BEGIN {mode}")


def create_database_engine(database_path: Path) -> Engine:
    """Create an engine for the SQLite file, creating its directory when needed."""
    database_path.parent.mkdir(parents=True, exist_ok=True)
    engine: Final = create_engine(
        f"sqlite:///{database_path}",
        connect_args={"check_same_thread": False, "timeout": BUSY_TIMEOUT_MILLISECONDS / 1000},
        pool_size=_POOL_SIZE,
        max_overflow=_MAX_CONNECTIONS - _POOL_SIZE,
    )
    event.listen(engine, "connect", _configure_connection)
    event.listen(engine, "begin", _begin)
    return engine


def _reject_write_outside_transaction(session: Session, _flush_context: object, _instances: object) -> None:
    if not session.info.get(_IN_WRITE_TRANSACTION) and (session.new or session.dirty or session.deleted):
        raise WriteOutsideTransaction("database changes must be made inside write_transaction()")


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create the factory for sessions, which only allows changes inside `write_transaction()`."""
    factory: Final = sessionmaker(engine, expire_on_commit=False)
    event.listen(factory, "before_flush", _reject_write_outside_transaction)
    return factory


@contextmanager
def write_transaction(session: Session) -> Generator[None]:
    """Run the block in a transaction that holds SQLite’s write lock from its first statement.

    `BEGIN IMMEDIATE` takes the lock up front, so everything that is read in
    the block stays valid until the commit, and a concurrent writer waits
    instead of failing halfway. This makes check-then-write sequences atomic,
    for example checking that an event is published and storing a submission.
    The block commits when it ends and rolls back on an exception.

    A read transaction that the session has open is ended first. Objects
    loaded in it stay usable and are reloaded on their next access. Unsaved
    changes are not allowed at that point, because they would be lost.
    Keep the block short: no network calls inside it.
    """
    if session.info.get(_IN_WRITE_TRANSACTION):
        raise NestedWriteTransaction("write_transaction() cannot be nested")
    if session.new or session.dirty or session.deleted:
        raise PendingChangesBeforeWrite("make changes inside write_transaction(), not before it")
    if session.in_transaction():
        session.rollback()
    session.info[_IN_WRITE_TRANSACTION] = True
    try:
        with session.begin():
            _ = session.connection(execution_options={BEGIN_MODE_OPTION: "IMMEDIATE"})
            yield
    finally:
        session.info[_IN_WRITE_TRANSACTION] = False


def alembic_config(database_path: Path) -> Config:
    """Return the Alembic configuration for migrating the given database file."""
    config: Final = Config(_ALEMBIC_INI)
    config.attributes["database_path"] = database_path
    return config


def ensure_database_is_migrated(engine: Engine, database_path: Path) -> None:
    """Raise `DatabaseNotMigrated` unless the schema is at the newest migration."""
    script: Final = ScriptDirectory.from_config(alembic_config(database_path))
    expected: Final = set(script.get_heads())
    with engine.connect() as connection:
        current: Final = set(MigrationContext.configure(connection).get_current_heads())
    if current != expected:
        message: Final = (
            f"the database at {database_path} is not migrated to the newest schema "
            + f"(current: {sorted(current) or 'empty'}, expected: {sorted(expected)}); "
            + "run `alembic upgrade head` (or `just migrate`) first"
        )
        raise DatabaseNotMigrated(message)
