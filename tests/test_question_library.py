from typing import Final

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import write_transaction
from app.models import QuestionnaireTemplate
from app.models import QuestionTemplate
from app.models import QuestionType
from app.models import TrainingEvent
from app.schemas.questionnaire import FreeTextQuestion
from app.schemas.questionnaire import Text
from app.schemas.questionnaire import elements_to_json
from app.schemas.questionnaire import question_from_template
from app.services.events import EventDetails
from app.services.events import create_event
from app.services.events import publish_event
from app.services.question_forms import QuestionForm
from app.services.question_library import create_question
from app.services.question_library import delete_question
from app.services.question_library import parse_template
from app.services.questionnaire_templates import create_template
from tests.helpers import ManualClock
from tests.helpers import csrf_token_in
from tests.helpers import log_in
from tests.helpers import new_admin

_BUILTIN_KEY = "overall_satisfaction"


@pytest.fixture
def admin_client(client: TestClient, session: Session, clock: ManualClock) -> TestClient:
    _ = new_admin(session, clock)
    _ = log_in(client)
    return client


def _post(
    client: TestClient, path: str, data: dict[str, object], page: str = "/admin/questions/new?type=free_text"
) -> Response:
    token: Final = csrf_token_in(client.get(page).text)
    return client.post(path, data={**data, "csrf_token": token}, follow_redirects=False)


def _create(client: TestClient, question_type: str, data: dict[str, object]) -> Response:
    return _post(
        client,
        "/admin/questions/new",
        {"type": question_type, **data},
        f"/admin/questions/new?type={question_type}",
    )


def _versions(session: Session, key: str) -> list[QuestionTemplate]:
    session.rollback()  # end the read snapshot
    return list(
        session.scalars(
            select(QuestionTemplate).where(QuestionTemplate.key == key).order_by(QuestionTemplate.version),
        ),
    )


def _custom(session: Session) -> list[QuestionTemplate]:
    session.rollback()  # end the read snapshot
    return list(session.scalars(select(QuestionTemplate).where(QuestionTemplate.is_builtin.is_(False))))


def test_pages_require_login(client: TestClient) -> None:
    for path in ("/admin/questions", "/admin/questions/new", f"/admin/questions/{_BUILTIN_KEY}/edit"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"].startswith("/admin/login")


def test_writes_require_login_and_csrf(client: TestClient, admin_client: TestClient, session: Session) -> None:
    anonymous = client  # the same client; first without a token
    response = anonymous.post("/admin/questions/new", data={"type": "free_text", "text_en": "x"})
    assert response.status_code == 403
    assert _custom(session) == []
    response = anonymous.post(f"/admin/questions/{_BUILTIN_KEY}/edit", data={"text_en": "x"})
    assert response.status_code == 403


def test_list_shows_current_builtin_versions_and_layout_has_logout(admin_client: TestClient) -> None:
    page: Final = admin_client.get("/admin/questions")
    assert page.status_code == 200
    assert _BUILTIN_KEY in page.text
    assert "Built-in" in page.text
    assert 'action="/admin/logout"' in page.text
    assert page.headers["cache-control"] == "no-store"


def test_new_without_type_offers_the_types(admin_client: TestClient) -> None:
    page: Final = admin_client.get("/admin/questions/new")
    assert page.status_code == 200
    assert 'href="/admin/questions/new?type=rating_matrix"' in page.text
    assert "<select" not in page.text


@pytest.mark.parametrize(
    ("question_type", "data"),
    [
        ("rating_scale", {"text_en": "Pace", "scale_min": "1", "scale_max": "7", "scale_min_label_en": "Low"}),
        (
            "bipolar_scale",
            {
                "text_en": "Speed",
                "option_en": ["Too slow", "", "Just right", "", "Too fast"],
                "option_de": ["", "", "", "", ""],
                "option_id": ["", "", "", "", ""],
            },
        ),
        ("single_choice", {"text_de": "Ort", "option_en": ["A", "B"], "option_id": ["", ""], "option_de": ["", ""]}),
        ("multiple_choice", {"text_en": "Topics", "option_en": ["A", "B", "C"], "option_id": ["", "", ""]}),
        ("free_text", {"text_en": "Comments", "multiline": "1", "max_length": "500"}),
        (
            "rating_matrix",
            {
                "text_en": "Days",
                "scale_min": "1",
                "scale_max": "5",
                "item_en": ["Day 1", "Day 2"],
                "item_de": ["Tag 1", "Tag 2"],
                "item_id": ["", ""],
                "scale_label_value": ["3"],
                "scale_label_en": ["Middle"],
                "scale_label_de": [""],
            },
        ),
    ],
)
def test_create_each_type(
    admin_client: TestClient, session: Session, question_type: str, data: dict[str, object]
) -> None:
    form: Final = {"scale_min": "1", "scale_max": "5", **data}
    response: Final = _create(admin_client, question_type, form)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/questions"
    created: Final = _custom(session)
    assert len(created) == 1
    assert created[0].type == QuestionType(question_type)
    assert created[0].version == 1
    assert not created[0].is_builtin
    listing: Final = admin_client.get("/admin/questions")
    assert "The question was added to the library." in listing.text
    assert created[0].key in listing.text
    assert "The question was added" not in admin_client.get("/admin/questions").text  # shown only once


def test_key_is_derived_from_the_text_and_unique(admin_client: TestClient, session: Session) -> None:
    for _index in range(2):
        assert _create(admin_client, "free_text", {"text_en": "Was the café nice?"}).status_code == 303
    keys: Final = sorted(template.key for template in _custom(session))
    assert keys == ["was_the_cafe_nice", "was_the_cafe_nice_2"]


def test_validation_errors_keep_the_entered_values(admin_client: TestClient, session: Session) -> None:
    response: Final = _create(
        admin_client,
        "single_choice",
        {
            "text_en": "Which <room>?",
            "description_de": "Beschreibung",
            "option_en": ["Only one"],
            "option_id": [""],
            "option_de": [""],
            "allow_comment": "1",
        },
    )
    assert response.status_code == 422
    assert "Please correct the errors below." in response.text
    assert "At least 2 entries are required." in response.text
    assert "Which &lt;room&gt;?" in response.text
    assert "Beschreibung" in response.text
    assert 'value="Only one"' in response.text
    assert "checked" in response.text
    assert _custom(session) == []


def test_missing_text_and_bad_numbers_are_reported(admin_client: TestClient) -> None:
    first: Final = _create(admin_client, "rating_scale", {"scale_min": "five", "scale_max": "5"})
    assert "Enter a whole number." in first.text
    assert first.status_code == 422
    second: Final = _create(admin_client, "rating_scale", {"scale_min": "5", "scale_max": "2"})
    assert "Enter the text in at least one language." in second.text
    assert "The minimum must be less than the maximum." in second.text


def test_unknown_type_is_rejected(admin_client: TestClient) -> None:
    assert _post(admin_client, "/admin/questions/new", {"type": "bogus"}).status_code == 400


def test_edit_creates_a_new_version(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    page: Final = admin_client.get(f"/admin/questions/{_BUILTIN_KEY}/edit")
    assert page.status_code == 200
    assert "Version 1" in page.text
    response: Final = _post(
        admin_client,
        f"/admin/questions/{_BUILTIN_KEY}/edit",
        {"text_en": "Changed text", "text_de": "Neuer Text", "scale_min": "1", "scale_max": "5"},
        f"/admin/questions/{_BUILTIN_KEY}/edit",
    )
    assert response.status_code == 303
    versions: Final = _versions(session, _BUILTIN_KEY)
    assert [version.version for version in versions] == [1, 2]
    assert [version.is_builtin for version in versions] == [True, False]
    assert versions[1].config["text"] == {"en": "Changed text", "de": "Neuer Text"}
    assert versions[0].config["text"] != versions[1].config["text"]
    listing: Final = admin_client.get("/admin/questions")
    assert "saved as version 2" in listing.text
    assert "Changed text" in listing.text
    # The key stays built-in: no delete link, and deleting is forbidden.
    assert f"/admin/questions/{_BUILTIN_KEY}/delete" not in listing.text
    assert admin_client.get(f"/admin/questions/{_BUILTIN_KEY}/delete").status_code == 403


def test_saving_unchanged_creates_no_version(admin_client: TestClient, session: Session) -> None:

    path: Final = f"/admin/questions/{_BUILTIN_KEY}/edit"
    page: Final = admin_client.get(path)
    # Submit the form exactly as rendered, by reading the values back from the stored template.
    template: Final = _versions(session, _BUILTIN_KEY)[0]

    question: Final = parse_template(template)
    assert question is not None
    form: Final = QuestionForm.from_question(question)
    data: dict[str, object] = {
        "text_en": form.text_en,
        "text_de": form.text_de,
        "scale_min": form.scale_min,
        "scale_max": form.scale_max,
        "scale_min_label_en": form.min_label_en,
        "scale_min_label_de": form.min_label_de,
        "scale_max_label_en": form.max_label_en,
        "scale_max_label_de": form.max_label_de,
    }
    for name in ("required", "allow_not_applicable", "allow_comment", "is_overall_satisfaction"):
        if getattr(form, name):
            data[name] = "1"
    token: Final = csrf_token_in(page.text)
    response: Final = admin_client.post(path, data={**data, "csrf_token": token}, follow_redirects=False)
    assert response.status_code == 303
    assert len(_versions(session, _BUILTIN_KEY)) == 1
    assert "no new version" in admin_client.get("/admin/questions").text


def test_edit_validation_error_keeps_values(admin_client: TestClient, session: Session) -> None:
    path: Final = f"/admin/questions/{_BUILTIN_KEY}/edit"
    response: Final = _post(admin_client, path, {"text_en": "", "text_de": "", "description_en": "kept"}, path)
    assert response.status_code == 422
    assert "kept" in response.text
    assert len(_versions(session, _BUILTIN_KEY)) == 1


def test_edit_unknown_key_is_404(admin_client: TestClient) -> None:
    assert admin_client.get("/admin/questions/nope/edit").status_code == 404


def test_builtin_cannot_be_deleted(admin_client: TestClient, session: Session) -> None:
    assert admin_client.get(f"/admin/questions/{_BUILTIN_KEY}/delete").status_code == 403
    response: Final = _post(admin_client, f"/admin/questions/{_BUILTIN_KEY}/delete", {}, "/admin/questions")
    assert response.status_code == 403
    assert len(_versions(session, _BUILTIN_KEY)) == 1
    assert f"/admin/questions/{_BUILTIN_KEY}/delete" not in admin_client.get("/admin/questions").text


def test_custom_question_can_be_deleted_with_all_versions(admin_client: TestClient, session: Session) -> None:
    assert _create(admin_client, "free_text", {"text_en": "Remove me"}).status_code == 303
    key: Final = _custom(session)[0].key
    edit: Final = f"/admin/questions/{key}/edit"
    assert _post(admin_client, edit, {"text_en": "Remove me now"}, edit).status_code == 303
    assert len(_versions(session, key)) == 2
    confirmation: Final = admin_client.get(f"/admin/questions/{key}/delete")
    assert confirmation.status_code == 200
    assert "Remove me now" in confirmation.text
    response: Final = _post(admin_client, f"/admin/questions/{key}/delete", {}, f"/admin/questions/{key}/delete")
    assert response.status_code == 303
    assert _versions(session, key) == []
    assert "deleted from the library" in admin_client.get("/admin/questions").text
    assert _post(admin_client, f"/admin/questions/{key}/delete", {}, "/admin/questions").status_code == 404


@pytest.mark.parametrize("reference", ["draft", "published", "questionnaire_template"])
def test_delete_then_recreate_with_the_same_text_gets_a_new_key(
    session: Session,
    clock: ManualClock,
    reference: str,
) -> None:
    question: Final = FreeTextQuestion(id="q1", text=Text(en="Anything else?"))
    original: Final = create_question(session, clock, question)
    elements: Final = elements_to_json([question_from_template(original)])
    event: Final = create_event(session, clock, EventDetails(title="Rust"))
    template: Final = create_template(session, clock, "Template", "")
    with write_transaction(session):
        if reference == "questionnaire_template":
            stored_template = session.get(QuestionnaireTemplate, template.id)
            assert stored_template is not None
            stored_template.elements = elements
        else:
            stored_event = session.get(TrainingEvent, event.id)
            assert stored_event is not None
            stored_event.draft_questionnaire = {"elements": elements}
    if reference == "published":
        _ = publish_event(session, clock, event.id)
        with write_transaction(session):
            # Only the published snapshot and its question rows still know the key.
            stored_event = session.get(TrainingEvent, event.id)
            assert stored_event is not None
            stored_event.draft_questionnaire = {"elements": []}
    delete_question(session, original.key)
    recreated: Final = create_question(session, clock, question)
    assert recreated.key != original.key
    assert recreated.key.startswith(original.key)


def test_search_and_type_filter(admin_client: TestClient) -> None:
    assert (
        _create(admin_client, "free_text", {"text_en": "Zebra stripes", "text_de": "Zebrastreifen"}).status_code == 303
    )
    assert "Zebra stripes" in admin_client.get("/admin/questions?q=zebra").text
    assert "Zebra stripes" in admin_client.get("/admin/questions?q=ZEBRASTREIFEN").text
    other: Final = admin_client.get("/admin/questions?q=zebra&type=rating_scale")
    assert "Zebra stripes" not in other.text
    assert "No matching questions" in other.text
    by_type: Final = admin_client.get("/admin/questions?type=free_text")
    assert "Zebra stripes" in by_type.text
    assert _BUILTIN_KEY not in by_type.text
    assert _BUILTIN_KEY in admin_client.get("/admin/questions?type=rating_scale").text
    assert "No matching questions" in admin_client.get("/admin/questions?q=qqqqqqqq").text


def test_forged_flash_cookie_is_ignored(admin_client: TestClient) -> None:
    admin_client.cookies.set("__Host-flash", "W1sic3VjY2VzcyIsICJIYWNrZWQiXV0=.deadbeef")
    page: Final = admin_client.get("/admin/questions")
    assert "Hacked" not in page.text
