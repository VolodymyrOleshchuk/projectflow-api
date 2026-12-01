"""Create projects and workspace-scoped project assignments."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_create_projects"
down_revision: str | None = "0003_create_workspaces"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    """Create projects and enforce workspace-consistent project assignments."""
    op.create_table(
        "projects",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'planning'"),
            nullable=False,
        ),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("deadline", sa.Date(), nullable=True),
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
            "status IN ('planning', 'active', 'completed', 'archived')",
            name="ck_projects_status",
        ),
        sa.CheckConstraint(
            "length(btrim(name)) > 0",
            name="ck_projects_name_nonempty",
        ),
        sa.CheckConstraint(
            "description IS NULL OR length(description) <= 5000",
            name="ck_projects_description_length",
        ),
        sa.CheckConstraint(
            "deadline IS NULL OR start_date IS NULL OR deadline >= start_date",
            name="ck_projects_date_range",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_projects_workspace",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_projects_created_by_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "workspace_id",
            "id",
            name="uq_projects_workspace_id_id",
        ),
    )
    op.create_index(
        "ix_projects_workspace_created_at",
        "projects",
        ["workspace_id", "created_at", "id"],
    )
    op.create_index(
        "ix_projects_workspace_status",
        "projects",
        ["workspace_id", "status"],
    )
    op.create_index(
        "ix_projects_workspace_deadline",
        "projects",
        ["workspace_id", "deadline", "id"],
    )
    op.create_index("ix_projects_created_by", "projects", ["created_by"])

    op.create_table(
        "project_members",
        sa.Column("project_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "assigned_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "project_id"],
            ["projects.workspace_id", "projects.id"],
            name="fk_project_members_project_workspace",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "user_id"],
            ["workspace_members.workspace_id", "workspace_members.user_id"],
            name="fk_project_members_workspace_member",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "project_id",
            "user_id",
            name="pk_project_members",
        ),
    )
    op.create_index(
        "ix_project_members_workspace_project",
        "project_members",
        ["workspace_id", "project_id"],
    )
    op.create_index(
        "ix_project_members_workspace_user",
        "project_members",
        ["workspace_id", "user_id"],
    )


def downgrade() -> None:
    """Remove assignments before their referenced projects."""
    op.drop_index(
        "ix_project_members_workspace_user",
        table_name="project_members",
    )
    op.drop_index(
        "ix_project_members_workspace_project",
        table_name="project_members",
    )
    op.drop_table("project_members")
    op.drop_index("ix_projects_created_by", table_name="projects")
    op.drop_index(
        "ix_projects_workspace_deadline",
        table_name="projects",
    )
    op.drop_index(
        "ix_projects_workspace_status",
        table_name="projects",
    )
    op.drop_index(
        "ix_projects_workspace_created_at",
        table_name="projects",
    )
    op.drop_table("projects")
