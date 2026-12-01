"""Create workspace- and project-scoped tasks."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_create_tasks"
down_revision: str | None = "0004_create_projects"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    """Create tasks with scoped project references and constrained values."""
    op.create_table(
        "tasks",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("project_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'todo'"),
            nullable=False,
        ),
        sa.Column(
            "priority",
            sa.String(length=20),
            server_default=sa.text("'medium'"),
            nullable=False,
        ),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("assigned_to", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('todo', 'in_progress', 'review', 'done')",
            name="ck_tasks_status",
        ),
        sa.CheckConstraint(
            "priority IN ('low', 'medium', 'high', 'urgent')",
            name="ck_tasks_priority",
        ),
        sa.CheckConstraint(
            "length(btrim(title)) > 0",
            name="ck_tasks_title_nonempty",
        ),
        sa.CheckConstraint(
            "description IS NULL OR length(description) <= 5000",
            name="ck_tasks_description_length",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "project_id"],
            ["projects.workspace_id", "projects.id"],
            name="fk_tasks_project_workspace",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assigned_to"],
            ["users.id"],
            name="fk_tasks_assigned_to_users",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_tasks_created_by_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_tasks_workspace_project_created_at_id",
        "tasks",
        ["workspace_id", "project_id", "created_at", "id"],
    )
    op.create_index(
        "ix_tasks_workspace_project_status",
        "tasks",
        ["workspace_id", "project_id", "status"],
    )
    op.create_index(
        "ix_tasks_workspace_project_priority",
        "tasks",
        ["workspace_id", "project_id", "priority"],
    )
    op.create_index(
        "ix_tasks_workspace_project_due_date",
        "tasks",
        ["workspace_id", "project_id", "due_date"],
    )
    op.create_index(
        "ix_tasks_workspace_assigned_to",
        "tasks",
        ["workspace_id", "assigned_to"],
    )
    op.create_index("ix_tasks_created_by", "tasks", ["created_by"])


def downgrade() -> None:
    """Drop the task table and its supporting indexes."""
    op.drop_index("ix_tasks_created_by", table_name="tasks")
    op.drop_index("ix_tasks_workspace_assigned_to", table_name="tasks")
    op.drop_index("ix_tasks_workspace_project_due_date", table_name="tasks")
    op.drop_index("ix_tasks_workspace_project_priority", table_name="tasks")
    op.drop_index("ix_tasks_workspace_project_status", table_name="tasks")
    op.drop_index(
        "ix_tasks_workspace_project_created_at_id",
        table_name="tasks",
    )
    op.drop_table("tasks")
