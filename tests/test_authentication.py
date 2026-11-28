from datetime import timedelta
from typing import Final
from typing import Optional

import pytest
from argon2 import PasswordHasher
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import write_transaction
from app.errors import AdminUserExists
from app.errors import AdminUserNotFound
from app.errors import InvalidPassword
from app.errors import InvalidUsername
from app.models import AdminSession
from app.models import AdminUser
from app.services.authentication import MAX_PASSWORD_LENGTH
from app.services.authentication import find_session_user
from app.services.authentication import hash_password
from app.services.authentication import log_in
from app.services.authentication import log_out
from app.services.authentication import login_url
from app.services.authentication import reset_password
from app.services.authentication import safe_next_path
from app.services.authentication import validate_username
from app.services.authentication import verify_password
from tests.helpers import TEST_ADMIN_PASSWORD
from tests.helpers import TEST_ADMIN_USERNAME
from tests.helpers import ManualClock
from tests.helpers import new_admin


def _session_count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(AdminSession)) or 0


def test_hashes_are_argon2id_and_salted() -> None:
    first: Final = hash_password("a secret password")
    second: Final = hash_password("a secret password")
    assert first.startswith("$argon2id$")
    assert first != second
    assert verify_password(first, "a secret password")
    assert not verify_password(first, "another password")


def test_verify_rejects_a_malformed_hash() -> None:
    assert not verify_password("not a hash", "a secret password")


@pytest.mark.parametrize("username", ["", "   ", "two words", "tab\there", "x" * 65, "bell\x07"])
def test_invalid_usernames_are_rejected(username: str) -> None:
    with pytest.raises(InvalidUsername):
        _ = validate_username(username)


def test_username_is_stripped() -> None:
    assert validate_username("  anna  ") == "anna"


def test_create_admin_stores_only_a_hash(session: Session, clock: ManualClock) -> None:
    user: Final = new_admin(session, clock)
    assert user.username == TEST_ADMIN_USERNAME
    assert TEST_ADMIN_PASSWORD not in user.password_hash
    assert verify_password(user.password_hash, TEST_ADMIN_PASSWORD)
    assert user.created_at == user.password_changed_at == clock.now()


def test_create_admin_refuses_duplicates(session: Session, clock: ManualClock) -> None:
    _ = new_admin(session, clock)
    with pytest.raises(AdminUserExists):
        _ = new_admin(session, clock, username=f" {TEST_ADMIN_USERNAME} ")


@pytest.mark.parametrize("password", ["short", "x" * (MAX_PASSWORD_LENGTH + 1)])
def test_create_admin_rejects_bad_passwords(session: Session, clock: ManualClock, password: str) -> None:
    with pytest.raises(InvalidPassword):
        _ = new_admin(session, clock, password=password)


def test_log_in_with_correct_credentials(session: Session, clock: ManualClock, settings: Settings) -> None:
    user: Final = new_admin(session, clock)
    token: Final = log_in(session, clock, settings, f" {TEST_ADMIN_USERNAME} ", TEST_ADMIN_PASSWORD, None)
    assert token is not None
    found: Final = find_session_user(session, clock, token)
    assert found is not None
    assert found.id == user.id
    stored: Final = session.scalars(select(AdminSession)).one()
    assert stored.token_hash != token
    assert stored.expires_at == clock.now() + timedelta(hours=settings.session_lifetime_hours)


@pytest.mark.parametrize(
    ("username", "password"),
    [
        (TEST_ADMIN_USERNAME, "wrong password"),
        ("nobody", TEST_ADMIN_PASSWORD),
        ("", TEST_ADMIN_PASSWORD),
        (TEST_ADMIN_USERNAME, "x" * (MAX_PASSWORD_LENGTH + 1)),
        ("x" * 65, TEST_ADMIN_PASSWORD),
    ],
)
def test_log_in_fails(session: Session, clock: ManualClock, settings: Settings, username: str, password: str) -> None:
    _ = new_admin(session, clock)
    assert log_in(session, clock, settings, username, password, None) is None
    assert _session_count(session) == 0


def test_log_in_replaces_the_previous_session(session: Session, clock: ManualClock, settings: Settings) -> None:
    _ = new_admin(session, clock)
    first: Final = log_in(session, clock, settings, TEST_ADMIN_USERNAME, TEST_ADMIN_PASSWORD, None)
    assert first is not None
    second: Final = log_in(session, clock, settings, TEST_ADMIN_USERNAME, TEST_ADMIN_PASSWORD, first)
    assert second is not None
    assert second != first
    assert find_session_user(session, clock, first) is None
    assert find_session_user(session, clock, second) is not None


def test_log_in_removes_expired_sessions(session: Session, clock: ManualClock, settings: Settings) -> None:
    _ = new_admin(session, clock)
    _ = log_in(session, clock, settings, TEST_ADMIN_USERNAME, TEST_ADMIN_PASSWORD, None)
    _ = clock.advance(timedelta(hours=settings.session_lifetime_hours))
    _ = log_in(session, clock, settings, TEST_ADMIN_USERNAME, TEST_ADMIN_PASSWORD, None)
    assert _session_count(session) == 1


def test_log_in_upgrades_an_outdated_hash(session: Session, clock: ManualClock, settings: Settings) -> None:
    user: Final = new_admin(session, clock)
    weak_hash: Final = PasswordHasher(time_cost=1, memory_cost=8 * 1024).hash(TEST_ADMIN_PASSWORD)
    with write_transaction(session):
        session.get_one(AdminUser, user.id).password_hash = weak_hash
    assert log_in(session, clock, settings, TEST_ADMIN_USERNAME, TEST_ADMIN_PASSWORD, None) is not None
    session.expire_all()
    upgraded: Final = session.get_one(AdminUser, user.id).password_hash
    assert upgraded != weak_hash
    assert verify_password(upgraded, TEST_ADMIN_PASSWORD)


def test_session_expires(session: Session, clock: ManualClock, settings: Settings) -> None:
    _ = new_admin(session, clock)
    token: Final = log_in(session, clock, settings, TEST_ADMIN_USERNAME, TEST_ADMIN_PASSWORD, None)
    assert token is not None
    _ = clock.advance(timedelta(hours=settings.session_lifetime_hours) - timedelta(seconds=1))
    assert find_session_user(session, clock, token) is not None
    _ = clock.advance(timedelta(seconds=1))
    assert find_session_user(session, clock, token) is None


def test_log_out_ends_the_session(session: Session, clock: ManualClock, settings: Settings) -> None:
    _ = new_admin(session, clock)
    token: Final = log_in(session, clock, settings, TEST_ADMIN_USERNAME, TEST_ADMIN_PASSWORD, None)
    assert token is not None
    log_out(session, token)
    assert find_session_user(session, clock, token) is None


def test_reset_password_ends_all_sessions(session: Session, clock: ManualClock, settings: Settings) -> None:
    _ = new_admin(session, clock)
    token: Final = log_in(session, clock, settings, TEST_ADMIN_USERNAME, TEST_ADMIN_PASSWORD, None)
    assert token is not None
    _ = clock.advance(timedelta(minutes=1))
    reset_password(session, clock, TEST_ADMIN_USERNAME, "a completely new password")
    assert find_session_user(session, clock, token) is None
    assert _session_count(session) == 0
    assert log_in(session, clock, settings, TEST_ADMIN_USERNAME, TEST_ADMIN_PASSWORD, None) is None
    assert log_in(session, clock, settings, TEST_ADMIN_USERNAME, "a completely new password", None) is not None


def test_sessions_from_before_a_password_change_are_invalid(
    session: Session,
    clock: ManualClock,
    settings: Settings,
) -> None:
    user: Final = new_admin(session, clock)
    token: Final = log_in(session, clock, settings, TEST_ADMIN_USERNAME, TEST_ADMIN_PASSWORD, None)
    assert token is not None
    with write_transaction(session):
        session.get_one(AdminUser, user.id).password_changed_at = clock.now() + timedelta(seconds=1)
    assert find_session_user(session, clock, token) is None


def test_reset_password_of_an_unknown_admin(session: Session, clock: ManualClock) -> None:
    with pytest.raises(AdminUserNotFound):
        reset_password(session, clock, "nobody", "a completely new password")


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "https://evil.example/admin",
        "//evil.example/admin",
        "/\\evil.example",
        "\\\\evil.example",
        "javascript:alert(1)",
        "admin",
        "/",
        "/events",
        "/administrator",
        "/admin/login",
        "/admin/login?next=//evil.example",
        "/admin/\nSet-Cookie:x",
        "http:/admin",
    ],
)
def test_unsafe_next_paths_fall_back_to_the_admin_home(value: Optional[str]) -> None:
    assert safe_next_path(value) == "/admin"


@pytest.mark.parametrize("value", ["/admin", "/admin/events/3", "/admin/events?status=draft"])
def test_admin_paths_are_kept(value: str) -> None:
    assert safe_next_path(value) == value


def test_login_url() -> None:
    assert login_url() == "/admin/login"
    assert login_url("/admin") == "/admin/login"
    assert login_url("/admin/events?a=1&b=2") == "/admin/login?next=%2Fadmin%2Fevents%3Fa%3D1%26b%3D2"
    assert login_url("https://evil.example/") == "/admin/login"
