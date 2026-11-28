"""Questionnaire definitions: element types, validation, and their JSON form.

A questionnaire is an ordered, flat list of elements. Sections are markers:
a section groups the elements that follow it up to the next section. Every
element and every answer option has a stable identifier that is independent
of its texts, so answers and analytics never depend on a translation.
"""

import secrets
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated
from typing import Final
from typing import Literal
from typing import Optional
from typing import Self
from typing import cast
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import StringConstraints
from pydantic import TypeAdapter
from pydantic import ValidationError
from pydantic import field_validator
from pydantic import model_validator
from pydantic_core import ErrorDetails
from pydantic_core import PydanticCustomError

from app.errors import DomainError
from app.models import JsonObject
from app.models import JsonValue
from app.models import QuestionTemplate
from app.models import QuestionType
from app.services.localization import Language
from app.services.localization import gettext as _
from app.services.localization import pick_localized

SCHEMA_VERSION = 1
MAX_ELEMENTS = 100
MAX_OPTIONS = 30
MAX_MATRIX_ITEMS = 30
MAX_SCALE_POINTS = 11
MIN_SCALE_VALUE = -10
MAX_SCALE_VALUE = 100
MAX_LABEL_LENGTH = 200
MAX_TEXT_LENGTH = 1000
MAX_LONG_TEXT_LENGTH = 5000
MAX_FREE_TEXT_LENGTH = 10000
DEFAULT_SHORT_FREE_TEXT_LENGTH = 200
DEFAULT_MULTILINE_FREE_TEXT_LENGTH = 2000

_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,31}$"
_KEY_PATTERN = r"^[a-z0-9_]{1,64}$"


@final
class InvalidStoredQuestionnaire(DomainError):
    """A questionnaire or question configuration stored by the application does not match its schema."""


def new_id() -> str:
    """Return a new random identifier for an element, option, or matrix item."""
    return secrets.token_hex(6)


type Identifier = Annotated[str, StringConstraints(pattern=_ID_PATTERN)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True, strict=True)


def _blank_to_none(value: Optional[str]) -> Optional[str]:
    """Treat a text without visible characters (empty, spaces, zero-width characters) as missing."""
    if value is None or not any(char.isprintable() and not char.isspace() for char in value):
        return None
    return value


class _Localized(_Model):
    """Administrator content in English and German; at least one variant is present."""

    en: Optional[str] = None
    de: Optional[str] = None

    @field_validator("en", "de", mode="after")
    @classmethod
    def _empty_is_missing(cls, value: Optional[str]) -> Optional[str]:
        return _blank_to_none(value)

    @model_validator(mode="after")
    def _one_variant_present(self) -> Self:
        if self.en is None and self.de is None:
            raise PydanticCustomError("text_missing", "Enter the text in at least one language.")
        return self

    def text(self, language: Optional[Language] = None) -> str:
        """Return the variant in the language, falling back to the other one."""
        return pick_localized(self.en, self.de, language)


@final
class Label(_Localized):
    """A short text such as an answer option or a scale label."""

    en: Optional[Annotated[str, StringConstraints(max_length=MAX_LABEL_LENGTH)]] = None
    de: Optional[Annotated[str, StringConstraints(max_length=MAX_LABEL_LENGTH)]] = None


@final
class Text(_Localized):
    """A question text or heading."""

    en: Optional[Annotated[str, StringConstraints(max_length=MAX_TEXT_LENGTH)]] = None
    de: Optional[Annotated[str, StringConstraints(max_length=MAX_TEXT_LENGTH)]] = None


@final
class LongText(_Localized):
    """A description or the content of an information block."""

    en: Optional[Annotated[str, StringConstraints(max_length=MAX_LONG_TEXT_LENGTH)]] = None
    de: Optional[Annotated[str, StringConstraints(max_length=MAX_LONG_TEXT_LENGTH)]] = None


@final
class TemplateReference(_Model):
    """The question template (key and version) an element was created from."""

    key: Annotated[str, StringConstraints(pattern=_KEY_PATTERN)]
    version: Annotated[int, Field(ge=1)]


@final
class Option(_Model):
    """An answer option; its `id` stays the same when its label changes."""

    id: Identifier
    label: Label


@final
class ScaleLabel(_Model):
    """A label for an intermediate value of a rating scale."""

    value: int
    label: Label


def _check_unique_ids(ids: Sequence[str]) -> None:
    seen: Final[set[str]] = set()
    for identifier in ids:
        if identifier in seen:
            raise PydanticCustomError("duplicate_id", "Duplicate identifier.", {"id": identifier})
        seen.add(identifier)


@final
class Scale(_Model):
    """A numeric rating scale from `min` to `max` in steps of one."""

    min: int = 1
    max: int = 5
    min_label: Optional[Label] = None
    max_label: Optional[Label] = None
    labels: Annotated[list[ScaleLabel], Field(max_length=MAX_SCALE_POINTS)] = Field(default_factory=list[ScaleLabel])

    @model_validator(mode="after")
    def _check_range(self) -> Self:
        if not MIN_SCALE_VALUE <= self.min <= MAX_SCALE_VALUE or not MIN_SCALE_VALUE <= self.max <= MAX_SCALE_VALUE:
            raise PydanticCustomError(
                "scale_value_out_of_bounds",
                "Scale value out of bounds.",
                {"lowest": MIN_SCALE_VALUE, "highest": MAX_SCALE_VALUE},
            )
        if self.min >= self.max:
            raise PydanticCustomError("scale_order", "The minimum must be less than the maximum.")
        if self.max - self.min + 1 > MAX_SCALE_POINTS:
            raise PydanticCustomError("scale_too_large", "Too many scale values.", {"max_points": MAX_SCALE_POINTS})
        values: Final[set[int]] = set()
        for label in self.labels:
            if not self.min < label.value < self.max:
                raise PydanticCustomError("scale_label_out_of_range", "Scale label out of range.")
            if label.value in values:
                raise PydanticCustomError("duplicate_scale_label", "Duplicate scale label.")
            values.add(label.value)
        return self

    @property
    def values(self) -> list[int]:
        """All values of the scale in ascending order."""
        return list(range(self.min, self.max + 1))


class _Question(_Model):
    """Configuration shared by all questions."""

    id: Identifier
    template: Optional[TemplateReference] = None
    text: Text
    description: Optional[LongText] = None
    required: bool = False


class _AnswerExtras(_Model):
    allow_not_applicable: bool = False
    allow_comment: bool = False


@final
class RatingScaleQuestion(_Question, _AnswerExtras):
    """A question answered with one value of a numeric scale."""

    type: Literal["rating_scale"] = "rating_scale"
    scale: Scale = Field(default_factory=Scale)
    is_overall_satisfaction: bool = False


@final
class BipolarScaleQuestion(_Question, _AnswerExtras):
    """An ordered scale with an odd number of options whose middle option is the desired answer."""

    type: Literal["bipolar_scale"] = "bipolar_scale"
    options: Annotated[list[Option], Field(min_length=3, max_length=MAX_SCALE_POINTS)]

    @model_validator(mode="after")
    def _check_options(self) -> Self:
        _check_unique_ids([option.id for option in self.options])
        if len(self.options) % 2 == 0:
            raise PydanticCustomError("bipolar_options_even", "Even number of options.")
        return self

    @property
    def desired_option(self) -> Option:
        """The middle option, which is the desired answer."""
        return self.options[len(self.options) // 2]


@final
class SingleChoiceQuestion(_Question, _AnswerExtras):
    """A question answered with exactly one option."""

    type: Literal["single_choice"] = "single_choice"
    options: Annotated[list[Option], Field(min_length=2, max_length=MAX_OPTIONS)]

    @model_validator(mode="after")
    def _check_options(self) -> Self:
        _check_unique_ids([option.id for option in self.options])
        return self


@final
class MultipleChoiceQuestion(_Question, _AnswerExtras):
    """A question answered with any number of options."""

    type: Literal["multiple_choice"] = "multiple_choice"
    options: Annotated[list[Option], Field(min_length=2, max_length=MAX_OPTIONS)]

    @model_validator(mode="after")
    def _check_options(self) -> Self:
        _check_unique_ids([option.id for option in self.options])
        return self


@final
class FreeTextQuestion(_Question):
    """A question answered with written text, on one line or several.

    It has no “not applicable” answer and no additional comment on purpose:
    an empty optional answer already means “nothing to say”, and the answer
    itself is the comment.
    """

    type: Literal["free_text"] = "free_text"
    multiline: bool = True
    max_length: Optional[Annotated[int, Field(ge=1, le=MAX_FREE_TEXT_LENGTH)]] = None

    @property
    def effective_max_length(self) -> int:
        """The maximum answer length, with a default that depends on `multiline`."""
        if self.max_length is not None:
            return self.max_length
        return DEFAULT_MULTILINE_FREE_TEXT_LENGTH if self.multiline else DEFAULT_SHORT_FREE_TEXT_LENGTH


@final
class RatingMatrixQuestion(_Question, _AnswerExtras):
    """Several items rated on one shared scale; `allow_not_applicable` applies per item."""

    type: Literal["rating_matrix"] = "rating_matrix"
    items: Annotated[list[Option], Field(min_length=1, max_length=MAX_MATRIX_ITEMS)]
    scale: Scale = Field(default_factory=Scale)

    @model_validator(mode="after")
    def _check_items(self) -> Self:
        _check_unique_ids([item.id for item in self.items])
        return self


@final
class Section(_Model):
    """Starts a group of the elements that follow it, up to the next section."""

    type: Literal["section"] = "section"
    id: Identifier
    heading: Optional[Text] = None
    description: Optional[LongText] = None


@final
class InformationBlock(_Model):
    """Explanatory text without an answer."""

    type: Literal["information"] = "information"
    id: Identifier
    text: LongText


Question = (
    RatingScaleQuestion
    | BipolarScaleQuestion
    | SingleChoiceQuestion
    | MultipleChoiceQuestion
    | FreeTextQuestion
    | RatingMatrixQuestion
)
Element = Annotated[Question | Section | InformationBlock, Field(discriminator="type")]
_QUESTION_TYPES = (
    RatingScaleQuestion,
    BipolarScaleQuestion,
    SingleChoiceQuestion,
    MultipleChoiceQuestion,
    FreeTextQuestion,
    RatingMatrixQuestion,
)
_ELEMENT_TAGS = frozenset({*(t.value for t in QuestionType), "section", "information"})


@final
class Questionnaire(_Model):
    """An ordered list of elements with the version of this JSON format."""

    schema_version: Literal[1] = SCHEMA_VERSION
    elements: Annotated[list[Element], Field(max_length=MAX_ELEMENTS)] = Field(default_factory=list[Element])

    @property
    def questions(self) -> list[Question]:
        """The elements that ask for an answer, in order."""
        return [element for element in self.elements if isinstance(element, _QUESTION_TYPES)]

    def question(self, element_id: str) -> Optional[Question]:
        """Return the question with the id, if there is one."""
        for question in self.questions:
            if question.id == element_id:
                return question
        return None

    @property
    def overall_satisfaction(self) -> Optional[RatingScaleQuestion]:
        """The question designated as overall satisfaction, if there is one."""
        for element in self.elements:
            if isinstance(element, RatingScaleQuestion) and element.is_overall_satisfaction:
                return element
        return None


def option_ids(question: Question) -> list[str]:
    """Return the ids of the answer options (matrix: the item ids) in order; empty for free text."""
    match question:
        case RatingMatrixQuestion():
            return [item.id for item in question.items]
        case BipolarScaleQuestion() | SingleChoiceQuestion() | MultipleChoiceQuestion():
            return [option.id for option in question.options]
        case _:
            return []


def _with_id(data: object) -> object:
    if not isinstance(data, Mapping):
        return data
    result: Final = dict(cast(Mapping[str, object], data))
    if not result.get("id"):
        result["id"] = new_id()
    for field in ("options", "items"):
        children = result.get(field)
        if isinstance(children, list):
            result[field] = [_with_id(child) for child in cast(list[object], children)]
    return result


def assign_ids(data: object) -> object:
    """Fill in missing ids of elements, options, and matrix items in untrusted builder data.

    Accepts one element, a list of elements, or a questionnaire object. Call
    it only for new content; stored questionnaires must already have all ids.
    """
    if isinstance(data, list):
        return [_with_id(element) for element in cast(list[object], data)]
    if isinstance(data, Mapping) and "elements" in data:
        mapping: Final = cast(Mapping[str, object], data)
        return {**mapping, "elements": assign_ids(mapping["elements"])}
    return _with_id(cast(object, data))


_ELEMENT_ADAPTER: TypeAdapter[Element] = TypeAdapter(Element)
_ELEMENTS_ADAPTER: TypeAdapter[list[Element]] = TypeAdapter(
    Annotated[list[Element], Field(max_length=MAX_ELEMENTS)],
)

type Location = tuple[str | int, ...]


@final
@dataclass(frozen=True)
class QuestionnaireIssue:
    """One problem found in a questionnaire definition.

    `location` is the path to the value, for example `("elements", 2, "scale", "max")`.
    """

    location: Location
    code: str
    context: Mapping[str, object]

    @property
    def message(self) -> str:
        """The problem as a sentence in the current language."""
        return _issue_message(self.code, self.context)


def _issue_message(code: str, context: Mapping[str, object]) -> str:  # noqa: C901, PLR0911, PLR0912
    match code:
        case "missing":
            return _("This value is required.")
        case "extra_forbidden":
            return _("This field is not supported.")
        case "string_too_long":
            return _("The text may be at most {max_length} characters long.").format(**context)
        case "too_long":
            return _("At most {max_length} entries are allowed.").format(**context)
        case "too_short":
            return _("At least {min_length} entries are required.").format(**context)
        case "greater_than_equal":
            return _("The value must be at least {ge}.").format(**context)
        case "less_than_equal":
            return _("The value must be at most {le}.").format(**context)
        case "string_pattern_mismatch":
            return _("The identifier is not valid.")
        case "union_tag_invalid" | "union_tag_not_found":
            return _("The element type is not known.")
        case "literal_error":
            return _("This value is not supported.")
        case "text_missing":
            return _("Enter the text in at least one language.")
        case "scale_value_out_of_bounds":
            return _("Scale values must lie between {lowest} and {highest}.").format(**context)
        case "scale_order":
            return _("The minimum must be less than the maximum.")
        case "scale_too_large":
            return _("A scale may have at most {max_points} values.").format(**context)
        case "scale_label_out_of_range":
            return _("A label value must lie between the minimum and the maximum.")
        case "duplicate_scale_label":
            return _("Each scale value may have only one label.")
        case "duplicate_id":
            return _("The identifier “{id}” is used more than once.").format(**context)
        case "bipolar_options_even":
            return _("A bipolar scale needs an odd number of options, so that the middle one is the desired answer.")
        case "multiple_overall_satisfaction":
            return _("Only one question may be marked as overall satisfaction.")
        case _:
            return _("This value is not valid.")


def _location(raw: Sequence[str | int]) -> Location:
    """Drop the union tag pydantic inserts after an element index."""
    result: Final[list[str | int]] = []
    for index, part in enumerate(raw):
        if (index == 0 or isinstance(raw[index - 1], int)) and part in _ELEMENT_TAGS:
            continue
        result.append(part)
    return tuple(result)


def _issues(error: ValidationError, prefix: Location = ()) -> list[QuestionnaireIssue]:
    def convert(details: ErrorDetails) -> QuestionnaireIssue:
        return QuestionnaireIssue(prefix + _location(details["loc"]), details["type"], details.get("ctx", {}))

    return [convert(details) for details in error.errors(include_url=False)]


def _cross_element_issues(elements: Sequence[Element], prefix: Location) -> list[QuestionnaireIssue]:
    issues: Final[list[QuestionnaireIssue]] = []
    seen_ids: Final[set[str]] = set()
    overall_seen = False
    for index, element in enumerate(elements):
        if element.id in seen_ids:
            issues.append(QuestionnaireIssue((*prefix, index, "id"), "duplicate_id", {"id": element.id}))
        seen_ids.add(element.id)
        if isinstance(element, RatingScaleQuestion) and element.is_overall_satisfaction:
            if overall_seen:
                issues.append(
                    QuestionnaireIssue(
                        (*prefix, index, "is_overall_satisfaction"),
                        "multiple_overall_satisfaction",
                        {},
                    ),
                )
            overall_seen = True
    return issues


def validate_questionnaire(data: object) -> Questionnaire | list[QuestionnaireIssue]:
    """Parse untrusted data into a questionnaire, or return every problem found.

    All ids must be present; use `assign_ids()` first for new content.
    """
    try:
        questionnaire: Final = Questionnaire.model_validate(data)
    except ValidationError as error:
        return _issues(error)
    issues: Final = _cross_element_issues(questionnaire.elements, ("elements",))
    return issues or questionnaire


def validate_elements(data: object) -> list[Element] | list[QuestionnaireIssue]:
    """Parse an untrusted list of elements (as stored in a questionnaire template), or return the problems."""
    try:
        elements: Final = _ELEMENTS_ADAPTER.validate_python(data)
    except ValidationError as error:
        return _issues(error)
    issues: Final = _cross_element_issues(elements, ())
    return issues or elements


def validate_element(data: object) -> Element | list[QuestionnaireIssue]:
    """Parse one untrusted element, or return the problems."""
    try:
        return _ELEMENT_ADAPTER.validate_python(data)
    except ValidationError as error:
        return _issues(error)


def validate_question_config(question_type: QuestionType, config: object) -> Question | list[QuestionnaireIssue]:
    """Parse the untrusted configuration of a question template, or return the problems.

    The configuration is a question element without `type`, `id`, and
    `template`; its options and matrix items must have ids. The returned
    question gets a new id.
    """
    if not isinstance(config, Mapping):
        return [QuestionnaireIssue((), "model_type", {})]
    data: Final = {**cast(Mapping[str, object], config), "type": question_type.value}
    for field in ("id", "template"):
        if field in data:
            return [QuestionnaireIssue((field,), "extra_forbidden", {})]
    data["id"] = new_id()
    result: Final = validate_element(data)
    if isinstance(result, (Section, InformationBlock)):  # pragma: no cover - the type tag is a question type
        raise AssertionError
    return result


def questionnaire_to_json(questionnaire: Questionnaire) -> JsonObject:
    """Return the JSON object stored for a questionnaire."""
    return cast(JsonObject, questionnaire.model_dump(mode="json", exclude_none=True))


def elements_to_json(elements: Sequence[Element]) -> list[JsonValue]:
    """Return the JSON list stored for the elements of a questionnaire template."""
    return [element_to_json(element) for element in elements]


def element_to_json(element: Element) -> JsonObject:
    """Return the JSON object for one element."""
    return cast(JsonObject, element.model_dump(mode="json", exclude_none=True))


def question_config_to_json(question: Question) -> JsonObject:
    """Return the configuration stored in a question template: the question without `type`, `id`, and `template`."""
    return cast(JsonObject, question.model_dump(mode="json", exclude_none=True, exclude={"type", "id", "template"}))


def load_questionnaire(data: object) -> Questionnaire:
    """Parse a questionnaire that the application stored itself, for example a published snapshot."""
    result: Final = validate_questionnaire(data)
    if isinstance(result, Questionnaire):
        return result
    details: Final = "; ".join(f"{'.'.join(map(str, issue.location))}: {issue.code}" for issue in result)
    message: Final = f"Stored questionnaire is invalid: {details}"
    raise InvalidStoredQuestionnaire(message)


def question_from_template(template: QuestionTemplate) -> Question:
    """Create a new question element from a question template.

    The element gets a new id and a copy of the configuration, so later
    changes to the template do not affect it.
    """
    result: Final = validate_question_config(template.type, template.config)
    if isinstance(result, list):
        details: Final = "; ".join(f"{'.'.join(map(str, issue.location))}: {issue.code}" for issue in result)
        message: Final = f"Question template {template.key} v{template.version} is invalid: {details}"
        raise InvalidStoredQuestionnaire(message)
    return result.model_copy(
        update={"id": new_id(), "template": TemplateReference(key=template.key, version=template.version)},
        deep=True,
    )
