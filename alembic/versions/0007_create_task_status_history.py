"""Create task status change history."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0007_create_task_status_history"
down_revision: str | None = "0006_create_comments"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    """Create the task status history table."""
    op.create_table(
        "task_status_history",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("task_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("old_status", sa.String(20), nullable=False),
        sa.Column("new_status", sa.String(20), nullable=False),
        sa.Column("changed_by", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "changed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "old_status IN ('todo', 'in_progress', 'review', 'done')",
            name="ck_task_status_history_old_status",
        ),
        sa.CheckConstraint(
            "new_status IN ('todo', 'in_progress', 'review', 'done')",
            name="ck_task_status_history_new_status",
        ),
        sa.CheckConstraint(
            "old_status != new_status",
            name="ck_task_status_history_status_changed",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name="fk_task_status_history_task",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["changed_by"],
            ["users.id"],
            name="fk_task_status_history_user",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_task_status_history_task_changed_at",
        "task_status_history",
        ["task_id", "changed_at", "id"],
    )


def downgrade() -> None:
    """Remove task status history without changing tasks."""
    op.drop_index(
        "ix_task_status_history_task_changed_at",
        table_name="task_status_history",
    )
    op.drop_table("task_status_history")
