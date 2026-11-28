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
from app.schemas.questionnaire import FreeTextQuestion
from app.schemas.questionnaire import QuestionnaireIssue
from app.schemas.questionnaire import question_from_template
from app.schemas.questionnaire import validate_elements
from app.services.builtin_content import GENERAL_EVALUATION_KEY
from app.services.builtin_content import LEGACY_GENERAL_EVALUATION_KEY
from app.services.builtin_content import PARTICIPANT_NAME_KEY
from app.services.builtin_content import QUESTION_VERSION
from app.services.builtin_content import builtin_question_config
from app.services.builtin_content import builtin_question_keys
from app.services.builtin_content import builtin_questionnaire_elements
from app.services.builtin_content import builtin_questionnaire_keys
from app.services.builtin_content import ensure_builtin_content
from app.services.question_library import builtin_keys
from app.services.question_library import update_question
from tests.helpers import ManualClock

_QUESTION_COUNT = 28
_QUESTIONNAIRE_COUNT = 5


def _counts(session: Session) -> tuple[int, int]:
    session.expire_all()
    return (
        session.scalar(select(func.count()).select_from(QuestionTemplate)) or 0,
        session.scalar(select(func.count()).select_from(QuestionnaireTemplate)) or 0,
    )


def test_startup_seeds(client: TestClient, session: Session) -> None:
    assert client.get("/").status_code == 200
    assert _counts(session) == (_QUESTION_COUNT, _QUESTIONNAIRE_COUNT)


def test_idempotent(session: Session, clock: ManualClock) -> None:
    assert ensure_builtin_content(session, clock) == _QUESTION_COUNT + _QUESTIONNAIRE_COUNT
    assert ensure_builtin_content(session, clock) == 0
    assert _counts(session) == (_QUESTION_COUNT, _QUESTIONNAIRE_COUNT)


def test_all_builtins_validate(session: Session, clock: ManualClock) -> None:
    _ = ensure_builtin_content(session, clock)
    templates: Final = session.scalars(select(QuestionTemplate)).all()
    assert {t.key for t in templates} == set(builtin_question_keys())
    for template in templates:
        assert template.is_builtin
        assert template.version == 1
        _ = question_from_template(template)
    questionnaires: Final = session.scalars(select(QuestionnaireTemplate)).all()
    assert {q.builtin_key for q in questionnaires} == set(builtin_questionnaire_keys())
    assert len(questionnaires) >= 4
    for questionnaire in questionnaires:
        assert questionnaire.is_builtin
        assert questionnaire.title_en
        assert questionnaire.title_de
        elements = validate_elements(questionnaire.elements)
        assert not (elements and isinstance(elements[0], QuestionnaireIssue))
        names = [e for e in elements if getattr(getattr(e, "template", None), "key", None) == PARTICIPANT_NAME_KEY]
        assert len(names) == 1
        assert isinstance(names[0], FreeTextQuestion)
        assert not names[0].required
        assert not names[0].multiline
    assert "training_pace" in builtin_keys(session)  # still built-in, so still not deletable
    assert ensure_builtin_content(session, clock) == 0


def test_default_questionnaire_has_the_optional_name_at_the_end() -> None:
    elements: Final = builtin_questionnaire_elements()
    last: Final = elements[-1]
    assert isinstance(last, FreeTextQuestion)
    assert last.template is not None
    assert last.template.key == PARTICIPANT_NAME_KEY
    assert not last.required
    assert last.max_length == 100
    assert last.text.text("en") == "Your name (optional)"
    assert last.text.text("de") == "Ihr Name (optional)"


def test_existing_install_with_the_old_default_keeps_it_and_gets_the_new_ones(
    session: Session,
    clock: ManualClock,
) -> None:
    with write_transaction(session):
        session.add(
            QuestionnaireTemplate(
                title_en="Edited by an admin",
                title_de="Von Admin bearbeitet",
                elements=[],
                is_builtin=True,
                builtin_key=LEGACY_GENERAL_EVALUATION_KEY,
                created_at=clock.now(),
                updated_at=clock.now(),
            ),
        )
    assert ensure_builtin_content(session, clock) == _QUESTION_COUNT + _QUESTIONNAIRE_COUNT
    assert ensure_builtin_content(session, clock) == 0
    session.expire_all()
    legacy: Final = session.scalars(
        select(QuestionnaireTemplate).where(QuestionnaireTemplate.builtin_key == LEGACY_GENERAL_EVALUATION_KEY),
    ).one()
    assert (legacy.title_en, legacy.elements) == ("Edited by an admin", [])
    assert _counts(session) == (_QUESTION_COUNT, _QUESTIONNAIRE_COUNT + 1)


def test_new_questionnaires_are_added_to_an_install_that_has_the_old_questions(
    session: Session,
    clock: ManualClock,
) -> None:
    _ = ensure_builtin_content(session, clock)
    with write_transaction(session):
        for questionnaire in session.scalars(select(QuestionnaireTemplate)).all():
            if questionnaire.builtin_key != GENERAL_EVALUATION_KEY:
                session.delete(questionnaire)
        session.delete(
            session.scalars(select(QuestionTemplate).where(QuestionTemplate.key == PARTICIPANT_NAME_KEY)).one()
        )
    assert ensure_builtin_content(session, clock) == _QUESTIONNAIRE_COUNT
    assert _counts(session) == (_QUESTION_COUNT, _QUESTIONNAIRE_COUNT)


def test_edits_are_not_overwritten(session: Session, clock: ManualClock) -> None:
    _ = ensure_builtin_content(session, clock)
    with write_transaction(session):
        template = session.scalars(select(QuestionTemplate).where(QuestionTemplate.key == "training_pace")).one()
        template.config = {**template.config, "required": True}
        questionnaire = session.scalars(
            select(QuestionnaireTemplate).where(QuestionnaireTemplate.builtin_key == GENERAL_EVALUATION_KEY),
        ).one()
        questionnaire.title_en = "Edited"
        questionnaire.elements = []
    assert ensure_builtin_content(session, clock) == 0
    session.expire_all()
    questionnaire = session.scalars(
        select(QuestionnaireTemplate).where(QuestionnaireTemplate.builtin_key == GENERAL_EVALUATION_KEY),
    ).one()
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
    assert ensure_builtin_content(session, clock) == _QUESTION_COUNT - 1 + _QUESTIONNAIRE_COUNT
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
    assert f"Created {_QUESTION_COUNT + _QUESTIONNAIRE_COUNT} " in capsys.readouterr().out
    assert main(["seed-builtin"]) == 0
    assert "Created 0 " in capsys.readouterr().out
