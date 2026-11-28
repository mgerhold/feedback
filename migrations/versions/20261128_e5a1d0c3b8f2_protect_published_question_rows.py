"""protect published question rows

Revision ID: e5a1d0c3b8f2
Revises: 8c45cc2e3a94
Create Date: 2026-11-28 22:00:00.000000

"""

from collections.abc import Sequence
from typing import Optional

from alembic import op

# Not part of the model metadata (the current SQL lives in
# `migrations/triggers.py`). Rows of `published_questions` are written once,
# by `publish_event()`, in the transaction that sets the snapshot.
#
# Deleting a row is allowed only while its event no longer exists: the
# foreign key's ON DELETE CASCADE deletes the rows after the event row, so
# deleting an event keeps working.
_NOT_DELETABLE_TRIGGER = """
    CREATE TRIGGER trg_published_questions_not_deletable
    BEFORE DELETE ON published_questions
    WHEN EXISTS (SELECT 1 FROM training_events WHERE id = OLD.event_id)
    BEGIN
        SELECT RAISE(ABORT, 'published questions are deleted only with their event');
    END
    """

# A new row must describe a question of the event's published snapshot: the
# element at index `position` has this id and type. `publish_event()` sets
# the snapshot before it inserts the rows, so publishing passes; a draft has
# no snapshot, so it gets no rows. With the unique (event_id, element_id)
# constraint and the snapshot being immutable, no foreign or duplicate rows
# can be added to a published event later.
_MATCH_SNAPSHOT_TRIGGER = """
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

# revision identifiers, used by Alembic.
revision: str = "e5a1d0c3b8f2"
down_revision: Optional[str | Sequence[str]] = "8c45cc2e3a94"
branch_labels: Optional[str | Sequence[str]] = None
depends_on: Optional[str | Sequence[str]] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(_NOT_DELETABLE_TRIGGER)
    op.execute(_MATCH_SNAPSHOT_TRIGGER)


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TRIGGER trg_published_questions_match_snapshot")
    op.execute("DROP TRIGGER trg_published_questions_not_deletable")
