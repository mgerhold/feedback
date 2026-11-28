import threading
from datetime import timedelta
from typing import Final
from typing import Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from starlette.requests import HTTPConnection
from starlette.types import Scope

from app.errors import LoginRateLimited
from app.services.client_ip import client_address
from app.services.rate_limiting import LoginRateLimiter
from tests.helpers import TEST_ADMIN_PASSWORD
from tests.helpers import TEST_ADMIN_USERNAME
from tests.helpers import ManualClock
from tests.helpers import log_in
from tests.helpers import new_admin

_DEVICE_COOKIE: Final = "__Host-login_device"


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


def _fail(limiter: LoginRateLimiter, address: str, username: str, device: Optional[str] = None) -> None:
    """Make an attempt that fails: the limiter counts it until `record_success()`."""
    _ = limiter.start_attempt(address, username, device)


def test_pair_is_limited_after_five_failures(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock)
    for _ in range(5):
        _fail(limiter, "10.0.0.1", "admin")
    with pytest.raises(LoginRateLimited) as raised:
        _ = limiter.start_attempt("10.0.0.1", " Admin ")
    assert raised.value.retry_after_seconds == 15 * 60
    _ = limiter.start_attempt("10.0.0.2", "admin")
    _ = limiter.start_attempt("10.0.0.1", "someone-else")


def test_failures_from_other_addresses_do_not_lock_out_the_username(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock)
    # 95 failures, below the limit of 100 for the username from all addresses.
    for number in range(19):
        for _ in range(5):
            _fail(limiter, f"10.0.{number}.1", "admin")
    _ = limiter.start_attempt("192.0.2.1", "admin")


def test_username_is_limited_across_many_addresses(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock, max_failures_per_username=10)
    for number in range(10):
        _fail(limiter, f"10.0.0.{number}", "admin")
    with pytest.raises(LoginRateLimited):
        _ = limiter.start_attempt("192.0.2.1", "admin")
    _ = limiter.start_attempt("192.0.2.1", "someone-else")


def test_a_known_device_is_exempt_from_the_other_limits(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock, max_failures_per_username=10)
    for number in range(20):
        _fail(limiter, "10.0.0.1", f"user{number}")
    for number in range(10):
        _fail(limiter, f"10.0.1.{number}", "admin")
    with pytest.raises(LoginRateLimited):
        _ = limiter.start_attempt("10.0.0.1", "admin")
    _ = limiter.start_attempt("10.0.0.1", "admin", "device-1")


def test_a_known_device_has_its_own_limit(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock)
    for _ in range(5):
        _fail(limiter, "10.0.0.1", "admin", "stolen-device")
    with pytest.raises(LoginRateLimited):
        _ = limiter.start_attempt("10.0.0.1", "admin", "stolen-device")
    _ = limiter.start_attempt("10.0.0.1", "admin", "other-device")
    _ = limiter.start_attempt("10.0.0.2", "admin")


def test_limit_ends_when_the_failures_leave_the_window(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock)
    for _ in range(5):
        _fail(limiter, "10.0.0.1", "admin")
        _ = clock.advance(timedelta(minutes=1))
    with pytest.raises(LoginRateLimited) as raised:
        _ = limiter.start_attempt("10.0.0.1", "admin")
    assert raised.value.retry_after_seconds == 10 * 60
    _ = clock.advance(timedelta(minutes=10))
    _ = limiter.start_attempt("10.0.0.1", "admin")


def test_address_is_limited_across_usernames(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock)
    for number in range(20):
        _fail(limiter, "10.0.0.1", f"user{number}")
    with pytest.raises(LoginRateLimited):
        _ = limiter.start_attempt("10.0.0.1", "fresh-user")
    _ = limiter.start_attempt("10.0.0.2", "fresh-user")


def test_ipv6_addresses_count_per_64_network(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock, max_failures_per_address=2)
    _fail(limiter, "2001:db8:1:2::1", "user1")
    _fail(limiter, "2001:db8:1:2:ffff::9", "user2")
    with pytest.raises(LoginRateLimited):
        _ = limiter.start_attempt("2001:db8:1:2:abcd::5", "user3")
    _ = limiter.start_attempt("2001:db8:1:3::1", "user3")


def test_ipv4_mapped_addresses_count_as_ipv4(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock, max_failures_per_address=1)
    _fail(limiter, "::ffff:10.0.0.1", "user1")
    with pytest.raises(LoginRateLimited):
        _ = limiter.start_attempt("10.0.0.1", "user2")
    _fail(limiter, "unknown", "user1")
    with pytest.raises(LoginRateLimited):
        _ = limiter.start_attempt("unknown", "user2")


def test_success_resets_the_username_and_takes_back_the_attempt(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock, max_failures_per_pair=2, max_failures_per_address=4)
    _fail(limiter, "10.0.0.1", "admin")
    _fail(limiter, "10.0.0.1", "other")
    limiter.record_success(limiter.start_attempt("10.0.0.1", "admin"))
    # The pair has no failures left, the address keeps the failure for "other".
    _fail(limiter, "10.0.0.1", "admin")
    _fail(limiter, "10.0.0.1", "admin")
    with pytest.raises(LoginRateLimited):
        _ = limiter.start_attempt("10.0.0.1", "someone")


def test_success_after_the_window_was_forgotten(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock, max_keys=3)
    attempt: Final = limiter.start_attempt("10.0.0.1", "admin")
    _fail(limiter, "10.0.0.2", "other")
    limiter.record_success(attempt)
    assert len(limiter._windows) == 3  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]


def test_attempts_are_counted_before_the_result_is_known(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock)
    attempts: Final = [limiter.start_attempt("10.0.0.1", "admin") for _ in range(5)]
    with pytest.raises(LoginRateLimited):
        _ = limiter.start_attempt("10.0.0.1", "admin")
    limiter.record_success(attempts[0])
    _ = limiter.start_attempt("10.0.0.1", "admin")


def test_concurrent_attempts_cannot_exceed_the_limit(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock)
    barrier: Final = threading.Barrier(40)
    allowed: Final[list[bool]] = []

    def attempt() -> None:
        _ = barrier.wait()
        try:
            _ = limiter.start_attempt("10.0.0.1", "admin")
        except LoginRateLimited:
            allowed.append(False)
        else:
            allowed.append(True)

    threads: Final = [threading.Thread(target=attempt) for _ in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert allowed.count(True) == 5


def test_keys_have_a_fixed_size(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock)
    _fail(limiter, "a" * 10_000, "b" * 10_000)
    keys: Final = limiter._windows.keys()  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
    assert {len(digest) for _, digest in keys} == {16}


def test_the_number_of_keys_is_capped(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock, max_keys=10, max_failures_per_device=1)
    for number in range(20):
        _fail(limiter, "10.0.0.1", "admin", f"device-{number}")
    assert len(limiter._windows) == 10  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
    # The oldest keys were dropped, the newest are kept.
    _ = limiter.start_attempt("10.0.0.1", "admin", "device-0")
    with pytest.raises(LoginRateLimited):
        _ = limiter.start_attempt("10.0.0.1", "admin", "device-19")


def test_old_keys_are_pruned(clock: ManualClock) -> None:
    limiter: Final = LoginRateLimiter(clock)
    for number in range(100):
        _fail(limiter, f"10.0.0.{number}", f"user{number}")
    _ = clock.advance(timedelta(minutes=16))
    _fail(limiter, "10.0.1.1", "late")
    assert len(limiter._windows) == 3  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]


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


def _move_device_cookie_out(client: TestClient) -> str:
    """Remove the known-device cookie from the client and return its value."""
    value: Final = client.cookies.get(_DEVICE_COOKIE)
    assert value is not None
    for domain in {cookie.domain for cookie in client.cookies.jar if cookie.name == _DEVICE_COOKIE}:
        client.cookies.delete(_DEVICE_COOKIE, domain=domain)
    return value


def test_known_device_can_log_in_while_the_username_is_attacked(
    client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    _ = new_admin(session, clock)
    assert log_in(client).status_code == 303
    device: Final = _move_device_cookie_out(client)
    for _ in range(25):
        _ = log_in(client, password="wrong password")
    assert log_in(client).status_code == 429
    client.cookies.set(_DEVICE_COOKIE, device)
    assert log_in(client).status_code == 303


def test_login_route_ignores_a_forged_device_cookie(client: TestClient, session: Session, clock: ManualClock) -> None:
    _ = new_admin(session, clock)
    client.cookies.set(_DEVICE_COOKIE, f"{'a' * 22}.{int(clock.now().timestamp())}.{'0' * 64}")
    for _ in range(5):
        _ = log_in(client, password="wrong password")
    assert log_in(client).status_code == 429


def test_impossible_usernames_are_not_counted(client: TestClient, session: Session, clock: ManualClock) -> None:
    _ = new_admin(session, clock)
    for _ in range(25):
        assert log_in(client, username="x" * 65, password="wrong password").status_code == 400
        assert log_in(client, username="  ", password="wrong password").status_code == 400
    assert log_in(client).status_code == 303
