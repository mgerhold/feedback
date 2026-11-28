import threading
from collections.abc import Mapping
from datetime import date
from datetime import timedelta
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import delete
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.context import app_context
from app.database import write_transaction
from app.errors import ElementsLocked
from app.errors import EventNotFound
from app.errors import InvalidEventDetails
from app.errors import InvalidEventTransition
from app.errors import QuestionnaireNotPublishable
from app.errors import QuestionnaireTemplateNotFound
from app.models import EventStatus
from app.models import FeedbackSubmission
from app.models import PublishedQuestion
from app.models import QuestionnaireTemplate
from app.models import QuestionTemplate
from app.models import QuestionType
from app.models import TrainingEvent
from app.routers import events as events_router
from app.schemas.questionnaire import InformationBlock
from app.schemas.questionnaire import LongText
from app.schemas.questionnaire import RatingScaleQuestion
from app.schemas.questionnaire import Text
from app.schemas.questionnaire import load_questionnaire
from app.services.builtin_content import GENERAL_EVALUATION_KEY
from app.services.events import EventDetails
from app.services.events import EventDraftElements
from app.services.events import EventRow
from app.services.events import close_event
from app.services.events import create_event
from app.services.events import delete_event
from app.services.events import duplicate_event
from app.services.events import list_events
from app.services.events import parse_event_details
from app.services.events import publish_event
from app.services.events import published_snapshot
from app.services.events import reopen_event
from app.services.events import update_event_details
from app.services.questionnaire_builder import add_element
from app.services.questionnaire_builder import update_elements
from app.services.questionnaire_templates import TemplateElements
from app.services.tokens import format_public_token
from tests.helpers import TEST_BASE_URL
from tests.helpers import ManualClock
from tests.helpers import csrf_token_in
from tests.helpers import log_in
from tests.helpers import new_admin
from tests.helpers import new_submission


@pytest.fixture(autouse=True)
def _builtin_content(client: TestClient) -> None:
    """The lifespan of the app (started by the client) stores the built-in templates."""


@pytest.fixture
def admin_client(client: TestClient, session: Session, clock: ManualClock) -> TestClient:
    _ = new_admin(session, clock)
    _ = log_in(client)
    return client


def _builtin_template(session: Session) -> QuestionnaireTemplate:
    template: Final = session.scalars(
        select(QuestionnaireTemplate).where(QuestionnaireTemplate.builtin_key == GENERAL_EVALUATION_KEY),
    ).one()
    return template


def _event(session: Session, event_id: int) -> TrainingEvent:
    session.rollback()
    event: Final = session.get(TrainingEvent, event_id, populate_existing=True)
    assert event is not None
    return event


def _published(session: Session, clock: ManualClock, title: str = "Rust Embedded Linux") -> TrainingEvent:
    event: Final = create_event(session, clock, EventDetails(title=title), _builtin_template(session).id)
    return publish_event(session, clock, event.id)


def _add_submission(session: Session, event: TrainingEvent, client_id: str = "0123456789abcdef") -> None:
    with write_transaction(session):
        session.add(new_submission(event, event.created_at, client_id))


def _info(element_id: str) -> InformationBlock:
    return InformationBlock(id=element_id, text=LongText(en="Thanks"))


# ---------- Service ----------


def test_create_from_template_copies_the_elements(session: Session, clock: ManualClock) -> None:
    template: Final = _builtin_template(session)
    event: Final = create_event(session, clock, EventDetails(title="Rust für Einsteiger"), template.id)
    stored: Final = _event(session, event.id)
    assert stored.status == EventStatus.DRAFT
    assert stored.slug == "rust-fuer-einsteiger"
    assert len(stored.public_token) == 20
    assert stored.draft_questionnaire == {"schema_version": 1, "elements": template.elements}
    assert stored.questionnaire_template_id == template.id
    assert stored.created_at == clock.now()
    assert stored.published_questionnaire is None


def test_create_blank_and_unknown_template(session: Session, clock: ManualClock) -> None:
    event: Final = create_event(session, clock, EventDetails(title="Workshop", customer_name="ACME"))
    stored: Final = _event(session, event.id)
    assert stored.draft_questionnaire == {"schema_version": 1, "elements": []}
    assert stored.questionnaire_template_id is None
    assert stored.customer_name == "ACME"
    with pytest.raises(QuestionnaireTemplateNotFound):
        _ = create_event(session, clock, EventDetails(title="x"), 99999)


def test_parse_event_details() -> None:
    details: Final = parse_event_details({
        "title": "  Rust  ",
        "starts_on": "2026-03-02",
        "ends_on": "2026-03-04",
        "expected_participants": "12",
        "customer_name": " ",
        "description": "Line 1\nLine 2",
    })
    assert details == EventDetails(
        title="Rust",
        description="Line 1\nLine 2",
        starts_on=date(2026, 3, 2),
        ends_on=date(2026, 3, 4),
        expected_participants=12,
    )
    with pytest.raises(InvalidEventDetails) as caught:
        _ = parse_event_details({
            "title": "",
            "starts_on": "2026-03-05",
            "ends_on": "2026-03-04",
            "expected_participants": "0",
            "customer_name": "x" * 201,
        })
    assert set(caught.value.errors) == {"title", "ends_on", "expected_participants", "customer_name"}
    with pytest.raises(InvalidEventDetails) as caught_dates:
        _ = parse_event_details({"title": "x" * 201, "starts_on": "2026-02-30", "ends_on": "tomorrow"})
    assert set(caught_dates.value.errors) == {"title", "starts_on", "ends_on"}


def test_publish_snapshots_the_draft_and_fills_published_questions(session: Session, clock: ManualClock) -> None:
    event: Final = create_event(session, clock, EventDetails(title="Rust"), _builtin_template(session).id)
    _ = clock.advance(timedelta(hours=1))
    _ = publish_event(session, clock, event.id)
    stored: Final = _event(session, event.id)
    assert stored.status == EventStatus.PUBLISHED
    assert stored.published_at == clock.now()
    snapshot: Final = published_snapshot(stored)
    assert snapshot is not None
    assert stored.published_questionnaire is not None
    assert stored.published_questionnaire["schema_version"] == 1
    assert snapshot == load_questionnaire(stored.draft_questionnaire)
    rows: Final = list(
        session.scalars(select(PublishedQuestion).where(PublishedQuestion.event_id == event.id).order_by("position")),
    )
    assert [row.element_id for row in rows] == [question.id for question in snapshot.questions]
    positions: Final = {element.id: index for index, element in enumerate(snapshot.elements)}
    for row in rows:
        question = snapshot.question(row.element_id)
        assert question is not None
        assert row.position == positions[row.element_id]
        assert row.question_type.value == question.type
        if question.template is None:
            assert row.question_key is None
            assert row.question_template_id is None
        else:
            assert (row.question_key, row.question_version) == (question.template.key, question.template.version)
            template = session.get(QuestionTemplate, row.question_template_id)
            assert template is not None
            assert (template.key, template.version) == (row.question_key, row.question_version)
    assert any(row.question_template_id is not None for row in rows)


def test_publish_a_custom_question_without_library_reference(session: Session, clock: ManualClock) -> None:
    event: Final = create_event(session, clock, EventDetails(title="Custom"))
    question: Final = RatingScaleQuestion(id="q1", text=Text(en="How was it?"))
    _ = update_elements(
        session,
        clock,
        EventDraftElements(event.id),
        lambda elements: [*add_element(elements, _info("intro")), question],
    )
    _ = publish_event(session, clock, event.id)
    rows: Final = session.scalars(select(PublishedQuestion).where(PublishedQuestion.event_id == event.id)).all()
    assert [(row.element_id, row.position, row.question_key, row.question_template_id) for row in rows] == [
        ("q1", 1, None, None),
    ]


def test_publish_rejects_empty_and_invalid_drafts(session: Session, clock: ManualClock) -> None:
    event: Final = create_event(session, clock, EventDetails(title="Empty"))
    with pytest.raises(QuestionnaireNotPublishable, match="at least one question"):
        _ = publish_event(session, clock, event.id)
    _ = update_elements(
        session, clock, EventDraftElements(event.id), lambda elements: add_element(elements, _info("a"))
    )
    with pytest.raises(QuestionnaireNotPublishable):
        _ = publish_event(session, clock, event.id)
    with write_transaction(session):
        _ = session.execute(
            update(TrainingEvent)
            .where(TrainingEvent.id == event.id)
            .values(draft_questionnaire={"elements": [{"type": "unknown"}]}),
        )
    with pytest.raises(QuestionnaireNotPublishable):
        _ = publish_event(session, clock, event.id)
    assert _event(session, event.id).status == EventStatus.DRAFT
    assert session.scalars(select(PublishedQuestion)).all() == []


def test_metadata_edit_after_publish_keeps_snapshot_token_and_slug(session: Session, clock: ManualClock) -> None:
    event: Final = _published(session, clock)
    before: Final = _event(session, event.id)
    snapshot: Final = before.published_questionnaire
    token: Final = before.public_token
    _ = clock.advance(timedelta(days=1))
    update_event_details(
        session,
        clock,
        event.id,
        EventDetails(title="Renamed", expected_participants=10, internal_notes="Room 3"),
    )
    after: Final = _event(session, event.id)
    assert after.title == "Renamed"
    assert after.expected_participants == 10
    assert after.internal_notes == "Room 3"
    assert after.published_questionnaire == snapshot
    assert after.public_token == token
    assert after.slug == "rust-embedded-linux"
    assert after.updated_at == clock.now()


def test_metadata_edit_of_a_draft_updates_the_slug(session: Session, clock: ManualClock) -> None:
    event: Final = create_event(session, clock, EventDetails(title="Old title"))
    update_event_details(session, clock, event.id, EventDetails(title="New title"))
    assert _event(session, event.id).slug == "new-title"
    with pytest.raises(EventNotFound):
        update_event_details(session, clock, 99999, EventDetails(title="x"))


def test_template_changes_after_publish_do_not_reach_the_snapshot(session: Session, clock: ManualClock) -> None:
    template: Final = _builtin_template(session)
    event: Final = _published(session, clock)
    snapshot: Final = _event(session, event.id).published_questionnaire
    _ = update_elements(session, clock, TemplateElements(template.id), lambda _elements: [_info("only")])
    assert _event(session, event.id).published_questionnaire == snapshot


def test_database_rejects_snapshot_and_published_question_changes(session: Session, clock: ManualClock) -> None:
    event: Final = _published(session, clock)
    with pytest.raises(IntegrityError, match="published questionnaire"), write_transaction(session):
        _ = session.execute(
            update(TrainingEvent).where(TrainingEvent.id == event.id).values(published_questionnaire={"elements": []}),
        )
    with pytest.raises(IntegrityError, match="published questions"), write_transaction(session):
        _ = session.execute(update(PublishedQuestion).values(position=99))
    with pytest.raises(IntegrityError, match="only with their event"), write_transaction(session):
        _ = session.execute(delete(PublishedQuestion).where(PublishedQuestion.event_id == event.id))
    with pytest.raises(IntegrityError, match="must match the published questionnaire"), write_transaction(session):
        session.add(
            PublishedQuestion(event_id=event.id, element_id="extra", question_type=QuestionType.FREE_TEXT, position=0),
        )


def test_deleting_a_library_question_clears_the_reference(session: Session, clock: ManualClock) -> None:
    event: Final = _published(session, clock)
    row: Final = session.scalars(
        select(PublishedQuestion).where(PublishedQuestion.question_template_id.is_not(None)),
    ).first()
    assert row is not None
    template_id: Final = row.question_template_id
    with write_transaction(session):
        _ = session.execute(delete(QuestionTemplate).where(QuestionTemplate.id == template_id))
    session.rollback()
    session.refresh(row)
    assert row.question_template_id is None
    assert row.question_key is not None
    assert row.event_id == event.id


def test_draft_builder_edits_are_rejected_after_publish(session: Session, clock: ManualClock) -> None:
    event: Final = _published(session, clock)
    with pytest.raises(ElementsLocked):
        _ = update_elements(
            session, clock, EventDraftElements(event.id), lambda elements: add_element(elements, _info("late"))
        )
    missing: Final = EventDraftElements(99999)
    with pytest.raises(EventNotFound):
        _ = missing.read_elements(session)


def test_close_and_reopen_keep_the_snapshot(session: Session, clock: ManualClock) -> None:
    event: Final = _published(session, clock)
    snapshot: Final = _event(session, event.id).published_questionnaire
    _ = clock.advance(timedelta(hours=2))
    close_event(session, clock, event.id)
    closed: Final = _event(session, event.id)
    assert closed.status == EventStatus.CLOSED
    assert closed.closed_at == clock.now()
    reopen_event(session, clock, event.id)
    reopened: Final = _event(session, event.id)
    assert reopened.status == EventStatus.PUBLISHED
    assert reopened.closed_at is None
    assert reopened.published_questionnaire == snapshot


def test_invalid_transitions(session: Session, clock: ManualClock) -> None:
    draft: Final = create_event(session, clock, EventDetails(title="Draft"))
    with pytest.raises(InvalidEventTransition):
        close_event(session, clock, draft.id)
    with pytest.raises(InvalidEventTransition):
        reopen_event(session, clock, draft.id)
    published: Final = _published(session, clock)
    with pytest.raises(InvalidEventTransition):
        _ = publish_event(session, clock, published.id)
    with pytest.raises(InvalidEventTransition):
        reopen_event(session, clock, published.id)
    close_event(session, clock, published.id)
    with pytest.raises(InvalidEventTransition) as caught:
        close_event(session, clock, published.id)
    assert (caught.value.current_status, caught.value.action) == ("closed", "close")
    with pytest.raises(InvalidEventTransition):
        _ = publish_event(session, clock, published.id)
    for operation in (publish_event, close_event, reopen_event, duplicate_event):
        with pytest.raises(EventNotFound):
            _ = operation(session, clock, 99999)
    with pytest.raises(EventNotFound):
        delete_event(session, 99999)


def test_duplicate_published_event_copies_the_snapshot(session: Session, clock: ManualClock) -> None:
    original: Final = _published(session, clock)
    with write_transaction(session):
        stored = session.get(TrainingEvent, original.id)
        assert stored is not None
        stored.expected_participants = 8
        stored.notification_recipients = ["trainer@example.com"]
    _add_submission(session, original)
    copy: Final = duplicate_event(session, clock, original.id)
    source: Final = _event(session, original.id)
    duplicate: Final = _event(session, copy.id)
    assert duplicate.status == EventStatus.DRAFT
    assert duplicate.title == "Rust Embedded Linux (copy)"
    assert duplicate.public_token != source.public_token
    assert duplicate.published_questionnaire is None
    assert duplicate.published_at is None
    assert duplicate.expected_participants == 8
    assert duplicate.notification_recipients == ["trainer@example.com"]
    assert source.published_questionnaire is not None
    assert duplicate.draft_questionnaire == {
        "schema_version": 1,
        "elements": source.published_questionnaire["elements"],
    }
    assert list_events(session)[0].responses == 0


def test_duplicate_draft_copies_the_draft(session: Session, clock: ManualClock) -> None:
    original: Final = create_event(session, clock, EventDetails(title="x" * 200))
    _ = update_elements(
        session, clock, EventDraftElements(original.id), lambda elements: add_element(elements, _info("a"))
    )
    copy: Final = duplicate_event(session, clock, original.id)
    duplicate: Final = _event(session, copy.id)
    assert len(duplicate.title) <= 200
    assert duplicate.title.endswith("(copy)")
    assert duplicate.draft_questionnaire == _event(session, original.id).draft_questionnaire


def test_delete_cascades_submissions_and_published_questions(session: Session, clock: ManualClock) -> None:
    event: Final = _published(session, clock)
    other: Final = _published(session, clock, "Other")
    _add_submission(session, event)
    _add_submission(session, other)
    delete_event(session, event.id)
    session.rollback()
    assert session.get(TrainingEvent, event.id) is None
    assert {s.event_id for s in session.scalars(select(FeedbackSubmission))} == {other.id}
    assert {q.event_id for q in session.scalars(select(PublishedQuestion))} == {other.id}


def test_list_search_filter_and_counts(session: Session, clock: ManualClock) -> None:
    first: Final = create_event(
        session, clock, EventDetails(title="Rust Grundlagen", customer_name="Müller GmbH", expected_participants=4)
    )
    _ = clock.advance(timedelta(minutes=1))
    second: Final = _published(session, clock, "Embedded Linux")
    _add_submission(session, second, "a" * 16)
    _add_submission(session, second, "b" * 16)
    rows: Final = list_events(session)
    assert [row.event.id for row in rows] == [second.id, first.id]
    assert [row.responses for row in rows] == [2, 0]
    assert rows[1].response_rate == 0.0
    assert rows[0].response_rate is None
    assert [row.event.id for row in list_events(session, "MÜLLER")] == [first.id]
    assert [row.event.id for row in list_events(session, "linux")] == [second.id]
    assert [row.event.id for row in list_events(session, status=EventStatus.DRAFT)] == [first.id]
    assert list_events(session, "rust", EventStatus.PUBLISHED) == []


def test_status_read_in_a_write_transaction_holds_against_a_concurrent_close(
    app: FastAPI, session: Session, clock: ManualClock
) -> None:
    """A writer that checked "published" keeps that answer until it commits; a concurrent close waits."""
    event: Final = _published(session, clock)
    closer_done: Final = threading.Event()
    errors: Final[list[BaseException]] = []

    def close_concurrently() -> None:
        try:
            with app_context(app).session_factory() as other:
                close_event(other, clock, event.id)
        except BaseException as error:  # noqa: BLE001 - reported to the test thread
            errors.append(error)
        finally:
            closer_done.set()

    with write_transaction(session):
        current = session.get(TrainingEvent, event.id, populate_existing=True)
        assert current is not None
        assert current.status == EventStatus.PUBLISHED
        closer: Final = threading.Thread(target=close_concurrently)
        closer.start()
        # The close waits for the write lock that this transaction holds.
        assert not closer_done.wait(0.3)
        session.add(new_submission(current, clock.now()))
    closer.join(10)
    assert errors == []
    stored: Final = _event(session, event.id)
    assert stored.status == EventStatus.CLOSED
    assert len(session.scalars(select(FeedbackSubmission)).all()) == 1


def test_concurrent_closes_succeed_only_once(app: FastAPI, session: Session, clock: ManualClock) -> None:
    event: Final = _published(session, clock)
    results: Final[list[str]] = []
    barrier: Final = threading.Barrier(2)

    def close_once() -> None:
        with app_context(app).session_factory() as other:
            _ = barrier.wait()
            try:
                close_event(other, clock, event.id)
                results.append("closed")
            except InvalidEventTransition:
                results.append("rejected")

    threads: Final = [threading.Thread(target=close_once) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert sorted(results) == ["closed", "rejected"]


# ---------- HTTP ----------


def _rows(session: Session) -> list[EventRow]:
    session.rollback()
    return list_events(session)


def _post(
    client: TestClient, path: str, data: Mapping[str, object] | None = None, page: str = "/admin/events"
) -> Response:
    token: Final = csrf_token_in(client.get(page).text)
    return client.post(path, data={**(data or {}), "csrf_token": token}, follow_redirects=False)


def test_pages_require_login(client: TestClient) -> None:
    for path in (
        "/admin/events",
        "/admin/events/new",
        "/admin/events/1",
        "/admin/events/1/edit",
        "/admin/events/1/delete",
        "/admin/events/1/questionnaire",
        "/admin/events/1/published-questionnaire",
    ):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"].startswith("/admin/login")


def test_writes_require_csrf(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = create_event(session, clock, EventDetails(title="Draft"))
    assert admin_client.post("/admin/events/new", data={"title": "x"}).status_code == 403
    for suffix in ("edit", "publish", "close", "reopen", "duplicate", "delete", "questionnaire/new/section"):
        assert admin_client.post(f"/admin/events/{event.id}/{suffix}", data={"confirm": "yes"}).status_code == 403
    assert len(_rows(session)) == 1
    assert _event(session, event.id).status == EventStatus.DRAFT


def test_create_from_template_through_the_form(admin_client: TestClient, session: Session) -> None:
    page: Final = admin_client.get("/admin/events/new")
    assert page.status_code == 200
    assert "General training evaluation" in page.text
    template: Final = _builtin_template(session)
    response: Final = _post(
        admin_client,
        "/admin/events/new",
        {"title": "Rust", "template": str(template.id), "starts_on": "2026-04-01", "expected_participants": "10"},
        "/admin/events/new",
    )
    assert response.status_code == 303
    event: Final = _rows(session)[0].event
    assert response.headers["location"] == f"/admin/events/{event.id}"
    assert event.questionnaire_template_id == template.id
    assert event.starts_on == date(2026, 4, 1)
    detail: Final = admin_client.get(response.headers["location"])
    assert "The event was created." in detail.text
    assert "Draft" in detail.text
    assert f"/admin/events/{event.id}/questionnaire" in detail.text
    assert format_public_token(event.public_token) not in detail.text


def test_create_blank_and_validation_errors(admin_client: TestClient, session: Session) -> None:
    invalid: Final = _post(
        admin_client,
        "/admin/events/new",
        {"title": " ", "template": "abc", "ends_on": "nope"},
        "/admin/events/new",
    )
    assert invalid.status_code == 422
    assert "Enter a title." in invalid.text
    assert "Choose a questionnaire template." in invalid.text
    assert "Enter a valid date." in invalid.text
    missing: Final = _post(admin_client, "/admin/events/new", {"title": "x", "template": "99999"}, "/admin/events/new")
    assert missing.status_code == 422
    assert _rows(session) == []
    blank: Final = _post(
        admin_client, "/admin/events/new", {"title": "Blank", "template": "blank"}, "/admin/events/new"
    )
    assert blank.status_code == 303
    assert _rows(session)[0].event.draft_questionnaire == {"schema_version": 1, "elements": []}


def test_lifecycle_through_the_pages(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = create_event(session, clock, EventDetails(title="Rust"), _builtin_template(session).id)
    path: Final = f"/admin/events/{event.id}"
    confirm: Final = admin_client.get(f"{path}/publish")
    assert confirm.status_code == 200
    assert "cannot be changed after publishing" in confirm.text
    assert _post(admin_client, f"{path}/publish", page=f"{path}/publish").headers["location"] == path
    stored: Final = _event(session, event.id)
    assert stored.status == EventStatus.PUBLISHED
    detail: Final = admin_client.get(path)
    url: Final = f"{TEST_BASE_URL}/e/rust/{format_public_token(stored.public_token)}"
    assert url in detail.text
    assert "data-copy-target" in detail.text
    assert "js/copy.js" in detail.text
    assert f"{path}/published-questionnaire" in detail.text
    assert f'href="{path}/questionnaire"' not in detail.text
    snapshot_page: Final = admin_client.get(f"{path}/published-questionnaire")
    assert snapshot_page.status_code == 200
    assert "Published questionnaire" in snapshot_page.text
    # Publishing twice, or opening the publish page again, only warns.
    again: Final = _post(admin_client, f"{path}/publish", page=path)
    assert again.status_code == 303
    assert "Only a draft can be published." in admin_client.get(path).text
    assert admin_client.get(f"{path}/publish", follow_redirects=False).status_code == 303
    assert _post(admin_client, f"{path}/reopen", page=path).status_code == 303
    assert "Only a closed event can be reopened." in admin_client.get(path).text
    assert _post(admin_client, f"{path}/close", page=path).status_code == 303
    assert _event(session, event.id).status == EventStatus.CLOSED
    closed_page: Final = admin_client.get(path)
    assert "New feedback is not accepted" in closed_page.text
    assert _post(admin_client, f"{path}/close", page=path).status_code == 303
    assert "Only a published event can be closed." in admin_client.get(path).text
    assert _post(admin_client, f"{path}/reopen", page=path).status_code == 303
    assert _event(session, event.id).status == EventStatus.PUBLISHED


def test_publishing_an_empty_draft_shows_the_reason(
    admin_client: TestClient, session: Session, clock: ManualClock
) -> None:
    event: Final = create_event(session, clock, EventDetails(title="Empty"))
    path: Final = f"/admin/events/{event.id}"
    assert _post(admin_client, f"{path}/publish", page=path).status_code == 303
    assert "Add at least one question before publishing." in admin_client.get(path).text
    assert _event(session, event.id).status == EventStatus.DRAFT
    assert admin_client.get(f"{path}/published-questionnaire").status_code == 404


def test_draft_builder_and_its_lock_after_publish(
    admin_client: TestClient, session: Session, clock: ManualClock
) -> None:
    event: Final = create_event(session, clock, EventDetails(title="Rust"))
    builder: Final = f"/admin/events/{event.id}/questionnaire"
    page: Final = admin_client.get(builder)
    assert page.status_code == 200
    assert "draft questionnaire of the event" in page.text
    added: Final = _post(admin_client, f"{builder}/new/information", {"text_en": "Hello"}, f"{builder}/new/information")
    assert added.status_code == 303
    assert added.headers["location"].startswith(f"{builder}#element-")
    assert len(_event(session, event.id).draft_questionnaire["elements"]) == 1  # pyright: ignore[reportArgumentType]
    token: Final = csrf_token_in(admin_client.get(f"/admin/events/{event.id}").text)
    with write_transaction(session):
        _ = session.execute(
            update(TrainingEvent)
            .where(TrainingEvent.id == event.id)
            .values(
                status=EventStatus.PUBLISHED,
                published_questionnaire={"schema_version": 1, "elements": []},
                published_at=clock.now(),
            ),
        )
    for locked_path in (builder, f"{builder}/preview", f"{builder}/add", f"{builder}/elements/x/delete"):
        locked_page = admin_client.get(locked_path)
        assert locked_page.status_code == 409
        # An admin page that explains the freeze and links to the event and the read-only snapshot.
        assert "Questionnaire is frozen" in locked_page.text
        assert "admin-header" in locked_page.text
        assert f'href="/admin/events/{event.id}"' in locked_page.text
        assert f'href="/admin/events/{event.id}/published-questionnaire"' in locked_page.text
    rejected: Final = admin_client.post(
        f"{builder}/new/information", data={"text_en": "Late", "csrf_token": token}, follow_redirects=False
    )
    assert rejected.status_code == 409
    assert "Questionnaire is frozen" in rejected.text
    assert len(_event(session, event.id).draft_questionnaire["elements"]) == 1  # pyright: ignore[reportArgumentType]
    assert admin_client.get("/admin/events/99999/questionnaire").status_code == 404


def test_builder_edit_racing_a_publish_is_rejected(
    app: FastAPI, admin_client: TestClient, session: Session, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The resolver still sees a draft, but the event is published before the write: 409, and nothing changes."""
    event: Final = create_event(session, clock, EventDetails(title="Rust"))
    builder: Final = f"/admin/events/{event.id}/questionnaire"
    token: Final = csrf_token_in(admin_client.get(f"{builder}/new/information").text)
    original_get_event: Final = events_router.get_event

    def get_event_then_publish(request_session: Session, event_id: int) -> TrainingEvent | None:
        found: Final = original_get_event(request_session, event_id)
        with app_context(app).session_factory() as other, write_transaction(other):
            _ = other.execute(
                update(TrainingEvent)
                .where(TrainingEvent.id == event_id)
                .values(
                    status=EventStatus.PUBLISHED,
                    published_questionnaire={"schema_version": 1, "elements": []},
                    published_at=clock.now(),
                ),
            )
        return found

    monkeypatch.setattr(events_router, "get_event", get_event_then_publish)
    rejected: Final = admin_client.post(
        f"{builder}/new/information", data={"text_en": "Late", "csrf_token": token}, follow_redirects=False
    )
    assert rejected.status_code == 409
    stored: Final = _event(session, event.id)
    assert stored.status == EventStatus.PUBLISHED
    assert stored.draft_questionnaire["elements"] == []


def test_edit_metadata_after_publish(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = _published(session, clock)
    path: Final = f"/admin/events/{event.id}"
    form: Final = admin_client.get(f"{path}/edit")
    assert form.status_code == 200
    assert "does not change the published questionnaire" in form.text
    snapshot: Final = _event(session, event.id).published_questionnaire
    invalid: Final = _post(admin_client, f"{path}/edit", {"title": ""}, f"{path}/edit")
    assert invalid.status_code == 422
    saved: Final = _post(
        admin_client,
        f"{path}/edit",
        {"title": "New title", "customer_name": "ACME", "expected_participants": "4"},
        f"{path}/edit",
    )
    assert saved.status_code == 303
    stored: Final = _event(session, event.id)
    assert (stored.title, stored.customer_name, stored.expected_participants) == ("New title", "ACME", 4)
    assert stored.published_questionnaire == snapshot
    assert admin_client.get("/admin/events/99999/edit").status_code == 404


def test_duplicate_through_the_page(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = _published(session, clock)
    response: Final = _post(admin_client, f"/admin/events/{event.id}/duplicate")
    assert response.status_code == 303
    copy: Final = _rows(session)[0].event
    assert copy.id != event.id
    assert response.headers["location"] == f"/admin/events/{copy.id}"
    assert copy.status == EventStatus.DRAFT
    assert _post(admin_client, "/admin/events/99999/duplicate").status_code == 404


def test_delete_needs_confirmation(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = _published(session, clock)
    event_id: Final = event.id
    _add_submission(session, event)
    path: Final = f"/admin/events/{event_id}/delete"
    page: Final = admin_client.get(path)
    assert page.status_code == 200
    assert "1 response will be deleted permanently" in page.text
    unconfirmed: Final = _post(admin_client, path, page=path)
    assert unconfirmed.status_code == 422
    assert _event(session, event.id).id == event.id
    session.rollback()
    confirmed: Final = _post(admin_client, path, {"confirm": "yes"}, path)
    assert confirmed.status_code == 303
    assert confirmed.headers["location"] == "/admin/events"
    session.rollback()
    assert session.get(TrainingEvent, event_id) is None
    assert session.scalars(select(FeedbackSubmission)).all() == []
    assert admin_client.get(path).status_code == 404


def test_list_page_search_filter_and_rate(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    empty: Final = admin_client.get("/admin/events")
    assert "No training events yet" in empty.text
    assert empty.headers["cache-control"] == "no-store"
    event: Final = _published(session, clock, "Rust Embedded")
    with write_transaction(session):
        stored = session.get(TrainingEvent, event.id)
        assert stored is not None
        stored.expected_participants = 4
        stored.starts_on = date(2026, 3, 2)
        stored.ends_on = date(2026, 3, 3)
    _add_submission(session, event)
    _ = create_event(session, clock, EventDetails(title="Draft event", customer_name="ACME"))
    page: Final = admin_client.get("/admin/events")
    assert "Rust Embedded" in page.text
    assert "Draft event" in page.text
    assert "25%" in page.text
    filtered: Final = admin_client.get("/admin/events", params={"status": "draft"})
    assert "Draft event" in filtered.text
    assert "Rust Embedded" not in filtered.text
    searched: Final = admin_client.get("/admin/events", params={"q": "acme", "status": "bogus"})
    assert "Draft event" in searched.text
    assert "Rust Embedded" not in searched.text
    none: Final = admin_client.get("/admin/events", params={"q": "nothing"})
    assert "No matching events" in none.text


def test_unknown_event_pages(admin_client: TestClient) -> None:
    for path in ("/admin/events/99999", "/admin/events/99999/publish", "/admin/events/99999/published-questionnaire"):
        assert admin_client.get(path).status_code == 404
    for suffix in ("publish", "close", "reopen"):
        assert _post(admin_client, f"/admin/events/99999/{suffix}").status_code == 404
