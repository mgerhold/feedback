"""The answers of a feedback submission, as stored in `FeedbackSubmission.answers`.

The JSON object maps element ids of the published questionnaire snapshot to
one answer object each. Which field an answer uses depends on the question
type in the snapshot:

    {
      "q1": {"value": 4, "comment": "Good pace"},            rating scale
      "q2": {"option": "agree"},                             bipolar scale, single choice
      "q3": {"options": ["rust", "c"]},                      multiple choice
      "q4": {"text": "More exercises, please."},             free text
      "q5": {"items": {"i1": {"value": 5},                   rating matrix (per item)
                       "i2": {"not_applicable": true}}},
      "q6": {"not_applicable": true},                        “Not applicable” for the whole question
      "q7": {"comment": "Only a comment"}                    no answer, but a comment
    }

A question the participant skipped has no entry at all (missing), which
analytics can tell apart from an explicit `not_applicable`. The same holds
for the items of a matrix. Fields without a value are left out, never `null`.
"""

from collections.abc import Mapping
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
from pydantic import model_validator
from pydantic_core import PydanticCustomError

from app.models import JsonObject
from app.schemas.questionnaire import MAX_FREE_TEXT_LENGTH
from app.schemas.questionnaire import MAX_MATRIX_ITEMS
from app.schemas.questionnaire import MAX_OPTIONS

# The longest additional comment of a question. The comment field of
# `components/questionnaire.html` has the same `maxlength`.
MAX_COMMENT_LENGTH = 2000

type _ElementId = Annotated[str, StringConstraints(min_length=1, max_length=32)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


@final
class ItemAnswer(_Model):
    """The answer to one item of a rating matrix: a scale value or “Not applicable”."""

    value: Optional[int] = None
    not_applicable: Optional[Literal[True]] = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.value is None) == (self.not_applicable is None):
            raise PydanticCustomError("item_answer_shape", "An item has either a value or not_applicable.")
        return self


@final
class Answer(_Model):
    """The answer to one question. At most one of the answer fields is set; `comment` may come with any."""

    value: Optional[int] = None
    option: Optional[_ElementId] = None
    options: Optional[Annotated[list[_ElementId], Field(min_length=1, max_length=MAX_OPTIONS)]] = None
    text: Optional[Annotated[str, StringConstraints(min_length=1, max_length=MAX_FREE_TEXT_LENGTH)]] = None
    items: Optional[Annotated[dict[_ElementId, ItemAnswer], Field(min_length=1, max_length=MAX_MATRIX_ITEMS)]] = None
    not_applicable: Optional[Literal[True]] = None
    comment: Optional[Annotated[str, StringConstraints(min_length=1, max_length=MAX_COMMENT_LENGTH)]] = None

    @model_validator(mode="after")
    def _one_answer(self) -> Self:
        given: Final = [
            field
            for field in (self.value, self.option, self.options, self.text, self.items, self.not_applicable)
            if field is not None
        ]
        if len(given) > 1:
            raise PydanticCustomError("answer_shape", "An answer has at most one answer field.")
        if not given and self.comment is None:
            raise PydanticCustomError("answer_empty", "An empty answer is stored as a missing entry.")
        return self

    @property
    def answered(self) -> bool:
        """Whether the question has an answer (possibly “Not applicable”), not only a comment."""
        return any(
            field is not None
            for field in (self.value, self.option, self.options, self.text, self.items, self.not_applicable)
        )


type Answers = Mapping[str, Answer]

_ANSWERS_ADAPTER: TypeAdapter[dict[_ElementId, Answer]] = TypeAdapter(dict[_ElementId, Answer])


def answers_to_json(answers: Answers) -> JsonObject:
    """Return the JSON object stored for the answers of a submission."""
    return cast(
        JsonObject,
        {element_id: answer.model_dump(mode="json", exclude_none=True) for element_id, answer in answers.items()},
    )


def load_answers(data: object) -> dict[str, Answer]:
    """Parse the stored answers of a submission (for example for analytics). Raises `ValidationError`."""
    return _ANSWERS_ADAPTER.validate_python(data)
