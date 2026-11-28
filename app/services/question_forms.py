"""HTML form data for one question: reading it, validating it with the questionnaire schema, and refilling a form.

Field names, with an optional `prefix` in front of each so that several
questions fit in one form:

- `text_en`, `text_de`, `description_en`, `description_de`
- `required`, `allow_not_applicable`, `allow_comment`, `is_overall_satisfaction`, `multiline` (checkboxes)
- `max_length` (free text), `scale_min`, `scale_max`
- `scale_min_label_en`, `scale_min_label_de`, `scale_max_label_en`, `scale_max_label_de`
- repeatable rows are parallel lists of the same name: `scale_label_value`/`_en`/`_de`,
  `option_id`/`_en`/`_de` (choices and bipolar scale), `item_id`/`_en`/`_de` (rating matrix).
  A row whose texts are all empty is ignored; an empty `_id` gets a new identifier.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field
from itertools import zip_longest
from typing import Final
from typing import Optional
from typing import final

from starlette.datastructures import FormData

from app.models import QuestionType
from app.schemas.questionnaire import BipolarScaleQuestion
from app.schemas.questionnaire import FreeTextQuestion
from app.schemas.questionnaire import MultipleChoiceQuestion
from app.schemas.questionnaire import Question
from app.schemas.questionnaire import QuestionnaireIssue
from app.schemas.questionnaire import RatingMatrixQuestion
from app.schemas.questionnaire import RatingScaleQuestion
from app.schemas.questionnaire import Scale
from app.schemas.questionnaire import SingleChoiceQuestion
from app.schemas.questionnaire import assign_ids
from app.schemas.questionnaire import validate_question_config
from app.services.localization import gettext as _

_WITH_SCALE = frozenset({QuestionType.RATING_SCALE, QuestionType.RATING_MATRIX})
_WITH_OPTIONS = frozenset({QuestionType.BIPOLAR_SCALE, QuestionType.SINGLE_CHOICE, QuestionType.MULTIPLE_CHOICE})
_WITH_EXTRAS = frozenset(QuestionType) - {QuestionType.FREE_TEXT}
_MIN_ROWS = {"option": 4, "item": 3, "scale_label": 2}
_BIPOLAR_ROWS = 5


@final
@dataclass
class Row:
    """A repeatable row: an answer option, a matrix item, or a scale label (`key` is its value)."""

    key: str = ""
    en: str = ""
    de: str = ""
    error: Optional[str] = None

    @property
    def is_blank(self) -> bool:
        return not (self.en.strip() or self.de.strip())


def _padded(rows: list[Row], minimum: int) -> list[Row]:
    """The rows plus empty ones, so that the form shows at least `minimum` and one spare row."""
    return [*rows, *(Row() for _ in range(max(minimum - len(rows), 1)))]


def _localized(en: str, de: str) -> dict[str, str]:
    return {"en": en, "de": de}


@final
@dataclass
class QuestionForm:
    """The values of a question form as text, with the errors found when validating them."""

    type: QuestionType
    text_en: str = ""
    text_de: str = ""
    description_en: str = ""
    description_de: str = ""
    required: bool = False
    allow_not_applicable: bool = False
    allow_comment: bool = False
    is_overall_satisfaction: bool = False
    multiline: bool = True
    max_length: str = ""
    scale_min: str = "1"
    scale_max: str = "5"
    min_label_en: str = ""
    min_label_de: str = ""
    max_label_en: str = ""
    max_label_de: str = ""
    scale_labels: list[Row] = field(default_factory=list[Row])
    options: list[Row] = field(default_factory=list[Row])
    items: list[Row] = field(default_factory=list[Row])
    errors: dict[str, str] = field(default_factory=dict[str, str])
    general_errors: list[str] = field(default_factory=list[str])

    @property
    def has_scale(self) -> bool:
        return self.type in _WITH_SCALE

    @property
    def has_options(self) -> bool:
        return self.type in _WITH_OPTIONS

    @property
    def has_items(self) -> bool:
        return self.type == QuestionType.RATING_MATRIX

    @property
    def has_extras(self) -> bool:
        return self.type in _WITH_EXTRAS

    @property
    def option_rows(self) -> list[Row]:
        return _padded(self.options, _BIPOLAR_ROWS if self.type == QuestionType.BIPOLAR_SCALE else _MIN_ROWS["option"])

    @property
    def item_rows(self) -> list[Row]:
        return _padded(self.items, _MIN_ROWS["item"])

    @property
    def scale_label_rows(self) -> list[Row]:
        return _padded(self.scale_labels, _MIN_ROWS["scale_label"])

    @classmethod
    def blank(cls, question_type: QuestionType) -> "QuestionForm":
        return cls(type=question_type)

    @classmethod
    def from_question(cls, question: Question) -> "QuestionForm":
        """Fill a form from a validated question, for editing."""
        form: Final = cls(
            type=QuestionType(question.type),
            text_en=question.text.en or "",
            text_de=question.text.de or "",
            description_en=question.description.en or "" if question.description else "",
            description_de=question.description.de or "" if question.description else "",
            required=question.required,
        )
        if isinstance(question, FreeTextQuestion):
            form.multiline = question.multiline
            form.max_length = "" if question.max_length is None else str(question.max_length)
            return form
        form.allow_not_applicable = question.allow_not_applicable
        form.allow_comment = question.allow_comment
        if isinstance(question, RatingScaleQuestion):
            form.is_overall_satisfaction = question.is_overall_satisfaction
        if isinstance(question, (RatingScaleQuestion, RatingMatrixQuestion)):
            form._fill_scale(question.scale)
        if isinstance(question, RatingMatrixQuestion):
            form.items = [Row(item.id, item.label.en or "", item.label.de or "") for item in question.items]
        if isinstance(question, (BipolarScaleQuestion, SingleChoiceQuestion, MultipleChoiceQuestion)):
            form.options = [Row(option.id, option.label.en or "", option.label.de or "") for option in question.options]
        return form

    def _fill_scale(self, scale: Scale) -> None:
        self.scale_min = str(scale.min)
        self.scale_max = str(scale.max)
        self.min_label_en = scale.min_label.en or "" if scale.min_label else ""
        self.min_label_de = scale.min_label.de or "" if scale.min_label else ""
        self.max_label_en = scale.max_label.en or "" if scale.max_label else ""
        self.max_label_de = scale.max_label.de or "" if scale.max_label else ""
        self.scale_labels = [Row(str(item.value), item.label.en or "", item.label.de or "") for item in scale.labels]

    @classmethod
    def from_form(cls, question_type: QuestionType, data: FormData, prefix: str = "") -> "QuestionForm":
        """Read the fields of a submitted form. Nothing is validated yet."""

        def text(name: str, default: str = "") -> str:
            value: Final[object] = data.get(prefix + name)
            return value if isinstance(value, str) else default

        def flag(name: str) -> bool:
            return (prefix + name) in data

        def rows(name: str, key_name: str) -> list[Row]:
            def values(suffix: str) -> list[str]:
                return [value for value in data.getlist(f"{prefix}{name}_{suffix}") if isinstance(value, str)]

            result: Final = [
                Row(key.strip(), en, de)
                for key, en, de in zip_longest(values(key_name), values("en"), values("de"), fillvalue="")
            ]
            return [row for row in result if not row.is_blank]

        return cls(
            type=question_type,
            text_en=text("text_en"),
            text_de=text("text_de"),
            description_en=text("description_en"),
            description_de=text("description_de"),
            required=flag("required"),
            allow_not_applicable=flag("allow_not_applicable"),
            allow_comment=flag("allow_comment"),
            is_overall_satisfaction=flag("is_overall_satisfaction"),
            multiline=flag("multiline"),
            max_length=text("max_length"),
            scale_min=text("scale_min"),
            scale_max=text("scale_max"),
            min_label_en=text("scale_min_label_en"),
            min_label_de=text("scale_min_label_de"),
            max_label_en=text("scale_max_label_en"),
            max_label_de=text("scale_max_label_de"),
            scale_labels=rows("scale_label", "value"),
            options=rows("option", "id"),
            items=rows("item", "id"),
        )

    def validate(self) -> Optional[Question]:
        """Validate with the schema. On problems, fill `errors`, `general_errors`, and the rows' errors."""
        self.errors.clear()
        self.general_errors.clear()
        config: Final = self._config()
        if config is None:
            return None
        result: Final = validate_question_config(self.type, config)
        if isinstance(result, list):
            self._assign_issues(result)
            return None
        return result

    def _number(self, name: str, value: str) -> Optional[int]:
        try:
            return int(value.strip())
        except ValueError:
            self.errors[name] = _("Enter a whole number.")
            return None

    def _optional_label(self, en: str, de: str) -> Optional[dict[str, str]]:
        return _localized(en, de) if en.strip() or de.strip() else None

    def _config(self) -> Optional[dict[str, object]]:  # noqa: C901
        """Build the question configuration; `None` when a number is not a number."""
        config: Final[dict[str, object]] = {
            "text": _localized(self.text_en, self.text_de),
            "required": self.required,
        }
        if self.description_en.strip() or self.description_de.strip():
            config["description"] = _localized(self.description_en, self.description_de)
        if self.type == QuestionType.FREE_TEXT:
            config["multiline"] = self.multiline
            if self.max_length.strip():
                length: Final = self._number("max_length", self.max_length)
                if length is not None:
                    config["max_length"] = length
            return None if self.errors else config
        config["allow_not_applicable"] = self.allow_not_applicable
        config["allow_comment"] = self.allow_comment
        if self.type == QuestionType.RATING_SCALE:
            config["is_overall_satisfaction"] = self.is_overall_satisfaction
        if self.has_scale:
            scale: Final[dict[str, object]] = {}
            low: Final = self._number("scale.min", self.scale_min)
            high: Final = self._number("scale.max", self.scale_max)
            labels: Final[list[dict[str, object]]] = []
            for row in self.scale_labels:
                try:
                    value = int(row.key)
                except ValueError:
                    row.error = _("Enter a whole number.")
                    self.errors["scale.labels"] = row.error
                    continue
                labels.append({"value": value, "label": _localized(row.en, row.de)})
            if low is not None:
                scale["min"] = low
            if high is not None:
                scale["max"] = high
            for name, en, de in (
                ("min_label", self.min_label_en, self.min_label_de),
                ("max_label", self.max_label_en, self.max_label_de),
            ):
                label = self._optional_label(en, de)
                if label is not None:
                    scale[name] = label
            scale["labels"] = labels
            config["scale"] = scale
        if self.has_options:
            config["options"] = assign_ids(self._row_data(self.options))
        if self.has_items:
            config["items"] = assign_ids(self._row_data(self.items))
        return None if self.errors else config

    @staticmethod
    def _row_data(rows: Iterable[Row]) -> list[dict[str, object]]:
        result: Final[list[dict[str, object]]] = []
        for row in rows:
            entry: dict[str, object] = {"label": _localized(row.en, row.de)}
            if row.key:
                entry["id"] = row.key
            result.append(entry)
        return result

    def _assign_issues(self, issues: Iterable[QuestionnaireIssue]) -> None:
        row_groups: Final = {"options": self.options, "items": self.items, "scale.labels": self.scale_labels}
        for issue in issues:
            parts = [str(part) for part in issue.location]
            if parts and parts[-1] in {"en", "de"}:
                _ = parts.pop()
            key = ".".join(parts)
            message = issue.message
            for group, rows in row_groups.items():
                match = re.fullmatch(rf"{re.escape(group)}\.(\d+)(?:\..*)?", key)
                if match is not None and int(match.group(1)) < len(rows):
                    row = rows[int(match.group(1))]
                    row.error = row.error or message
                    break
            else:
                if key in _FIELD_KEYS:
                    _ = self.errors.setdefault(key, message)
                else:
                    self.general_errors.append(message)


_FIELD_KEYS: Final = frozenset({
    "text",
    "description",
    "required",
    "max_length",
    "multiline",
    "scale",
    "scale.min",
    "scale.max",
    "scale.min_label",
    "scale.max_label",
    "scale.labels",
    "options",
    "items",
})


def question_type_from(value: object) -> Optional[QuestionType]:
    """Return the question type named by a form or query value, or `None`."""
    if not isinstance(value, str):
        return None
    try:
        return QuestionType(value)
    except ValueError:
        return None
