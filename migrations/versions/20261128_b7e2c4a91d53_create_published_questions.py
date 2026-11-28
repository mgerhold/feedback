"""create published questions

Revision ID: b7e2c4a91d53
Revises: 3315999f7e09
Create Date: 2026-11-28 18:00:00.000000

"""

from collections.abc import Sequence
from typing import Optional

import sqlalchemy as sa
from alembic import op

# Not part of the model metadata. The rows of a published questionnaire never
# change; only deleting the library question may clear `question_template_id`
# (ON DELETE SET NULL). A later migration that recreates `published_questions`
# must create this trigger again.
_IMMUTABILITY_TRIGGER = """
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

# revision identifiers, used by Alembic.
revision: str = "b7e2c4a91d53"
down_revision: Optional[str | Sequence[str]] = "3315999f7e09"
branch_labels: Optional[str | Sequence[str]] = None
depends_on: Optional[str | Sequence[str]] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "published_questions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("element_id", sa.String(length=32), nullable=False),
        sa.Column(
            "question_type",
            sa.Enum(
                "rating_scale",
                "bipolar_scale",
                "single_choice",
                "multiple_choice",
                "free_text",
                "rating_matrix",
                name="questiontype",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("question_key", sa.String(length=64), nullable=True),
        sa.Column("question_version", sa.Integer(), nullable=True),
        sa.Column("question_template_id", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "(question_key IS NULL) = (question_version IS NULL)",
            name=op.f("ck_published_questions_key_and_version_together"),
        ),
        sa.CheckConstraint("position >= 0", name=op.f("ck_published_questions_position_not_negative")),
        sa.CheckConstraint(
            "question_type IN ('rating_scale', 'bipolar_scale', 'single_choice', 'multiple_choice', "
            + "'free_text', 'rating_matrix')",
            name=op.f("ck_published_questions_question_type_valid"),
        ),
        sa.CheckConstraint(
            "question_version IS NULL OR question_version >= 1",
            name=op.f("ck_published_questions_version_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["training_events.id"],
            name=op.f("fk_published_questions_event_id_training_events"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["question_template_id"],
            ["question_templates.id"],
            name=op.f("fk_published_questions_question_template_id_question_templates"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_published_questions")),
        sa.UniqueConstraint("event_id", "element_id", name=op.f("uq_published_questions_event_id_element_id")),
    )
    with op.batch_alter_table("published_questions", schema=None) as batch_op:
        batch_op.create_index(
            "ix_published_questions_question_key_question_version",
            ["question_key", "question_version"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_published_questions_question_template_id"),
            ["question_template_id"],
            unique=False,
        )
    op.execute(_IMMUTABILITY_TRIGGER)


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TRIGGER trg_published_questions_immutable")
    with op.batch_alter_table("published_questions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_published_questions_question_template_id"))
        batch_op.drop_index("ix_published_questions_question_key_question_version")

    op.drop_table("published_questions")
