"""Command-line interface for operating the application, run as `python -m app.cli` or `training-feedback`."""

import argparse
import getpass
import os
import sqlite3
import sys
import tempfile
from collections.abc import Callable
from collections.abc import Generator
from collections.abc import Sequence
from contextlib import closing
from contextlib import contextmanager
from pathlib import Path
from typing import Final
from typing import Optional

from sqlalchemy.orm import Session

from app.clock import SystemClock
from app.config import SUPPORTED_LANGUAGES
from app.config import Language
from app.config import get_settings
from app.database import create_database_engine
from app.database import create_session_factory
from app.database import ensure_database_is_migrated
from app.errors import AdminUserExists
from app.errors import AdminUserNotFound
from app.errors import BackupSourceMissing
from app.errors import BackupTargetExists
from app.errors import DatabaseNotMigrated
from app.errors import DomainError
from app.errors import PasswordEntryAborted
from app.errors import PasswordMismatch
from app.services.authentication import create_admin
from app.services.authentication import find_admin
from app.services.authentication import normalize_username
from app.services.authentication import reset_password
from app.services.authentication import validate_new_password
from app.services.authentication import validate_username
from app.services.builtin_content import ensure_builtin_content

type Command = Callable[[argparse.Namespace], int]


def backup_database(source: Path, target: Path) -> None:
    """Copy a live database consistently with SQLite’s backup API, including changes still in the WAL file.

    The target must not exist yet, so an earlier backup is never
    overwritten by mistake. The copy goes to a temporary file next to the
    target, which is renamed only when the copy is complete, so a failed
    backup leaves no partial target behind.
    """
    if not source.is_file():
        message: Final = f"database file not found: {source}"
        raise BackupSourceMissing(message)
    target_message: Final = f"backup target exists already: {target}"
    if target.exists():
        raise BackupTargetExists(target_message)
    descriptor, temporary_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    os.close(descriptor)
    temporary: Final = Path(temporary_name)
    try:
        # `mode=rw` never creates a missing file, unlike a plain connect.
        with (
            closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=rw", uri=True)) as source_connection,
            closing(sqlite3.connect(temporary)) as target_connection,
        ):
            source_connection.backup(target_connection)
        if target.exists():  # created while the copy ran
            raise BackupTargetExists(target_message)
        _ = temporary.rename(target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _run_backup(arguments: argparse.Namespace) -> int:
    target: Final[Path] = arguments.path
    source: Final[Path] = arguments.database or get_settings().database_path
    backup_database(source, target)
    print(f"Backed up {source} to {target}")
    return 0


def _run_seed_builtin(arguments: argparse.Namespace) -> int:
    del arguments
    settings: Final = get_settings()
    engine: Final = create_database_engine(settings.database_path)
    try:
        ensure_database_is_migrated(engine, settings.database_path)
        with create_session_factory(engine)() as session:
            created: Final = ensure_builtin_content(session, SystemClock())
    finally:
        engine.dispose()
    print(f"Created {created} built-in templates")
    return 0


@contextmanager
def _database_session() -> Generator[Session]:
    """Open the configured database, which must exist and be migrated."""
    path: Final = get_settings().database_path
    if not path.is_file():
        message: Final = f"database file not found: {path}; run `alembic upgrade head` (or `just migrate`) first"
        raise DatabaseNotMigrated(message)
    engine: Final = create_database_engine(path)
    try:
        ensure_database_is_migrated(engine, path)
        with create_session_factory(engine)() as session:
            yield session
    finally:
        engine.dispose()


def _ask_for_password(prompt: str) -> str:
    try:
        return getpass.getpass(prompt)
    except (EOFError, KeyboardInterrupt):
        # Leave the line of the prompt before the error message.
        print(file=sys.stderr)
        raise PasswordEntryAborted("no password was entered") from None


def _read_new_password(from_stdin: bool) -> str:
    """Read the password from the first line of standard input, or ask for it twice on the terminal."""
    if from_stdin:
        return validate_new_password(sys.stdin.readline().removesuffix("\n").removesuffix("\r"))
    password: Final = validate_new_password(_ask_for_password("New password: "))
    if _ask_for_password("Repeat the new password: ") != password:
        raise PasswordMismatch("the passwords do not match")
    return password


def _run_create_admin(arguments: argparse.Namespace) -> int:
    username: Final = validate_username(arguments.username)
    language: Final[Language] = arguments.language or get_settings().default_language
    with _database_session() as session:
        # Checked before asking for the password; `create_admin()` checks again in its transaction.
        if find_admin(session, username) is not None:
            message: Final = f"an administrator named {username!r} exists already"
            raise AdminUserExists(message)
        # No read transaction stays open while the user types.
        session.rollback()
        password: Final = _read_new_password(arguments.password_stdin)
        user: Final = create_admin(session, SystemClock(), username, password, language)
    print(f"Created the administrator {user.username!r}")
    return 0


def _run_reset_password(arguments: argparse.Namespace) -> int:
    username: Final = normalize_username(arguments.username)
    with _database_session() as session:
        if find_admin(session, username) is None:
            message: Final = f"there is no administrator named {username!r}"
            raise AdminUserNotFound(message)
        session.rollback()
        password: Final = _read_new_password(arguments.password_stdin)
        reset_password(session, SystemClock(), username, password)
    print(f"Changed the password of {username!r} and ended all of its sessions")
    return 0


def _add_password_stdin_argument(parser: argparse.ArgumentParser) -> None:
    _ = parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the password from the first line of standard input instead of asking for it, for scripts",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser: Final = argparse.ArgumentParser(prog="training-feedback", description=__doc__)
    commands: Final = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    backup: Final = commands.add_parser("backup", help="copy the database consistently to a new file")
    _ = backup.add_argument("path", type=Path, help="the backup file to create; it must not exist")
    _ = backup.add_argument(
        "--database",
        type=Path,
        default=None,
        help="the database to back up (default: DATABASE_PATH from the configuration)",
    )
    backup.set_defaults(handler=_run_backup)

    seed: Final = commands.add_parser("seed-builtin", help="create missing built-in templates")
    seed.set_defaults(handler=_run_seed_builtin)
    create: Final = commands.add_parser("create-admin", help="create an administrator account")
    _ = create.add_argument("username", help="the login name of the new administrator")
    _ = create.add_argument(
        "--language",
        choices=SUPPORTED_LANGUAGES,
        default=None,
        help="language of the emails to this administrator (default: DEFAULT_LANGUAGE)",
    )
    _add_password_stdin_argument(create)
    create.set_defaults(handler=_run_create_admin)

    reset: Final = commands.add_parser(
        "reset-password",
        help="set a new password for an administrator and end all of its sessions",
    )
    _ = reset.add_argument("username", help="the login name of the administrator")
    _add_password_stdin_argument(reset)
    reset.set_defaults(handler=_run_reset_password)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the command given on the command line and return the exit code."""
    arguments: Final = _build_parser().parse_args(argv)
    handler: Final[Command] = arguments.handler
    try:
        return handler(arguments)
    except DomainError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
