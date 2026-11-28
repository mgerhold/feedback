"""Built-in question templates and the general training evaluation questionnaire.

The texts are administrator-editable content in both languages, so they are
written directly here and not translated with gettext.

`ensure_builtin_content()` only inserts what is missing and never touches an
existing row, so edits by administrators survive updates. A built-in question
template is identified by key, `QUESTION_VERSION`, and `is_builtin`; an
administrator’s edit is a new version with `is_builtin` false, so it is never
mistaken for shipped content. A questionnaire template is identified by
`builtin_key`. Administrators cannot delete built-ins, so a missing one is
one that an update added, and it is inserted on the next start.

A shipped questionnaire is never changed afterwards, because an existing row
may have been edited. An improved version therefore gets a new `builtin_key`
(`general_training_evaluation_v2` follows `general_training_evaluation`):
installs that already have the old row keep it untouched and get the new one
next to it, and new installs only get the new one.
"""

import logging
from dataclasses import dataclass
from typing import Final
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clock import Clock
from app.database import write_transaction
from app.models import JsonObject
from app.models import QuestionnaireTemplate
from app.models import QuestionTemplate
from app.models import QuestionType
from app.schemas.questionnaire import Element
from app.schemas.questionnaire import InformationBlock
from app.schemas.questionnaire import Section
from app.schemas.questionnaire import TemplateReference
from app.schemas.questionnaire import elements_to_json
from app.schemas.questionnaire import question_config_to_json
from app.schemas.questionnaire import validate_question_config

_LOGGER = logging.getLogger(__name__)

GENERAL_EVALUATION_KEY = "general_training_evaluation_v2"
LEGACY_GENERAL_EVALUATION_KEY = "general_training_evaluation"
PARTICIPANT_NAME_KEY = "participant_name"
QUESTION_VERSION = 1

type _Question = tuple[QuestionType, JsonObject]


def _t(en: str, de: str) -> JsonObject:
    return {"en": en, "de": de}


def _rating(
    text: JsonObject,
    low: JsonObject,
    high: JsonObject,
    *,
    overall: bool = False,
) -> _Question:
    config: JsonObject = {
        "text": text,
        "required": overall,
        "scale": {"min": 1, "max": 5, "min_label": low, "max_label": high},
        "allow_not_applicable": not overall,
        "allow_comment": True,
    }
    if overall:
        config["is_overall_satisfaction"] = True
    return QuestionType.RATING_SCALE, config


def _bipolar(text: JsonObject, labels: list[tuple[str, JsonObject]]) -> _Question:
    config: JsonObject = {
        "text": text,
        "required": False,
        "options": [{"id": option_id, "label": label} for option_id, label in labels],
        "allow_comment": True,
    }
    return QuestionType.BIPOLAR_SCALE, config


def _free_text(text: JsonObject, description: Optional[JsonObject] = None) -> _Question:
    config: JsonObject = {"text": text, "required": False, "multiline": True, "max_length": 2000}
    if description:
        config["description"] = description
    return QuestionType.FREE_TEXT, config


def _short_text(text: JsonObject, description: Optional[JsonObject] = None, *, max_length: int = 100) -> _Question:
    config: JsonObject = {"text": text, "required": False, "multiline": False, "max_length": max_length}
    if description:
        config["description"] = description
    return QuestionType.FREE_TEXT, config


def _matrix(
    text: JsonObject,
    items: list[tuple[str, JsonObject]],
    low: JsonObject,
    high: JsonObject,
) -> _Question:
    config: JsonObject = {
        "text": text,
        "required": False,
        "items": [{"id": item_id, "label": label} for item_id, label in items],
        "scale": {"min": 1, "max": 5, "min_label": low, "max_label": high},
        "allow_not_applicable": True,
        "allow_comment": True,
    }
    return QuestionType.RATING_MATRIX, config


_POOR = _t("Poor", "Schlecht")
_EXCELLENT = _t("Excellent", "Ausgezeichnet")

_QUESTIONS: dict[str, _Question] = {
    "overall_satisfaction": _rating(
        _t("Overall, how satisfied are you with the training?", "Wie zufrieden sind Sie insgesamt mit der Schulung?"),
        _t("Very dissatisfied", "Sehr unzufrieden"),
        _t("Very satisfied", "Sehr zufrieden"),
        overall=True,
    ),
    "training_content": _rating(
        _t("How would you rate the content of the training?", "Wie bewerten Sie die Inhalte der Schulung?"),
        _POOR,
        _EXCELLENT,
    ),
    "trainer_competence": _rating(
        _t(
            "How would you rate the trainer’s subject-matter competence?",
            "Wie bewerten Sie die fachliche Kompetenz der Trainerin bzw. des Trainers?",
        ),
        _POOR,
        _EXCELLENT,
    ),
    "trainer_communication": _rating(
        _t(
            "How would you rate the trainer’s communication and presentation?",
            "Wie bewerten Sie die Kommunikation und Vermittlung der Trainerin bzw. des Trainers?",
        ),
        _POOR,
        _EXCELLENT,
    ),
    "explanation_clarity": _rating(
        _t("How clear were the explanations?", "Wie verständlich waren die Erklärungen?"),
        _t("Very unclear", "Sehr unverständlich"),
        _t("Very clear", "Sehr verständlich"),
    ),
    "training_pace": _bipolar(
        _t("How did you find the pace of the training?", "Wie empfanden Sie das Tempo der Schulung?"),
        [
            ("much_too_slow", _t("Much too slow", "Viel zu langsam")),
            ("slightly_too_slow", _t("Slightly too slow", "Etwas zu langsam")),
            ("just_right", _t("Just right", "Genau richtig")),
            ("slightly_too_fast", _t("Slightly too fast", "Etwas zu schnell")),
            ("much_too_fast", _t("Much too fast", "Viel zu schnell")),
        ],
    ),
    "difficulty_level": _bipolar(
        _t("How did you find the difficulty level?", "Wie empfanden Sie den Schwierigkeitsgrad?"),
        [
            ("much_too_easy", _t("Much too easy", "Viel zu leicht")),
            ("slightly_too_easy", _t("Slightly too easy", "Etwas zu leicht")),
            ("just_right", _t("Just right", "Genau richtig")),
            ("slightly_too_difficult", _t("Slightly too difficult", "Etwas zu schwierig")),
            ("much_too_difficult", _t("Much too difficult", "Viel zu schwierig")),
        ],
    ),
    "theory_practice_balance": _bipolar(
        _t(
            "How did you find the balance between theory and practice?",
            "Wie empfanden Sie das Verhältnis von Theorie und Praxis?",
        ),
        [
            ("far_too_much_theory", _t("Far too much theory", "Viel zu viel Theorie")),
            ("slightly_too_much_theory", _t("Slightly too much theory", "Etwas zu viel Theorie")),
            ("balanced", _t("Well balanced", "Ausgewogen")),
            ("slightly_too_much_practice", _t("Slightly too much practice", "Etwas zu viel Praxis")),
            ("far_too_much_practice", _t("Far too much practice", "Viel zu viel Praxis")),
        ],
    ),
    "materials_quality": _rating(
        _t(
            "How would you rate the quality of the training materials?",
            "Wie bewerten Sie die Qualität der Schulungsunterlagen?",
        ),
        _POOR,
        _EXCELLENT,
    ),
    "exercises_quality": _rating(
        _t(
            "How would you rate the quality of the practical exercises?",
            "Wie bewerten Sie die Qualität der praktischen Übungen?",
        ),
        _POOR,
        _EXCELLENT,
    ),
    "everyday_relevance": _rating(
        _t(
            "How relevant is the training to your everyday work?",
            "Wie relevant ist die Schulung für Ihren Arbeitsalltag?",
        ),
        _t("Not relevant at all", "Überhaupt nicht relevant"),
        _t("Highly relevant", "Sehr relevant"),
    ),
    "learning_objectives": _rating(
        _t("To what extent were the learning objectives achieved?", "In welchem Maß wurden die Lernziele erreicht?"),
        _t("Not at all", "Überhaupt nicht"),
        _t("Completely", "Vollständig"),
    ),
    "application_confidence": _rating(
        _t(
            "How confident are you in applying the knowledge you acquired?",
            "Wie sicher fühlen Sie sich, das erworbene Wissen anzuwenden?",
        ),
        _t("Not confident at all", "Überhaupt nicht sicher"),
        _t("Very confident", "Sehr sicher"),
    ),
    "recommendation": (
        QuestionType.RATING_SCALE,
        {
            "text": _t(
                "How likely are you to recommend this training to colleagues?",
                "Wie wahrscheinlich ist es, dass Sie die Schulung Kolleginnen und Kollegen weiterempfehlen?",
            ),
            "required": False,
            "scale": {
                "min": 0,
                "max": 10,
                "min_label": _t("Not likely at all", "Überhaupt nicht wahrscheinlich"),
                "max_label": _t("Extremely likely", "Äußerst wahrscheinlich"),
            },
            "allow_not_applicable": False,
            "allow_comment": False,
        },
    ),
    "useful_topics": _free_text(
        _t("Which topics were particularly useful to you?", "Welche Themen waren für Sie besonders nützlich?"),
    ),
    "topics_needing_more": _free_text(
        _t(
            "Which topics should have been explained in more detail?",
            "Welche Themen hätten ausführlicher erklärt werden sollen?",
        ),
    ),
    "improvement_suggestions": _free_text(
        _t(
            "What suggestions do you have for improving the training?",
            "Welche Verbesserungsvorschläge haben Sie für die Schulung?",
        ),
    ),
    "participant_name": _short_text(
        _t("Your name (optional)", "Ihr Name (optional)"),
        _t(
            "Entirely voluntary. Leave this field empty to give your feedback anonymously.",
            "Vollkommen freiwillig. Lassen Sie das Feld leer, um Ihr Feedback anonym zu geben.",
        ),
    ),
    "daily_ratings": _matrix(
        _t("How would you rate the individual days?", "Wie bewerten Sie die einzelnen Tage?"),
        [(f"day_{n}", _t(f"Day {n}", f"Tag {n}")) for n in range(1, 6)],
        _POOR,
        _EXCELLENT,
    ),
    "exercise_time": _bipolar(
        _t(
            "How did you find the time available for the exercises?",
            "Wie empfanden Sie die Zeit für die Übungen?",
        ),
        [
            ("much_too_little", _t("Much too little", "Viel zu wenig")),
            ("slightly_too_little", _t("Slightly too little", "Etwas zu wenig")),
            ("just_right", _t("Just right", "Genau richtig")),
            ("slightly_too_much", _t("Slightly too much", "Etwas zu viel")),
            ("much_too_much", _t("Much too much", "Viel zu viel")),
        ],
    ),
    "lab_environment": _rating(
        _t(
            "How well did the lab environment (systems, access, tools) work?",
            "Wie gut hat die Laborumgebung (Systeme, Zugänge, Werkzeuge) funktioniert?",
        ),
        _POOR,
        _EXCELLENT,
    ),
    "lab_support": _rating(
        _t(
            "How helpful was the support during the exercises?",
            "Wie hilfreich war die Unterstützung bei den Übungen?",
        ),
        _t("Not helpful at all", "Überhaupt nicht hilfreich"),
        _t("Very helpful", "Sehr hilfreich"),
    ),
    "exercise_instructions": _rating(
        _t(
            "How clear were the exercise instructions?",
            "Wie verständlich waren die Anleitungen zu den Übungen?",
        ),
        _t("Very unclear", "Sehr unverständlich"),
        _t("Very clear", "Sehr verständlich"),
    ),
    "online_audio_video": _rating(
        _t(
            "How would you rate the audio and video quality?",
            "Wie bewerten Sie die Audio- und Videoqualität?",
        ),
        _POOR,
        _EXCELLENT,
    ),
    "online_platform": _rating(
        _t(
            "How well did the online platform and tools work for you?",
            "Wie gut haben die Online-Plattform und die Werkzeuge für Sie funktioniert?",
        ),
        _POOR,
        _EXCELLENT,
    ),
    "online_interaction": _rating(
        _t(
            "How would you rate the opportunities to ask questions and interact?",
            "Wie bewerten Sie die Möglichkeiten für Fragen und Interaktion?",
        ),
        _POOR,
        _EXCELLENT,
    ),
    "technical_problems": _free_text(
        _t(
            "Did you run into technical problems? If so, which ones?",
            "Sind technische Probleme aufgetreten? Wenn ja, welche?",
        ),
    ),
    "additional_comments": _free_text(
        _t("Do you have any additional comments?", "Haben Sie weitere Anmerkungen?"),
        _t("Anything else you would like to tell us.", "Alles, was Sie uns sonst noch mitteilen möchten."),
    ),
}

type _Structure = list[tuple[JsonObject, list[str]]]


@dataclass(frozen=True)
class _QuestionnaireDefinition:
    key: str
    title_en: str
    title_de: str
    intro: JsonObject
    structure: _Structure


_INTRO = _t(
    "Thank you for taking part. Your feedback helps us improve future trainings. You can give it anonymously.",
    "Vielen Dank für Ihre Teilnahme. Ihr Feedback hilft uns, künftige Schulungen zu verbessern. Anonym ist möglich.",
)
_OVERALL = _t("Overall impression", "Gesamteindruck")
_TRAINER = _t("Trainer", "Trainerin bzw. Trainer")
_OWN_WORDS = _t("Your feedback in your own words", "Ihr Feedback in eigenen Worten")
_NAME_SECTION: tuple[JsonObject, list[str]] = (
    _t("About you (optional)", "Zu Ihrer Person (optional)"),
    [PARTICIPANT_NAME_KEY],
)

_DEFINITIONS: Final[list[_QuestionnaireDefinition]] = [
    _QuestionnaireDefinition(
        GENERAL_EVALUATION_KEY,
        "General training evaluation (with optional name)",
        "Allgemeine Schulungsbewertung (mit optionalem Namen)",
        _INTRO,
        [
            (_OVERALL, ["overall_satisfaction", "recommendation"]),
            (_TRAINER, ["trainer_competence", "trainer_communication", "explanation_clarity"]),
            (
                _t("Content and format", "Inhalt und Ablauf"),
                [
                    "training_content",
                    "training_pace",
                    "difficulty_level",
                    "theory_practice_balance",
                    "materials_quality",
                    "exercises_quality",
                ],
            ),
            (
                _t("Learning outcome", "Lernerfolg"),
                ["learning_objectives", "everyday_relevance", "application_confidence"],
            ),
            (
                _OWN_WORDS,
                ["useful_topics", "topics_needing_more", "improvement_suggestions", "additional_comments"],
            ),
            _NAME_SECTION,
        ],
    ),
    _QuestionnaireDefinition(
        "short_feedback",
        "Short feedback",
        "Kurzes Feedback",
        _t(
            "Thank you for taking part. This takes about two minutes. You can give your feedback anonymously.",
            "Vielen Dank für Ihre Teilnahme. Das dauert etwa zwei Minuten. Sie können Ihr Feedback anonym abgeben.",
        ),
        [
            (_t("Your impression", "Ihr Eindruck"), ["overall_satisfaction", "training_pace", "everyday_relevance"]),
            (_t("In your own words", "In eigenen Worten"), ["improvement_suggestions"]),
            _NAME_SECTION,
        ],
    ),
    _QuestionnaireDefinition(
        "multi_day_training",
        "Multi-day training",
        "Mehrtägige Schulung",
        _INTRO,
        [
            (_OVERALL, ["overall_satisfaction", "recommendation"]),
            (_t("The individual days", "Die einzelnen Tage"), ["daily_ratings"]),
            (
                _t("Content and format", "Inhalt und Ablauf"),
                ["training_content", "training_pace", "difficulty_level", "materials_quality"],
            ),
            (_TRAINER, ["trainer_competence", "trainer_communication"]),
            (_t("Learning outcome", "Lernerfolg"), ["learning_objectives", "application_confidence"]),
            (_OWN_WORDS, ["useful_topics", "topics_needing_more", "improvement_suggestions"]),
            _NAME_SECTION,
        ],
    ),
    _QuestionnaireDefinition(
        "hands_on_workshop",
        "Workshop / hands-on lab",
        "Workshop / praktisches Labor",
        _INTRO,
        [
            (_OVERALL, ["overall_satisfaction"]),
            (
                _t("Exercises", "Übungen"),
                [
                    "exercises_quality",
                    "exercise_instructions",
                    "exercise_time",
                    "difficulty_level",
                    "theory_practice_balance",
                ],
            ),
            (_t("Environment and support", "Umgebung und Unterstützung"), ["lab_environment", "lab_support"]),
            (_t("Practical relevance", "Praxisbezug"), ["everyday_relevance", "application_confidence"]),
            (_OWN_WORDS, ["useful_topics", "improvement_suggestions"]),
            _NAME_SECTION,
        ],
    ),
    _QuestionnaireDefinition(
        "online_training",
        "Online training",
        "Online-Schulung",
        _INTRO,
        [
            (_OVERALL, ["overall_satisfaction", "recommendation"]),
            (_t("Technology", "Technik"), ["online_audio_video", "online_platform", "technical_problems"]),
            (
                _t("Content and interaction", "Inhalt und Interaktion"),
                ["training_content", "online_interaction", "training_pace", "trainer_communication"],
            ),
            (_OWN_WORDS, ["useful_topics", "improvement_suggestions"]),
            _NAME_SECTION,
        ],
    ),
]


def builtin_question_keys() -> list[str]:
    """The keys of all built-in question templates."""
    return list(_QUESTIONS)


def builtin_question_config(key: str) -> tuple[QuestionType, JsonObject]:
    """Return type and stored configuration (validated and normalized) of a built-in question template."""
    question_type, config = _QUESTIONS[key]
    result: Final = validate_question_config(question_type, config)
    if isinstance(result, list):
        message: Final = f"built-in question {key} is invalid: {result}"
        raise ValueError(message)
    return question_type, question_config_to_json(result)


def builtin_questionnaire_keys() -> list[str]:
    """The `builtin_key` of every questionnaire template that is seeded."""
    return [definition.key for definition in _DEFINITIONS]


def builtin_questionnaire_elements(builtin_key: str = GENERAL_EVALUATION_KEY) -> list[Element]:
    """Build the elements of a shipped questionnaire (default: the general evaluation) with fixed ids."""
    definition: Final = next(d for d in _DEFINITIONS if d.key == builtin_key)
    elements: Final[list[Element]] = [InformationBlock.model_validate({"id": "intro", "text": definition.intro})]
    for index, (heading, keys) in enumerate(definition.structure, start=1):
        elements.append(Section.model_validate({"id": f"section_{index}", "heading": heading}))
        for key in keys:
            question_type, config = builtin_question_config(key)
            validated = validate_question_config(question_type, config)
            if isinstance(validated, list):
                raise ValueError("built-in question " + key + " is invalid")
            elements.append(
                validated.model_copy(
                    update={"id": key, "template": TemplateReference(key=key, version=QUESTION_VERSION)}
                ),
            )
    return elements


def ensure_builtin_content(session: Session, clock: Clock) -> int:
    """Insert the built-in content that is missing and return how many rows were created.

    Existing rows are never changed, whatever an administrator did to them.
    """
    created = 0
    with write_transaction(session):
        now: Final = clock.now()
        existing: Final = dict(
            session.execute(
                select(QuestionTemplate.key, QuestionTemplate.is_builtin).where(
                    QuestionTemplate.version == QUESTION_VERSION,
                ),
            ).all(),
        )
        for key in _QUESTIONS:
            if key in existing:
                if not existing[key]:
                    # Another question holds the key and version; it stays as it is.
                    _LOGGER.warning("Built-in question %s v%d collides with a custom question", key, QUESTION_VERSION)
                continue
            question_type, config = builtin_question_config(key)
            session.add(
                QuestionTemplate(
                    key=key,
                    version=QUESTION_VERSION,
                    type=question_type,
                    config=config,
                    is_builtin=True,
                    created_at=now,
                    updated_at=now,
                ),
            )
            created += 1
        existing_keys: Final = set(
            session.scalars(
                select(QuestionnaireTemplate.builtin_key).where(QuestionnaireTemplate.builtin_key.is_not(None)),
            ),
        )
        for definition in _DEFINITIONS:
            if definition.key in existing_keys:
                continue
            session.add(
                QuestionnaireTemplate(
                    title_en=definition.title_en,
                    title_de=definition.title_de,
                    elements=elements_to_json(builtin_questionnaire_elements(definition.key)),
                    is_builtin=True,
                    builtin_key=definition.key,
                    created_at=now,
                    updated_at=now,
                ),
            )
            created += 1
    if created:
        _LOGGER.info("Created %d built-in templates", created)
    return created
