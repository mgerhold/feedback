from datetime import timedelta
from typing import Final

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from starlette.requests import HTTPConnection
from starlette.types import Scope

from app.errors import LoginRateLimited
from app.services.rate_limiting import LoginRateLimiter
from app.services.rate_limiting import client_address
from tests.helpers import TEST_ADMIN_PASSWORD
from tests.helpers import TEST_ADMIN_USERNAME
from tests.helpers import ManualClock
from tests.helpers import log_in
from tests.helpers import new_admin


def _connection(peer: str, *forwarded_for: str) -> HTTPConnection:
    scope: Final[Scope] = {
        "type": "http",
        "headers": [(b"x-forwarded-for", value.encode()) for value in forwarded_for],
        "client": (peer, 12345),
    }
    return HTTPConnection(scope)


def test_client_address_without_proxies_ignores_the_header() -> None:
    assert client_address(_connection("10.0.0.1", "203.0.113.9"), 0) == "10.0.0.1"


def test_client_address_behind_one_proxy() -> None:
    assert client_address(_connection("10.0.0.1", "198.51.100.7, 203.0.113.9"), 1) == "203.0.113.9"


def test_client_address_behind_two_proxies_ignores_spoofed_entries() -> None:
    connection: Final = _connection("10.0.0.1", "1.2.3.4, 198.51.100.7", "203.0.113.9")
    assert client_address(connection, 2) == "198.51.100.7"


def test_client_address_with_too_few_entries_uses_the_peer() -> None:
    assert client_address(_connection("10.0.0.1", "203.0.113.9"), 2) == "10.0.0.1"


def test_client_address_without_a_peer() -> None:
    assert client_address(HTTPConnection({"type": "http", "headers": []}), 0) == "unknown"


def test_username_is_limited_after_five_failures(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock)
    for number in range(5):
        limiter.check(f"10.0.0.{number}", "Admin")
        limiter.record_failure(f"10.0.0.{number}", "Admin")
    with pytest.raises(LoginRateLimited) as raised:
        limiter.check("10.0.0.99", " admin ")
    assert raised.value.retry_after_seconds == 15 * 60
    limiter.check("10.0.0.99", "someone-else")


def test_limit_ends_when_the_failures_leave_the_window(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock)
    for _ in range(5):
        limiter.record_failure("10.0.0.1", "admin")
        _ = clock.advance(timedelta(minutes=1))
    with pytest.raises(LoginRateLimited) as raised:
        limiter.check("10.0.0.1", "admin")
    assert raised.value.retry_after_seconds == 10 * 60
    _ = clock.advance(timedelta(minutes=10))
    limiter.check("10.0.0.1", "admin")


def test_address_is_limited_across_usernames(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock)
    for number in range(20):
        limiter.record_failure("10.0.0.1", f"user{number}")
    with pytest.raises(LoginRateLimited):
        limiter.check("10.0.0.1", "fresh-user")
    limiter.check("10.0.0.2", "fresh-user")


def test_success_resets_the_username_but_not_the_address(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock, max_failures_per_username=2, max_failures_per_address=3)
    limiter.record_failure("10.0.0.1", "admin")
    limiter.record_failure("10.0.0.1", "admin")
    limiter.record_success("10.0.0.2", "admin")
    limiter.check("10.0.0.2", "admin")
    limiter.record_failure("10.0.0.1", "other")
    with pytest.raises(LoginRateLimited):
        limiter.check("10.0.0.1", "admin")


def test_old_keys_are_pruned(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock)
    for number in range(1001):
        limiter.record_failure("10.0.0.1", f"user{number}")
    _ = clock.advance(timedelta(minutes=16))
    limiter.record_failure("10.0.0.2", "late")
    assert len(limiter._windows) == 2  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]


def test_login_route_is_rate_limited(client: TestClient, session: Session, clock: ManualClock) -> None:
    _ = new_admin(session, clock)
    for _ in range(5):
        assert log_in(client, password="wrong password").status_code == 400
    refused: Final = log_in(client)
    assert refused.status_code == 429
    assert refused.headers["retry-after"] == str(15 * 60)
    assert "Please try again in 15 minutes." in refused.text
    _ = clock.advance(timedelta(minutes=15))
    assert log_in(client).status_code == 303


def test_login_route_uses_the_forwarded_address(client: TestClient, session: Session, clock: ManualClock) -> None:
    """With the default of no trusted proxies, a client cannot escape the limit by faking the header."""
    _ = new_admin(session, clock)
    for number in range(20):
        _ = log_in(client, username=f"user{number}", password="wrong password")
    client.headers["X-Forwarded-For"] = "203.0.113.9"
    assert log_in(client, TEST_ADMIN_USERNAME, TEST_ADMIN_PASSWORD).status_code == 429
