"""accept submissions only for published events

Revision ID: c41f8e2d7a90
Revises: b7e2c4a91d53
Create Date: 2026-11-28 20:00:00.000000

"""

from collections.abc import Sequence
from typing import Optional

from alembic import op

# Not part of the model metadata. Defense in depth behind `submit_feedback()`,
# which checks the status inside its write transaction: no code path can store
# feedback for a draft or a closed event. An unknown event gives a NULL status,
# so the comparison is not true and the foreign key reports the error instead.
# A later migration that recreates `feedback_submissions` must create this
# trigger again.
_PUBLISHED_ONLY_TRIGGER = """
    CREATE TRIGGER trg_feedback_submissions_event_published
    BEFORE INSERT ON feedback_submissions
    WHEN (SELECT status FROM training_events WHERE id = NEW.event_id) <> 'published'
    BEGIN
        SELECT RAISE(ABORT, 'feedback is accepted only for published events');
    END
    """

# revision identifiers, used by Alembic.
revision: str = "c41f8e2d7a90"
down_revision: Optional[str | Sequence[str]] = "b7e2c4a91d53"
branch_labels: Optional[str | Sequence[str]] = None
depends_on: Optional[str | Sequence[str]] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(_PUBLISHED_ONLY_TRIGGER)


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TRIGGER trg_feedback_submissions_event_published")
