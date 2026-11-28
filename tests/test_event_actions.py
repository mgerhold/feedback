from typing import Final

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import write_transaction
from app.models import EventStatus
from app.models import TrainingEvent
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


def _event(session: Session, clock: ManualClock, status: EventStatus, title: str, responses: int = 0) -> TrainingEvent:
    published = status != EventStatus.DRAFT
    event: Final = new_event(
        clock.now(),
        title=title,
        status=EventStatus.PUBLISHED if published else status,
        published_questionnaire={"elements": []} if published else None,
        published_at=clock.now() if published else None,
    )
    _add(session, event)
    for index in range(responses):
        _add(session, new_submission(event, clock.now(), f"{title[0]}{index}".ljust(16, "x")))
    if status == EventStatus.CLOSED:  # the database accepts feedback only while an event is published
        with write_transaction(session):
            event.status = EventStatus.CLOSED
            event.closed_at = clock.now()
    return event


def _action_bar(html: str) -> str:
    return html.split('<nav class="action-bar"', 1)[1].split("</nav>", 1)[0]


def test_published_event_shows_the_feedback_actions_first(
    admin_client: TestClient, session: Session, clock: ManualClock
) -> None:
    event: Final = _event(session, clock, EventStatus.PUBLISHED, "Pub", responses=3)
    path: Final = f"/admin/events/{event.id}"
    page: Final = admin_client.get(path).text
    bar: Final = _action_bar(page)
    assert bar.index("View feedback (3)") < bar.index("Responses") < bar.index("Share / QR code") < bar.index("Export")
    assert f'href="{path}/analytics" class="action-button action-button-primary"' in bar
    assert f'href="{path}/submissions"' in bar
    assert 'href="#sharing"' in bar
    assert f"{path}/export.csv" in bar
    assert f"{path}/export.json" in bar
    assert f'href="{path}/edit"' in bar
    assert f'action="{path}/close"' not in bar  # Close sits in the page header, not the action bar
    assert f'action="{path}/close"' in page
    assert "/reopen" not in page
    assert "/publish" not in bar


def test_closed_event_offers_reopen(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = _event(session, clock, EventStatus.CLOSED, "Closed", responses=1)
    page: Final = admin_client.get(f"/admin/events/{event.id}").text
    bar: Final = _action_bar(page)
    assert "View feedback (1)" in bar
    assert f'action="/admin/events/{event.id}/reopen"' in page
    assert "/close" not in page


def test_draft_event_shows_the_editing_actions(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = _event(session, clock, EventStatus.DRAFT, "Draft")
    path: Final = f"/admin/events/{event.id}"
    bar: Final = _action_bar(admin_client.get(path).text)
    assert bar.index("Edit questionnaire") < bar.index("Preview") < bar.index("Edit details") < bar.index("Publish")
    assert f'href="{path}/questionnaire" class="action-button action-button-primary"' in bar
    assert f'href="{path}/questionnaire/preview"' in bar
    assert f'href="{path}/edit"' in bar
    assert f'href="{path}/publish"' in bar
    assert "analytics" not in bar
    assert "View feedback" not in bar


def test_expected_participants_hint_links_to_edit_details(
    admin_client: TestClient, session: Session, clock: ManualClock
) -> None:
    event: Final = _event(session, clock, EventStatus.PUBLISHED, "Hint")
    html: Final = admin_client.get(f"/admin/events/{event.id}").text
    assert "Enter the expected participants in Edit details" in html
    assert html.count(f'href="/admin/events/{event.id}/edit"') >= 2


def test_list_links_to_results_only_for_events_with_responses(
    admin_client: TestClient, session: Session, clock: ManualClock
) -> None:
    with_responses: Final = _event(session, clock, EventStatus.PUBLISHED, "With", responses=2)
    without: Final = _event(session, clock, EventStatus.PUBLISHED, "Without")
    html: Final = admin_client.get("/admin/events").text
    assert f'href="/admin/events/{with_responses.id}/analytics"' in html
    assert f'href="/admin/events/{without.id}/analytics"' not in html


def test_dashboard_links_to_results(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    with_responses: Final = _event(session, clock, EventStatus.PUBLISHED, "With", responses=2)
    without: Final = _event(session, clock, EventStatus.PUBLISHED, "Without")
    html: Final = admin_client.get("/admin").text
    assert html.count(f'href="/admin/events/{with_responses.id}/analytics"') == 2  # activity and recent events
    assert f'href="/admin/events/{without.id}/analytics"' not in html
