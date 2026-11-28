"""Client addresses behind reverse proxies, and the in-memory limit on failed login attempts."""

import math
import threading
from collections import deque
from datetime import datetime
from datetime import timedelta
from typing import Final
from typing import Optional
from typing import final

from starlette.requests import HTTPConnection

from app.clock import Clock
from app.errors import LoginRateLimited

# Above this many tracked keys, keys without recent failures are dropped.
_PRUNE_THRESHOLD: Final = 1000


def client_address(connection: HTTPConnection, trusted_proxy_count: int) -> str:
    """Return the address of the client, as far as the trusted proxies tell it.

    Each trusted proxy appends the address of its peer to `X-Forwarded-For`,
    so the client is the entry `trusted_proxy_count` places from the right.
    Entries further left were sent by the client itself and are never used.
    The address is meant for in-memory rate limiting only; never log or store
    it.
    """
    peer: Final = connection.client.host if connection.client is not None else "unknown"
    if trusted_proxy_count == 0:
        return peer
    entries: Final = [
        entry.strip()
        for header in connection.headers.getlist("x-forwarded-for")
        for entry in header.split(",")
        if entry.strip()
    ]
    if len(entries) < trusted_proxy_count:
        # Fewer proxies than configured: the header cannot be trusted at all.
        return peer
    return entries[-trusted_proxy_count]


@final
class _FailureWindow:
    """Times of the recent failures for one key, oldest first."""

    def __init__(self) -> None:
        self.failures: Final[deque[datetime]] = deque()

    def forget_before(self, start: datetime) -> None:
        while self.failures and self.failures[0] <= start:
            _ = self.failures.popleft()


@final
class LoginRateLimiter:
    """Counts failed logins per client address and per username in a sliding window.

    Once a key reaches its limit, further attempts for it are refused, even
    with the right password, until its oldest failure leaves the window. The
    per-address limit is higher than the per-username limit, so that people
    behind a shared address are not locked out by a single mistyping
    colleague. State lives in memory, which suits a single worker process.
    """

    def __init__(
        self,
        clock: Clock,
        max_failures_per_username: int = 5,
        max_failures_per_address: int = 20,
        window: timedelta = timedelta(minutes=15),
    ) -> None:
        self.clock: Final = clock
        self.max_failures_per_username: Final = max_failures_per_username
        self.max_failures_per_address: Final = max_failures_per_address
        self.window: Final = window
        self._lock: Final = threading.Lock()
        self._windows: Final[dict[tuple[str, str], _FailureWindow]] = {}

    @staticmethod
    def _keys(address: str, username: str) -> tuple[tuple[str, str], tuple[str, str]]:
        return ("address", address), ("username", username.strip().casefold())

    def _limit(self, key: tuple[str, str]) -> int:
        return self.max_failures_per_address if key[0] == "address" else self.max_failures_per_username

    def _retry_after(self, key: tuple[str, str], now: datetime) -> Optional[timedelta]:
        window: Final = self._windows.get(key)
        if window is None:
            return None
        window.forget_before(now - self.window)
        if len(window.failures) < self._limit(key):
            return None
        return window.failures[0] + self.window - now

    def check(self, address: str, username: str) -> None:
        """Raise `LoginRateLimited` when the address or the username has too many recent failures."""
        now: Final = self.clock.now()
        with self._lock:
            waits: Final = [wait for key in self._keys(address, username) if (wait := self._retry_after(key, now))]
        if waits:
            raise LoginRateLimited(max(1, math.ceil(max(waits).total_seconds())))

    def record_failure(self, address: str, username: str) -> None:
        now: Final = self.clock.now()
        with self._lock:
            if len(self._windows) > _PRUNE_THRESHOLD:
                self._prune(now)
            for key in self._keys(address, username):
                self._windows.setdefault(key, _FailureWindow()).failures.append(now)

    def record_success(self, address: str, username: str) -> None:
        """Forget the failures for the username. Those of the address stay counted."""
        with self._lock:
            _ = self._windows.pop(self._keys(address, username)[1], None)

    def _prune(self, now: datetime) -> None:
        for key, window in list(self._windows.items()):
            window.forget_before(now - self.window)
            if not window.failures:
                del self._windows[key]
