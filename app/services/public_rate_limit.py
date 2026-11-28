"""In-memory token bucket rate limiting for the public feedback pages."""

import math
from typing import Final
from typing import final

from app.clock import Clock


@final
class TokenBucketLimiter:
    """Token buckets per key: up to `capacity` requests at once, refilled at `refill_per_second`.

    Buckets are kept in least recently used order. Buckets that have refilled
    completely carry no information and are dropped, so keys such as client
    addresses stay in memory only for a short time. At most `max_keys` buckets
    are kept; the least recently used one is dropped first.
    """

    def __init__(self, clock: Clock, capacity: int, refill_per_second: float, max_keys: int = 10_000) -> None:
        self.clock: Final = clock
        self.capacity: Final = float(capacity)
        self.refill_per_second: Final = refill_per_second
        self.max_keys: Final = max_keys
        # Key to (tokens, time of the last update in seconds).
        self._buckets: Final[dict[str, tuple[float, float]]] = {}

    def acquire(self, key: str) -> float:
        """Take one token for the key. Return 0 if it was available, otherwise the seconds until it is."""
        now: Final = self.clock.now().timestamp()
        self._drop_full_buckets(now)
        tokens: Final = self._tokens(key, now)
        _ = self._buckets.pop(key, None)
        if tokens >= 1:
            self._buckets[key] = (tokens - 1, now)
            wait = 0.0
        else:
            self._buckets[key] = (tokens, now)
            wait = (1 - tokens) / self.refill_per_second
        while len(self._buckets) > self.max_keys:
            del self._buckets[next(iter(self._buckets))]
        return wait

    def __len__(self) -> int:
        return len(self._buckets)

    def _tokens(self, key: str, now: float) -> float:
        bucket: Final = self._buckets.get(key)
        if bucket is None:
            return self.capacity
        tokens, updated_at = bucket
        return min(self.capacity, tokens + max(0.0, now - updated_at) * self.refill_per_second)

    def _drop_full_buckets(self, now: float) -> None:
        while self._buckets:
            oldest: str = next(iter(self._buckets))
            if self._tokens(oldest, now) < self.capacity:
                break
            del self._buckets[oldest]


def retry_after_seconds(wait: float) -> int:
    """Round a waiting time up to whole seconds for a `Retry-After` header."""
    return max(1, math.ceil(wait))


@final
class PublicRateLimiter:
    """Limits requests to the public feedback pages per client address.

    Each client address has one bucket per public token, so a whole class
    behind one NAT address can open and submit a form, and one bucket across
    all tokens, which bounds attempts to guess tokens.
    """

    def __init__(
        self,
        clock: Clock,
        per_token_capacity: int = 300,
        per_token_refill_per_second: float = 2.0,
        per_client_capacity: int = 600,
        per_client_refill_per_second: float = 5.0,
    ) -> None:
        self.per_token: Final = TokenBucketLimiter(clock, per_token_capacity, per_token_refill_per_second)
        self.per_client: Final = TokenBucketLimiter(clock, per_client_capacity, per_client_refill_per_second)

    def acquire(self, client: str, token: str) -> float:
        """Count one request. Return 0 if it may proceed, otherwise the seconds to wait."""
        wait: Final = self.per_client.acquire(client)
        if wait > 0:
            return wait
        return self.per_token.acquire(f"{client} {token}")


def public_token_segment(path: str) -> str:
    """Return the normalized token part of a public path `/e/{slug}/{token}/...`, or an empty string."""
    parts: Final = path.split("/")
    raw: Final = parts[3] if len(parts) > 3 else ""
    return raw.replace("-", "").lower()[:64]
