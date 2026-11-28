"""Analytics of one event: general statistics and one result per question of the published snapshot.

All calculations use the snapshot's element, option, and item ids, never
displayed texts, so they do not depend on the interface language.

Conventions for every result:

- “Missing” means the submission has no answer for the question (no entry,
  or only an additional comment); “not applicable” is an explicit answer.
  Neither counts towards means, medians, or percentages; each question has
  its own `answered` count, which is the denominator of its percentages.
- Numbers are unrounded `float`s; percentages are on a scale of 0 to 100.
  Rounding and formatting are left to the view. A statistic that is not
  defined (no answers, no expected participants) is `None`, never zero.
- An answer that does not fit the snapshot (wrong field, unknown option,
  value outside the scale) should never be stored. If one is found anyway,
  it is left out of that question and counted in `ignored`; a submission
  whose answers cannot be read at all counts in `unreadable_submissions`.
"""

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from typing import Optional
from typing import final

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import FeedbackSubmission
from app.models import TrainingEvent
from app.schemas.answers import Answer
from app.schemas.answers import ItemAnswer
from app.schemas.answers import load_answers
from app.schemas.questionnaire import BipolarScaleQuestion
from app.schemas.questionnaire import FreeTextQuestion
from app.schemas.questionnaire import InformationBlock
from app.schemas.questionnaire import MultipleChoiceQuestion
from app.schemas.questionnaire import Question
from app.schemas.questionnaire import Questionnaire
from app.schemas.questionnaire import RatingMatrixQuestion
from app.schemas.questionnaire import RatingScaleQuestion
from app.schemas.questionnaire import Scale
from app.schemas.questionnaire import Section
from app.schemas.questionnaire import SingleChoiceQuestion
from app.services.events import published_snapshot


@final
@dataclass(frozen=True)
class GeneralStats:
    responses: int
    expected_participants: Optional[int]
    # Responses as a percentage of the expected participants; may exceed 100.
    response_rate: Optional[float]
    first_submission_at: Optional[datetime]
    last_submission_at: Optional[datetime]


@final
@dataclass(frozen=True)
class TextEntry:
    """A free-text answer or an additional comment, with the time of its submission."""

    text: str
    submitted_at: datetime


@final
@dataclass(frozen=True)
class ValueCount:
    """How often a scale value was chosen; `percentage` of the answered count, `None` without answers."""

    value: int
    count: int
    percentage: Optional[float]


@final
@dataclass(frozen=True)
class OptionCount:
    """How often an option was chosen; `percentage` of the answered count, `None` without answers."""

    option_id: str
    count: int
    percentage: Optional[float]


@final
@dataclass(frozen=True)
class ScaleStats:
    """Statistics of one rating scale (a question or one matrix item)."""

    answered: int
    not_applicable: int
    missing: int
    mean: Optional[float]
    median: Optional[float]
    distribution: tuple[ValueCount, ...]  # every scale value in ascending order


@final
@dataclass(frozen=True)
class RatingScaleResult:
    question: RatingScaleQuestion
    section: Optional[Section]
    stats: ScaleStats
    comments: tuple[TextEntry, ...]
    ignored: int


@final
@dataclass(frozen=True)
class BipolarScaleResult:
    """Distribution over the options in order; deliberately without a mean."""

    question: BipolarScaleQuestion
    section: Optional[Section]
    answered: int
    not_applicable: int
    missing: int
    distribution: tuple[OptionCount, ...]
    desired_option_id: str
    desired_percentage: Optional[float]
    comments: tuple[TextEntry, ...]
    ignored: int


@final
@dataclass(frozen=True)
class SingleChoiceResult:
    question: SingleChoiceQuestion
    section: Optional[Section]
    answered: int
    not_applicable: int
    missing: int
    distribution: tuple[OptionCount, ...]
    comments: tuple[TextEntry, ...]
    ignored: int


@final
@dataclass(frozen=True)
class MultipleChoiceResult:
    """Per option the respondents who chose it, as a percentage of those who answered the question."""

    question: MultipleChoiceQuestion
    section: Optional[Section]
    answered: int
    not_applicable: int
    missing: int
    distribution: tuple[OptionCount, ...]
    comments: tuple[TextEntry, ...]
    ignored: int
    # The percentages may add up to more than 100, since respondents can choose several options.
    percentages_may_exceed_100: bool = True


@final
@dataclass(frozen=True)
class MatrixItemResult:
    item_id: str
    stats: ScaleStats


@final
@dataclass(frozen=True)
class MatrixItemMean:
    """One row of the compact comparison between items."""

    item_id: str
    answered: int
    mean: Optional[float]


@final
@dataclass(frozen=True)
class RatingMatrixResult:
    """Statistics per item. `answered` counts submissions that rated at least one item.

    `not_applicable` and `missing` refer to the whole question; an item counts
    a whole-question “not applicable” as not applicable for itself.
    """

    question: RatingMatrixQuestion
    section: Optional[Section]
    answered: int
    not_applicable: int
    missing: int
    items: tuple[MatrixItemResult, ...]
    comparison: tuple[MatrixItemMean, ...]
    comments: tuple[TextEntry, ...]
    ignored: int


@final
@dataclass(frozen=True)
class FreeTextResult:
    question: FreeTextQuestion
    section: Optional[Section]
    responses: tuple[TextEntry, ...]  # non-empty answers in submission order
    missing: int
    ignored: int

    @property
    def count(self) -> int:
        return len(self.responses)


type QuestionResult = (
    RatingScaleResult
    | BipolarScaleResult
    | SingleChoiceResult
    | MultipleChoiceResult
    | RatingMatrixResult
    | FreeTextResult
)


@final
@dataclass(frozen=True)
class EventAnalytics:
    general: GeneralStats
    # Only when the snapshot explicitly designates an overall satisfaction question; never an average of others.
    overall_satisfaction: Optional[RatingScaleResult]
    questions: tuple[QuestionResult, ...]  # in snapshot order; group them by `section`
    unreadable_submissions: int


@final
@dataclass(frozen=True)
class _Submission:
    submitted_at: datetime
    answers: dict[str, Answer]


def _percentage(count: int, total: int) -> Optional[float]:
    return count * 100 / total if total else None


def _has_text(value: Optional[str]) -> bool:
    return value is not None and any(char.isprintable() and not char.isspace() for char in value)


def _comments(question: Question, submissions: Sequence[_Submission]) -> tuple[TextEntry, ...]:
    entries: Final[list[TextEntry]] = []
    for submission in submissions:
        answer = submission.answers.get(question.id)
        if answer is not None and answer.comment is not None and _has_text(answer.comment):
            entries.append(TextEntry(answer.comment, submission.submitted_at))
    return tuple(entries)


def _scale_stats(scale: Scale, values: Sequence[int], not_applicable: int, missing: int) -> ScaleStats:
    answered: Final = len(values)
    return ScaleStats(
        answered=answered,
        not_applicable=not_applicable,
        missing=missing,
        mean=statistics.fmean(values) if values else None,
        median=float(statistics.median(values)) if values else None,
        distribution=tuple(
            ValueCount(value, values.count(value), _percentage(values.count(value), answered)) for value in scale.values
        ),
    )


def _option_counts(option_ids: Sequence[str], chosen: Sequence[str], answered: int) -> tuple[OptionCount, ...]:
    return tuple(
        OptionCount(option_id, chosen.count(option_id), _percentage(chosen.count(option_id), answered))
        for option_id in option_ids
    )


def _rating_scale(
    question: RatingScaleQuestion, section: Optional[Section], submissions: Sequence[_Submission]
) -> RatingScaleResult:
    values: Final[list[int]] = []
    not_applicable = missing = ignored = 0
    for submission in submissions:
        answer = submission.answers.get(question.id)
        if answer is None or not answer.answered:
            missing += 1
        elif answer.not_applicable:
            not_applicable += 1
        elif answer.value is not None and question.scale.min <= answer.value <= question.scale.max:
            values.append(answer.value)
        else:
            ignored += 1
    return RatingScaleResult(
        question=question,
        section=section,
        stats=_scale_stats(question.scale, values, not_applicable, missing),
        comments=_comments(question, submissions),
        ignored=ignored,
    )


@final
@dataclass(frozen=True)
class _Choices:
    chosen: list[str]
    answered: int
    not_applicable: int
    missing: int
    ignored: int


def _single_choices(
    question: BipolarScaleQuestion | SingleChoiceQuestion, submissions: Sequence[_Submission]
) -> _Choices:
    known: Final = {option.id for option in question.options}
    chosen: Final[list[str]] = []
    not_applicable = missing = ignored = 0
    for submission in submissions:
        answer = submission.answers.get(question.id)
        if answer is None or not answer.answered:
            missing += 1
        elif answer.not_applicable:
            not_applicable += 1
        elif answer.option is not None and answer.option in known:
            chosen.append(answer.option)
        else:
            ignored += 1
    return _Choices(chosen, len(chosen), not_applicable, missing, ignored)


def _bipolar(
    question: BipolarScaleQuestion, section: Optional[Section], submissions: Sequence[_Submission]
) -> BipolarScaleResult:
    choices: Final = _single_choices(question, submissions)
    desired: Final = question.desired_option.id
    return BipolarScaleResult(
        question=question,
        section=section,
        answered=choices.answered,
        not_applicable=choices.not_applicable,
        missing=choices.missing,
        distribution=_option_counts([o.id for o in question.options], choices.chosen, choices.answered),
        desired_option_id=desired,
        desired_percentage=_percentage(choices.chosen.count(desired), choices.answered),
        comments=_comments(question, submissions),
        ignored=choices.ignored,
    )


def _single_choice(
    question: SingleChoiceQuestion, section: Optional[Section], submissions: Sequence[_Submission]
) -> SingleChoiceResult:
    choices: Final = _single_choices(question, submissions)
    return SingleChoiceResult(
        question=question,
        section=section,
        answered=choices.answered,
        not_applicable=choices.not_applicable,
        missing=choices.missing,
        distribution=_option_counts([o.id for o in question.options], choices.chosen, choices.answered),
        comments=_comments(question, submissions),
        ignored=choices.ignored,
    )


def _multiple_choice(
    question: MultipleChoiceQuestion, section: Optional[Section], submissions: Sequence[_Submission]
) -> MultipleChoiceResult:
    known: Final = {option.id for option in question.options}
    chosen: Final[list[str]] = []
    answered = not_applicable = missing = ignored = 0
    for submission in submissions:
        answer = submission.answers.get(question.id)
        if answer is None or not answer.answered:
            missing += 1
        elif answer.not_applicable:
            not_applicable += 1
        elif answer.options is not None and set(answer.options) <= known:
            answered += 1
            chosen.extend(set(answer.options))
        else:
            ignored += 1
    return MultipleChoiceResult(
        question=question,
        section=section,
        answered=answered,
        not_applicable=not_applicable,
        missing=missing,
        distribution=_option_counts([o.id for o in question.options], chosen, answered),
        comments=_comments(question, submissions),
        ignored=ignored,
    )


def _valid_items(question: RatingMatrixQuestion, items: dict[str, ItemAnswer]) -> Optional[dict[str, ItemAnswer]]:
    known: Final = {item.id for item in question.items}
    scale: Final = question.scale
    for item_id, item in items.items():
        if item_id not in known or (item.value is not None and not scale.min <= item.value <= scale.max):
            return None
    return items


def _rating_matrix(
    question: RatingMatrixQuestion, section: Optional[Section], submissions: Sequence[_Submission]
) -> RatingMatrixResult:
    values: Final[dict[str, list[int]]] = {item.id: [] for item in question.items}
    item_na: Final[dict[str, int]] = dict.fromkeys(values, 0)
    answered = not_applicable = missing = ignored = 0
    for submission in submissions:
        answer = submission.answers.get(question.id)
        if answer is None or not answer.answered:
            missing += 1
            continue
        if answer.not_applicable:
            not_applicable += 1
            for item_id in item_na:
                item_na[item_id] += 1
            continue
        items = _valid_items(question, answer.items) if answer.items is not None else None
        if items is None:
            ignored += 1
            continue
        if any(item.value is not None for item in items.values()):
            answered += 1
        elif items:
            not_applicable += 1  # every answered item is “Not applicable”
        else:
            missing += 1
        for item_id, item in items.items():
            if item.value is not None:
                values[item_id].append(item.value)
            else:
                item_na[item_id] += 1
    considered: Final = len(submissions) - ignored
    item_results: Final = tuple(
        MatrixItemResult(
            item_id,
            _scale_stats(
                question.scale, values[item_id], item_na[item_id], considered - len(values[item_id]) - item_na[item_id]
            ),
        )
        for item_id in values
    )
    return RatingMatrixResult(
        question=question,
        section=section,
        answered=answered,
        not_applicable=not_applicable,
        missing=missing,
        items=item_results,
        comparison=tuple(MatrixItemMean(r.item_id, r.stats.answered, r.stats.mean) for r in item_results),
        comments=_comments(question, submissions),
        ignored=ignored,
    )


def _free_text(
    question: FreeTextQuestion, section: Optional[Section], submissions: Sequence[_Submission]
) -> FreeTextResult:
    responses: Final[list[TextEntry]] = []
    missing = ignored = 0
    for submission in submissions:
        answer = submission.answers.get(question.id)
        if answer is None or not answer.answered:
            missing += 1
        elif answer.text is not None:
            if _has_text(answer.text):
                responses.append(TextEntry(answer.text, submission.submitted_at))
            else:
                missing += 1
        else:
            ignored += 1
    return FreeTextResult(
        question=question, section=section, responses=tuple(responses), missing=missing, ignored=ignored
    )


def _question_result(
    question: Question, section: Optional[Section], submissions: Sequence[_Submission]
) -> QuestionResult:
    match question:
        case RatingScaleQuestion():
            return _rating_scale(question, section, submissions)
        case BipolarScaleQuestion():
            return _bipolar(question, section, submissions)
        case SingleChoiceQuestion():
            return _single_choice(question, section, submissions)
        case MultipleChoiceQuestion():
            return _multiple_choice(question, section, submissions)
        case RatingMatrixQuestion():
            return _rating_matrix(question, section, submissions)
        case FreeTextQuestion():
            return _free_text(question, section, submissions)


def _question_results(snapshot: Questionnaire, submissions: Sequence[_Submission]) -> tuple[QuestionResult, ...]:
    results: Final[list[QuestionResult]] = []
    section: Optional[Section] = None
    for element in snapshot.elements:
        if isinstance(element, Section):
            section = element
        elif not isinstance(element, InformationBlock):
            results.append(_question_result(element, section, submissions))
    return tuple(results)


def _load_submissions(session: Session, event: TrainingEvent) -> tuple[list[_Submission], int]:
    rows: Final = session.execute(
        select(FeedbackSubmission.submitted_at, FeedbackSubmission.answers)
        .where(FeedbackSubmission.event_id == event.id)
        .order_by(FeedbackSubmission.submitted_at, FeedbackSubmission.id),
    ).all()
    submissions: Final[list[_Submission]] = []
    unreadable = 0
    for submitted_at, data in rows:
        try:
            answers = load_answers(data)
        except ValidationError:
            unreadable += 1
            answers = {}
        submissions.append(_Submission(submitted_at, answers))
    return submissions, unreadable


def event_analytics(session: Session, event: TrainingEvent) -> EventAnalytics:
    """Calculate the analytics of an event from one query of its submissions. A draft has no question results."""
    submissions, unreadable = _load_submissions(session, event)
    snapshot: Final = published_snapshot(event)
    expected: Final = event.expected_participants
    general: Final = GeneralStats(
        responses=len(submissions),
        expected_participants=expected,
        response_rate=_percentage(len(submissions), expected) if expected else None,
        first_submission_at=submissions[0].submitted_at if submissions else None,
        last_submission_at=submissions[-1].submitted_at if submissions else None,
    )
    questions: Final = _question_results(snapshot, submissions) if snapshot is not None else ()
    overall_id: Final = (
        snapshot.overall_satisfaction.id if snapshot is not None and snapshot.overall_satisfaction else None
    )
    overall: Final = next(
        (r for r in questions if isinstance(r, RatingScaleResult) and r.question.id == overall_id),
        None,
    )
    return EventAnalytics(general, overall, questions, unreadable)
