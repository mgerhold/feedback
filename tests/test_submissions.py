"""Submission validation against the snapshot, idempotent storage, and consistency with closing an event."""

import re
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.context import app_context
from app.database import write_transaction
from app.errors import EventNotFound
from app.errors import FeedbackNotAccepted
from app.models import EventStatus
from app.models import FeedbackSubmission
from app.models import TrainingEvent
from app.schemas.answers import MAX_COMMENT_LENGTH
from app.schemas.answers import Answer
from app.schemas.answers import ItemAnswer
from app.schemas.answers import answers_to_json
from app.schemas.answers import load_answers
from app.services.events import EventDetails
from app.services.events import close_event
from app.services.events import create_event
from app.services.events import reopen_event
from app.services.submissions import FeedbackForm
from app.services.submissions import error_summary
from app.services.submissions import find_public_event
from app.services.submissions import form_storage_key
from app.services.submissions import is_valid_client_submission_id
from app.services.submissions import new_client_submission_id
from app.services.submissions import parse_feedback_form
from app.services.submissions import submit_feedback
from app.services.tokens import format_public_token
from tests.helpers import ManualClock
from tests.helpers import new_event
from tests.helpers import new_submission
from tests.submission_helpers import CLIENT_ID
from tests.submission_helpers import QUESTIONNAIRE
from tests.submission_helpers import REQUIRED_FIELDS
from tests.submission_helpers import published_event

_INSERT_PUBLISHED_EVENT = (
    "INSERT INTO training_events (title, slug, public_token, status, draft_questionnaire, created_at, "  # noqa: S608 (fixed values)
    + "updated_at, published_questionnaire, published_at) VALUES ('T', 't', '00000000000000000000', "
    + "'published', '{}', '2026-03-02 09:00:00', '2026-03-02 09:00:00', '{}', '2026-03-02 09:00:00')"
)
_INSERT_SUBMISSION = (
    "INSERT INTO feedback_submissions (event_id, client_submission_id, submitted_at, answers) "
    + "VALUES (1, ?, '2026-03-02 09:00:00', '{}')"
)
_TEMPLATE = Path(__file__).resolve().parent.parent / "app" / "templates" / "components" / "questionnaire.html"


def _parse(*fields: tuple[str, str], client_id: str = CLIENT_ID, required: bool = True) -> FeedbackForm:
    base: Final = [("client_submission_id", client_id), *(REQUIRED_FIELDS if required else [])]
    overridden: Final = {name for name, _value in fields}
    return parse_feedback_form(QUESTIONNAIRE, [*(item for item in base if item[0] not in overridden), *fields])


def _count(session: Session) -> int:
    session.rollback()
    return session.scalar(select(func.count()).select_from(FeedbackSubmission)) or 0


# --- Answer shape ---------------------------------------------------------------------------------------------


def test_a_full_valid_form_gives_the_documented_answer_shape() -> None:
    form: Final = _parse(
        ("answer.rating", "5"),
        ("comment.rating", "  Good pace\r\nand examples "),
        ("answer.pace", "right"),
        ("answer.single", "na"),
        ("answer.multi", "m3"),
        ("answer.multi", "m1"),
        ("answer.short", "Rust"),
        ("answer.long", "   "),
        ("answer.matrix.i1", "3"),
        ("answer.matrix.i2", "na"),
        ("answer.optmatrix.j2", "0"),
        ("comment.multi", "Only a comment"),
    )
    assert form.is_valid, form.field_errors
    assert answers_to_json(form.answers) == {
        "rating": {"value": 5, "comment": "Good pace\nand examples"},
        "pace": {"option": "right"},
        "single": {"not_applicable": True},
        "multi": {"options": ["m1", "m3"], "comment": "Only a comment"},
        "short": {"text": "Rust"},
        "matrix": {"items": {"i1": {"value": 3}, "i2": {"not_applicable": True}}},
        "optmatrix": {"items": {"j2": {"value": 0}}},
    }


def test_stored_answers_load_back() -> None:
    form: Final = _parse(("answer.multi", "m2"))
    assert load_answers(answers_to_json(form.answers)) == form.answers


@pytest.mark.parametrize(
    "data",
    [
        {"q": {}},
        {"q": {"value": 1, "option": "a"}},
        {"q": {"not_applicable": False}},
        {"q": {"value": "1"}},
        {"q": {"items": {"i": {}}}},
        {"q": {"items": {"i": {"value": 1, "not_applicable": True}}}},
        {"q": {"unknown": 1}},
    ],
)
def test_malformed_stored_answers_are_rejected(data: object) -> None:
    with pytest.raises(ValidationError):
        _ = load_answers(data)


def test_answered_tells_an_answer_from_a_comment_only() -> None:
    assert Answer(not_applicable=True).answered
    assert Answer(items={"i": ItemAnswer(value=1)}).answered
    assert not Answer(comment="x").answered


def test_skipped_optional_questions_are_missing_not_not_applicable() -> None:
    form: Final = _parse()
    assert form.is_valid
    assert set(form.answers) == {"rating", "matrix"}


# --- Required questions -------------------------------------------------------------------------------------------


def test_required_questions_must_be_answered() -> None:
    form: Final = _parse(required=False)
    assert not form.is_valid
    assert form.errors == {
        "answer.rating": "Please answer this question.",
        "answer.matrix": "Please answer this question.",
    }
    assert form.answers == {}


def test_a_comment_does_not_answer_a_required_question() -> None:
    form: Final = _parse(("answer.rating", ""), ("comment.rating", "Just a comment"))
    assert form.errors == {"answer.rating": "Please answer this question."}
    assert form.values["comment.rating"] == "Just a comment"


def test_a_required_matrix_needs_every_item() -> None:
    form: Final = _parse(("answer.matrix.i1", "1"), ("answer.matrix.i2", ""))
    assert form.errors == {"answer.matrix.i2": "Rate this item."}


def test_an_optional_matrix_may_be_answered_in_part() -> None:
    form: Final = _parse(("answer.optmatrix.j1", "10"))
    assert form.is_valid
    assert form.answers["optmatrix"] == Answer(items={"j1": ItemAnswer(value=10)})


# --- Values from the snapshot only ------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["0", "6", "4.0", "+4", " 4x", "-1", "1e1", "４", "99999999999"])
def test_scale_values_must_lie_on_the_scale(value: str) -> None:
    form: Final = _parse(("answer.rating", value))
    assert form.errors == {"answer.rating": "Select one of the given answers."}


def test_negative_scale_values_are_read() -> None:
    from app.schemas.questionnaire import Questionnaire  # noqa: PLC0415 - local to this test
    from app.schemas.questionnaire import RatingScaleQuestion  # noqa: PLC0415
    from app.schemas.questionnaire import Scale  # noqa: PLC0415
    from app.schemas.questionnaire import Text  # noqa: PLC0415

    questionnaire: Final = Questionnaire(
        elements=[RatingScaleQuestion(id="q", text=Text(en="Q"), scale=Scale(min=-2, max=2))],
    )
    form: Final = parse_feedback_form(questionnaire, [("client_submission_id", CLIENT_ID), ("answer.q", "-2")])
    assert form.answers == {"q": Answer(value=-2)}


@pytest.mark.parametrize(
    ("name", "value"),
    [("answer.pace", "unknown"), ("answer.single", "slow"), ("answer.matrix.i1", "4"), ("answer.optmatrix.j1", "na")],
)
def test_options_and_item_values_must_exist(name: str, value: str) -> None:
    form: Final = _parse((name, value))
    assert form.errors == {name: "Select one of the given answers."}


def test_multiple_choice_accepts_only_known_options() -> None:
    form: Final = _parse(("answer.multi", "m1"), ("answer.multi", "evil"))
    assert form.errors == {"answer.multi": "Select only the given answers."}
    assert form.values["answer.multi"] == ["m1", "evil"]


def test_duplicate_multiple_choice_values_count_once() -> None:
    form: Final = _parse(("answer.multi", "m2"), ("answer.multi", "m2"))
    assert form.answers["multi"] == Answer(options=["m2"])


def test_single_value_inputs_take_one_value() -> None:
    form: Final = _parse(("answer.pace", "slow"), ("answer.pace", "fast"))
    assert form.errors == {"answer.pace": "Select only one answer."}


@pytest.mark.parametrize("name", ["answer.short", "comment.rating"])
def test_text_inputs_take_one_value(name: str) -> None:
    form: Final = _parse((name, "a"), (name, "b"))
    assert form.errors == {name: "This field was sent more than once."}


def test_unknown_fields_are_ignored() -> None:
    form: Final = _parse(
        ("answer.nope", "1"),
        ("answer.rating.extra", "1"),
        ("comment.pace", "comments are not allowed here"),
        ("comment.short", "free text has no comment"),
        ("answer.info", "1"),
        ("answer.matrix.i9", "1"),
        ("status", "closed"),
    )
    assert form.is_valid
    assert set(form.answers) == {"rating", "matrix"}


# --- Not applicable --------------------------------------------------------------------------------------------------


def test_not_applicable_where_allowed() -> None:
    form: Final = _parse(("answer.rating", "na"), ("answer.multi", "na"))
    assert form.answers["rating"] == Answer(not_applicable=True)
    assert form.answers["multi"] == Answer(not_applicable=True)


@pytest.mark.parametrize("name", ["answer.pace", "answer.optmatrix.j1"])
def test_not_applicable_only_where_allowed(name: str) -> None:
    form: Final = _parse((name, "na"))
    assert form.errors == {name: "Select one of the given answers."}


def test_not_applicable_in_multiple_choice_only_if_allowed() -> None:
    from app.schemas.questionnaire import Label  # noqa: PLC0415 - local to this test
    from app.schemas.questionnaire import MultipleChoiceQuestion  # noqa: PLC0415
    from app.schemas.questionnaire import Option  # noqa: PLC0415
    from app.schemas.questionnaire import Questionnaire  # noqa: PLC0415
    from app.schemas.questionnaire import Text  # noqa: PLC0415

    options: Final = [Option(id=i, label=Label(en=i)) for i in ("a", "b")]
    questionnaire: Final = Questionnaire(elements=[MultipleChoiceQuestion(id="q", text=Text(en="Q"), options=options)])
    form: Final = parse_feedback_form(questionnaire, [("client_submission_id", CLIENT_ID), ("answer.q", "na")])
    assert form.errors == {"answer.q": "Select only the given answers."}


def test_not_applicable_cannot_be_combined_with_choices() -> None:
    form: Final = _parse(("answer.multi", "m1"), ("answer.multi", "na"))
    assert form.errors == {"answer.multi": "“Not applicable” cannot be combined with other answers."}


def test_na_is_plain_text_in_a_free_text_answer() -> None:
    form: Final = _parse(("answer.short", "na"))
    assert form.answers["short"] == Answer(text="na")


# --- Lengths and malformed input ------------------------------------------------------------------------------------


def test_free_text_length_follows_the_snapshot() -> None:
    assert _parse(("answer.short", "x" * 20)).is_valid
    form: Final = _parse(("answer.short", "x" * 21))
    assert form.errors == {"answer.short": "The answer may be at most 20 characters long."}
    assert form.values["answer.short"] == "x" * 21


def test_line_breaks_count_as_one_character() -> None:
    form: Final = _parse(("answer.short", "a\r\n" * 9 + "b"))
    assert form.is_valid
    assert form.answers["short"] == Answer(text="a\n" * 9 + "b")


def test_control_characters_are_dropped() -> None:
    form: Final = _parse(("answer.long", "a\x00b\x1bc\td"))
    assert form.answers["long"] == Answer(text="abc\td")


@pytest.mark.parametrize(
    "invisible",
    ["\x85", "\x9f", "\u202a", "\u202e", "\u2066", "\u2069", "\u2028", "\u2029", "\u200b", "\u200d", "\ufeff"],
)
def test_invisible_characters_are_dropped_from_text_and_comments(invisible: str) -> None:
    form: Final = _parse(
        ("answer.long", f"a{invisible}b\nc"),
        ("answer.rating", "4"),
        ("comment.rating", f"{invisible}x{invisible}"),
    )
    assert form.answers["long"] == Answer(text="ab\nc")
    assert form.answers["rating"].comment == "x"


def test_comment_length_is_limited() -> None:
    assert _parse(("comment.rating", "c" * MAX_COMMENT_LENGTH)).is_valid
    form: Final = _parse(("comment.rating", "c" * (MAX_COMMENT_LENGTH + 1)))
    assert form.errors == {"comment.rating": f"The comment may be at most {MAX_COMMENT_LENGTH} characters long."}


def test_the_comment_field_has_the_same_maxlength_as_the_service() -> None:
    assert re.findall(r'name="\{\{ name \}\}" rows="3" maxlength="(\d+)"', _TEMPLATE.read_text("utf-8")) == [
        str(MAX_COMMENT_LENGTH),
    ]


@pytest.mark.parametrize("client_id", ["", "short", "x" * 65, "0123456789abcdef!", "0123456789abcdéf"])
def test_the_client_submission_id_must_be_well_formed(client_id: str) -> None:
    form: Final = _parse(client_id=client_id)
    assert form.client_submission_id is None
    assert form.general_errors
    assert form.answers == {}


def test_the_client_submission_id_must_be_sent_once() -> None:
    form: Final = parse_feedback_form(
        QUESTIONNAIRE,
        [("client_submission_id", CLIENT_ID), ("client_submission_id", CLIENT_ID), *REQUIRED_FIELDS],
    )
    assert form.client_submission_id is None
    assert not form.is_valid


def test_server_generated_ids_are_valid_and_random() -> None:
    first: Final = new_client_submission_id()
    assert is_valid_client_submission_id(first)
    assert first != new_client_submission_id()


def test_error_summary_follows_the_questionnaire_order() -> None:
    form: Final = _parse(("comment.rating", "c" * (MAX_COMMENT_LENGTH + 1)), ("answer.pace", "x"), required=False)
    assert [(anchor, message) for anchor, _text, message in error_summary(QUESTIONNAIRE, form)] == [
        ("q-rating", "Please answer this question."),
        ("comment-rating", f"The comment may be at most {MAX_COMMENT_LENGTH} characters long."),
        ("q-pace", "Select one of the given answers."),
        ("q-matrix", "Please answer this question."),
    ]


# --- Finding the event ------------------------------------------------------------------------------------------------


def test_find_public_event_by_any_spelling_of_the_token(session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    for spelling in (event.public_token, format_public_token(event.public_token), event.public_token.upper()):
        found = find_public_event(session, spelling)
        assert found is not None
        assert found.id == event.id


def test_find_public_event_hides_drafts_and_unknown_tokens(session: Session, clock: ManualClock) -> None:
    draft: Final = create_event(session, clock, EventDetails(title="Draft"))
    assert find_public_event(session, draft.public_token) is None
    assert find_public_event(session, "0" * 20) is None
    assert find_public_event(session, "not a token") is None


def test_the_storage_key_does_not_contain_the_token(session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    key: Final = form_storage_key(event)
    assert event.public_token not in key
    assert re.fullmatch(r"[0-9a-f]{32}", key)


# --- Storing --------------------------------------------------------------------------------------------------------


def test_submit_feedback_stores_the_answers(session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    form: Final = _parse(("answer.pace", "fast"))
    result: Final = submit_feedback(session, clock, event.id, CLIENT_ID, form.answers)
    assert not result.already_accepted
    stored: Final = session.scalars(select(FeedbackSubmission)).one()
    assert stored.event_id == event.id
    assert stored.client_submission_id == CLIENT_ID
    assert stored.submitted_at == clock.now()
    assert load_answers(stored.answers) == form.answers


def test_the_same_id_twice_is_stored_once(session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    answers: Final = _parse().answers
    assert not submit_feedback(session, clock, event.id, CLIENT_ID, answers).already_accepted
    assert submit_feedback(session, clock, event.id, CLIENT_ID, answers).already_accepted
    assert _count(session) == 1


def test_the_same_id_for_another_event_is_independent(session: Session, clock: ManualClock) -> None:
    first: Final = published_event(session, clock)
    second: Final = published_event(session, clock, "Other")
    answers: Final = _parse().answers
    _ = submit_feedback(session, clock, first.id, CLIENT_ID, answers)
    assert not submit_feedback(session, clock, second.id, CLIENT_ID, answers).already_accepted
    assert _count(session) == 2


def test_closed_and_draft_events_reject_feedback(session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    close_event(session, clock, event.id)
    with pytest.raises(FeedbackNotAccepted):
        _ = submit_feedback(session, clock, event.id, CLIENT_ID, _parse().answers)
    draft: Final = create_event(session, clock, EventDetails(title="Draft"))
    with pytest.raises(FeedbackNotAccepted):
        _ = submit_feedback(session, clock, draft.id, CLIENT_ID, _parse().answers)
    with pytest.raises(EventNotFound):
        _ = submit_feedback(session, clock, 9999, CLIENT_ID, _parse().answers)
    assert _count(session) == 0
    reopen_event(session, clock, event.id)
    assert not submit_feedback(session, clock, event.id, CLIENT_ID, _parse().answers).already_accepted


def test_a_retry_after_closing_is_still_confirmed(session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    _ = submit_feedback(session, clock, event.id, CLIENT_ID, _parse().answers)
    close_event(session, clock, event.id)
    assert submit_feedback(session, clock, event.id, CLIENT_ID, _parse().answers).already_accepted
    assert _count(session) == 1


def test_concurrent_duplicates_store_exactly_one_row(app: FastAPI, session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    answers: Final = _parse().answers
    thread_count: Final = 8
    barrier: Final = threading.Barrier(thread_count)
    results: Final[list[bool]] = []
    errors: Final[list[BaseException]] = []

    def submit() -> None:
        try:
            with app_context(app).session_factory() as own_session:
                _ = barrier.wait(5)
                results.append(submit_feedback(own_session, clock, event.id, CLIENT_ID, answers).already_accepted)
        except BaseException as error:  # noqa: BLE001 - reported to the test thread
            errors.append(error)

    threads: Final = [threading.Thread(target=submit) for _ in range(thread_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert errors == []
    assert sorted(results) == [False] + [True] * (thread_count - 1)
    assert _count(session) == 1


def test_no_submission_is_accepted_after_a_close_commits(app: FastAPI, session: Session, clock: ManualClock) -> None:
    """A submission that starts while a close holds the write lock waits for it, then sees the closed status."""
    event: Final = published_event(session, clock)
    answers: Final = _parse().answers
    started: Final = threading.Event()
    outcome: Final[list[BaseException | bool]] = []

    def submit() -> None:
        with app_context(app).session_factory() as own_session:
            started.set()
            try:
                outcome.append(submit_feedback(own_session, clock, event.id, CLIENT_ID, answers).already_accepted)
            except FeedbackNotAccepted as error:
                outcome.append(error)

    with write_transaction(session):
        _ = session.execute(
            update(TrainingEvent)
            .where(TrainingEvent.id == event.id)
            .values(status=EventStatus.CLOSED, closed_at=clock.now()),
        )
        submitter = threading.Thread(target=submit)
        submitter.start()
        assert started.wait(5)
        # The submission waits for the write lock of this transaction.
        submitter.join(0.3)
        assert submitter.is_alive()
    submitter.join(10)
    assert len(outcome) == 1
    assert isinstance(outcome[0], FeedbackNotAccepted)
    assert _count(session) == 0


def test_a_close_waits_for_a_running_submission(app: FastAPI, session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    closed: Final = threading.Event()

    def close() -> None:
        with app_context(app).session_factory() as own_session:
            close_event(own_session, clock, event.id)
        closed.set()

    closer: Final = threading.Thread(target=close)
    original_add: Final = Session.add

    def add_and_start_closer(self: Session, instance: object) -> None:
        original_add(self, instance)
        if isinstance(instance, FeedbackSubmission):
            closer.start()
            assert not closed.wait(0.3)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Session, "add", add_and_start_closer)
        _ = submit_feedback(session, clock, event.id, CLIENT_ID, _parse().answers)
    closer.join(10)
    assert closed.is_set()
    assert _count(session) == 1


# --- Database trigger -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [EventStatus.DRAFT, EventStatus.CLOSED])
def test_the_trigger_rejects_submissions_for_events_that_are_not_published(
    session: Session,
    clock: ManualClock,
    status: EventStatus,
) -> None:
    event: Final = new_event(clock.now(), status=status)
    if status != EventStatus.DRAFT:
        event.published_questionnaire = {"elements": []}
        event.published_at = clock.now()
        event.closed_at = clock.now()
    with write_transaction(session):
        session.add(event)
    with (
        pytest.raises(IntegrityError, match="feedback is accepted only for published events"),
        write_transaction(
            session,
        ),
    ):
        session.add(new_submission(event, clock.now()))
    assert _count(session) == 0


def test_the_trigger_lets_submissions_for_published_events_pass(database_path: Path) -> None:
    with closing(sqlite3.connect(database_path)) as connection:
        _ = connection.execute(_INSERT_PUBLISHED_EVENT)
        _ = connection.execute(_INSERT_SUBMISSION, ("0123456789abcdef",))
        _ = connection.execute("UPDATE training_events SET status = 'closed', closed_at = published_at")
        with pytest.raises(sqlite3.IntegrityError, match="only for published events"):
            _ = connection.execute(_INSERT_SUBMISSION, ("fedcba9876543210",))
