from datetime import timedelta
from typing import Final

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.errors import ElementNotFound
from app.errors import InvalidReorder
from app.errors import QuestionnaireTemplateNotFound
from app.models import QuestionnaireTemplate
from app.models import QuestionTemplate
from app.schemas.questionnaire import Element
from app.schemas.questionnaire import InformationBlock
from app.schemas.questionnaire import InvalidStoredQuestionnaire
from app.schemas.questionnaire import LongText
from app.schemas.questionnaire import RatingScaleQuestion
from app.schemas.questionnaire import Section
from app.schemas.questionnaire import TemplateReference
from app.schemas.questionnaire import Text
from app.services.question_library import get_current_question
from app.services.questionnaire_builder import InvalidElements
from app.services.questionnaire_builder import add_element
from app.services.questionnaire_builder import add_question_from_template
from app.services.questionnaire_builder import check_elements
from app.services.questionnaire_builder import element_summary
from app.services.questionnaire_builder import element_type_label
from app.services.questionnaire_builder import find_element
from app.services.questionnaire_builder import move_element
from app.services.questionnaire_builder import parse_elements
from app.services.questionnaire_builder import referenced_config
from app.services.questionnaire_builder import remove_element
from app.services.questionnaire_builder import reorder_elements
from app.services.questionnaire_builder import replace_element
from app.services.questionnaire_builder import update_elements
from app.services.questionnaire_templates import TemplateElements
from app.services.questionnaire_templates import create_template
from tests.helpers import ManualClock


def _info(element_id: str, text: str = "x") -> InformationBlock:
    return InformationBlock(id=element_id, text=LongText(en=text))


def _ids(elements: list[Element]) -> list[str]:
    return [element.id for element in elements]


def test_operations_do_not_change_their_input() -> None:
    original: Final[list[Element]] = [_info("a"), _info("b"), _info("c")]
    assert _ids(add_element(original, _info("d"))) == ["a", "b", "c", "d"]
    assert _ids(remove_element(original, "b")) == ["a", "c"]
    assert _ids(move_element(original, "a", "down")) == ["b", "a", "c"]
    assert _ids(move_element(original, "a", "up")) == ["a", "b", "c"]
    assert _ids(move_element(original, "c", "down")) == ["a", "b", "c"]
    assert _ids(reorder_elements(original, ["c", "a", "b"])) == ["c", "a", "b"]
    assert _ids(original) == ["a", "b", "c"]


def test_unknown_ids_and_bad_orders() -> None:
    original: Final[list[Element]] = [_info("a"), _info("b")]
    with pytest.raises(ElementNotFound):
        _ = remove_element(original, "x")
    with pytest.raises(ElementNotFound):
        _ = move_element(original, "x", "up")
    with pytest.raises(ElementNotFound):
        _ = find_element(original, "x")
    with pytest.raises(ElementNotFound):
        _ = replace_element(original, "x", _info("y"))
    for order in (["a"], ["a", "a"], ["a", "b", "c"], ["a", "x"]):
        with pytest.raises(InvalidReorder):
            _ = reorder_elements(original, order)


def test_replace_keeps_the_reference_only_for_an_unchanged_configuration(client: TestClient, session: Session) -> None:
    template: Final = get_current_question(session, "overall_satisfaction")
    assert template is not None
    added: Final = add_question_from_template([_info("a")], template)
    question: Final = added[1]
    assert isinstance(question, RatingScaleQuestion)
    assert question.template is not None
    assert (question.template.key, question.template.version) == ("overall_satisfaction", template.version)
    library: Final = referenced_config(session, question)
    assert library is not None
    same: Final = replace_element(added, question.id, question.model_copy(update={"id": "other"}), library)
    assert _ids(same) == ["a", question.id]
    assert same[1].model_copy(update={}) == question
    replacement: Final = question.model_copy(update={"id": "other", "template": None, "required": False})
    result: Final = replace_element(added, question.id, replacement, library)
    assert _ids(result) == ["a", question.id]
    changed: Final = result[1]
    assert isinstance(changed, RatingScaleQuestion)
    assert not changed.required
    assert changed.template is None
    assert replace_element(added, question.id, replacement)[1] == changed  # no library config: no reference
    section: Final = replace_element([_info("s")], "s", Section(id="zzz", heading=Text(en="H")))
    assert _ids(section) == ["s"]
    assert referenced_config(session, _info("s")) is None
    assert referenced_config(session, question.model_copy(update={"template": None})) is None
    missing: Final = TemplateReference(key="overall_satisfaction", version=999)
    assert referenced_config(session, question.model_copy(update={"template": missing})) is None


def test_adding_from_a_template_copies_the_configuration(client: TestClient, session: Session) -> None:
    template: QuestionTemplate | None = get_current_question(session, "overall_satisfaction")
    assert template is not None
    first: Final = add_question_from_template([], template)
    second: Final = add_question_from_template(first, template)
    assert first[0].id != second[1].id
    assert first[0].model_copy(update={"id": ""}) == second[1].model_copy(update={"id": ""})


def test_check_elements_reports_problems() -> None:
    elements: Final[list[Element]] = [_info("a"), _info("a")]
    with pytest.raises(InvalidElements) as error:
        _ = check_elements(elements)
    assert error.value.messages == ["The identifier “a” is used more than once."]
    assert check_elements([_info("a")]) == [_info("a")]


def test_parse_elements_rejects_invalid_stored_data() -> None:
    with pytest.raises(InvalidStoredQuestionnaire):
        _ = parse_elements([{"type": "nope", "id": "a"}])
    assert parse_elements([]) == []


def test_labels_and_summaries() -> None:
    section: Final = Section(id="s", description=LongText(en="Only a description"))
    assert element_summary(section) == "Only a description"
    assert element_summary(Section(id="s")) == ""
    assert element_summary(_info("i", "Info")) == "Info"
    assert element_type_label(section) == "Section"
    assert element_type_label(_info("i")) == "Information block"
    assert element_type_label(RatingScaleQuestion(id="q", text=Text(en="Q"))) == "Rating scale"


def test_update_elements_stores_the_result_atomically(session: Session, clock: ManualClock) -> None:
    template: Final = create_template(session, clock, "T", "")
    container: Final = TemplateElements(template.id)
    _ = update_elements(session, clock, container, lambda elements: add_element(elements, _info("a")))
    _ = clock.advance(timedelta(minutes=5))
    with pytest.raises(InvalidElements):
        _ = update_elements(session, clock, container, lambda elements: [*elements, _info("a")])
    with pytest.raises(ElementNotFound):
        _ = update_elements(session, clock, container, lambda elements: remove_element(elements, "zzz"))
    session.rollback()
    stored: Final = session.get(QuestionnaireTemplate, template.id, populate_existing=True)
    assert stored is not None
    assert [element["id"] for element in stored.elements if isinstance(element, dict)] == ["a"]
    assert stored.updated_at == stored.created_at  # failed updates stored nothing
    _ = update_elements(session, clock, container, lambda elements: remove_element(elements, "a"))
    assert TemplateElements(template.id).read_elements(session) == []


def test_template_container_for_a_deleted_template(session: Session, clock: ManualClock) -> None:
    with pytest.raises(QuestionnaireTemplateNotFound):
        _ = TemplateElements(9999).read_elements(session)
