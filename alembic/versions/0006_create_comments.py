"""Create task comments."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0006_create_comments"
down_revision: str | None = "0005_create_tasks"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    """Create plain-text comments with historical-author constraints."""
    op.create_table(
        "comments",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("task_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("author_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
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
            "content ~ '[^[:space:]]'",
            name="ck_comments_content_nonempty",
        ),
        sa.CheckConstraint(
            "length(content) <= 5000",
            name="ck_comments_content_length",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name="fk_comments_task",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["author_id"],
            ["users.id"],
            name="fk_comments_author_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_comments_task_created_at_id",
        "comments",
        ["task_id", "created_at", "id"],
    )
    op.create_index(
        "ix_comments_author_id",
        "comments",
        ["author_id"],
    )


def downgrade() -> None:
    """Drop comment indexes and table without changing parent records."""
    op.drop_index("ix_comments_author_id", table_name="comments")
    op.drop_index("ix_comments_task_created_at_id", table_name="comments")
    op.drop_table("comments")
