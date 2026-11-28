"""create notification tables

Revision ID: 8c45cc2e3a94
Revises: c41f8e2d7a90
Create Date: 2026-11-28 21:00:00.000000

"""

from collections.abc import Sequence
from typing import Optional

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8c45cc2e3a94"
down_revision: Optional[str | Sequence[str]] = "c41f8e2d7a90"
branch_labels: Optional[str | Sequence[str]] = None
depends_on: Optional[str | Sequence[str]] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "notification_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=True),
        sa.Column("interval_minutes", sa.Integer(), nullable=True),
        sa.Column("recipients", sa.JSON(), nullable=True),
        sa.CheckConstraint("id = 1", name=op.f("ck_notification_settings_single_row")),
        sa.CheckConstraint(
            "interval_minutes IS NULL OR interval_minutes > 0", name=op.f("ck_notification_settings_interval_positive")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notification_settings")),
    )
    op.create_table(
        "notification_batches",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "open", "queued", "sending", "delivered", "skipped", name="batchstatus", native_enum=False, length=16
            ),
            nullable=False,
        ),
        sa.Column("window_start", sa.DateTime(), nullable=False),
        sa.Column("deadline", sa.DateTime(), nullable=False),
        sa.Column("first_submission_id", sa.Integer(), nullable=False),
        sa.Column("last_submission_id", sa.Integer(), nullable=False),
        sa.Column("submission_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.String(length=300), nullable=True),
        sa.Column("delivered_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status <> 'delivered' OR delivered_at IS NOT NULL",
            name=op.f("ck_notification_batches_delivered_has_timestamp"),
        ),
        sa.CheckConstraint(
            "status <> 'queued' OR next_attempt_at IS NOT NULL",
            name=op.f("ck_notification_batches_queued_has_next_attempt"),
        ),
        sa.CheckConstraint(
            "status <> 'sending' OR lease_expires_at IS NOT NULL",
            name=op.f("ck_notification_batches_sending_has_lease"),
        ),
        sa.CheckConstraint(
            "status IN ('open', 'queued', 'sending', 'delivered', 'skipped')",
            name=op.f("ck_notification_batches_status_valid"),
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_notification_batches_attempts_not_negative")),
        sa.CheckConstraint("deadline >= window_start", name=op.f("ck_notification_batches_deadline_after_start")),
        sa.CheckConstraint(
            "last_submission_id >= first_submission_id", name=op.f("ck_notification_batches_id_range_ordered")
        ),
        sa.CheckConstraint("submission_count > 0", name=op.f("ck_notification_batches_count_positive")),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["training_events.id"],
            name=op.f("fk_notification_batches_event_id_training_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notification_batches")),
    )
    with op.batch_alter_table("notification_batches", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_notification_batches_event_id"), ["event_id"], unique=False)
        batch_op.create_index(
            "ix_notification_batches_status_next_attempt_at", ["status", "next_attempt_at"], unique=False
        )
        batch_op.create_index(
            "uq_notification_batches_open_event", ["event_id"], unique=True, sqlite_where=sa.text("status = 'open'")
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("notification_batches", schema=None) as batch_op:
        batch_op.drop_index("uq_notification_batches_open_event", sqlite_where=sa.text("status = 'open'"))
        batch_op.drop_index("ix_notification_batches_status_next_attempt_at")
        batch_op.drop_index(batch_op.f("ix_notification_batches_event_id"))

    op.drop_table("notification_batches")
    op.drop_table("notification_settings")
