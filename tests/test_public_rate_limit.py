from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient
from starlette.requests import HTTPConnection

from app.context import app_context
from app.services.client_ip import client_address
from app.services.public_rate_limit import PublicRateLimiter
from app.services.public_rate_limit import TokenBucketLimiter
from app.services.public_rate_limit import public_token_segment
from app.services.public_rate_limit import retry_after_seconds
from tests.helpers import ManualClock
from tests.helpers import make_settings

_TOKEN_PATH: Final = "/e/rust-embedded-linux/7km4-9w3d-x8nf-2j6r-p5tc"


@pytest.fixture
def proxied_app(database_path: Path, clock: ManualClock) -> Iterator[FastAPI]:
    from app.main import create_app  # Imported late, as in `conftest.py`.

    application: Final = create_app(make_settings(database_path, trusted_proxy_count=1), clock)
    yield application
    app_context(application).engine.dispose()


def test_bucket_allows_burst_then_refills(clock: ManualClock) -> None:
    limiter: Final = TokenBucketLimiter(clock, capacity=3, refill_per_second=0.5)
    assert [limiter.acquire("a") for _ in range(3)] == [0, 0, 0]
    assert limiter.acquire("a") == pytest.approx(2.0)
    assert limiter.acquire("b") == 0  # Other keys have their own bucket.
    _ = clock.advance(timedelta(seconds=2))
    assert limiter.acquire("a") == 0
    assert limiter.acquire("a") > 0


def test_full_buckets_are_forgotten(clock: ManualClock) -> None:
    limiter: Final = TokenBucketLimiter(clock, capacity=2, refill_per_second=1)
    _ = limiter.acquire("a")
    _ = limiter.acquire("b")
    assert len(limiter) == 2
    _ = clock.advance(timedelta(seconds=5))
    _ = limiter.acquire("c")
    assert len(limiter) == 1


def test_number_of_buckets_is_bounded(clock: ManualClock) -> None:
    limiter: Final = TokenBucketLimiter(clock, capacity=1, refill_per_second=0.001, max_keys=3)
    for key in "abcde":
        _ = limiter.acquire(key)
    assert len(limiter) == 3
    assert limiter.acquire("a") == 0  # The oldest bucket was dropped.


def test_retry_after_is_rounded_up() -> None:
    assert retry_after_seconds(0.2) == 1
    assert retry_after_seconds(2.01) == 3


def test_public_limiter_bounds_guessing_across_tokens(clock: ManualClock) -> None:
    limiter: Final = PublicRateLimiter(
        clock,
        per_token_capacity=10,
        per_token_refill_per_second=1,
        per_client_capacity=3,
        per_client_refill_per_second=1,
    )
    assert [limiter.acquire("10.0.0.1", token) for token in ("a", "b", "c")] == [0, 0, 0]
    assert limiter.acquire("10.0.0.1", "d") > 0
    assert limiter.acquire("10.0.0.2", "d") == 0


@pytest.mark.parametrize(
    ("path", "token"),
    [
        (_TOKEN_PATH, "7km49w3dx8nf2j6rp5tc"),
        ("/e/slug/7KM4-9W3D/submit", "7km49w3d"),
        ("/e/slug", ""),
        ("/e/", ""),
    ],
)
def test_public_token_segment(path: str, token: str) -> None:
    assert public_token_segment(path) == token


def test_client_address_reads_all_forwarded_for_headers() -> None:
    """A client-sent entry, the client as seen by the host proxy, and the host proxy as seen by Nginx."""
    headers: Final = [(b"x-forwarded-for", b"6.6.6.6, 1.2.3.4"), (b"x-forwarded-for", b"10.0.0.1")]
    connection: Final = HTTPConnection({"type": "http", "headers": headers, "client": ("172.18.0.2", 1234)})
    assert client_address(connection, 1) == "10.0.0.1"
    assert client_address(connection, 2) == "1.2.3.4"


def _public_app(app: FastAPI) -> TestClient:
    @app.get("/e/{slug}/{token}")
    def public_form(slug: str, token: str) -> PlainTextResponse:
        return PlainTextResponse(f"{slug} {token}")

    @app.post("/e/{slug}/{token}")
    def submit(slug: str, token: str) -> PlainTextResponse:
        return PlainTextResponse("submitted")

    # Ahead of the real public form, so that the limit is tested without a database event.
    routes: Final = app.router.routes
    routes[:0] = [routes.pop(), routes.pop()]
    return TestClient(app)


def test_classroom_behind_one_address_is_not_blocked(app: FastAPI) -> None:
    """Thirty participants behind one NAT address each open the form, submit, and reload."""
    with _public_app(app) as client:
        for _ in range(30):
            assert client.get(_TOKEN_PATH).status_code == 200
            assert client.post(_TOKEN_PATH).status_code == 200
            assert client.get(_TOKEN_PATH).status_code == 200


def test_rate_limit_answers_429_and_recovers(app: FastAPI, clock: ManualClock) -> None:
    with _public_app(app) as client:
        statuses: Final = [client.get(_TOKEN_PATH).status_code for _ in range(301)]
        assert statuses[:300] == [200] * 300
        blocked: Final = client.get(_TOKEN_PATH, headers={"Accept-Language": "de"})
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1
        assert '<html lang="de">' in blocked.text
        assert 'class="layout-public"' in blocked.text
        assert blocked.headers["x-robots-tag"] == "noindex, nofollow"
        assert blocked.headers["cache-control"] == "no-store"
        assert client.post(_TOKEN_PATH).status_code == 429
        # Other pages are not limited.
        assert client.get("/").status_code == 200
        _ = clock.advance(timedelta(seconds=5))
        assert client.get(_TOKEN_PATH).status_code == 200


def test_rate_limit_uses_forwarded_client_address(proxied_app: FastAPI) -> None:
    with _public_app(proxied_app) as client:
        for _ in range(300):
            _ = client.get(_TOKEN_PATH, headers={"X-Forwarded-For": "1.2.3.4"})
        assert client.get(_TOKEN_PATH, headers={"X-Forwarded-For": "1.2.3.4"}).status_code == 429
        assert client.get(_TOKEN_PATH, headers={"X-Forwarded-For": "5.6.7.8"}).status_code == 200
