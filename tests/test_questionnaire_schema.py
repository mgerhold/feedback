"""Tests for questionnaire element types and their validation."""

import copy
from typing import Final
from typing import cast

import pytest

from app.models import JsonObject
from app.models import JsonValue
from app.models import QuestionTemplate
from app.models import QuestionType
from app.schemas.questionnaire import MAX_ELEMENTS
from app.schemas.questionnaire import MAX_OPTIONS
from app.schemas.questionnaire import BipolarScaleQuestion
from app.schemas.questionnaire import FreeTextQuestion
from app.schemas.questionnaire import InformationBlock
from app.schemas.questionnaire import InvalidStoredQuestionnaire
from app.schemas.questionnaire import MultipleChoiceQuestion
from app.schemas.questionnaire import Questionnaire
from app.schemas.questionnaire import QuestionnaireIssue
from app.schemas.questionnaire import RatingMatrixQuestion
from app.schemas.questionnaire import RatingScaleQuestion
from app.schemas.questionnaire import Section
from app.schemas.questionnaire import SingleChoiceQuestion
from app.schemas.questionnaire import assign_ids
from app.schemas.questionnaire import element_to_json
from app.schemas.questionnaire import elements_to_json
from app.schemas.questionnaire import load_questionnaire
from app.schemas.questionnaire import option_ids
from app.schemas.questionnaire import question_config_to_json
from app.schemas.questionnaire import question_from_template
from app.schemas.questionnaire import questionnaire_to_json
from app.schemas.questionnaire import validate_element
from app.schemas.questionnaire import validate_elements
from app.schemas.questionnaire import validate_question_config
from app.schemas.questionnaire import validate_questionnaire
from app.services.localization import use_language
from tests.helpers import TEST_START_TIME


def _options(*ids: str) -> list[JsonValue]:
    return [{"id": i, "label": {"en": i.upper()}} for i in ids]


def _all_elements() -> list[JsonObject]:
    elements: Final[list[JsonObject]] = [
        {"type": "section", "id": "s1", "heading": {"en": "General", "de": "Allgemein"}},
        {"type": "information", "id": "i1", "text": {"de": "Danke!"}},
        {
            "type": "rating_scale",
            "id": "q1",
            "template": {"key": "overall_satisfaction", "version": 1},
            "text": {"en": "How satisfied?"},
            "required": True,
            "allow_not_applicable": True,
            "allow_comment": True,
            "is_overall_satisfaction": True,
            "scale": {
                "min": 1,
                "max": 5,
                "min_label": {"en": "Bad"},
                "max_label": {"en": "Good"},
                "labels": [{"value": 3, "label": {"en": "OK"}}],
            },
        },
        {"type": "bipolar_scale", "id": "q2", "text": {"en": "Pace"}, "options": _options("slow", "right", "fast")},
        {"type": "single_choice", "id": "q3", "text": {"en": "Role"}, "options": _options("a", "b")},
        {"type": "multiple_choice", "id": "q4", "text": {"en": "Topics"}, "options": _options("a", "b", "c")},
        {"type": "free_text", "id": "q5", "text": {"en": "Comments"}, "multiline": False, "max_length": 100},
        {
            "type": "rating_matrix",
            "id": "q6",
            "text": {"en": "Days"},
            "items": _options("day1", "day2"),
            "scale": {"min": 0, "max": 10},
        },
    ]
    return elements


def _questionnaire(*elements: JsonObject) -> JsonObject:
    return {"schema_version": 1, "elements": list(elements)}


def _issues(data: object) -> list[QuestionnaireIssue]:
    result: Final = validate_questionnaire(data)
    assert isinstance(result, list)
    return result


def _codes(data: object) -> list[tuple[tuple[str | int, ...], str]]:
    return [(issue.location, issue.code) for issue in _issues(data)]


def _with(index: int, **changes: object) -> JsonObject:
    elements: Final = _all_elements()
    element: Final = elements[index]
    assert isinstance(element, dict)
    element.update(changes)  # pyright: ignore[reportArgumentType, reportCallIssue]
    return _questionnaire(*elements)


def test_parses_every_element_type() -> None:
    result: Final = validate_questionnaire(_questionnaire(*_all_elements()))
    assert isinstance(result, Questionnaire)
    assert [type(e) for e in result.elements] == [
        Section,
        InformationBlock,
        RatingScaleQuestion,
        BipolarScaleQuestion,
        SingleChoiceQuestion,
        MultipleChoiceQuestion,
        FreeTextQuestion,
        RatingMatrixQuestion,
    ]
    assert [q.id for q in result.questions] == ["q1", "q2", "q3", "q4", "q5", "q6"]
    assert result.overall_satisfaction is result.elements[2]
    rating: Final = result.elements[2]
    assert isinstance(rating, RatingScaleQuestion)
    assert rating.scale.values == [1, 2, 3, 4, 5]
    assert rating.template is not None
    assert rating.template.key == "overall_satisfaction"


def test_round_trips_through_json() -> None:
    data: Final = _questionnaire(*_all_elements())
    parsed: Final = validate_questionnaire(data)
    assert isinstance(parsed, Questionnaire)
    stored: Final = questionnaire_to_json(parsed)
    assert load_questionnaire(stored) == parsed


def test_defaults_and_generated_ids() -> None:
    data: Final = {"elements": [{"type": "rating_scale", "text": {"en": "Q"}}, {"type": "section"}]}
    assert _codes(data) == [(("elements", 0, "id"), "missing"), (("elements", 1, "id"), "missing")]
    result: Final = validate_questionnaire(assign_ids(data))
    assert isinstance(result, Questionnaire)
    assert result.schema_version == 1
    rating: Final = result.elements[0]
    assert isinstance(rating, RatingScaleQuestion)
    assert (rating.scale.min, rating.scale.max, rating.required) == (1, 5, False)
    assert len(rating.id) == 12
    assert rating.id != result.elements[1].id
    assert result.overall_satisfaction is None


def test_generates_missing_option_ids() -> None:
    data: Final = {
        "type": "single_choice",
        "text": {"en": "Q"},
        "options": [{"label": {"en": "A"}}, {"id": "b", "label": {"en": "B"}}],
    }
    missing: Final = validate_element(data)
    assert isinstance(missing, list)
    assert [(i.location, i.code) for i in missing] == [(("id",), "missing"), (("options", 0, "id"), "missing")]
    result: Final = validate_element(assign_ids([data])[0])  # pyright: ignore[reportIndexIssue, reportUnknownArgumentType]
    assert isinstance(result, SingleChoiceQuestion)
    assert result.options[0].id != result.options[1].id


def test_localized_text_falls_back_and_strips() -> None:
    result: Final = validate_element({"type": "information", "id": "i", "text": {"en": "  ", "de": " Hallo "}})
    assert isinstance(result, InformationBlock)
    assert result.text.en is None
    with use_language("en"):
        assert result.text.text() == "Hallo"


def test_free_text_effective_max_length() -> None:
    short: Final = FreeTextQuestion.model_validate({"id": "f", "text": {"en": "Q"}, "multiline": False})
    long: Final = FreeTextQuestion.model_validate({"id": "f", "text": {"en": "Q"}})
    assert (short.effective_max_length, long.effective_max_length) == (200, 2000)
    fixed: Final = FreeTextQuestion.model_validate({"id": "f", "text": {"en": "Q"}, "max_length": 50})
    assert fixed.effective_max_length == 50


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (_with(2, text={}), (("text",), "text_missing")),
        (_with(2, text={"en": "", "de": None}), (("text",), "text_missing")),
        (_with(2, text={"en": "x" * 1001}), (("text", "en"), "string_too_long")),
        (_with(2, scale={"min": 5, "max": 5}), (("scale",), "scale_order")),
        (_with(2, scale={"min": 0, "max": 11}), (("scale",), "scale_too_large")),
        (_with(2, scale={"min": -20, "max": -15}), (("scale",), "scale_value_out_of_bounds")),
        (
            _with(2, scale={"min": 1, "max": 5, "labels": [{"value": 5, "label": {"en": "x"}}]}),
            (("scale",), "scale_label_out_of_range"),
        ),
        (
            _with(2, scale={"min": 1, "max": 5, "labels": [{"value": 2, "label": {"en": "x"}}] * 2}),
            (("scale",), "duplicate_scale_label"),
        ),
        (_with(2, template={"key": "Bad Key", "version": 1}), (("template", "key"), "string_pattern_mismatch")),
        (_with(2, template={"key": "k", "version": 0}), (("template", "version"), "greater_than_equal")),
        (_with(2, id="Not Valid"), (("id",), "string_pattern_mismatch")),
        (_with(2, unknown=1), (("unknown",), "extra_forbidden")),
        (_with(3, options=_options("a", "b", "c", "d")), ((), "bipolar_options_even")),
        (_with(3, desired_option_id="right"), (("desired_option_id",), "extra_forbidden")),
        (_with(2, required="yes"), (("required",), "bool_type")),
        (_with(2, required=0), (("required",), "bool_type")),
        (_with(2, scale={"min": 1.0, "max": 5}), (("scale", "min"), "int_type")),
        (_with(2, scale={"min": "1", "max": 5}), (("scale", "min"), "int_type")),
        (_with(6, max_length=5.0), (("max_length",), "int_type")),
        (_with(2, text={"en": "\u200b \u200d"}), (("text",), "text_missing")),
        (_with(2, id=""), (("id",), "string_pattern_mismatch")),
        (_with(3, options=_options("a", "b")), (("options",), "too_short")),
        (_with(3, options=_options("a", "a", "b")), ((), "duplicate_id")),
        (_with(4, options=_options("a")), (("options",), "too_short")),
        (_with(4, options=_options("a", "a")), ((), "duplicate_id")),
        (
            _with(5, options=_options(*(f"o{i}" for i in range(MAX_OPTIONS + 1)))),
            (("options",), "too_long"),
        ),
        (_with(5, options=_options("a", "a")), ((), "duplicate_id")),
        (_with(6, max_length=0), (("max_length",), "greater_than_equal")),
        (_with(6, max_length=10001), (("max_length",), "less_than_equal")),
        (_with(6, allow_comment=True), (("allow_comment",), "extra_forbidden")),
        (_with(7, items=[]), (("items",), "too_short")),
        (_with(7, items=_options("a", "a")), ((), "duplicate_id")),
        (_with(0, heading={"en": "x" * 1001}), (("heading", "en"), "string_too_long")),
        (_with(1, text={"en": "x" * 5001}), (("text", "en"), "string_too_long")),
        (_with(1, text=None), (("text",), "model_type")),
        (_with(1, type="unknown"), ((), "union_tag_invalid")),
    ],
)
def test_element_rules(data: JsonObject, expected: tuple[tuple[str | int, ...], str]) -> None:
    location, code = expected
    elements: Final = data["elements"]
    assert isinstance(elements, list)
    index: Final = next(i for i, e in enumerate(elements) if e != _all_elements()[i])
    assert (("elements", index, *location), code) in _codes(data)


def test_questionnaire_level_rules() -> None:
    elements: Final = _all_elements()
    assert _codes({"schema_version": 2, "elements": []}) == [(("schema_version",), "literal_error")]
    assert _codes(_questionnaire(elements[0], elements[0])) == [(("elements", 1, "id"), "duplicate_id")]
    second: Final = copy.deepcopy(elements[2])
    second["id"] = "q9"
    assert _codes(_questionnaire(elements[2], second)) == [
        (("elements", 1, "is_overall_satisfaction"), "multiple_overall_satisfaction"),
    ]
    many: Final = [{"type": "section", "id": f"s{i}"} for i in range(MAX_ELEMENTS + 1)]
    assert _codes({"elements": many}) == [(("elements",), "too_long")]
    assert _codes([]) == [((), "model_type")]
    assert _codes({"elements": [{"id": "x"}]}) == [(("elements", 0), "union_tag_not_found")]


def test_messages_are_readable() -> None:
    codes: Final[list[tuple[str, dict[str, object]]]] = [
        ("missing", {}),
        ("extra_forbidden", {}),
        ("string_too_long", {"max_length": 5}),
        ("too_long", {"max_length": 5}),
        ("too_short", {"min_length": 2}),
        ("greater_than_equal", {"ge": 1}),
        ("less_than_equal", {"le": 9}),
        ("string_pattern_mismatch", {}),
        ("union_tag_invalid", {}),
        ("literal_error", {}),
        ("text_missing", {}),
        ("scale_value_out_of_bounds", {"lowest": -10, "highest": 100}),
        ("scale_order", {}),
        ("scale_too_large", {"max_points": 11}),
        ("scale_label_out_of_range", {}),
        ("duplicate_scale_label", {}),
        ("duplicate_id", {"id": "a"}),
        ("bipolar_options_even", {}),
        ("multiple_overall_satisfaction", {}),
        ("something_else", {}),
    ]
    with use_language("en"):
        messages: Final = [QuestionnaireIssue((), code, context).message for code, context in codes]
    assert all(m and "{" not in m for m in messages)
    assert len(set(messages)) == len(messages)
    assert messages[2] == "The text may be at most 5 characters long."


def test_validate_elements_for_templates() -> None:
    result: Final = validate_elements(_all_elements())
    assert isinstance(result, list)
    stored: Final = elements_to_json([e for e in result if not isinstance(e, QuestionnaireIssue)])
    assert validate_elements(stored) == result
    first: Final = _all_elements()[0]
    duplicates: Final = validate_elements([first, first])
    assert duplicates == [QuestionnaireIssue((1, "id"), "duplicate_id", {"id": "s1"})]
    invalid: Final = validate_elements("nope")
    assert isinstance(invalid, list)
    assert [i.code for i in invalid if isinstance(i, QuestionnaireIssue)] == ["list_type"]


def test_question_config_validation() -> None:
    config: Final[JsonObject] = {"text": {"en": "Q"}, "options": _options("a", "b")}
    result: Final = validate_question_config(QuestionType.SINGLE_CHOICE, config)
    assert isinstance(result, SingleChoiceQuestion)
    assert question_config_to_json(result) == {
        "text": {"en": "Q"},
        "required": False,
        "allow_not_applicable": False,
        "allow_comment": False,
        "options": [{"id": "a", "label": {"en": "A"}}, {"id": "b", "label": {"en": "B"}}],
    }
    assert validate_question_config(QuestionType.SINGLE_CHOICE, []) == [QuestionnaireIssue((), "model_type", {})]
    assert validate_question_config(QuestionType.SINGLE_CHOICE, {**config, "id": "x"}) == [
        QuestionnaireIssue(("id",), "extra_forbidden", {}),
    ]
    bad: Final = validate_question_config(QuestionType.FREE_TEXT, {"text": {}})
    assert isinstance(bad, list)
    assert bad[0].code == "text_missing"


def _template(config: JsonObject) -> QuestionTemplate:
    return QuestionTemplate(
        key="pace",
        version=2,
        type=QuestionType.BIPOLAR_SCALE,
        config=config,
        is_builtin=False,
        created_at=TEST_START_TIME,
        updated_at=TEST_START_TIME,
    )


def test_question_from_template_copies_config() -> None:
    config: Final[JsonObject] = {
        "text": {"en": "Pace"},
        "options": _options("slow", "right", "fast"),
    }
    template: Final = _template(config)
    first: Final = question_from_template(template)
    second: Final = question_from_template(template)
    assert isinstance(first, BipolarScaleQuestion)
    assert first.id != second.id
    assert first.template is not None
    assert (first.template.key, first.template.version) == ("pace", 2)
    options: Final = config["options"]
    assert isinstance(options, list)
    label: Final = options[0]
    assert isinstance(label, dict)
    label["label"] = {"en": "Changed"}
    assert first.options[0].label.en == "SLOW"
    assert element_to_json(first)["template"] == {"key": "pace", "version": 2}


def test_invalid_stored_data_raises() -> None:
    with pytest.raises(InvalidStoredQuestionnaire, match="elements.0"):
        _ = load_questionnaire({"elements": [{"type": "section", "id": "!"}]})
    with pytest.raises(InvalidStoredQuestionnaire, match="pace v2"):
        _ = question_from_template(_template({"text": {"en": "Pace"}}))


def test_bipolar_desired_option_is_middle() -> None:
    result: Final = validate_element(_all_elements()[3])
    assert isinstance(result, BipolarScaleQuestion)
    assert result.desired_option.id == "right"


def test_lookup_helpers() -> None:
    result: Final = load_questionnaire(_questionnaire(*_all_elements()))
    assert result.question("q3") is result.elements[4]
    assert result.question("s1") is None
    assert result.question("missing") is None
    ids: Final = {q.id: option_ids(q) for q in result.questions}
    assert ids == {
        "q1": [],
        "q2": ["slow", "right", "fast"],
        "q3": ["a", "b"],
        "q4": ["a", "b", "c"],
        "q5": [],
        "q6": ["day1", "day2"],
    }


def test_strict_mode_accepts_json() -> None:
    import json  # noqa: PLC0415

    data: Final = json.loads(json.dumps(_questionnaire(*_all_elements())))
    assert isinstance(validate_questionnaire(data), Questionnaire)
    assert isinstance(Questionnaire.model_validate_json(json.dumps(data)), Questionnaire)


def test_assign_ids_keeps_existing_and_ignores_non_objects() -> None:
    assert assign_ids({"type": "section", "id": "keep"}) == {"type": "section", "id": "keep"}
    assert assign_ids("x") == "x"
    assert assign_ids([1]) == [1]
    filled: Final = assign_ids({"type": "rating_matrix", "items": [{"label": {"en": "A"}}]})
    assert isinstance(filled, dict)
    items: Final = cast(dict[str, object], filled)["items"]
    assert isinstance(items, list)
    assert len(cast(list[object], items)) == 1


def test_load_rejects_missing_ids() -> None:
    with pytest.raises(InvalidStoredQuestionnaire, match="missing"):
        _ = load_questionnaire({"elements": [{"type": "section"}]})
