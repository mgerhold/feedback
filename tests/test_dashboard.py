from datetime import timedelta
from typing import Final

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import write_transaction
from app.models import EventStatus
from app.models import TrainingEvent
from app.services.dashboard import load_dashboard
from tests.helpers import ManualClock
from tests.helpers import log_in
from tests.helpers import new_admin
from tests.helpers import new_event
from tests.helpers import new_submission


@pytest.fixture
def admin_client(client: TestClient, session: Session, clock: ManualClock) -> TestClient:
    _ = new_admin(session, clock)
    _ = log_in(client)
    return client


def _add(session: Session, row: object) -> None:
    with write_transaction(session):
        session.add(row)


def _published(session: Session, clock: ManualClock, title: str, **overrides: object) -> TrainingEvent:
    event: Final = new_event(
        clock.now(),
        title=title,
        status=EventStatus.PUBLISHED,
        published_questionnaire={"elements": []},
        published_at=clock.now(),
        **overrides,
    )
    _add(session, event)
    return event


def test_requires_login(client: TestClient) -> None:
    response: Final = client.get("/admin", follow_redirects=False)
    assert response.status_code in (302, 303)
    assert "/admin/login" in response.headers["location"]


def test_empty_state(admin_client: TestClient) -> None:
    html: Final = admin_client.get("/admin").text
    assert "Create your first training event" in html
    assert "stat-tile" not in html


def test_counts_activity_and_awaiting(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    old: Final = _published(session, clock, "Old", expected_participants=2)
    _add(session, new_submission(old, clock.now() - timedelta(days=10), "a" * 16))
    _ = clock.advance(timedelta(days=10))
    full: Final = _published(session, clock, "Full", expected_participants=1)
    open_event: Final = _published(session, clock, "Open event", expected_participants=4)
    unknown: Final = _published(session, clock, "No expectation")
    _add(session, new_event(clock.now(), title="Draft one"))
    _add(session, new_submission(full, clock.now() - timedelta(days=8), "b" * 16))
    _add(session, new_submission(open_event, clock.now() - timedelta(days=1), "c" * 16))
    _add(session, new_submission(open_event, clock.now() - timedelta(hours=1), "d" * 16))
    _add(session, new_submission(unknown, clock.now(), "e" * 16))

    data: Final = load_dashboard(session, clock)
    assert (data.total_events, data.published_events, data.total_submissions) == (5, 4, 5)
    assert data.recent_submissions == 3
    assert [(r.event.title, r.recent_responses) for r in data.activity] == [("No expectation", 1), ("Open event", 2)]
    assert data.activity[1].latest_submission_at == clock.now() - timedelta(hours=1)
    assert [r.event.title for r in data.awaiting] == ["Old", "Open event"]

    _ = log_in(admin_client)  # the session expired while the clock moved
    html: Final = admin_client.get("/admin").text
    assert f'href="/admin/events/{open_event.id}"' in html
    assert "Events awaiting feedback" in html


def test_window_is_controlled_by_clock(session: Session, clock: ManualClock) -> None:
    event: Final = _published(session, clock, "E")
    _add(session, new_submission(event, clock.now(), "f" * 16))
    assert load_dashboard(session, clock).recent_submissions == 1
    _ = clock.advance(timedelta(days=8))
    data: Final = load_dashboard(session, clock)
    assert data.recent_submissions == 0
    assert data.activity == []
