"""Event analytics: statistics per question type, NA versus missing, zero responses, and robustness."""

from datetime import timedelta
from typing import Final

import pytest
from sqlalchemy.orm import Session

from app.database import write_transaction
from app.models import FeedbackSubmission
from app.models import JsonObject
from app.models import TrainingEvent
from app.schemas.questionnaire import Questionnaire
from app.schemas.questionnaire import RatingScaleQuestion
from app.schemas.questionnaire import Scale
from app.schemas.questionnaire import Text
from app.schemas.questionnaire import questionnaire_to_json
from app.services.analytics import BipolarScaleResult
from app.services.analytics import EventAnalytics
from app.services.analytics import FreeTextResult
from app.services.analytics import MultipleChoiceResult
from app.services.analytics import RatingMatrixResult
from app.services.analytics import RatingScaleResult
from app.services.analytics import SingleChoiceResult
from app.services.analytics import event_analytics
from app.services.events import EventDetails
from app.services.events import create_event
from app.services.events import publish_event
from tests.helpers import ManualClock
from tests.submission_helpers import published_event


def _submit(session: Session, clock: ManualClock, event: TrainingEvent, *answer_sets: JsonObject) -> None:
    with write_transaction(session):
        for index, answers in enumerate(answer_sets):
            session.add(
                FeedbackSubmission(
                    event_id=event.id,
                    client_submission_id=f"client-submission-{index:04d}",
                    submitted_at=clock.now() + timedelta(minutes=index),
                    answers=answers,
                ),
            )


def _analytics(session: Session, clock: ManualClock, *answer_sets: JsonObject) -> EventAnalytics:
    event: Final = published_event(session, clock)
    _submit(session, clock, event, *answer_sets)
    return event_analytics(session, event)


def _rating(value: int) -> JsonObject:
    return {"rating": {"value": value}}


def _result[T](analytics: EventAnalytics, question_id: str, kind: type[T]) -> T:
    for result in analytics.questions:
        if result.question.id == question_id:
            assert isinstance(result, kind)
            return result
    raise AssertionError(question_id)


def test_questions_in_snapshot_order_with_sections(session: Session, clock: ManualClock) -> None:
    analytics: Final = _analytics(session, clock)
    assert [r.question.id for r in analytics.questions] == [
        "rating", "pace", "single", "multi", "short", "long", "matrix", "optmatrix",
    ]  # fmt: skip
    assert all(r.section is not None and r.section.id == "s1" for r in analytics.questions)


def test_zero_responses(session: Session, clock: ManualClock) -> None:
    analytics: Final = _analytics(session, clock)
    general: Final = analytics.general
    assert (general.responses, general.response_rate) == (0, None)
    assert general.first_submission_at is None
    assert general.last_submission_at is None
    rating: Final = _result(analytics, "rating", RatingScaleResult).stats
    assert (rating.answered, rating.mean, rating.median) == (0, None, None)
    assert [(v.value, v.count, v.percentage) for v in rating.distribution] == [(i, 0, None) for i in range(1, 6)]
    pace: Final = _result(analytics, "pace", BipolarScaleResult)
    assert pace.desired_percentage is None
    assert all(o.percentage is None for o in _result(analytics, "multi", MultipleChoiceResult).distribution)
    matrix: Final = _result(analytics, "matrix", RatingMatrixResult)
    assert [(c.item_id, c.mean) for c in matrix.comparison] == [("i1", None), ("i2", None)]
    assert _result(analytics, "long", FreeTextResult).count == 0
    assert analytics.overall_satisfaction is None


@pytest.mark.parametrize(
    ("values", "mean", "median"),
    [([1, 2, 5], 8 / 3, 2.0), ([1, 2, 4, 5], 3.0, 3.0), ([2, 3], 2.5, 2.5)],
)
def test_rating_scale_mean_and_median(
    session: Session, clock: ManualClock, values: list[int], mean: float, median: float
) -> None:
    stats: Final = _result(_analytics(session, clock, *(_rating(v) for v in values)), "rating", RatingScaleResult).stats
    assert stats.mean == pytest.approx(mean)
    assert stats.median == median


def test_rating_scale_distribution_na_missing_and_comments(session: Session, clock: ManualClock) -> None:
    result: Final = _result(
        _analytics(
            session,
            clock,
            {"rating": {"value": 4, "comment": "Good"}},
            {"rating": {"value": 4}},
            {"rating": {"value": 5}},
            {"rating": {"not_applicable": True}},
            {"rating": {"comment": "Only a comment"}},
            {},
        ),
        "rating",
        RatingScaleResult,
    )
    stats: Final = result.stats
    assert (stats.answered, stats.not_applicable, stats.missing) == (3, 1, 2)
    assert stats.mean == pytest.approx(13 / 3)
    assert [(v.value, v.count) for v in stats.distribution] == [(1, 0), (2, 0), (3, 0), (4, 2), (5, 1)]
    assert stats.distribution[3].percentage == pytest.approx(200 / 3)
    assert stats.distribution[0].percentage == 0
    assert [c.text for c in result.comments] == ["Good", "Only a comment"]


def test_bipolar_distribution_and_desired_midpoint(session: Session, clock: ManualClock) -> None:
    result: Final = _result(
        _analytics(
            session,
            clock,
            {"pace": {"option": "right"}},
            {"pace": {"option": "right"}},
            {"pace": {"option": "right"}},
            {"pace": {"option": "fast"}},
            {},
        ),
        "pace",
        BipolarScaleResult,
    )
    assert [(o.option_id, o.count, o.percentage) for o in result.distribution] == [
        ("slow", 0, 0),
        ("right", 3, 75),
        ("fast", 1, 25),
    ]
    assert (result.desired_option_id, result.desired_percentage) == ("right", 75)
    assert (result.answered, result.missing) == (4, 1)
    assert not hasattr(result, "mean")


def test_single_choice_counts_na_and_missing(session: Session, clock: ManualClock) -> None:
    result: Final = _result(
        _analytics(
            session,
            clock,
            {"single": {"option": "x"}},
            {"single": {"option": "y"}},
            {"single": {"option": "y"}},
            {"single": {"not_applicable": True}},
            {},
        ),
        "single",
        SingleChoiceResult,
    )
    assert [(o.option_id, o.count) for o in result.distribution] == [("x", 1), ("y", 2)]
    assert result.distribution[1].percentage == pytest.approx(200 / 3)
    assert (result.answered, result.not_applicable, result.missing) == (3, 1, 1)


def test_multiple_choice_percentages_can_exceed_100(session: Session, clock: ManualClock) -> None:
    result: Final = _result(
        _analytics(
            session,
            clock,
            {"multi": {"options": ["m1", "m2"]}},
            {"multi": {"options": ["m1"]}},
            {"multi": {"not_applicable": True}},
            {},
        ),
        "multi",
        MultipleChoiceResult,
    )
    assert [(o.option_id, o.count, o.percentage) for o in result.distribution] == [
        ("m1", 2, 100),
        ("m2", 1, 50),
        ("m3", 0, 0),
    ]
    assert sum(o.percentage or 0 for o in result.distribution) > 100
    assert result.percentages_may_exceed_100
    assert (result.answered, result.not_applicable, result.missing) == (2, 1, 1)


def test_rating_matrix_per_item(session: Session, clock: ManualClock) -> None:
    result: Final = _result(
        _analytics(
            session,
            clock,
            {"matrix": {"items": {"i1": {"value": 1}, "i2": {"value": 3}}}},
            {"matrix": {"items": {"i1": {"value": 2}, "i2": {"not_applicable": True}}}},
            {"matrix": {"items": {"i1": {"value": 3}}}},
            {"matrix": {"not_applicable": True}},
            {},
        ),
        "matrix",
        RatingMatrixResult,
    )
    i1, i2 = (item.stats for item in result.items)
    assert (i1.answered, i1.not_applicable, i1.missing, i1.mean, i1.median) == (3, 1, 1, 2.0, 2.0)
    assert (i2.answered, i2.not_applicable, i2.missing, i2.mean) == (1, 2, 2, 3.0)
    assert [(v.value, v.count) for v in i2.distribution] == [(1, 0), (2, 0), (3, 1)]
    assert [(c.item_id, c.answered, c.mean) for c in result.comparison] == [("i1", 3, 2.0), ("i2", 1, 3.0)]
    assert (result.answered, result.not_applicable, result.missing) == (3, 1, 1)


def test_rating_matrix_with_every_item_not_applicable_counts_as_not_applicable(
    session: Session,
    clock: ManualClock,
) -> None:
    result: Final = _result(
        _analytics(
            session,
            clock,
            {"matrix": {"items": {"i1": {"not_applicable": True}, "i2": {"not_applicable": True}}}},
            {"matrix": {"items": {"i1": {"not_applicable": True}}}},
            {"matrix": {"items": {"i1": {"value": 2}}}},
            {"matrix": {"items": {}}},
            {},
        ),
        "matrix",
        RatingMatrixResult,
    )
    assert (result.answered, result.not_applicable, result.missing, result.ignored) == (1, 2, 2, 0)
    assert result.answered + result.not_applicable + result.missing + result.ignored == 5


def test_free_text_in_submission_order_without_empties(session: Session, clock: ManualClock) -> None:
    result: Final = _result(
        _analytics(
            session,
            clock,
            {"long": {"text": "First"}},
            {"long": {"text": "  "}},
            {},
            {"long": {"text": "Second"}},
        ),
        "long",
        FreeTextResult,
    )
    assert [r.text for r in result.responses] == ["First", "Second"]
    assert result.responses[0].submitted_at < result.responses[1].submitted_at
    assert (result.count, result.missing) == (2, 2)


def test_general_stats_and_response_rate(session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    _submit(session, clock, event, {}, {}, {})
    without: Final = event_analytics(session, event).general
    assert (without.responses, without.expected_participants, without.response_rate) == (3, None, None)
    assert without.first_submission_at == clock.now()
    assert without.last_submission_at == clock.now() + timedelta(minutes=2)
    with write_transaction(session):
        event.expected_participants = 4
    assert event_analytics(session, event).general.response_rate == 75


def test_answers_that_do_not_match_the_snapshot_are_ignored(session: Session, clock: ManualClock) -> None:
    analytics: Final = _analytics(
        session,
        clock,
        {
            "rating": {"value": 99},
            "pace": {"option": "unknown"},
            "single": {"value": 1},
            "multi": {"options": ["m1", "zzz"]},
            "long": {"value": 3},
            "matrix": {"items": {"zzz": {"value": 1}}},
            "unknown": {"value": 1},
        },
        {"rating": "not an answer"},
    )
    assert analytics.unreadable_submissions == 1
    assert _result(analytics, "rating", RatingScaleResult).ignored == 1
    assert _result(analytics, "rating", RatingScaleResult).stats.answered == 0
    assert _result(analytics, "pace", BipolarScaleResult).ignored == 1
    assert _result(analytics, "single", SingleChoiceResult).ignored == 1
    assert _result(analytics, "multi", MultipleChoiceResult).ignored == 1
    assert _result(analytics, "long", FreeTextResult).ignored == 1
    matrix: Final = _result(analytics, "matrix", RatingMatrixResult)
    assert (matrix.ignored, matrix.items[0].stats.missing) == (1, 1)


def test_overall_satisfaction_only_when_designated(session: Session, clock: ManualClock) -> None:
    assert _analytics(session, clock, {"rating": {"value": 5}}).overall_satisfaction is None
    questionnaire: Final = Questionnaire(
        elements=[
            RatingScaleQuestion(id="other", text=Text(en="Other"), scale=Scale(min=1, max=5)),
            RatingScaleQuestion(id="overall", text=Text(en="Overall"), is_overall_satisfaction=True),
        ],
    )
    event: Final = create_event(session, clock, EventDetails(title="Designated"))
    with write_transaction(session):
        event.draft_questionnaire = questionnaire_to_json(questionnaire)
    published: Final = publish_event(session, clock, event.id)
    _submit(session, clock, published, {"other": {"value": 1}, "overall": {"value": 4}})
    overall: Final = event_analytics(session, published).overall_satisfaction
    assert overall is not None
    assert (overall.question.id, overall.stats.mean) == ("overall", 4.0)
    assert overall.section is None


def test_draft_event_has_no_question_results(session: Session, clock: ManualClock) -> None:
    event: Final = create_event(session, clock, EventDetails(title="Draft"))
    analytics: Final = event_analytics(session, event)
    assert (analytics.questions, analytics.general.responses) == ((), 0)
