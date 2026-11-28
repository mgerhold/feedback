"""create initial schema

Revision ID: 6ac7fe9526cb
Revises:
Create Date: 2026-11-28 16:03:31.440753

"""

from collections.abc import Sequence
from typing import Optional

import sqlalchemy as sa
from alembic import op

# These triggers are not part of the model metadata. A later migration that
# recreates `training_events` (SQLite batch mode) drops them and must create
# them again.
_IMMUTABILITY_TRIGGERS = (
    """
    CREATE TRIGGER trg_training_events_published_questionnaire_immutable
    BEFORE UPDATE OF published_questionnaire ON training_events
    WHEN OLD.published_questionnaire IS NOT NULL
        AND NEW.published_questionnaire IS NOT OLD.published_questionnaire
    BEGIN
        SELECT RAISE(ABORT, 'the published questionnaire of an event cannot be changed');
    END
    """,
    """
    CREATE TRIGGER trg_training_events_public_token_immutable
    BEFORE UPDATE OF public_token ON training_events
    WHEN NEW.public_token IS NOT OLD.public_token
    BEGIN
        SELECT RAISE(ABORT, 'the public token of an event cannot be changed');
    END
    """,
)

# revision identifiers, used by Alembic.
revision: str = "6ac7fe9526cb"
down_revision: Optional[str | Sequence[str]] = None
branch_labels: Optional[str | Sequence[str]] = None
depends_on: Optional[str | Sequence[str]] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "admin_users",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("preferred_language", sa.String(length=2), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("password_changed_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("preferred_language IN ('en', 'de')", name=op.f("ck_admin_users_preferred_language_valid")),
        sa.CheckConstraint("length(trim(username)) > 0", name=op.f("ck_admin_users_username_not_blank")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_users")),
        sa.UniqueConstraint("username", name=op.f("uq_admin_users_username")),
    )
    op.create_table(
        "question_templates",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column(
            "type",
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
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("is_builtin", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("key <> '' AND key NOT GLOB '*[^a-z0-9_]*'", name=op.f("ck_question_templates_key_format")),
        sa.CheckConstraint(
            "type IN ('rating_scale', 'bipolar_scale', 'single_choice', 'multiple_choice', 'free_text', "
            + "'rating_matrix')",
            name=op.f("ck_question_templates_type_valid"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_question_templates_version_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_question_templates")),
        sa.UniqueConstraint("key", "version", name=op.f("uq_question_templates_key_version")),
    )
    op.create_table(
        "questionnaire_templates",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("title_en", sa.String(length=200), nullable=True),
        sa.Column("title_de", sa.String(length=200), nullable=True),
        sa.Column("elements", sa.JSON(), nullable=False),
        sa.Column("is_builtin", sa.Boolean(), nullable=False),
        sa.Column("builtin_key", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "length(trim(coalesce(title_en, ''))) > 0 OR length(trim(coalesce(title_de, ''))) > 0",
            name=op.f("ck_questionnaire_templates_title_present"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_questionnaire_templates")),
        sa.UniqueConstraint("builtin_key", name=op.f("uq_questionnaire_templates_builtin_key")),
    )
    op.create_table(
        "training_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("public_token", sa.String(length=20), nullable=False),
        sa.Column(
            "status",
            sa.Enum("draft", "published", "closed", name="eventstatus", native_enum=False, length=16),
            nullable=False,
        ),
        sa.Column("draft_questionnaire", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("starts_on", sa.Date(), nullable=True),
        sa.Column("ends_on", sa.Date(), nullable=True),
        sa.Column("customer_name", sa.String(length=200), nullable=True),
        sa.Column("expected_participants", sa.Integer(), nullable=True),
        sa.Column("internal_notes", sa.Text(), nullable=True),
        sa.Column("questionnaire_template_id", sa.Integer(), nullable=True),
        sa.Column("published_questionnaire", sa.JSON(), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("closed_at", sa.DateTime(), nullable=True),
        sa.Column("notifications_enabled", sa.Boolean(), nullable=True),
        sa.Column("notification_interval_minutes", sa.Integer(), nullable=True),
        sa.Column("notification_recipients", sa.JSON(), nullable=True),
        sa.CheckConstraint(
            "length(public_token) = 20 AND public_token NOT GLOB '*[^0-9abcdefghjkmnpqrstvwxyz]*'",
            name=op.f("ck_training_events_public_token_format"),
        ),
        sa.CheckConstraint("slug <> '' AND slug NOT GLOB '*[^a-z0-9-]*'", name=op.f("ck_training_events_slug_format")),
        sa.CheckConstraint(
            "status <> 'closed' OR closed_at IS NOT NULL", name=op.f("ck_training_events_closed_has_timestamp")
        ),
        sa.CheckConstraint(
            "status = 'draft' OR (published_questionnaire IS NOT NULL AND published_at IS NOT NULL)",
            name=op.f("ck_training_events_published_has_snapshot"),
        ),
        sa.CheckConstraint("status IN ('draft', 'published', 'closed')", name=op.f("ck_training_events_status_valid")),
        sa.CheckConstraint(
            "ends_on IS NULL OR starts_on IS NULL OR ends_on >= starts_on",
            name=op.f("ck_training_events_dates_ordered"),
        ),
        sa.CheckConstraint(
            "expected_participants IS NULL OR expected_participants > 0",
            name=op.f("ck_training_events_expected_positive"),
        ),
        sa.CheckConstraint("length(trim(title)) > 0", name=op.f("ck_training_events_title_not_blank")),
        sa.CheckConstraint(
            "notification_interval_minutes IS NULL OR notification_interval_minutes > 0",
            name=op.f("ck_training_events_notification_interval_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["questionnaire_template_id"],
            ["questionnaire_templates.id"],
            name=op.f("fk_training_events_questionnaire_template_id_questionnaire_templates"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_events")),
        sa.UniqueConstraint("public_token", name=op.f("uq_training_events_public_token")),
    )
    with op.batch_alter_table("training_events", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_training_events_created_at"), ["created_at"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_training_events_questionnaire_template_id"), ["questionnaire_template_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_training_events_starts_on"), ["starts_on"], unique=False)
        batch_op.create_index(batch_op.f("ix_training_events_status"), ["status"], unique=False)

    for trigger in _IMMUTABILITY_TRIGGERS:
        op.execute(trigger)

    op.create_table(
        "feedback_submissions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("client_submission_id", sa.String(length=64), nullable=False),
        sa.Column("submitted_at", sa.DateTime(), nullable=False),
        sa.Column("answers", sa.JSON(), nullable=False),
        sa.CheckConstraint(
            "length(client_submission_id) BETWEEN 16 AND 64 AND client_submission_id NOT GLOB '*[^0-9A-Za-z_-]*'",
            name=op.f("ck_feedback_submissions_client_submission_id_format"),
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["training_events.id"],
            name=op.f("fk_feedback_submissions_event_id_training_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_feedback_submissions")),
        sa.UniqueConstraint(
            "event_id", "client_submission_id", name=op.f("uq_feedback_submissions_event_id_client_submission_id")
        ),
    )
    with op.batch_alter_table("feedback_submissions", schema=None) as batch_op:
        batch_op.create_index(
            "ix_feedback_submissions_event_id_submitted_at", ["event_id", "submitted_at"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_feedback_submissions_submitted_at"), ["submitted_at"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("feedback_submissions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_feedback_submissions_submitted_at"))
        batch_op.drop_index("ix_feedback_submissions_event_id_submitted_at")

    op.drop_table("feedback_submissions")
    op.execute("DROP TRIGGER trg_training_events_public_token_immutable")
    op.execute("DROP TRIGGER trg_training_events_published_questionnaire_immutable")
    with op.batch_alter_table("training_events", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_training_events_status"))
        batch_op.drop_index(batch_op.f("ix_training_events_starts_on"))
        batch_op.drop_index(batch_op.f("ix_training_events_questionnaire_template_id"))
        batch_op.drop_index(batch_op.f("ix_training_events_created_at"))

    op.drop_table("training_events")
    op.drop_table("questionnaire_templates")
    op.drop_table("question_templates")
    op.drop_table("admin_users")
