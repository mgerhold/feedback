"""The public feedback form below `/e/{slug}/{token}`."""

import re
import threading
from typing import Final
from typing import Optional
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import EventNotFound
from app.models import FeedbackSubmission
from app.models import QuestionnaireTemplate
from app.models import TrainingEvent
from app.routers import public
from app.schemas.answers import Answers
from app.services.builtin_content import GENERAL_EVALUATION_KEY
from app.services.events import EventDetails
from app.services.events import close_event
from app.services.events import create_event
from app.services.events import publish_event
from app.services.submissions import SubmissionResult
from app.services.submissions import form_storage_key
from app.services.submissions import submit_feedback
from app.services.tokens import format_public_token
from tests.helpers import ManualClock
from tests.helpers import csrf_token_in
from tests.submission_helpers import CLIENT_ID
from tests.submission_helpers import REQUIRED_FIELDS
from tests.submission_helpers import published_event

_CLIENT_ID_INPUT = re.compile(r'name="client_submission_id" value="([^"]+)"')


def _path(event: TrainingEvent) -> str:
    return f"/e/{event.slug}/{format_public_token(event.public_token)}"


def _count(session: Session) -> int:
    session.rollback()
    return session.scalar(select(func.count()).select_from(FeedbackSubmission)) or 0


def _encode(fields: list[tuple[str, str]]) -> str:
    return urlencode(fields)


def _submit(
    client: TestClient,
    event: TrainingEvent,
    fields: list[tuple[str, str]],
    client_id: str = CLIENT_ID,
) -> Response:
    csrf: Final = csrf_token_in(client.get(_path(event)).text)
    return client.post(
        _path(event),
        content=_encode([("csrf_token", csrf), ("client_submission_id", client_id), *fields]),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )


@pytest.fixture
def event(client: TestClient, session: Session, clock: ManualClock) -> TrainingEvent:
    _ = client
    return published_event(session, clock)


# --- Finding the event ---------------------------------------------------------------------------------------------


def test_the_form_shows_the_published_questionnaire(client: TestClient, event: TrainingEvent) -> None:
    response: Final = client.get(_path(event))
    assert response.status_code == 200
    html: Final = response.text
    assert "<h1>Rust Embedded Linux</h1>" in html
    assert "Two days of Rust." in html
    assert "How satisfied are you?" in html
    assert 'class="required-mark"' in html
    assert "Questions marked with * are required." in html
    assert 'href="/privacy"' in html
    assert "Submit feedback" in html
    assert f'data-storage-key="{form_storage_key(event)}"' in html
    assert "feedback-form.js" in html
    assert " checked" not in html
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Robots-Tag"] == "noindex, nofollow"


def test_each_rendering_gets_a_new_server_generated_submission_id(client: TestClient, event: TrainingEvent) -> None:
    first: Final = _CLIENT_ID_INPUT.search(client.get(_path(event)).text)
    second: Final = _CLIENT_ID_INPUT.search(client.get(_path(event)).text)
    assert first is not None
    assert second is not None
    assert first.group(1) != second.group(1)


def test_the_privacy_text_says_that_the_name_is_not_asked_for(client: TestClient, event: TrainingEvent) -> None:
    html: Final = client.get(_path(event)).text
    assert "The form does not ask for your name or email address." in html
    assert "Giving your name is optional" not in html


def test_the_default_questionnaire_offers_the_name_as_optional(
    client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    template_id: Final = session.scalars(
        select(QuestionnaireTemplate.id).where(QuestionnaireTemplate.builtin_key == GENERAL_EVALUATION_KEY),
    ).one()
    named: Final = publish_event(
        session, clock, create_event(session, clock, EventDetails(title="Named"), template_id).id
    )
    html: Final = client.get(_path(named)).text
    assert "Your name (optional)" in html
    assert "Giving your name is optional; you can give feedback anonymously." in html
    assert "The form does not ask for your name" not in html
    assert (
        _submit(client, named, [("answer.overall_satisfaction", "4"), ("answer.participant_name", "")]).status_code
        == 303
    )


@pytest.mark.parametrize("variant", ["slug", "token-case", "token-without-hyphens"])
def test_other_spellings_redirect_to_the_canonical_url(client: TestClient, event: TrainingEvent, variant: str) -> None:
    formatted: Final = format_public_token(event.public_token)
    path: Final = {
        "slug": f"/e/old-title/{formatted}",
        "token-case": f"/e/{event.slug}/{formatted.upper()}",
        "token-without-hyphens": f"/e/{event.slug}/{event.public_token}",
    }[variant]
    response: Final = client.get(path, follow_redirects=False)
    assert response.status_code == 301
    assert response.headers["location"] == _path(event)


def test_unknown_invalid_and_draft_tokens_get_the_same_404(
    client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    draft: Final = create_event(session, clock, EventDetails(title="Secret draft"))
    responses: Final = [
        client.get(_path(draft)),
        client.get(f"/e/x/{format_public_token('0' * 20)}"),
        client.get("/e/x/not-a-token"),
        client.get("/e/x/" + "a" * 100),
    ]
    assert {response.status_code for response in responses} == {404}

    def normalized(html: str) -> str:
        return re.sub(r'name="next" value="[^"]*"', "", html)

    assert len({normalized(response.text) for response in responses}) == 1
    assert "Secret draft" not in responses[0].text


def test_posting_to_a_draft_is_the_same_404(
    client: TestClient,
    session: Session,
    clock: ManualClock,
    event: TrainingEvent,
) -> None:
    draft: Final = create_event(session, clock, EventDetails(title="Secret draft"))
    csrf: Final = csrf_token_in(client.get(_path(event)).text)
    response: Final = client.post(
        _path(draft),
        content=_encode([("csrf_token", csrf), ("client_submission_id", CLIENT_ID), *REQUIRED_FIELDS]),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 404
    assert _count(session) == 0


def test_a_closed_event_explains_that_feedback_is_no_longer_accepted(
    client: TestClient,
    session: Session,
    clock: ManualClock,
    event: TrainingEvent,
) -> None:
    close_event(session, clock, event.id)
    response: Final = client.get(_path(event))
    assert response.status_code == 200
    assert "no longer accepted" in response.text
    assert '<form method="post" action="/e/' not in response.text
    assert "How satisfied are you?" not in response.text


# --- Submitting ---------------------------------------------------------------------------------------------------


def test_a_valid_submission_redirects_to_the_thank_you_page(
    client: TestClient,
    session: Session,
    event: TrainingEvent,
) -> None:
    response: Final = _submit(client, event, [*REQUIRED_FIELDS, ("answer.short", "Great")])
    assert response.status_code == 303
    thanks: Final = f"{_path(event)}/thanks?submission={CLIENT_ID}"
    assert response.headers["location"] == thanks
    assert _count(session) == 1
    page: Final = client.get(thanks)
    assert page.status_code == 200
    assert "Thank you for your feedback!" in page.text
    assert f'data-confirmed-submission="{CLIENT_ID}"' in page.text
    # Reloading the confirmation only reads.
    assert client.get(thanks).status_code == 200
    assert _count(session) == 1


def test_the_same_submission_twice_is_stored_once(client: TestClient, session: Session, event: TrainingEvent) -> None:
    first: Final = _submit(client, event, REQUIRED_FIELDS)
    second: Final = _submit(client, event, REQUIRED_FIELDS)
    assert first.status_code == second.status_code == 303
    assert first.headers["location"] == second.headers["location"]
    assert _count(session) == 1


def test_concurrent_duplicate_requests_store_one_row(
    client: TestClient, session: Session, event: TrainingEvent
) -> None:
    csrf: Final = csrf_token_in(client.get(_path(event)).text)
    body: Final = _encode([("csrf_token", csrf), ("client_submission_id", CLIENT_ID), *REQUIRED_FIELDS])
    barrier: Final = threading.Barrier(6)
    statuses: Final[list[int]] = []

    def post() -> None:
        _ = barrier.wait(5)
        response = client.post(
            _path(event),
            content=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            follow_redirects=False,
        )
        statuses.append(response.status_code)

    threads: Final = [threading.Thread(target=post) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert statuses == [303] * 6
    assert _count(session) == 1


def test_a_submission_for_a_closed_event_is_rejected(
    client: TestClient,
    session: Session,
    clock: ManualClock,
    event: TrainingEvent,
) -> None:
    csrf: Final = csrf_token_in(client.get(_path(event)).text)
    close_event(session, clock, event.id)
    response: Final = client.post(
        _path(event),
        content=_encode([("csrf_token", csrf), ("client_submission_id", CLIENT_ID), *REQUIRED_FIELDS]),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert response.status_code == 409
    assert "no longer accepted" in response.text
    assert _count(session) == 0


def test_a_retry_after_closing_still_gets_the_confirmation(
    client: TestClient,
    session: Session,
    clock: ManualClock,
    event: TrainingEvent,
) -> None:
    csrf: Final = csrf_token_in(client.get(_path(event)).text)
    body: Final = _encode([("csrf_token", csrf), ("client_submission_id", CLIENT_ID), *REQUIRED_FIELDS])
    headers: Final = {"Content-Type": "application/x-www-form-urlencoded"}
    assert client.post(_path(event), content=body, headers=headers, follow_redirects=False).status_code == 303
    close_event(session, clock, event.id)
    retry: Final = client.post(_path(event), content=body, headers=headers, follow_redirects=False)
    assert retry.status_code == 303
    assert client.get(retry.headers["location"]).status_code == 200
    assert _count(session) == 1


def test_submitting_without_csrf_token_is_rejected(client: TestClient, session: Session, event: TrainingEvent) -> None:
    _ = client.get(_path(event))
    response: Final = client.post(
        _path(event),
        content=_encode([("client_submission_id", CLIENT_ID), *REQUIRED_FIELDS]),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 403
    assert _count(session) == 0


def test_a_failed_csrf_check_shows_the_answers_again_with_a_fresh_token(
    client: TestClient, session: Session, event: TrainingEvent
) -> None:
    # As if a mobile browser had dropped the session-only CSRF cookie while the form was open.
    stale: Final = csrf_token_in(client.get(_path(event)).text)
    client.cookies.clear()
    response: Final = client.post(
        _path(event),
        content=_encode([("csrf_token", stale), ("client_submission_id", CLIENT_ID), *REQUIRED_FIELDS]),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 403
    assert _count(session) == 0
    html: Final = response.text
    assert "Your answers have not been sent yet." in html
    assert "Please correct the errors below." not in html
    assert f'name="client_submission_id" value="{CLIENT_ID}"' in html
    assert 'value="4" checked' in html
    fresh: Final = csrf_token_in(html)
    assert fresh != stale
    assert response.cookies
    # Submitting again with the fresh token works.
    retry: Final = client.post(
        _path(event),
        content=_encode([("csrf_token", fresh), ("client_submission_id", CLIENT_ID), *REQUIRED_FIELDS]),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert retry.status_code == 303
    assert _count(session) == 1


def test_an_event_deleted_during_the_submission_gets_the_404(
    client: TestClient, session: Session, event: TrainingEvent, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deleted(*args: object, **kwargs: object) -> SubmissionResult:
        raise EventNotFound("deleted")

    monkeypatch.setattr(public, "submit_feedback", deleted)
    response: Final = _submit(client, event, REQUIRED_FIELDS)
    assert response.status_code == 404
    assert _count(session) == 0


def test_validation_errors_keep_the_answers(client: TestClient, session: Session, event: TrainingEvent) -> None:
    response: Final = _submit(
        client,
        event,
        [
            ("answer.pace", "fast"),
            ("answer.multi", "m1"),
            ("answer.multi", "m3"),
            ("answer.short", "x" * 21),
            ("comment.rating", "<b>bold</b>"),
            ("answer.matrix.i1", "2"),
        ],
    )
    assert response.status_code == 422
    html: Final = response.text
    assert _count(session) == 0
    assert "Please correct the errors below." in html
    assert 'href="#q-rating"' in html
    assert 'href="#q-short"' in html
    assert "Please answer this question." in html
    assert "Rate this item." in html
    assert 'aria-describedby="answer-matrix-i2-error"' in html
    assert 'value="fast" checked' in html
    assert 'value="m1" checked' in html
    assert 'value="m3" checked' in html
    assert 'value="m2" checked' not in html
    assert 'value="2" checked' in html
    assert f'value="{"x" * 21}"' in html
    assert "&lt;b&gt;bold&lt;/b&gt;</textarea>" in html
    # The same id stays in the form, so that the corrected submission is the same submission.
    assert f'name="client_submission_id" value="{CLIENT_ID}"' in html


def test_a_missing_submission_id_gets_a_new_one(client: TestClient, session: Session, event: TrainingEvent) -> None:
    response: Final = _submit(client, event, REQUIRED_FIELDS, client_id="bad")
    assert response.status_code == 422
    assert "The form was incomplete." in response.text
    match: Final = _CLIENT_ID_INPUT.search(response.text)
    assert match is not None
    assert match.group(1) != "bad"
    assert _count(session) == 0


def test_malformed_bodies_do_not_cause_server_errors(
    client: TestClient, session: Session, event: TrainingEvent
) -> None:
    csrf: Final = csrf_token_in(client.get(_path(event)).text)
    for body in (
        f"csrf_token={csrf}&client_submission_id={CLIENT_ID}&answer.rating=%FF%FE&answer.matrix.i1=1&answer.matrix.i2=1",
        f"csrf_token={csrf}&client_submission_id={CLIENT_ID}&answer.rating&&=&answer.rating=4",
        f"csrf_token={csrf}&client_submission_id={CLIENT_ID}&" + "answer.multi=m1&" * 500,
    ):
        response = client.post(
            _path(event),
            content=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            follow_redirects=False,
        )
        assert response.status_code == 422
    assert _count(session) == 0


def test_oversized_requests_are_rejected(client: TestClient, session: Session, event: TrainingEvent) -> None:
    response: Final = _submit(client, event, [*REQUIRED_FIELDS, ("answer.long", "x" * 2_000_000)])
    assert response.status_code == 413
    assert _count(session) == 0


# --- Thank-you page ------------------------------------------------------------------------------------------------


def test_the_thank_you_page_needs_an_accepted_id(client: TestClient, event: TrainingEvent) -> None:
    for query in ("", f"?submission={CLIENT_ID}", "?submission=bad"):
        response = client.get(f"{_path(event)}/thanks{query}", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == _path(event)


def test_the_thank_you_page_redirects_to_its_canonical_url(
    client: TestClient,
    session: Session,
    event: TrainingEvent,
) -> None:
    _ = _submit(client, event, REQUIRED_FIELDS)
    _ = session
    response: Final = client.get(
        f"/e/other/{event.public_token}/thanks?submission={CLIENT_ID}",
        follow_redirects=False,
    )
    assert response.status_code == 301
    assert response.headers["location"] == f"{_path(event)}/thanks?submission={CLIENT_ID}"


def test_the_thank_you_page_of_a_draft_is_the_404(client: TestClient, session: Session, clock: ManualClock) -> None:
    draft: Final = create_event(session, clock, EventDetails(title="Draft"))
    assert client.get(f"{_path(draft)}/thanks?submission={CLIENT_ID}").status_code == 404


def test_a_close_between_the_check_and_the_insert_is_rejected(
    client: TestClient,
    session: Session,
    clock: ManualClock,
    event: TrainingEvent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The route reads the status before validating; the write transaction reads it again."""

    def close_first(
        own_session: Session,
        own_clock: ManualClock,
        event_id: int,
        client_id: str,
        answers: Answers,
        settings: Optional[Settings] = None,
    ) -> SubmissionResult:
        close_event(session, clock, event_id)
        return submit_feedback(own_session, own_clock, event_id, client_id, answers, settings)

    monkeypatch.setattr(public, "submit_feedback", close_first)
    response: Final = _submit(client, event, REQUIRED_FIELDS)
    assert response.status_code == 409
    assert "no longer accepted" in response.text
    assert _count(session) == 0


# --- Markup of the scales and the browser helper -------------------------------------------------------------------


def test_a_rating_scale_has_one_unchecked_radio_per_value_with_labels_in_the_option(
    client: TestClient, event: TrainingEvent
) -> None:
    html: Final = client.get(_path(event)).text
    scale: Final = re.search(r'<div class="q-scale q-scale-count-(\d+)">(.*?)</div>', html, re.DOTALL)
    assert scale is not None
    radios: Final = re.findall(r'<input type="radio" name="answer\.[^"]+" value="(\d+)"([^>]*)>', scale.group(2))
    assert len(radios) == int(scale.group(1))
    assert [value for value, _ in radios] == sorted({value for value, _ in radios}, key=int)
    assert all("checked" not in attributes for _, attributes in radios)
    assert scale.group(2).count("<label") == len(radios)
    assert scale.group(2).count("</label>") == len(radios)


def test_scale_end_labels_are_read_inside_the_options(client: TestClient, event: TrainingEvent) -> None:
    html: Final = client.get(_path(event)).text
    if "q-scale-ends" in html:
        assert 'class="visually-hidden"> – ' in html


def test_the_form_offers_submitting_another_response(client: TestClient, event: TrainingEvent) -> None:
    html: Final = client.get(_path(event)).text
    assert "data-submit-another" in html
    assert "Submit another response" in html


def test_the_privacy_links_open_in_a_new_tab_and_a_summary_is_shown(client: TestClient, event: TrainingEvent) -> None:
    html: Final = client.get(_path(event)).text
    links: Final = re.findall(r'<a href="/privacy"([^>]*)>', html)
    assert len(links) == 2
    for attributes in links:
        assert 'target="_blank"' in attributes
        assert 'rel="noopener noreferrer"' in attributes
    assert html.count("(opens in a new tab)") == 2
    assert '<details class="feedback-privacy-summary">' in html
    assert "<summary>How your feedback is handled</summary>" in html
    assert "data-initially-dirty" not in html


def test_the_summary_and_the_new_tab_hint_are_translated(client: TestClient, event: TrainingEvent) -> None:
    html: Final = client.get(_path(event), headers={"Accept-Language": "de"}).text
    assert "<summary>So wird mit Ihrem Feedback umgegangen</summary>" in html
    assert "(öffnet in einem neuen Tab)" in html
    assert "(opens in a new tab)" not in html


def test_the_form_rendered_with_answers_is_dirty_from_load(client: TestClient, event: TrainingEvent) -> None:
    response: Final = _submit(client, event, [("answer.pace", "fast"), ("answer.short", "x" * 21)])
    assert response.status_code == 422
    assert "data-initially-dirty" in response.text
