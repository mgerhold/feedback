import re
from collections.abc import Mapping
from collections.abc import Sequence
from typing import Final
from typing import cast

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import write_transaction
from app.models import JsonObject
from app.models import JsonValue
from app.models import QuestionnaireTemplate
from app.models import TrainingEvent
from app.schemas.questionnaire import validate_elements
from app.services.builtin_content import GENERAL_EVALUATION_KEY
from tests.helpers import ManualClock
from tests.helpers import csrf_token_in
from tests.helpers import log_in
from tests.helpers import new_admin
from tests.helpers import new_event


@pytest.fixture
def admin_client(client: TestClient, session: Session, clock: ManualClock) -> TestClient:
    _ = new_admin(session, clock)
    _ = log_in(client)
    return client


def _post(
    client: TestClient, path: str, data: Mapping[str, object] | None = None, page: str = "/admin/templates"
) -> Response:
    token: Final = csrf_token_in(client.get(page).text)
    return client.post(path, data={**(data or {}), "csrf_token": token}, follow_redirects=False)


def _templates(session: Session) -> list[QuestionnaireTemplate]:
    session.rollback()
    return list(session.scalars(select(QuestionnaireTemplate).order_by(QuestionnaireTemplate.id)))


def _builtin(session: Session) -> QuestionnaireTemplate:
    return next(t for t in _templates(session) if t.builtin_key == GENERAL_EVALUATION_KEY)


def _create(client: TestClient, session: Session, title: str = "Workshop") -> QuestionnaireTemplate:
    response: Final = _post(client, "/admin/templates/new", {"title_en": title}, "/admin/templates/new")
    assert response.status_code == 303
    created: Final = [t for t in _templates(session) if not t.is_builtin]
    assert response.headers["location"] == f"/admin/templates/{created[-1].id}"
    return created[-1]


def _elements(session: Session, template: QuestionnaireTemplate) -> list[JsonObject]:
    session.rollback()
    session.refresh(template)
    return [element for element in template.elements if isinstance(element, dict)]


def _set_elements(session: Session, template: QuestionnaireTemplate, elements: Sequence[Mapping[str, object]]) -> None:
    with write_transaction(session):
        template.elements = cast(list[JsonValue], elements)


def _ids(session: Session, template: QuestionnaireTemplate) -> list[str]:
    return [str(element["id"]) for element in _elements(session, template)]


def _add_info(client: TestClient, template: QuestionnaireTemplate, text: str) -> None:
    path: Final = f"/admin/templates/{template.id}"
    response = _post(client, f"{path}/new/information", {"text_en": text}, f"{path}/new/information")
    assert response.status_code == 303


def test_pages_require_login(client: TestClient) -> None:
    for path in ("/admin/templates", "/admin/templates/new", "/admin/templates/1", "/admin/templates/1/preview"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"].startswith("/admin/login")


def test_writes_require_csrf(admin_client: TestClient, session: Session) -> None:
    before: Final = len(_templates(session))
    assert admin_client.post("/admin/templates/new", data={"title_en": "x"}).status_code == 403
    template: Final = _builtin(session)
    for suffix in ("duplicate", "delete", "title", "reorder", "add/library", "new/section"):
        assert admin_client.post(f"/admin/templates/{template.id}/{suffix}", data={}).status_code == 403
    assert len(_templates(session)) == before


def test_list_shows_builtin_template(admin_client: TestClient) -> None:
    page: Final = admin_client.get("/admin/templates")
    assert page.status_code == 200
    assert "General training evaluation" in page.text
    assert "Built-in" in page.text
    assert page.headers["cache-control"] == "no-store"


def test_create_requires_a_title(admin_client: TestClient, session: Session) -> None:
    before: Final = len(_templates(session))
    response: Final = _post(
        admin_client, "/admin/templates/new", {"title_en": "  ", "title_de": ""}, "/admin/templates/new"
    )
    assert response.status_code == 422
    assert "Enter a title in at least one language." in response.text
    assert len(_templates(session)) == before


def test_create_and_rename(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    assert template.elements == []
    assert not template.is_builtin
    page: Final = admin_client.get(f"/admin/templates/{template.id}")
    assert "The questionnaire template was created." in page.text
    assert "No elements yet" in page.text
    renamed: Final = _post(
        admin_client,
        f"/admin/templates/{template.id}/title",
        {"title_en": "", "title_de": "Werkstatt"},
        f"/admin/templates/{template.id}",
    )
    assert renamed.status_code == 303
    session.rollback()
    session.refresh(template)
    assert (template.title_en, template.title_de) == (None, "Werkstatt")
    failed: Final = _post(admin_client, f"/admin/templates/{template.id}/title", {}, f"/admin/templates/{template.id}")
    assert failed.status_code == 303
    assert "Enter a title in at least one language." in admin_client.get(f"/admin/templates/{template.id}").text
    assert _post(admin_client, "/admin/templates/9999/title", {"title_en": "x"}).status_code == 404


def test_duplicate_builtin_copies_elements(admin_client: TestClient, session: Session) -> None:
    builtin: Final = _builtin(session)
    response: Final = _post(admin_client, f"/admin/templates/{builtin.id}/duplicate")
    assert response.status_code == 303
    copy: Final = _templates(session)[-1]
    assert copy.id != builtin.id
    assert response.headers["location"] == f"/admin/templates/{copy.id}"
    assert not copy.is_builtin
    assert copy.builtin_key is None
    assert copy.elements == builtin.elements
    assert copy.title_en == "General training evaluation (with optional name) (copy)"
    assert copy.title_de is not None
    assert _post(admin_client, "/admin/templates/9999/duplicate").status_code == 404


def test_delete_unused_template(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    template_id: Final = template.id
    confirm: Final = admin_client.get(f"/admin/templates/{template_id}/delete")
    assert confirm.status_code == 200
    assert f'action="/admin/templates/{template_id}/delete"' in confirm.text
    response: Final = _post(admin_client, f"/admin/templates/{template_id}/delete")
    assert response.status_code == 303
    assert template_id not in [t.id for t in _templates(session)]
    assert _post(admin_client, f"/admin/templates/{template_id}/delete").status_code == 404
    assert admin_client.get(f"/admin/templates/{template_id}/delete").status_code == 404


def test_delete_forbidden_for_builtin(admin_client: TestClient, session: Session) -> None:
    builtin: Final = _builtin(session)
    assert admin_client.get(f"/admin/templates/{builtin.id}/delete").status_code == 403
    assert _post(admin_client, f"/admin/templates/{builtin.id}/delete").status_code == 403
    assert builtin.id in [t.id for t in _templates(session)]
    assert f"/admin/templates/{builtin.id}/delete" not in admin_client.get("/admin/templates").text


def test_delete_refused_when_an_event_uses_the_template(
    admin_client: TestClient, session: Session, clock: ManualClock
) -> None:
    template: Final = _create(admin_client, session)
    with write_transaction(session):
        session.add(new_event(clock.now(), questionnaire_template_id=template.id))
    page: Final = admin_client.get(f"/admin/templates/{template.id}/delete")
    assert "used by 1 event" in page.text
    assert 'method="post" action="/admin/templates/' not in page.text.split("used by 1 event")[1]
    response: Final = _post(admin_client, f"/admin/templates/{template.id}/delete")
    assert response.status_code == 303
    assert template.id in [t.id for t in _templates(session)]
    assert "used by events" in admin_client.get("/admin/templates").text
    session.rollback()
    assert session.scalar(select(TrainingEvent.questionnaire_template_id)) == template.id


# ---------- Builder ----------


def test_add_question_from_library_copies_config_and_reference(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    picker: Final = admin_client.get(f"{path}/add?q=overall")
    assert picker.status_code == 200
    assert 'value="overall_satisfaction"' in picker.text
    response: Final = _post(admin_client, f"{path}/add/library", {"key": "overall_satisfaction"}, f"{path}/add")
    assert response.status_code == 303
    [element] = _elements(session, template)
    assert response.headers["location"] == f"{path}/add#lib-overall_satisfaction"
    assert element["type"] == "rating_scale"
    assert element["template"] == {"key": "overall_satisfaction", "version": 1}
    assert element["is_overall_satisfaction"] is True
    assert "1 question was added and saved." in admin_client.get(f"{path}/add").text
    assert "overall_satisfaction v1" in admin_client.get(path).text
    unknown: Final = _post(admin_client, f"{path}/add/library", {"key": "nope"}, f"{path}/add")
    assert unknown.status_code == 404


def test_library_picker_marks_questions_already_added(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    before: Final = admin_client.get(f"{path}/add?q=overall").text
    assert 'class="added-mark"' not in before
    _ = _post(admin_client, f"{path}/add/library", {"key": "overall_satisfaction"}, f"{path}/add")
    after: Final = admin_client.get(f"{path}/add?q=overall").text
    assert 'class="added-mark"' in after
    assert "Add again" in after
    # Still addable.
    again: Final = _post(admin_client, f"{path}/add/library", {"key": "overall_satisfaction"}, f"{path}/add")
    assert again.status_code == 303


def test_library_picker_filters(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}/add"
    assert "No matching questions" in admin_client.get(f"{path}?q=zzzzzz").text
    free_text: Final = admin_client.get(f"{path}?type=free_text").text
    # The whole library is rendered so that the script can filter it; the server hides what the filter excludes.
    assert re.search(r'data-search="overall_satisfaction[^>]*\shidden>', free_text)


def test_add_custom_question(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    form: Final = admin_client.get(f"{path}/new/single_choice")
    assert form.status_code == 200
    assert 'name="option_en"' in form.text
    response: Final = _post(
        admin_client,
        f"{path}/new/single_choice",
        {
            "text_en": "Venue",
            "required": "1",
            "option_id": ["", ""],
            "option_en": ["Good", "Bad"],
            "option_de": ["", ""],
        },
        f"{path}/new/single_choice",
    )
    assert response.status_code == 303
    [element] = _elements(session, template)
    assert element["type"] == "single_choice"
    assert element["required"] is True
    assert "template" not in element
    assert len(str(element["id"])) > 3
    assert admin_client.get(f"{path}/new/unknown").status_code == 404


def test_custom_question_validation_error_keeps_input(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    response: Final = _post(
        admin_client,
        f"{path}/new/rating_scale",
        {"text_en": "", "scale_min": "5", "scale_max": "1"},
        f"{path}/new/rating_scale",
    )
    assert response.status_code == 422
    assert "Please correct the errors below." in response.text
    assert "The minimum must be less than the maximum." in response.text
    assert _elements(session, template) == []


def test_second_overall_satisfaction_is_rejected(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    data: Final = {"text_en": "Overall", "scale_min": "1", "scale_max": "5", "is_overall_satisfaction": "1"}
    assert _post(admin_client, f"{path}/new/rating_scale", data, f"{path}/new/rating_scale").status_code == 303
    response: Final = _post(admin_client, f"{path}/new/rating_scale", data, f"{path}/new/rating_scale")
    assert response.status_code == 422
    assert "Only one question may be marked as overall satisfaction." in response.text
    assert len(_elements(session, template)) == 1


def test_add_section_and_information(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    assert (
        _post(admin_client, f"{path}/new/section", {"heading_de": "Inhalt"}, f"{path}/new/section").status_code == 303
    )
    _add_info(admin_client, template, "Read this first")
    sec, info = _elements(session, template)
    assert sec["type"] == "section"
    assert sec["heading"] == {"de": "Inhalt"}
    assert info["type"] == "information"
    assert info["text"] == {"en": "Read this first"}
    empty: Final = _post(admin_client, f"{path}/new/information", {"text_en": " "}, f"{path}/new/information")
    assert empty.status_code == 422
    assert "Enter the text in at least one language." in empty.text
    bad_section: Final = _post(admin_client, f"{path}/new/section", {"heading_en": "x" * 1001}, f"{path}/new/section")
    assert bad_section.status_code == 422


def test_edit_element_keeps_id_and_drops_the_reference_when_changed(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    _ = _post(admin_client, f"{path}/add/library", {"key": "overall_satisfaction"}, f"{path}/add")
    [original] = _elements(session, template)
    edit: Final = f"{path}/elements/{original['id']}/edit"
    page: Final = admin_client.get(edit)
    assert page.status_code == 200
    assert "Overall" in page.text or "overall" in page.text
    response: Final = _post(
        admin_client,
        edit,
        {"text_en": "Changed", "scale_min": "1", "scale_max": "7"},
        edit,
    )
    assert response.status_code == 303
    [changed] = _elements(session, template)
    assert changed["id"] == original["id"]
    assert "template" not in changed
    assert original["template"] == {"key": "overall_satisfaction", "version": 1}
    assert changed["text"] == {"en": "Changed"}
    assert changed["scale"] == {"min": 1, "max": 7, "labels": []}
    invalid: Final = _post(admin_client, edit, {"text_en": "", "scale_min": "1", "scale_max": "5"}, edit)
    assert invalid.status_code == 422


def test_edit_section_and_information(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    _ = _post(admin_client, f"{path}/new/section", {"heading_en": "A"}, f"{path}/new/section")
    _add_info(admin_client, template, "B")
    section, info = _elements(session, template)
    for element, data in (
        (section, {"heading_en": "A2", "description_en": "Desc"}),
        (info, {"text_en": "B2"}),
    ):
        edit = f"{path}/elements/{element['id']}/edit"
        assert admin_client.get(edit).status_code == 200
        assert _post(admin_client, edit, data, edit).status_code == 303
    section, info = _elements(session, template)
    assert section["heading"] == {"en": "A2"}
    assert section["description"] == {"en": "Desc"}
    assert info["text"] == {"en": "B2"}


def test_unknown_element_leads_back_with_a_warning(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    for response in (
        admin_client.get(f"{path}/elements/gone/edit", follow_redirects=False),
        _post(admin_client, f"{path}/elements/gone/edit", {"text_en": "x"}, path),
        _post(admin_client, f"{path}/elements/gone/delete", {}, path),
        _post(admin_client, f"{path}/elements/gone/move", {"direction": "up"}, path),
    ):
        assert response.status_code == 303
        assert response.headers["location"] == path
    assert "That element does not exist any more." in admin_client.get(path).text


def test_move_and_delete(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    for text in ("one", "two", "three"):
        _add_info(admin_client, template, text)
    first, second, third = _ids(session, template)
    assert _post(admin_client, f"{path}/elements/{third}/move", {"direction": "up"}, path).status_code == 303
    assert _ids(session, template) == [first, third, second]
    _ = _post(admin_client, f"{path}/elements/{first}/move", {"direction": "up"}, path)  # already first
    assert _ids(session, template) == [first, third, second]
    _ = _post(admin_client, f"{path}/elements/{first}/move", {"direction": "down"}, path)
    assert _ids(session, template) == [third, first, second]
    assert _post(admin_client, f"{path}/elements/{first}/move", {"direction": "sideways"}, path).status_code == 400
    confirm: Final = admin_client.get(f"{path}/elements/{first}/delete")
    assert confirm.status_code == 200
    assert f'action="{path}/elements/{first}/delete"' in confirm.text
    assert _ids(session, template) == [third, first, second]  # the confirmation page deletes nothing
    assert _post(admin_client, f"{path}/elements/{first}/delete", {}, path).status_code == 303
    assert _ids(session, template) == [third, second]
    assert admin_client.get(f"{path}/elements/{first}/delete", follow_redirects=False).status_code == 303


def test_reorder(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    for text in ("one", "two", "three"):
        _add_info(admin_client, template, text)
    first, second, third = _ids(session, template)
    token: Final = csrf_token_in(admin_client.get(path).text)
    response: Final = admin_client.post(
        f"{path}/reorder",
        data={"order": [third, first, second]},
        headers={"X-CSRF-Token": token, "Accept": "application/json"},
    )
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert _ids(session, template) == [third, first, second]
    stale: Final = admin_client.post(
        f"{path}/reorder",
        data={"order": [first, second]},
        headers={"X-CSRF-Token": token, "Accept": "application/json"},
    )
    assert stale.status_code == 409
    assert _ids(session, template) == [third, first, second]
    form_post: Final = _post(admin_client, f"{path}/reorder", {"order": [second, first]}, path)
    assert form_post.status_code == 303
    assert "The questionnaire was changed in the meantime." in admin_client.get(path).text
    ok: Final = _post(admin_client, f"{path}/reorder", {"order": [first, second, third]}, path)
    assert ok.status_code == 303
    assert _ids(session, template) == [first, second, third]


def test_element_limit_is_enforced(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    _set_elements(session, template, [{"type": "information", "id": f"i{n}", "text": {"en": "x"}} for n in range(100)])
    response: Final = _post(admin_client, f"{path}/new/information", {"text_en": "one more"}, f"{path}/new/information")
    assert response.status_code == 422
    assert "At most 100 entries are allowed." in response.text
    library: Final = _post(admin_client, f"{path}/add/library", {"key": "overall_satisfaction"}, path)
    assert library.status_code == 303
    assert "At most 100 entries are allowed." in admin_client.get(path).text
    assert len(_elements(session, template)) == 100


def test_builder_page_lists_elements_with_controls(admin_client: TestClient, session: Session) -> None:
    builtin: Final = _builtin(session)
    page: Final = admin_client.get(f"/admin/templates/{builtin.id}")
    assert page.status_code == 200
    assert 'data-reorder-url="' in page.text
    assert 'src="/static/js/builder.js?v=' in page.text
    assert "Move down:" in page.text
    assert re.search(r'data-csrf-token="[^"]+"', page.text)
    assert 'disabled="disabled"' in page.text  # first element cannot move up


# ---------- Preview ----------


_ALL_TYPES = [
    {"type": "section", "id": "s1", "heading": {"en": "Part one"}, "description": {"en": "About part one"}},
    {"type": "information", "id": "i1", "text": {"en": "Please answer honestly"}},
    {
        "type": "rating_scale",
        "id": "rs",
        "text": {"en": "Rate it"},
        "required": True,
        "allow_not_applicable": True,
        "allow_comment": True,
        "scale": {"min": 1, "max": 5, "min_label": {"en": "Poor"}, "max_label": {"de": "Super"}},
    },
    {
        "type": "bipolar_scale",
        "id": "bp",
        "text": {"en": "Pace"},
        "options": [{"id": f"o{n}", "label": {"en": f"Pace {n}"}} for n in range(3)],
    },
    {
        "type": "single_choice",
        "id": "sc",
        "text": {"en": "Where"},
        "options": [{"id": "a", "label": {"en": "Berlin"}}, {"id": "b", "label": {"en": "Munich"}}],
    },
    {
        "type": "multiple_choice",
        "id": "mc",
        "text": {"en": "Topics"},
        "options": [{"id": "a", "label": {"en": "Rust"}}, {"id": "b", "label": {"en": "C"}}],
    },
    {"type": "free_text", "id": "ft", "text": {"de": "Freitext"}, "multiline": False, "max_length": 50},
    {
        "type": "rating_matrix",
        "id": "rm",
        "text": {"en": "Days"},
        "allow_not_applicable": True,
        "items": [{"id": "d1", "label": {"en": "Day 1"}}, {"id": "d2", "label": {"en": "Day 2"}}],
        "scale": {"min": 1, "max": 4},
    },
]


def test_preview_renders_all_element_types(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    assert not [i for i in validate_elements(_ALL_TYPES) if hasattr(i, "code")]
    _set_elements(session, template, list(_ALL_TYPES))
    page: Final = admin_client.get(f"/admin/templates/{template.id}/preview")
    assert page.status_code == 200
    html: Final = page.text
    assert "Preview" in html
    assert 'class="preview-banner"' in html
    assert '<fieldset class="preview-form" disabled>' in html
    assert 'href="/static/css/questionnaire.css?v=' in html
    assert "<form" not in html.replace('<form class="inline-form"', "").split("</header>")[1]
    assert "Part one" in html
    assert "About part one" in html
    assert "Please answer honestly" in html
    assert 'type="radio" name="answer.rs" value="1"' in html
    assert 'name="answer.rs" value="na"' in html
    assert "Not applicable" in html
    assert "Poor" in html
    assert "Super" in html  # fallback to German
    assert 'name="comment.rs"' in html
    assert "required" in html
    assert 'name="answer.bp" value="o1"' in html
    assert 'name="answer.sc" value="a"' in html
    assert 'type="checkbox" name="answer.mc" value="b"' in html
    assert 'name="answer.ft"' in html
    assert 'maxlength="50"' in html
    assert "Freitext" in html
    assert 'name="answer.rm.d1" value="1"' in html
    assert 'name="answer.rm.d2" value="na"' in html
    assert " checked" not in html  # nothing is preselected
    assert page.headers["cache-control"] == "no-store"


def test_preview_of_empty_questionnaire(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    page: Final = admin_client.get(f"/admin/templates/{template.id}/preview")
    assert "The questionnaire has no elements yet." in page.text


def test_preview_of_builtin_template(admin_client: TestClient, session: Session) -> None:
    builtin: Final = _builtin(session)
    page: Final = admin_client.get(f"/admin/templates/{builtin.id}/preview")
    assert page.status_code == 200
    assert 'name="answer.overall_satisfaction"' in page.text


# ---------- Workflow: back links, bulk add, save status ----------


def test_preview_back_link_depends_on_where_it_was_opened_from(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    listing: Final = admin_client.get("/admin/templates").text
    assert f'href="{path}/preview"' in listing
    assert f'href="{path}/preview?from=builder"' in admin_client.get(path).text
    from_list: Final = admin_client.get(f"{path}/preview").text
    assert 'href="/admin/templates"' in from_list
    assert "Back to templates" in from_list
    assert "Back to the builder" not in from_list
    from_builder: Final = admin_client.get(f"{path}/preview?from=builder").text
    assert f'href="{path}"' in from_builder
    assert "Back to the builder" in from_builder
    assert "Back to templates" not in from_builder
    other: Final = admin_client.get(f"{path}/preview?from=https://evil.example").text
    assert "Back to templates" in other
    assert 'href="https://evil.example' not in other


def test_bulk_add_adds_several_questions_and_stays_on_the_add_page(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    keys: Final = ["overall_satisfaction", "recommendation"]
    page: Final = admin_client.get(f"{path}/add").text
    for key in keys:
        assert f'value="{key}"' in page
    assert 'form="add-selected"' in page
    assert "Add selected (0)" in page
    response: Final = _post(admin_client, f"{path}/add/library", {"key": keys, "q": "", "type": ""}, f"{path}/add")
    assert response.status_code == 303
    assert response.headers["location"] == f"{path}/add#lib-overall_satisfaction"
    elements: Final = _elements(session, template)
    assert [element["template"] for element in elements] == [{"key": key, "version": 1} for key in keys]
    after: Final = admin_client.get(f"{path}/add").text
    assert "2 questions were added and saved." in after
    assert after.count('class="added-mark"') == 2
    assert f'href="{path}"' in after  # back to the builder


def test_bulk_add_keeps_the_filter_and_rejects_bad_input(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    filtered: Final = _post(
        admin_client,
        f"{path}/add/library",
        {"key": "overall_satisfaction", "q": "overall", "type": "rating_scale"},
        f"{path}/add",
    )
    assert filtered.headers["location"] == f"{path}/add?q=overall&type=rating_scale#lib-overall_satisfaction"
    nothing: Final = _post(admin_client, f"{path}/add/library", {}, f"{path}/add")
    assert nothing.status_code == 303
    assert "Select at least one question." in admin_client.get(f"{path}/add").text
    unknown: Final = _post(admin_client, f"{path}/add/library", {"key": ["recommendation", "nope"]}, f"{path}/add")
    assert unknown.status_code == 404
    assert len(_elements(session, template)) == 1


def test_bulk_add_beyond_the_limit_saves_nothing(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    _set_elements(session, template, [{"type": "information", "id": f"i{n}", "text": {"en": "x"}} for n in range(99)])
    response: Final = _post(
        admin_client, f"{path}/add/library", {"key": ["overall_satisfaction", "recommendation"]}, f"{path}/add"
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"{path}/add#lib-overall_satisfaction"
    assert "At most 100 entries are allowed." in admin_client.get(f"{path}/add").text
    assert len(_elements(session, template)) == 99


def test_builder_shows_the_save_status_with_the_last_saved_time(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    _add_info(admin_client, template, "hello")
    page: Final = admin_client.get(path).text
    assert "All changes are saved automatically." in page
    assert "Last saved:" in page
    assert 'data-text-saving="' in page
    assert "The element was added and saved." in page


def test_reorder_json_reports_when_it_was_saved(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    for text in ("one", "two"):
        _add_info(admin_client, template, text)
    first, second = _ids(session, template)
    token: Final = csrf_token_in(admin_client.get(path).text)
    response: Final = admin_client.post(
        f"{path}/reorder",
        data={"order": [second, first]},
        headers={"X-CSRF-Token": token, "Accept": "application/json"},
    )
    assert response.json()["ok"] is True
    assert response.json()["saved_at"]


def test_add_page_rows_have_the_picker_structure_and_versioned_styles(
    admin_client: TestClient, session: Session
) -> None:
    template: Final = _create(admin_client, session)
    page: Final = admin_client.get(f"/admin/templates/{template.id}/add").text
    row: Final = re.search(r'<li class="picker-row".*?</li>', page, re.DOTALL)
    assert row is not None
    html: Final = row.group(0)
    # checkbox, label with the text and meta line, and the add form are the three cells of the grid row
    assert html.index('type="checkbox"') < html.index('class="picker-text"') < html.index("<form")
    assert 'for="pick-' in html and 'class="element-kind"' in html
    # the stylesheet URL changes with its content, so browsers never mix old CSS with new markup
    assert re.search(r'href="/static/css/admin\.css\?v=[0-9a-f]{10}"', page)


def _post_json(client: TestClient, path: str, data: Mapping[str, object], page: str) -> Response:
    token: Final = csrf_token_in(client.get(page).text)
    return client.post(
        path, data={**data, "csrf_token": token}, headers={"Accept": "application/json"}, follow_redirects=False
    )


def test_library_rows_have_ids_for_the_return_fragment(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    page: Final = admin_client.get(f"/admin/templates/{template.id}/add").text
    assert 'id="lib-overall_satisfaction"' in page
    assert "data-picker-add" in page


def test_add_from_library_answers_json_for_scripts(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    single: Final = _post_json(admin_client, f"{path}/add/library", {"key": "overall_satisfaction"}, f"{path}/add")
    assert single.status_code == 200
    body: Final = single.json()
    assert body["ok"] is True
    assert body["added"] == 1
    assert body["keys"] == ["overall_satisfaction"]
    assert body["saved_at"]
    assert body["message"] == "1 question was added and saved."
    bulk: Final = _post_json(
        admin_client, f"{path}/add/library", {"key": ["recommendation", "additional_comments"]}, f"{path}/add"
    )
    assert bulk.json()["added"] == 2
    assert bulk.json()["keys"] == ["additional_comments", "overall_satisfaction", "recommendation"]
    assert len(_elements(session, template)) == 3
    # No flash message is left behind for the next page.
    assert "question was added" not in admin_client.get(f"{path}/add").text


def test_add_from_library_json_errors(admin_client: TestClient, session: Session) -> None:
    template: Final = _create(admin_client, session)
    path: Final = f"/admin/templates/{template.id}"
    unknown: Final = _post_json(admin_client, f"{path}/add/library", {"key": "nope"}, f"{path}/add")
    assert unknown.status_code == 404
    assert unknown.json()["ok"] is False
    nothing: Final = _post_json(admin_client, f"{path}/add/library", {}, f"{path}/add")
    assert nothing.status_code == 422
    assert nothing.json()["message"] == "Select at least one question."
    _set_elements(session, template, [{"type": "information", "id": f"i{n}", "text": {"en": "x"}} for n in range(99)])
    full: Final = _post_json(
        admin_client, f"{path}/add/library", {"key": ["overall_satisfaction", "recommendation"]}, f"{path}/add"
    )
    assert full.status_code == 422
    assert full.json()["ok"] is False
    assert full.json()["message"]
