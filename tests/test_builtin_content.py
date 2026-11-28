from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cli import main
from app.config import Settings
from app.database import write_transaction
from app.models import QuestionnaireTemplate
from app.models import QuestionTemplate
from app.schemas.questionnaire import QuestionnaireIssue
from app.schemas.questionnaire import question_from_template
from app.schemas.questionnaire import validate_elements
from app.services.builtin_content import GENERAL_EVALUATION_KEY
from app.services.builtin_content import QUESTION_VERSION
from app.services.builtin_content import builtin_question_config
from app.services.builtin_content import builtin_question_keys
from app.services.builtin_content import ensure_builtin_content
from app.services.question_library import builtin_keys
from app.services.question_library import update_question
from tests.helpers import ManualClock

_QUESTION_COUNT = 18


def _counts(session: Session) -> tuple[int, int]:
    session.expire_all()
    return (
        session.scalar(select(func.count()).select_from(QuestionTemplate)) or 0,
        session.scalar(select(func.count()).select_from(QuestionnaireTemplate)) or 0,
    )


def test_startup_seeds(client: TestClient, session: Session) -> None:
    assert client.get("/").status_code == 200
    assert _counts(session) == (_QUESTION_COUNT, 1)


def test_idempotent(session: Session, clock: ManualClock) -> None:
    assert ensure_builtin_content(session, clock) == _QUESTION_COUNT + 1
    assert ensure_builtin_content(session, clock) == 0
    assert _counts(session) == (_QUESTION_COUNT, 1)


def test_all_builtins_validate(session: Session, clock: ManualClock) -> None:
    _ = ensure_builtin_content(session, clock)
    templates: Final = session.scalars(select(QuestionTemplate)).all()
    assert {t.key for t in templates} == set(builtin_question_keys())
    for template in templates:
        assert template.is_builtin
        assert template.version == 1
        _ = question_from_template(template)
    questionnaire: Final = session.scalars(select(QuestionnaireTemplate)).one()
    assert questionnaire.builtin_key == GENERAL_EVALUATION_KEY
    elements: Final = validate_elements(questionnaire.elements)
    assert not (elements and isinstance(elements[0], QuestionnaireIssue))
    assert len(elements) == 1 + 5 + _QUESTION_COUNT


def test_edits_are_not_overwritten(session: Session, clock: ManualClock) -> None:
    _ = ensure_builtin_content(session, clock)
    with write_transaction(session):
        template = session.scalars(select(QuestionTemplate).where(QuestionTemplate.key == "training_pace")).one()
        template.config = {**template.config, "required": True}
        questionnaire = session.scalars(select(QuestionnaireTemplate)).one()
        questionnaire.title_en = "Edited"
        questionnaire.elements = []
    assert ensure_builtin_content(session, clock) == 0
    session.expire_all()
    questionnaire = session.scalars(select(QuestionnaireTemplate)).one()
    assert questionnaire.title_en == "Edited"
    assert questionnaire.elements == []
    template = session.scalars(select(QuestionTemplate).where(QuestionTemplate.key == "training_pace")).one()
    assert template.config["required"] is True


def test_missing_builtin_is_created(session: Session, clock: ManualClock) -> None:
    _ = ensure_builtin_content(session, clock)
    with write_transaction(session):
        session.delete(session.scalars(select(QuestionTemplate).where(QuestionTemplate.key == "training_pace")).one())
    assert ensure_builtin_content(session, clock) == 1


def test_edit_of_a_builtin_is_not_builtin_content(session: Session, clock: ManualClock) -> None:
    _ = ensure_builtin_content(session, clock)
    original: Final = session.scalars(select(QuestionTemplate).where(QuestionTemplate.key == "training_pace")).one()
    question: Final = question_from_template(original)
    edited: Final = update_question(session, clock, "training_pace", question.model_copy(update={"required": True}))
    assert edited is not None
    assert (edited.version, edited.is_builtin) == (QUESTION_VERSION + 1, False)
    assert "training_pace" in builtin_keys(session)  # still built-in, so still not deletable
    assert ensure_builtin_content(session, clock) == 0


def test_custom_question_with_a_builtin_key_is_left_alone(
    session: Session,
    clock: ManualClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    question_type, config = builtin_question_config("training_pace")
    with write_transaction(session):
        session.add(
            QuestionTemplate(
                key="training_pace",
                version=QUESTION_VERSION,
                type=question_type,
                config={**config, "required": True},
                is_builtin=False,
                created_at=clock.now(),
                updated_at=clock.now(),
            ),
        )
    assert ensure_builtin_content(session, clock) == _QUESTION_COUNT
    assert "collides" in caplog.text
    session.expire_all()
    custom: Final = session.scalars(select(QuestionTemplate).where(QuestionTemplate.key == "training_pace")).one()
    assert (custom.is_builtin, custom.config["required"]) == (False, True)


def test_cli_seed_builtin(
    app: FastAPI,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("app.cli.get_settings", lambda: settings)
    assert main(["seed-builtin"]) == 0
    assert f"Created {_QUESTION_COUNT + 1} " in capsys.readouterr().out
    assert main(["seed-builtin"]) == 0
    assert "Created 0 " in capsys.readouterr().out
