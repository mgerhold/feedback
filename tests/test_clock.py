from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Final

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.clock import SystemClock
from app.context import ClockDep
from app.context import SettingsDep
from tests.helpers import TEST_START_TIME
from tests.helpers import ManualClock


def test_system_clock_returns_aware_utc_now() -> None:
    before: Final = datetime.now(UTC)
    now: Final = SystemClock().now()
    assert now.tzinfo is UTC
    assert before <= now <= datetime.now(UTC)


def test_manual_clock_moves_only_when_told() -> None:
    clock: Final = ManualClock()
    assert clock.now() == TEST_START_TIME
    assert clock.advance(timedelta(hours=2)) == TEST_START_TIME + timedelta(hours=2)
    clock.set(datetime.fromisoformat("2026-05-01T12:00:00+02:00"))
    assert clock.now() == datetime(2026, 5, 1, 10, 0, tzinfo=UTC)


def test_routes_get_the_clock_and_settings_of_the_app(app: FastAPI, clock: ManualClock) -> None:
    @app.get("/test-clock")
    def show(clock: ClockDep, settings: SettingsDep) -> dict[str, str]:
        return {"now": clock.now().isoformat(), "base": settings.public_base_url}

    _ = clock.advance(timedelta(minutes=5))
    with TestClient(app) as client:
        assert client.get("/test-clock").json() == {
            "now": "2026-03-02T09:05:00+00:00",
            "base": "https://feedback.example.com",
        }
