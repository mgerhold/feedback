"""Command-line interface for operating the application, run as `python -m app.cli` or `training-feedback`."""

import argparse
import sqlite3
import sys
from collections.abc import Callable
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Final
from typing import Optional

from app.clock import SystemClock
from app.config import get_settings
from app.database import create_database_engine
from app.database import create_session_factory
from app.database import ensure_database_is_migrated
from app.errors import BackupSourceMissing
from app.errors import BackupTargetExists
from app.errors import DomainError
from app.services.builtin_content import ensure_builtin_content

type Command = Callable[[argparse.Namespace], int]


def backup_database(source: Path, target: Path) -> None:
    """Copy a live database consistently with SQLite’s backup API, including changes still in the WAL file.

    The target must not exist yet, so an earlier backup is never
    overwritten by mistake.
    """
    if not source.is_file():
        message: Final = f"database file not found: {source}"
        raise BackupSourceMissing(message)
    if target.exists():
        target_message: Final = f"backup target exists already: {target}"
        raise BackupTargetExists(target_message)
    # `mode=rw` never creates a missing file, unlike a plain connect.
    with (
        closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=rw", uri=True)) as source_connection,
        closing(sqlite3.connect(target)) as target_connection,
    ):
        source_connection.backup(target_connection)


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
