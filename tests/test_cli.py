import getpass
import io
import sqlite3
import sys
from collections.abc import Generator
from contextlib import closing
from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from sqlalchemy import select

from app.cli import backup_database
from app.cli import main
from app.config import get_settings
from app.database import create_database_engine
from app.database import create_session_factory
from app.models import AdminUser
from app.services.authentication import verify_password


def _make_wal_database(path: Path) -> sqlite3.Connection:
    """Leave a connection open with a committed row still in the WAL file, as in a running app."""
    connection: Final = sqlite3.connect(path)
    _ = connection.execute("PRAGMA journal_mode = WAL")
    _ = connection.execute("PRAGMA wal_autocheckpoint = 0")
    _ = connection.execute("CREATE TABLE notes (text TEXT)")
    _ = connection.execute("INSERT INTO notes VALUES ('kept')")
    connection.commit()
    return connection


def test_backup_includes_changes_still_in_the_wal(tmp_path: Path) -> None:
    source: Final = tmp_path / "live.db"
    target: Final = tmp_path / "backup.db"
    live: Final = _make_wal_database(source)
    try:
        assert Path(f"{source}-wal").stat().st_size > 0
        assert main(["backup", str(target), "--database", str(source)]) == 0
    finally:
        live.close()
    with closing(sqlite3.connect(target)) as copy:
        assert copy.execute("SELECT text FROM notes").fetchall() == [("kept",)]
        assert copy.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_backup_refuses_to_overwrite(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source: Final = tmp_path / "live.db"
    _make_wal_database(source).close()
    target: Final = tmp_path / "backup.db"
    _ = target.write_bytes(b"older backup")
    assert main(["backup", str(target), "--database", str(source)]) == 1
    assert "exists already" in capsys.readouterr().err
    assert target.read_bytes() == b"older backup"


def test_backup_of_a_missing_database_fails_without_creating_it(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source: Final = tmp_path / "missing.db"
    assert main(["backup", str(tmp_path / "backup.db"), "--database", str(source)]) == 1
    assert "database file not found" in capsys.readouterr().err
    assert not source.exists()
    assert not (tmp_path / "backup.db").exists()


def test_backup_uses_the_configured_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source: Final = tmp_path / "configured.db"
    _make_wal_database(source).close()
    monkeypatch.setenv("DATABASE_PATH", str(source))
    get_settings.cache_clear()
    try:
        target: Final = tmp_path / "backup.db"
        assert main(["backup", str(target)]) == 0
        assert target.is_file()
    finally:
        get_settings.cache_clear()


def test_backup_database_function(tmp_path: Path) -> None:
    source: Final = tmp_path / "live.db"
    _make_wal_database(source).close()
    backup_database(source, tmp_path / "copy.db")
    assert (tmp_path / "copy.db").is_file()


def test_failed_backup_leaves_no_partial_target(tmp_path: Path) -> None:
    source: Final = tmp_path / "live.db"
    _ = source.write_bytes(b"not a database" * 100)
    target: Final = tmp_path / "backup" / "copy.db"
    target.parent.mkdir()
    with pytest.raises(sqlite3.DatabaseError):
        backup_database(source, target)
    assert list(target.parent.iterdir()) == []
    source.unlink()
    _make_wal_database(source).close()
    backup_database(source, target)  # the next run is not refused
    assert list(target.parent.iterdir()) == [target]


def test_a_command_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        _ = main([])
    assert "COMMAND" in capsys.readouterr().err


@pytest.fixture
def configured_database(database_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Path]:
    """Point the CLI at the migrated test database."""
    monkeypatch.setenv("DATABASE_PATH", str(database_path))
    monkeypatch.setenv("DEFAULT_LANGUAGE", "de")
    get_settings.cache_clear()
    yield database_path
    get_settings.cache_clear()


def _admin(database_path: Path, username: str) -> Optional[AdminUser]:
    engine: Final = create_database_engine(database_path)
    try:
        with create_session_factory(engine)() as session:
            return session.scalars(select(AdminUser).where(AdminUser.username == username)).one_or_none()
    finally:
        engine.dispose()


def _answer_prompts(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[str]:
    prompts: Final[list[str]] = []
    remaining: Final = list(answers)

    def fake_getpass(prompt: str = "Password: ") -> str:
        prompts.append(prompt)
        return remaining.pop(0)

    monkeypatch.setattr(getpass, "getpass", fake_getpass)
    return prompts


def test_create_admin_asks_for_the_password_twice(
    configured_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    prompts: Final = _answer_prompts(monkeypatch, "a long enough password", "a long enough password")
    assert main(["create-admin", "anna"]) == 0
    assert len(prompts) == 2
    assert "Created the administrator 'anna'" in capsys.readouterr().out
    user: Final = _admin(configured_database, "anna")
    assert user is not None
    assert user.preferred_language == "de"
    assert verify_password(user.password_hash, "a long enough password")


def test_create_admin_rejects_a_mismatched_confirmation(
    configured_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = _answer_prompts(monkeypatch, "a long enough password", "a different password")
    assert main(["create-admin", "anna"]) == 1
    assert "do not match" in capsys.readouterr().err
    assert _admin(configured_database, "anna") is None


def test_create_admin_reads_the_password_from_stdin(
    configured_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("password from a script\nignored\n"))
    assert main(["create-admin", "anna", "--language", "en", "--password-stdin"]) == 0
    user: Final = _admin(configured_database, "anna")
    assert user is not None
    assert user.preferred_language == "en"
    assert verify_password(user.password_hash, "password from a script")


def test_create_admin_rejects_a_short_password(
    configured_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("short\n"))
    assert main(["create-admin", "anna", "--password-stdin"]) == 1
    assert "the password must have 12 to 1024 characters" in capsys.readouterr().err
    assert _admin(configured_database, "anna") is None


def test_create_admin_refuses_an_existing_username(
    configured_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("a long enough password\n"))
    assert main(["create-admin", "anna", "--password-stdin"]) == 0
    monkeypatch.setattr(sys, "stdin", io.StringIO("another long password\n"))
    assert main(["create-admin", "anna", "--password-stdin"]) == 1
    assert "exists already" in capsys.readouterr().err


def test_reset_password(
    configured_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("a long enough password\n"))
    assert main(["create-admin", "anna", "--password-stdin"]) == 0
    _ = _answer_prompts(monkeypatch, "the new password!", "the new password!")
    assert main(["reset-password", "anna"]) == 0
    assert "ended all of its sessions" in capsys.readouterr().out
    user: Final = _admin(configured_database, "anna")
    assert user is not None
    assert verify_password(user.password_hash, "the new password!")


def test_reset_password_of_an_unknown_admin(
    configured_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    prompts: Final = _answer_prompts(monkeypatch, "a long enough password", "a long enough password")
    assert main(["reset-password", "Nobody"]) == 1
    assert "no administrator named 'nobody'" in capsys.readouterr().err
    assert prompts == []


def test_reset_password_finds_the_admin_in_any_case(
    configured_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("a long enough password\n"))
    assert main(["create-admin", "Anna", "--password-stdin"]) == 0
    assert "Created the administrator 'anna'" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO("the new password!\n"))
    assert main(["reset-password", "ANNA", "--password-stdin"]) == 0
    assert "Changed the password of 'anna'" in capsys.readouterr().out
    user: Final = _admin(configured_database, "anna")
    assert user is not None
    assert verify_password(user.password_hash, "the new password!")


def test_create_admin_checks_the_username_before_asking_for_the_password(
    configured_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("a long enough password\n"))
    assert main(["create-admin", "anna", "--password-stdin"]) == 0
    prompts: Final = _answer_prompts(monkeypatch, "another long password", "another long password")
    assert main(["create-admin", "ANNA"]) == 1
    assert main(["create-admin", "two words"]) == 1
    assert "exists already" in capsys.readouterr().err
    assert prompts == []


@pytest.mark.parametrize("interruption", [EOFError, KeyboardInterrupt])
def test_an_interrupted_password_prompt_fails_cleanly(
    configured_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interruption: type[BaseException],
) -> None:
    def interrupted_getpass(prompt: str = "Password: ") -> str:
        del prompt
        raise interruption

    monkeypatch.setattr(getpass, "getpass", interrupted_getpass)
    assert main(["create-admin", "anna"]) == 1
    assert "error: no password was entered" in capsys.readouterr().err
    assert _admin(configured_database, "anna") is None


def test_admin_commands_check_the_database_before_asking_for_the_password(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "missing.db"))
    prompts: Final = _answer_prompts(monkeypatch, "a long enough password", "a long enough password")
    get_settings.cache_clear()
    try:
        assert main(["create-admin", "anna"]) == 1
        assert main(["reset-password", "anna"]) == 1
    finally:
        get_settings.cache_clear()
    assert "database file not found" in capsys.readouterr().err
    assert prompts == []


def test_password_is_not_accepted_as_an_argument(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        _ = main(["create-admin", "anna", "--password", "secret"])
    assert "unrecognized arguments" in capsys.readouterr().err


def test_admin_commands_need_an_existing_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing: Final = tmp_path / "missing.db"
    monkeypatch.setenv("DATABASE_PATH", str(missing))
    monkeypatch.setattr(sys, "stdin", io.StringIO("a long enough password\n"))
    get_settings.cache_clear()
    try:
        assert main(["create-admin", "anna", "--password-stdin"]) == 1
    finally:
        get_settings.cache_clear()
    assert "database file not found" in capsys.readouterr().err
    assert not missing.exists()


def test_admin_commands_need_a_migrated_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty: Final = tmp_path / "empty.db"
    sqlite3.connect(empty).close()
    monkeypatch.setenv("DATABASE_PATH", str(empty))
    monkeypatch.setattr(sys, "stdin", io.StringIO("a long enough password\n"))
    get_settings.cache_clear()
    try:
        assert main(["create-admin", "anna", "--password-stdin"]) == 1
    finally:
        get_settings.cache_clear()
    assert "not migrated" in capsys.readouterr().err
