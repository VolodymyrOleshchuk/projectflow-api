"""Create workspace activity logs."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_create_activity_logs"
down_revision: str | None = "0007_create_task_status_history"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    """Create activity metadata with workspace-scoped chronological indexing."""
    op.create_table(
        "activity_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("actor_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("resource_type", sa.String(32), nullable=False),
        sa.Column("resource_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_activity_logs_workspace",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name="fk_activity_logs_actor",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_activity_logs_workspace_created_at_id",
        "activity_logs",
        ["workspace_id", "created_at", "id"],
    )


def downgrade() -> None:
    """Remove activity logs without changing business resources."""
    op.drop_index(
        "ix_activity_logs_workspace_created_at_id",
        table_name="activity_logs",
    )
    op.drop_table("activity_logs")
