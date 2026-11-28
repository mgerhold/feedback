"""Administrator accounts, Argon2id password hashes, login sessions, and the guard of the admin pages."""

import hashlib
import hmac
import re
import secrets
import unicodedata
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Annotated
from typing import Final
from typing import Optional
from urllib.parse import quote
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError
from argon2.exceptions import VerificationError
from fastapi import Depends
from sqlalchemy import delete
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import Session
from starlette.requests import HTTPConnection
from starlette.responses import Response

from app.clock import Clock
from app.config import Language
from app.config import Settings
from app.context import ClockDep
from app.context import SessionDep
from app.context import SettingsDep
from app.database import write_transaction
from app.errors import AdminUserExists
from app.errors import AdminUserNotFound
from app.errors import AuthenticationRequired
from app.errors import InvalidPassword
from app.errors import InvalidUsername
from app.models import AdminSession
from app.models import AdminUser

MIN_PASSWORD_LENGTH: Final = 12
# Longer input is rejected before hashing, so it cannot be used to tie up the server.
MAX_PASSWORD_LENGTH: Final = 1024
MAX_USERNAME_LENGTH: Final = 64
# Normalization can shorten a username, so a login may type a few more characters than are stored.
_MAX_TYPED_USERNAME_LENGTH = 4 * MAX_USERNAME_LENGTH

ADMIN_HOME_PATH: Final = "/admin"
LOGIN_PATH: Final = "/admin/login"

# argon2-cffi uses Argon2id with the parameters recommended by RFC 9106.
_HASHER: Final = PasswordHasher()

_DEVICE_COOKIE_LIFETIME = timedelta(days=180)
_DEVICE_COOKIE_PATTERN = re.compile(r"^([A-Za-z0-9_-]{22})\.([0-9]{1,10})\.([0-9a-f]{64})$")


def hash_password(password: str) -> str:
    return _HASHER.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _HASHER.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


# Computed once at import, so that the first login for an unknown username takes no longer than later ones.
_DUMMY_HASH = hash_password("password of no account, used to take as long as a real check")


def normalize_username(username: str) -> str:
    """Return the username without surrounding whitespace, NFKC-normalized and case-folded.

    Usernames are stored and looked up in this form, so `Anna` and `anna`
    name the same account.
    """
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", username.strip()).casefold())


def login_username(username: str) -> Optional[str]:
    """Return the normalized username typed at a login, or `None` if no account can have it."""
    if len(username) > _MAX_TYPED_USERNAME_LENGTH:
        return None
    name: Final = normalize_username(username)
    return name if 0 < len(name) <= MAX_USERNAME_LENGTH else None


def validate_username(username: str) -> str:
    """Return the normalized username (see `normalize_username()`), or raise `InvalidUsername`."""
    name: Final = normalize_username(username)
    if not name or len(name) > MAX_USERNAME_LENGTH:
        message: Final = f"the username must have 1 to {MAX_USERNAME_LENGTH} characters"
        raise InvalidUsername(message)
    if any(character.isspace() or unicodedata.category(character).startswith("C") for character in name):
        raise InvalidUsername("the username must not contain spaces or control characters")
    return name


def validate_new_password(password: str) -> str:
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        message: Final = (
            f"the password must have {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters, got {len(password)}"
        )
        raise InvalidPassword(message)
    return password


def _find_user(session: Session, name: str) -> Optional[AdminUser]:
    return session.scalars(select(AdminUser).where(AdminUser.username == name)).one_or_none()


def find_admin(session: Session, username: str) -> Optional[AdminUser]:
    """Return the administrator with the username, compared in normalized form."""
    return _find_user(session, normalize_username(username))


def create_admin(session: Session, clock: Clock, username: str, password: str, language: Language) -> AdminUser:
    """Create an administrator account, or raise `AdminUserExists`."""
    name: Final = validate_username(username)
    password_hash: Final = hash_password(validate_new_password(password))
    with write_transaction(session):
        if _find_user(session, name) is not None:
            message: Final = f"an administrator named {name!r} exists already"
            raise AdminUserExists(message)
        now: Final = clock.now()
        user: Final = AdminUser(
            username=name,
            password_hash=password_hash,
            preferred_language=language,
            created_at=now,
            password_changed_at=now,
        )
        session.add(user)
    return user


def set_preferred_language(session: Session, admin_id: int, language: Language) -> None:
    """Save the language of the emails to the administrator."""
    with write_transaction(session):
        user = session.get(AdminUser, admin_id, populate_existing=True)
        if user is not None:
            user.preferred_language = language


def reset_password(session: Session, clock: Clock, username: str, password: str) -> None:
    """Set a new password and end all sessions of the administrator, or raise `AdminUserNotFound`."""
    name: Final = normalize_username(username)
    password_hash: Final = hash_password(validate_new_password(password))
    with write_transaction(session):
        user: Final = _find_user(session, name)
        if user is None:
            message: Final = f"there is no administrator named {name!r}"
            raise AdminUserNotFound(message)
        user.password_hash = password_hash
        user.password_changed_at = clock.now()
        _ = session.execute(delete(AdminSession).where(AdminSession.admin_user_id == user.id))


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def log_in(
    session: Session,
    clock: Clock,
    settings: Settings,
    username: str,
    password: str,
    previous_token: Optional[str],
) -> Optional[str]:
    """Check the credentials and start a new session. Return its token for the cookie, or `None`.

    A new token is issued on every login and the previous session, if any,
    is deleted, so a session id planted before the login is worthless.
    Unknown usernames take as long as wrong passwords.
    """
    name: Final = login_username(username)
    if name is None or len(password) > MAX_PASSWORD_LENGTH:
        return None
    user: Final = _find_user(session, name)
    if user is None:
        _ = verify_password(_DUMMY_HASH, password)
        return None
    user_id: Final = user.id
    verified_hash: Final = user.password_hash
    # Hashing is slow on purpose, so it happens before the write lock is taken.
    if not verify_password(verified_hash, password):
        return None
    new_hash: Final = hash_password(password) if _HASHER.check_needs_rehash(verified_hash) else None
    token: Final = secrets.token_urlsafe(32)
    with write_transaction(session):
        # The password may have been reset (or the account deleted) since the hash was checked.
        current_hash: Final = session.scalar(select(AdminUser.password_hash).where(AdminUser.id == user_id))
        if current_hash != verified_hash:
            return None
        now: Final = clock.now()
        if previous_token is not None:
            _ = session.execute(delete(AdminSession).where(AdminSession.token_hash == _hash_token(previous_token)))
        _ = session.execute(delete(AdminSession).where(AdminSession.expires_at <= now))
        if new_hash is not None:
            _ = session.execute(update(AdminUser).where(AdminUser.id == user_id).values(password_hash=new_hash))
        session.add(
            AdminSession(
                token_hash=_hash_token(token),
                admin_user_id=user_id,
                created_at=now,
                expires_at=now + timedelta(hours=settings.session_lifetime_hours),
            ),
        )
    return token


def log_out(session: Session, token: str) -> None:
    with write_transaction(session):
        _ = session.execute(delete(AdminSession).where(AdminSession.token_hash == _hash_token(token)))


def find_session_user(session: Session, clock: Clock, token: str) -> Optional[AdminUser]:
    """Return the administrator of an unexpired session that started after the last password change."""
    row: Final = session.execute(
        select(AdminSession, AdminUser)
        .join(AdminUser, AdminUser.id == AdminSession.admin_user_id)
        .where(AdminSession.token_hash == _hash_token(token), AdminSession.expires_at > clock.now()),
    ).one_or_none()
    if row is None:
        return None
    admin_session, user = row
    return user if admin_session.created_at >= user.password_changed_at else None


def session_cookie_name(settings: Settings) -> str:
    """The `__Host-` prefix, possible only over HTTPS, keeps subdomains from setting the cookie."""
    return "__Host-admin_session" if settings.secure_cookies else "admin_session"


def session_token(connection: HTTPConnection, settings: Settings) -> Optional[str]:
    return connection.cookies.get(session_cookie_name(settings)) or None


def set_session_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        session_cookie_name(settings),
        token,
        max_age=settings.session_lifetime_hours * 3600,
        path="/",
        secure=settings.secure_cookies,
        httponly=True,
        samesite="lax",
    )


def delete_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        session_cookie_name(settings),
        path="/",
        secure=settings.secure_cookies,
        httponly=True,
        samesite="lax",
    )


def device_cookie_name(settings: Settings) -> str:
    return "__Host-login_device" if settings.secure_cookies else "login_device"


def _device_signature(settings: Settings, device_id: str, issued: str, name: str) -> str:
    key: Final = hashlib.sha256(b"login-device\x00" + settings.session_secret.get_secret_value().encode()).digest()
    return hmac.new(key, f"{device_id}\x00{issued}\x00{name}".encode(), hashlib.sha256).hexdigest()


def set_device_cookie(response: Response, settings: Settings, clock: Clock, name: str) -> None:
    """Mark the browser as a known device of the administrator with the normalized username `name`.

    The cookie holds a random device id, its issue time, and an HMAC that
    binds both to the username. The login rate limit counts failures of a
    known device by its id alone, so attackers cannot lock it out.
    """
    device_id: Final = secrets.token_urlsafe(16)
    issued: Final = str(int(clock.now().timestamp()))
    response.set_cookie(
        device_cookie_name(settings),
        f"{device_id}.{issued}.{_device_signature(settings, device_id, issued, name)}",
        max_age=int(_DEVICE_COOKIE_LIFETIME.total_seconds()),
        path="/",
        secure=settings.secure_cookies,
        httponly=True,
        samesite="strict",
    )


def known_device(connection: HTTPConnection, settings: Settings, clock: Clock, name: str) -> Optional[str]:
    """Return the device id of a valid, unexpired known-device cookie for the normalized username, or `None`."""
    match: Final = _DEVICE_COOKIE_PATTERN.fullmatch(connection.cookies.get(device_cookie_name(settings), ""))
    if match is None:
        return None
    device_id, issued, signature = match.groups()
    if not hmac.compare_digest(signature, _device_signature(settings, device_id, issued, name)):
        return None
    age: Final = clock.now() - datetime.fromtimestamp(int(issued), UTC)
    return device_id if timedelta(0) <= age < _DEVICE_COOKIE_LIFETIME else None


def safe_next_path(value: Optional[str]) -> str:
    """Return `value` if it is a path of the admin area on this site, otherwise the admin start page.

    This keeps the redirect after the login from leading to another site.
    """
    if not value or any(character == "\\" or not character.isprintable() for character in value):
        return ADMIN_HOME_PATH
    parts: Final = urlsplit(value)
    if parts.scheme or parts.netloc or not value.startswith("/") or value.startswith("//"):
        return ADMIN_HOME_PATH
    if parts.path != ADMIN_HOME_PATH and not parts.path.startswith(ADMIN_HOME_PATH + "/"):
        return ADMIN_HOME_PATH
    if parts.path.startswith(LOGIN_PATH):
        return ADMIN_HOME_PATH
    return value


def login_url(next_path: Optional[str] = None) -> str:
    target: Final = safe_next_path(next_path)
    return LOGIN_PATH if target == ADMIN_HOME_PATH else f"{LOGIN_PATH}?next={quote(target, safe='')}"


def optional_admin(
    connection: HTTPConnection,
    session: SessionDep,
    settings: SettingsDep,
    clock: ClockDep,
) -> Optional[AdminUser]:
    """The signed-in administrator, or `None`."""
    token: Final = session_token(connection, settings)
    return None if token is None else find_session_user(session, clock, token)


def require_admin(admin: Annotated[Optional[AdminUser], Depends(optional_admin)]) -> AdminUser:
    """The signed-in administrator. Without one, `AuthenticationRequired` leads to the login page."""
    if admin is None:
        raise AuthenticationRequired("this page requires an administrator login")
    return admin


AdminDep = Annotated[AdminUser, Depends(require_admin)]
OptionalAdminDep = Annotated[Optional[AdminUser], Depends(optional_admin)]
