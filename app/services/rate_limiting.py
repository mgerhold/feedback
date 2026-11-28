"""The in-memory limit on failed login attempts."""

import hashlib
import ipaddress
import math
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from typing import Final
from typing import Literal
from typing import Optional
from typing import final

from app.clock import Clock
from app.errors import LoginRateLimited

type _KeyKind = Literal["address", "pair", "username", "device"]
type _Key = tuple[_KeyKind, bytes]

# Keys are hashed to this many bytes, so long usernames or addresses take no extra memory.
_KEY_DIGEST_SIZE: Final = 16
# An IPv6 client usually gets a whole /64 network, so its addresses count together.
_IPV6_GROUP_PREFIX: Final = 64


def _address_group(address: str) -> str:
    """Return an IPv4 address (or anything that is not an address) as it is, and the /64 network of an IPv6 one."""
    try:
        parsed: Final = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv4Address):
        return str(parsed)
    if parsed.ipv4_mapped is not None:
        return str(parsed.ipv4_mapped)
    return str(ipaddress.IPv6Network((parsed.packed, _IPV6_GROUP_PREFIX), strict=False))


def _key(kind: _KeyKind, *parts: str) -> _Key:
    digest: Final = hashlib.blake2b("\x00".join(parts).encode(), digest_size=_KEY_DIGEST_SIZE).digest()
    return kind, digest


@final
class _FailureWindow:
    """Times of the recent failures for one key, oldest first."""

    def __init__(self) -> None:
        self.failures: Final[deque[datetime]] = deque()

    def forget_before(self, start: datetime) -> None:
        while self.failures and self.failures[0] <= start:
            _ = self.failures.popleft()


@final
@dataclass(frozen=True)
class LoginAttempt:
    """An attempt that `LoginRateLimiter.start_attempt()` let through, counted as failed until it succeeds."""

    keys: tuple[_Key, ...]
    time: datetime


@final
class LoginRateLimiter:
    """Counts failed logins in a sliding window and refuses further attempts once a limit is reached.

    Without a known-device cookie, an attempt counts for three keys: the
    pair of username and client address, with a strict limit; the client
    address alone, with a higher limit, so that people behind a shared
    address are not locked out by one mistyping colleague; and the username
    from all addresses, with a much higher limit that only stops attacks
    spread over many addresses. An IPv6 address counts as its /64 network.
    A browser that shows a valid known-device cookie for the username (set
    at its last successful login) is counted only by that cookie, so nobody
    else can lock it out, not even with failures for the username from
    everywhere.

    `start_attempt()` counts an attempt as failed before the password is
    checked, under the lock, so concurrent attempts cannot all pass the
    limit; `record_success()` takes it back. Keys are hashed, and the number
    of keys is capped (the least recently failed ones go first), so the
    memory stays bounded. State lives in memory, which suits a single worker
    process.
    """

    def __init__(
        self,
        clock: Clock,
        *,
        max_failures_per_pair: int = 5,
        max_failures_per_address: int = 20,
        max_failures_per_username: int = 100,
        max_failures_per_device: int = 5,
        window: timedelta = timedelta(minutes=15),
        max_keys: int = 10_000,
    ) -> None:
        self.clock: Final = clock
        self.limits: Final[dict[_KeyKind, int]] = {
            "pair": max_failures_per_pair,
            "address": max_failures_per_address,
            "username": max_failures_per_username,
            "device": max_failures_per_device,
        }
        self.window: Final = window
        self.max_keys: Final = max_keys
        self._lock: Final = threading.Lock()
        # Ordered by the newest failure, least recent first.
        self._windows: Final[dict[_Key, _FailureWindow]] = {}

    @staticmethod
    def _keys(address: str, username: str, device: Optional[str]) -> tuple[_Key, ...]:
        if device is not None:
            return (_key("device", device),)
        name: Final = username.strip().casefold()
        group: Final = _address_group(address)
        return _key("pair", name, group), _key("address", group), _key("username", name)

    def _retry_after(self, key: _Key, now: datetime) -> Optional[timedelta]:
        window: Final = self._windows.get(key)
        if window is None:
            return None
        window.forget_before(now - self.window)
        if len(window.failures) < self.limits[key[0]]:
            return None
        return window.failures[0] + self.window - now

    def start_attempt(self, address: str, username: str, device: Optional[str] = None) -> LoginAttempt:
        """Count a login attempt as failed, or raise `LoginRateLimited` if one of its keys is at its limit.

        `username` is the normalized username, at most `MAX_USERNAME_LENGTH`
        characters long. `device` is the id of a valid known-device cookie
        for that username. Call `record_success()` if the login succeeds.
        """
        now: Final = self.clock.now()
        keys: Final = self._keys(address, username, device)
        with self._lock:
            self._forget_stale(now)
            waits: Final = [wait for key in keys if (wait := self._retry_after(key, now))]
            if waits:
                raise LoginRateLimited(max(1, math.ceil(max(waits).total_seconds())))
            for key in keys:
                window = self._windows.pop(key, None) or _FailureWindow()
                window.failures.append(now)
                self._windows[key] = window
            while len(self._windows) > self.max_keys:
                del self._windows[next(iter(self._windows))]
        return LoginAttempt(keys, now)

    def record_success(self, attempt: LoginAttempt) -> None:
        """Forget the failures for the username or the device; for the address, take back only this attempt."""
        with self._lock:
            for key in attempt.keys:
                if key[0] != "address":
                    _ = self._windows.pop(key, None)
                elif (window := self._windows.get(key)) is not None and attempt.time in window.failures:
                    window.failures.remove(attempt.time)

    def _forget_stale(self, now: datetime) -> None:
        """Drop the keys whose newest failure has left the window. They are all at the front."""
        start: Final = now - self.window
        while self._windows:
            failures = next(iter(self._windows.values())).failures
            if failures and failures[-1] > start:
                return
            del self._windows[next(iter(self._windows))]
