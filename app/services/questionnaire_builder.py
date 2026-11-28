"""Changes to the ordered element list of a questionnaire, independent of where the list is stored.

Every operation takes the current elements and returns a new list; it never
changes its argument. `update_elements()` runs an operation on a stored list
inside a write transaction and validates the result with the questionnaire
schema before anything is saved. Where the list lives (a questionnaire
template, the draft of an event) is up to an `ElementContainer`.
"""

from collections.abc import Callable
from collections.abc import Sequence
from datetime import datetime
from typing import Final
from typing import Literal
from typing import Optional
from typing import Protocol
from typing import final

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clock import Clock
from app.database import write_transaction
from app.errors import ElementNotFound
from app.errors import InvalidReorder
from app.errors import QuestionnaireBuilderError
from app.models import JsonObject
from app.models import JsonValue
from app.models import QuestionTemplate
from app.models import QuestionType
from app.schemas.questionnaire import Element
from app.schemas.questionnaire import InformationBlock
from app.schemas.questionnaire import InvalidStoredQuestionnaire
from app.schemas.questionnaire import Question
from app.schemas.questionnaire import QuestionnaireIssue
from app.schemas.questionnaire import Section
from app.schemas.questionnaire import elements_to_json
from app.schemas.questionnaire import question_config_to_json
from app.schemas.questionnaire import question_from_template
from app.schemas.questionnaire import validate_elements
from app.schemas.questionnaire import validate_question_config
from app.services.localization import gettext as _
from app.services.question_library import question_type_label

type Direction = Literal["up", "down"]
type ElementOperation = Callable[[list[Element]], list[Element]]


@final
class InvalidElements(QuestionnaireBuilderError):
    """The changed element list does not match the questionnaire schema."""

    def __init__(self, issues: Sequence[QuestionnaireIssue]) -> None:
        super().__init__("the questionnaire is not valid")
        self.issues: Final = list(issues)

    @property
    def messages(self) -> list[str]:
        """The problems as sentences in the current language, without duplicates."""
        result: Final[list[str]] = []
        for issue in self.issues:
            if issue.message not in result:
                result.append(issue.message)
        return result


class ElementContainer(Protocol):
    """A stored list of questionnaire elements, for example a questionnaire template or an event draft.

    Both methods run inside the write transaction of `update_elements()`.
    `write_elements()` must assign a new value instead of changing the JSON
    list in place.
    """

    def read_elements(self, session: Session) -> list[JsonValue]:
        """Return the stored element list, freshly read from the database."""
        ...

    def write_elements(self, session: Session, elements: list[JsonValue], now: datetime) -> None:
        """Store the element list and mark the container as changed at `now`."""
        ...


def _validated(data: object) -> tuple[list[Element], list[QuestionnaireIssue]]:
    result: Final = validate_elements(data)
    elements: Final[list[Element]] = []
    issues: Final[list[QuestionnaireIssue]] = []
    for item in result:
        if isinstance(item, QuestionnaireIssue):
            issues.append(item)
        else:
            elements.append(item)
    return elements, issues


def parse_elements(raw: Sequence[JsonValue]) -> list[Element]:
    """Parse an element list that the application stored itself. Raises `InvalidStoredQuestionnaire`."""
    elements, issues = _validated(list(raw))
    if issues:
        details: Final = "; ".join(f"{'.'.join(map(str, issue.location))}: {issue.code}" for issue in issues)
        message: Final = f"Stored elements are invalid: {details}"
        raise InvalidStoredQuestionnaire(message)
    return elements


def check_elements(elements: Sequence[Element]) -> list[Element]:
    """Validate a whole element list (limits, unique ids, one overall satisfaction). Raises `InvalidElements`."""
    checked, issues = _validated(elements_to_json(elements))
    if issues:
        raise InvalidElements(issues)
    return checked


def _index_of(elements: Sequence[Element], element_id: str) -> int:
    for index, element in enumerate(elements):
        if element.id == element_id:
            return index
    raise ElementNotFound(element_id)


def find_element(elements: Sequence[Element], element_id: str) -> Element:
    """Return the element with the id. Raises `ElementNotFound`."""
    return elements[_index_of(elements, element_id)]


def add_element(elements: Sequence[Element], element: Element) -> list[Element]:
    """Return the elements with the new element at the end."""
    return [*elements, element]


def add_question_from_template(elements: Sequence[Element], template: QuestionTemplate) -> list[Element]:
    """Return the elements with a copy of the question template at the end.

    The copy has a new id and a reference to the template's key and version.
    """
    return add_element(elements, question_from_template(template))


def add_questions_from_templates(elements: Sequence[Element], templates: Sequence[QuestionTemplate]) -> list[Element]:
    """Return the elements with a copy of each question template at the end, in the order of `templates`."""
    return [*elements, *(question_from_template(template) for template in templates)]


def referenced_config(session: Session, element: Element) -> Optional[JsonObject]:
    """Return the normalized configuration of the question template version a question refers to.

    `None` for other elements, questions without a reference, and references to a version that does not exist.
    """
    if not isinstance(element, Question) or element.template is None:
        return None
    template: Final = session.scalars(
        select(QuestionTemplate).where(
            QuestionTemplate.key == element.template.key,
            QuestionTemplate.version == element.template.version,
        ),
    ).first()
    if template is None:
        return None
    question: Final = validate_question_config(template.type, template.config)
    return None if isinstance(question, list) else question_config_to_json(question)


def replace_element(
    elements: Sequence[Element],
    element_id: str,
    element: Element,
    library_config: Optional[JsonObject] = None,
) -> list[Element]:
    """Return the elements with the element replaced at the same position.

    The replacement keeps the id of the old element. A question keeps its
    template reference only when its configuration equals `library_config`
    (from `referenced_config()`); a changed question may mean something else,
    so analytics must not treat it as the library question.
    """
    index: Final = _index_of(elements, element_id)
    old: Final = elements[index]
    update: Final[dict[str, object]] = {"id": element_id}
    if isinstance(old, Question) and isinstance(element, Question):
        unchanged: Final = library_config is not None and question_config_to_json(element) == library_config
        update["template"] = old.template if unchanged else None
    result: Final = list(elements)
    result[index] = element.model_copy(update=update)
    return result


def remove_element(elements: Sequence[Element], element_id: str) -> list[Element]:
    """Return the elements without the element."""
    index: Final = _index_of(elements, element_id)
    return [*elements[:index], *elements[index + 1 :]]


def move_element(elements: Sequence[Element], element_id: str, direction: Direction) -> list[Element]:
    """Return the elements with the element one position earlier or later; at the end of the list nothing changes."""
    index: Final = _index_of(elements, element_id)
    target: Final = index - 1 if direction == "up" else index + 1
    result: Final = list(elements)
    if 0 <= target < len(result):
        result[index], result[target] = result[target], result[index]
    return result


def reorder_elements(elements: Sequence[Element], ordered_ids: Sequence[str]) -> list[Element]:
    """Return the elements in the given order. `ordered_ids` must name every element exactly once."""
    by_id: Final = {element.id: element for element in elements}
    if len(ordered_ids) != len(by_id) or set(ordered_ids) != set(by_id):
        raise InvalidReorder("the order must list every element exactly once")
    return [by_id[element_id] for element_id in ordered_ids]


def update_elements(
    session: Session,
    clock: Clock,
    container: ElementContainer,
    operation: ElementOperation,
) -> list[Element]:
    """Apply an operation to the stored elements, validate the result, and store it.

    Everything happens in one write transaction, so concurrent changes are
    applied one after the other. Raises `InvalidElements` (nothing is stored)
    and whatever the operation raises, for example `ElementNotFound`.
    """
    now: Final = clock.now()
    with write_transaction(session):
        current: Final = parse_elements(container.read_elements(session))
        result: Final = check_elements(operation(current))
        container.write_elements(session, elements_to_json(result), now)
    return result


def element_type_label(element: Element) -> str:
    """The name of the kind of an element in the current language."""
    if isinstance(element, Section):
        return _("Section")
    if isinstance(element, InformationBlock):
        return _("Information block")
    return question_type_label(QuestionType(element.type))


def element_summary(element: Element) -> str:
    """The main text of an element in the current language, for lists."""
    if isinstance(element, Section):
        if element.heading is not None:
            return element.heading.text()
        return element.description.text() if element.description is not None else ""
    return element.text.text()
