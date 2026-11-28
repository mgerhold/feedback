"""Analytics page, print view, and individual submissions of an event."""

import json
import re
from datetime import timedelta
from typing import Final

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import write_transaction
from app.models import FeedbackSubmission
from app.models import JsonObject
from app.models import TrainingEvent
from app.schemas.questionnaire import questionnaire_to_json
from app.services.events import EventDetails
from app.services.events import create_event
from app.services.events import publish_event
from app.services.submission_browser import PAGE_SIZE
from tests.helpers import ManualClock
from tests.helpers import log_in
from tests.helpers import new_admin
from tests.submission_helpers import QUESTIONNAIRE
from tests.submission_helpers import published_event


@pytest.fixture(autouse=True)
def _started(client: TestClient) -> None:
    """Start the app (through the client) so that the built-in content exists."""


@pytest.fixture
def admin_client(client: TestClient, session: Session, clock: ManualClock) -> TestClient:
    _ = new_admin(session, clock)
    _ = log_in(client)
    return client


FIRST: JsonObject = {
    "rating": {"value": 4, "comment": "Clear <b>structure</b>"},
    "pace": {"option": "right"},
    "single": {"option": "x"},
    "multi": {"options": ["m1", "m3"], "comment": "Mehr Praxis"},
    "short": {"text": "Great"},
    "long": {"text": "Line one\nLine <i>two</i>"},
    "matrix": {"items": {"i1": {"value": 2}, "i2": {"not_applicable": True}}},
}
SECOND: JsonObject = {
    "rating": {"not_applicable": True},
    "pace": {"option": "slow"},
    "multi": {"not_applicable": True},
    "matrix": {"items": {"i1": {"value": 3}, "i2": {"value": 1}}},
}
THIRD: JsonObject = {
    "rating": {"value": 5},
    "pace": {"option": "right"},
    "single": {"not_applicable": True},
    "matrix": {"not_applicable": True},
}
ANALYTICS_PAGES = ("analytics", "analytics/print", "submissions")


def _add(session: Session, event: TrainingEvent, clock: ManualClock, *answers: JsonObject) -> list[int]:
    ids: Final[list[int]] = []
    with write_transaction(session):
        for index, data in enumerate(answers):
            submission = FeedbackSubmission(
                event_id=event.id,
                client_submission_id=f"client{index:014d}",
                submitted_at=clock.now() + timedelta(minutes=index),
                answers=data,
            )
            session.add(submission)
            session.flush()
            ids.append(submission.id)
    return ids


def _german(client: TestClient, path: str) -> str:
    response: Final = client.get(path, headers={"Accept-Language": "de"})
    assert response.status_code == 200
    return response.text


def test_pages_require_login(client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    ids: Final = _add(session, event, clock, FIRST)
    for suffix in (*ANALYTICS_PAGES, f"submissions/{ids[0]}"):
        response = client.get(f"/admin/events/{event.id}/{suffix}", follow_redirects=False)
        assert response.status_code in {303, 307, 401}
        assert "/admin/login" in response.headers.get("location", "/admin/login")


def test_draft_and_unknown_events_are_not_found(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    draft: Final = create_event(session, clock, EventDetails(title="Draft"))
    for suffix in (*ANALYTICS_PAGES, "submissions/1"):
        assert admin_client.get(f"/admin/events/{draft.id}/{suffix}").status_code == 404
        assert admin_client.get(f"/admin/events/999999/{suffix}").status_code == 404
    page: Final = admin_client.get(f"/admin/events/{draft.id}").text
    assert "/analytics" not in page
    assert "/submissions" not in page


def test_detail_page_links_to_analytics_and_submissions(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = published_event(session, clock)
    page: Final = admin_client.get(f"/admin/events/{event.id}").text
    for suffix in ANALYTICS_PAGES:
        assert f"/admin/events/{event.id}/{suffix}" in page


def test_analytics_page_shows_every_question_type(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = published_event(session, clock)
    _ = _add(session, event, clock, FIRST, SECOND, THIRD)
    response: Final = admin_client.get(f"/admin/events/{event.id}/analytics")
    assert response.status_code == 200
    page: Final = response.text
    assert "vendor/chartjs/chart.umd.min.js" in page
    assert "js/analytics-charts.js" in page
    for text in (
        "How satisfied are you?",
        "The pace was",
        "Which format?",
        "Which topics?",
        "One word",
        "Anything else?",
        "Rate the parts",
        "Option right",
        "Item i1" if "Item i1" in page else "Option i1",
    ):
        assert text in page
    assert "General" in page  # the section heading
    # Rating scale: two answers (4 and 5), one not applicable, one missing is not possible here.
    assert "4.50" in page
    assert "Not applicable: 1" in page
    # Bipolar: two of three chose the desired middle option.
    assert "66.7%" in page
    assert "(desired answer)" in page
    # Multiple choice: the note about more than 100 percent.
    assert "add up to more than 100%" in page
    # Matrix comparison and free text.
    assert "Mean per item" in page
    assert "Great" in page
    assert "Line one" in page
    # Comments next to their question; user content is escaped.
    assert "Mehr Praxis" in page
    assert "Clear &lt;b&gt;structure&lt;/b&gt;" in page
    assert "<b>structure</b>" not in page
    assert "No answer:" in page
    # No overall satisfaction without a designated question.
    assert "Overall satisfaction" not in page


def test_chart_data_is_in_attributes_not_inline_scripts(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = published_event(session, clock)
    _ = _add(session, event, clock, FIRST, SECOND, THIRD)
    page: Final = admin_client.get(f"/admin/events/{event.id}/analytics").text
    assert not re.search(r"<script(?![^>]*\ssrc=)", page)
    assert not re.search(r"\son[a-z]+=", page)
    assert not re.search(r"\sstyle=", page)
    specs: Final = re.findall(r"<canvas[^>]*data-chart='([^']*)'", page)
    assert specs
    first: Final = json.loads(specs[0].replace("&#34;", '"').replace("&amp;", "&"))
    assert first["values"] == [0, 0, 0, 1, 1]
    assert first["labels"] == ["1", "2", "3", "4", "5"]
    csp: Final = admin_client.get(f"/admin/events/{event.id}/analytics").headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp


def test_german_page_formats_numbers_and_percentages(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = published_event(session, clock)
    _ = _add(session, event, clock, FIRST, SECOND, THIRD)
    page: Final = _german(admin_client, f"/admin/events/{event.id}/analytics")
    assert 'lang="de"' in page
    assert "4,50" in page
    assert "66,7" in page
    assert "4.50" not in page


def test_response_rate_and_overall_satisfaction_only_when_designated(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = published_event(session, clock)
    with write_transaction(session):
        event.expected_participants = 4
    _ = _add(session, event, clock, FIRST, SECOND)
    page: Final = admin_client.get(f"/admin/events/{event.id}/analytics").text
    assert "50.0%" in page
    assert "Overall satisfaction" not in page


def test_overall_satisfaction_is_shown_for_the_designated_question(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = create_event(session, clock, EventDetails(title="Overall"))
    data: Final = questionnaire_to_json(QUESTIONNAIRE)
    elements: Final = data["elements"]
    assert isinstance(elements, list)
    for element in elements:
        assert isinstance(element, dict)
        if element["id"] == "rating":
            element["is_overall_satisfaction"] = True
    with write_transaction(session):
        event.draft_questionnaire = data
    published: Final = publish_event(session, clock, event.id)
    _ = _add(session, published, clock, FIRST, THIRD)
    page: Final = admin_client.get(f"/admin/events/{event.id}/analytics").text
    assert "Overall satisfaction" in page


def test_zero_responses_show_an_empty_state(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    for suffix in ANALYTICS_PAGES:
        response = admin_client.get(f"/admin/events/{event.id}/{suffix}")
        assert response.status_code == 200
        assert "No responses yet" in response.text
    assert "<canvas" not in admin_client.get(f"/admin/events/{event.id}/analytics").text


def _print_svgs(page: str) -> list[str]:
    return re.findall(r"<svg\b.*?</svg>", page, flags=re.DOTALL)


def test_print_view_has_svg_charts_and_no_chart_library(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = published_event(session, clock)
    _ = _add(session, event, clock, FIRST, SECOND, THIRD)
    page: Final = admin_client.get(f"/admin/events/{event.id}/analytics/print").text
    assert "<canvas" not in page
    assert "chart.umd" not in page
    assert "admin-nav" not in page
    assert "js/print.js" in page
    assert "data-print" in page
    assert "<table" not in page
    assert "print-break" not in page
    assert "Line one" in page
    assert not re.search(r"<script(?![^>]*\ssrc=)", page)
    assert not re.search(r"\sstyle=", page)
    charts: Final = _print_svgs(page)
    assert len(charts) == 5  # rating, bipolar, single, multiple choice, matrix (the optional matrix has no answers)
    for chart in charts:
        assert 'role="img"' in chart
        assert "aria-label=" in chart
        assert "<title>" in chart


def test_print_view_charts_show_labels_counts_and_the_desired_answer(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = published_event(session, clock)
    _ = _add(session, event, clock, FIRST, SECOND, THIRD)
    charts: Final = _print_svgs(admin_client.get(f"/admin/events/{event.id}/analytics/print").text)
    rating, pace, single, multi, matrix = charts
    # Rating 1 to 5 answered with 4 and 5: five labels, two bars, the counts as text.
    assert rating.count("<text") == 5 * 2
    assert rating.count("<rect") == 2
    assert "1 (50.0%)" in rating
    assert "0 (0.0%)" in rating
    # The desired answer is marked with text and with another color.
    assert "Option right (desired answer)" in pace
    assert "2 (66.7%)" in pace
    assert "1 (33.3%)" in pace
    assert pace.count("#1b7a46") == 1
    assert "Option slow" in pace
    assert "Option x" in single
    assert "1 (100.0%)" in single
    assert "Option m1" in multi
    assert "Option m3" in multi
    assert "Option m2" in multi
    # The matrix compares the items: counts per rating value and the mean, per item.
    assert "Option i1" in matrix
    assert "Option i2" in matrix
    assert "Mean: 2.50" in matrix
    assert "Mean: 1.00" in matrix
    assert "2 answers" in matrix
    assert "1 answer<" in matrix


def test_print_view_formats_numbers_per_language(
    admin_client: TestClient, session: Session, clock: ManualClock
) -> None:
    event: Final = published_event(session, clock)
    _ = _add(session, event, clock, FIRST, SECOND, THIRD)
    path: Final = f"/admin/events/{event.id}/analytics/print"
    english: Final = admin_client.get(path).text
    german: Final = _german(admin_client, path)
    assert "4.50" in english
    assert "66.7%" in "".join(_print_svgs(english))
    assert "4,50" in german
    assert "66,7" in "".join(_print_svgs(german))
    assert "66.7" not in "".join(_print_svgs(german))


def test_print_view_without_responses_has_no_charts(
    admin_client: TestClient, session: Session, clock: ManualClock
) -> None:
    event: Final = published_event(session, clock)
    page: Final = admin_client.get(f"/admin/events/{event.id}/analytics/print").text
    assert "No responses yet" in page
    assert "<svg" not in page


def test_chart_library_is_served_locally(admin_client: TestClient) -> None:
    response: Final = admin_client.get("/static/vendor/chartjs/chart.umd.min.js")
    assert response.status_code == 200
    assert b"Chart.js v4" in response.content[:200]
    assert admin_client.get("/static/vendor/chartjs/LICENSE").status_code == 200
    assert admin_client.get("/static/js/analytics-charts.js").status_code == 200


def test_submission_list_is_paginated(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    ids: Final = _add(session, event, clock, *([THIRD] * (PAGE_SIZE + 3)))
    first: Final = admin_client.get(f"/admin/events/{event.id}/submissions").text
    assert f"/submissions/{ids[0]}" in first
    assert f"/submissions/{ids[-1]}" not in first
    assert "Page 1 of 2" in first
    second: Final = admin_client.get(f"/admin/events/{event.id}/submissions?page=2").text
    assert f"/submissions/{ids[-1]}" in second
    assert f"/submissions/{ids[0]}" not in second
    assert admin_client.get(f"/admin/events/{event.id}/submissions?page=99").status_code == 200
    assert admin_client.get(f"/admin/events/{event.id}/submissions?page=0").status_code == 400


def test_submission_detail_shows_na_and_missing_distinctly(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = published_event(session, clock)
    ids: Final = _add(session, event, clock, FIRST, SECOND, THIRD)
    page: Final = admin_client.get(f"/admin/events/{event.id}/submissions/{ids[1]}").text
    assert "Submission 2 of 3" in page
    assert page.count("answer-na") >= 2  # rating and multiple choice
    assert "answer-missing" in page  # single choice, free texts
    assert "Option slow" in page
    assert f"/submissions/{ids[0]}" in page
    assert f"/submissions/{ids[2]}" in page
    first: Final = admin_client.get(f"/admin/events/{event.id}/submissions/{ids[0]}").text
    assert "Clear &lt;b&gt;structure&lt;/b&gt;" in first
    assert "Line one" in first
    assert "Option m1" in first
    assert 'rel="prev"' not in first
    assert 'rel="next"' in first
    last: Final = admin_client.get(f"/admin/events/{event.id}/submissions/{ids[2]}").text
    assert 'rel="next"' not in last


def test_submission_of_another_event_is_not_found(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = published_event(session, clock)
    other: Final = published_event(session, clock, "Other event")
    ids: Final = _add(session, other, clock, FIRST)
    assert admin_client.get(f"/admin/events/{event.id}/submissions/{ids[0]}").status_code == 404
    assert admin_client.get(f"/admin/events/{event.id}/submissions/999999").status_code == 404


def test_unreadable_answers_do_not_break_the_pages(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = published_event(session, clock)
    ids: Final = _add(session, event, clock, FIRST, {"rating": {"value": "bad"}})
    assert admin_client.get(f"/admin/events/{event.id}/analytics").status_code == 200
    assert "Unreadable" in admin_client.get(f"/admin/events/{event.id}/submissions").text
    assert admin_client.get(f"/admin/events/{event.id}/submissions/{ids[1]}").status_code == 200
