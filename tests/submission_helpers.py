"""A published event with every question type, for the submission tests."""

from typing import Final

from sqlalchemy.orm import Session

from app.database import write_transaction
from app.models import TrainingEvent
from app.schemas.questionnaire import BipolarScaleQuestion
from app.schemas.questionnaire import FreeTextQuestion
from app.schemas.questionnaire import InformationBlock
from app.schemas.questionnaire import Label
from app.schemas.questionnaire import LongText
from app.schemas.questionnaire import MultipleChoiceQuestion
from app.schemas.questionnaire import Option
from app.schemas.questionnaire import Questionnaire
from app.schemas.questionnaire import RatingMatrixQuestion
from app.schemas.questionnaire import RatingScaleQuestion
from app.schemas.questionnaire import Scale
from app.schemas.questionnaire import Section
from app.schemas.questionnaire import SingleChoiceQuestion
from app.schemas.questionnaire import Text
from app.schemas.questionnaire import questionnaire_to_json
from app.services.events import EventDetails
from app.services.events import create_event
from app.services.events import publish_event
from tests.helpers import ManualClock

CLIENT_ID = "0123456789abcdef0123"


def _options(*ids: str) -> list[Option]:
    return [Option(id=option_id, label=Label(en=f"Option {option_id}", de=f"Option {option_id}")) for option_id in ids]


QUESTIONNAIRE = Questionnaire(
    elements=[
        Section(id="s1", heading=Text(en="General")),
        InformationBlock(id="info", text=LongText(en="Thank you for taking part.")),
        RatingScaleQuestion(
            id="rating",
            text=Text(en="How satisfied are you?"),
            required=True,
            allow_not_applicable=True,
            allow_comment=True,
            scale=Scale(min=1, max=5),
        ),
        BipolarScaleQuestion(id="pace", text=Text(en="The pace was"), options=_options("slow", "right", "fast")),
        SingleChoiceQuestion(
            id="single",
            text=Text(en="Which format?"),
            options=_options("x", "y"),
            allow_not_applicable=True,
        ),
        MultipleChoiceQuestion(
            id="multi",
            text=Text(en="Which topics?"),
            options=_options("m1", "m2", "m3"),
            allow_not_applicable=True,
            allow_comment=True,
        ),
        FreeTextQuestion(id="short", text=Text(en="One word"), multiline=False, max_length=20),
        FreeTextQuestion(id="long", text=Text(en="Anything else?")),
        RatingMatrixQuestion(
            id="matrix",
            text=Text(en="Rate the parts"),
            required=True,
            allow_not_applicable=True,
            items=_options("i1", "i2"),
            scale=Scale(min=1, max=3),
        ),
        RatingMatrixQuestion(
            id="optmatrix",
            text=Text(en="Rate more parts"),
            items=_options("j1", "j2"),
            scale=Scale(min=0, max=10),
        ),
    ],
)

# The smallest valid answer set: the two required questions.
REQUIRED_FIELDS = [
    ("answer.rating", "4"),
    ("answer.matrix.i1", "2"),
    ("answer.matrix.i2", "na"),
]


def published_event(session: Session, clock: ManualClock, title: str = "Rust Embedded Linux") -> TrainingEvent:
    """Store and publish an event whose questionnaire is `QUESTIONNAIRE`."""
    event: Final = create_event(session, clock, EventDetails(title=title, description="Two days of Rust."))
    with write_transaction(session):
        current = session.get(TrainingEvent, event.id)
        assert current is not None
        current.draft_questionnaire = questionnaire_to_json(QUESTIONNAIRE)
    return publish_event(session, clock, event.id)
