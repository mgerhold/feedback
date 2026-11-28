"""The current SQL of the database triggers, and helpers to keep them across a batch-mode table rebuild.

The triggers are not part of the model metadata, so Alembic neither
compares nor recreates them. Each migration that created a trigger keeps its
own copy of the SQL as it was then; this module holds the SQL of the newest
schema, and `test_trigger_sql_matches_the_migrated_schema` checks that both
agree. A migration that changes a trigger updates the constant here, too.

SQLite batch mode rebuilds a table: it creates a copy, copies the rows,
drops the table (with its triggers), and renames the copy. The rename checks
every trigger, view, and foreign key in the schema, and it fails while a
trigger of another table refers to the table that was just dropped (for
example `trg_feedback_submissions_event_published` refers to
`training_events`). So a migration rebuilds `training_events` like this:

    with rebuilding_training_events(op):
        with op.batch_alter_table("training_events", recreate="always") as batch_op:
            ...

and `published_questions` with `rebuilding_published_questions(op)`. Like
the migrations, this module never imports application code.
"""

from collections.abc import Generator
from collections.abc import Iterable
from contextlib import contextmanager
from typing import Final
from typing import Protocol


class _Operations(Protocol):
    """The part of `alembic.op` that the helpers use."""

    def execute(self, sqltext: str) -> object: ...


TRAINING_EVENTS_PUBLISHED_QUESTIONNAIRE_IMMUTABLE: Final = """
    CREATE TRIGGER trg_training_events_published_questionnaire_immutable
    BEFORE UPDATE OF published_questionnaire ON training_events
    WHEN OLD.published_questionnaire IS NOT NULL
        AND NEW.published_questionnaire IS NOT OLD.published_questionnaire
    BEGIN
        SELECT RAISE(ABORT, 'the published questionnaire of an event cannot be changed');
    END
    """

TRAINING_EVENTS_PUBLIC_TOKEN_IMMUTABLE: Final = """
    CREATE TRIGGER trg_training_events_public_token_immutable
    BEFORE UPDATE OF public_token ON training_events
    WHEN NEW.public_token IS NOT OLD.public_token
    BEGIN
        SELECT RAISE(ABORT, 'the public token of an event cannot be changed');
    END
    """  # noqa: S105 (trigger SQL, not a password)

PUBLISHED_QUESTIONS_IMMUTABLE: Final = """
    CREATE TRIGGER trg_published_questions_immutable
    BEFORE UPDATE ON published_questions
    WHEN NEW.id IS NOT OLD.id
        OR NEW.event_id IS NOT OLD.event_id
        OR NEW.element_id IS NOT OLD.element_id
        OR NEW.question_type IS NOT OLD.question_type
        OR NEW.position IS NOT OLD.position
        OR NEW.question_key IS NOT OLD.question_key
        OR NEW.question_version IS NOT OLD.question_version
        OR (NEW.question_template_id IS NOT OLD.question_template_id AND NEW.question_template_id IS NOT NULL)
    BEGIN
        SELECT RAISE(ABORT, 'published questions cannot be changed');
    END
    """

PUBLISHED_QUESTIONS_NOT_DELETABLE: Final = """
    CREATE TRIGGER trg_published_questions_not_deletable
    BEFORE DELETE ON published_questions
    WHEN EXISTS (SELECT 1 FROM training_events WHERE id = OLD.event_id)
    BEGIN
        SELECT RAISE(ABORT, 'published questions are deleted only with their event');
    END
    """

PUBLISHED_QUESTIONS_MATCH_SNAPSHOT: Final = """
    CREATE TRIGGER trg_published_questions_match_snapshot
    BEFORE INSERT ON published_questions
    WHEN NOT EXISTS (
        SELECT 1
        FROM training_events AS event, json_each(event.published_questionnaire, '$.elements') AS element
        WHERE event.id = NEW.event_id
            AND element.key = NEW.position
            AND json_extract(element.value, '$.id') = NEW.element_id
            AND json_extract(element.value, '$.type') = NEW.question_type
    )
    BEGIN
        SELECT RAISE(ABORT, 'published questions must match the published questionnaire of their event');
    END
    """

FEEDBACK_SUBMISSIONS_EVENT_PUBLISHED: Final = """
    CREATE TRIGGER trg_feedback_submissions_event_published
    BEFORE INSERT ON feedback_submissions
    WHEN (SELECT status FROM training_events WHERE id = NEW.event_id) <> 'published'
    BEGIN
        SELECT RAISE(ABORT, 'feedback is accepted only for published events');
    END
    """

# The triggers on `training_events` itself.
TRAINING_EVENTS_TRIGGERS: Final = (
    TRAINING_EVENTS_PUBLISHED_QUESTIONNAIRE_IMMUTABLE,
    TRAINING_EVENTS_PUBLIC_TOKEN_IMMUTABLE,
)
# The triggers on `published_questions` itself.
PUBLISHED_QUESTIONS_TRIGGERS: Final = (
    PUBLISHED_QUESTIONS_IMMUTABLE,
    PUBLISHED_QUESTIONS_NOT_DELETABLE,
    PUBLISHED_QUESTIONS_MATCH_SNAPSHOT,
)
# The triggers of other tables whose body refers to `training_events`.
TRIGGERS_REFERRING_TO_TRAINING_EVENTS: Final = (
    PUBLISHED_QUESTIONS_NOT_DELETABLE,
    PUBLISHED_QUESTIONS_MATCH_SNAPSHOT,
    FEEDBACK_SUBMISSIONS_EVENT_PUBLISHED,
)
ALL_TRIGGERS: Final = (
    *TRAINING_EVENTS_TRIGGERS,
    PUBLISHED_QUESTIONS_IMMUTABLE,
    *TRIGGERS_REFERRING_TO_TRAINING_EVENTS,
)


def trigger_name(sql: str) -> str:
    """The name in a `CREATE TRIGGER <name> ...` statement."""
    words: Final = sql.split()
    if words[:2] != ["CREATE", "TRIGGER"]:
        message: Final = f"not a CREATE TRIGGER statement: {sql!r}"
        raise ValueError(message)
    return words[2]


def drop_triggers(op: _Operations, triggers: Iterable[str]) -> None:
    """Drop the given triggers (their `CREATE TRIGGER` SQL), if they exist."""
    for sql in triggers:
        _ = op.execute(f"DROP TRIGGER IF EXISTS {trigger_name(sql)}")


def create_triggers(op: _Operations, triggers: Iterable[str]) -> None:
    """Create the given triggers."""
    for sql in triggers:
        _ = op.execute(sql)


@contextmanager
def rebuilding_training_events(op: _Operations) -> Generator[None]:
    """Keep all triggers across a batch-mode rebuild of `training_events` in the block.

    Drops the triggers of other tables that refer to `training_events` (so
    the batch rename does not fail on them) and the table's own triggers;
    afterwards creates all of them again with the current SQL.
    """
    drop_triggers(op, (*TRIGGERS_REFERRING_TO_TRAINING_EVENTS, *TRAINING_EVENTS_TRIGGERS))
    yield
    create_triggers(op, (*TRAINING_EVENTS_TRIGGERS, *TRIGGERS_REFERRING_TO_TRAINING_EVENTS))


@contextmanager
def rebuilding_published_questions(op: _Operations) -> Generator[None]:
    """Keep the triggers of `published_questions` across a batch-mode rebuild of it in the block.

    No trigger of another table refers to `published_questions`; the
    table's own triggers disappear with the old table and are created again.
    """
    drop_triggers(op, PUBLISHED_QUESTIONS_TRIGGERS)
    yield
    create_triggers(op, PUBLISHED_QUESTIONS_TRIGGERS)
