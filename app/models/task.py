"""Task persistence model."""

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.comment import Comment
    from app.models.project import Project
    from app.models.user import User


class Task(Base):
    """A unit of work scoped to one workspace project."""

    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('todo', 'in_progress', 'review', 'done')",
            name="ck_tasks_status",
        ),
        CheckConstraint(
            "priority IN ('low', 'medium', 'high', 'urgent')",
            name="ck_tasks_priority",
        ),
        CheckConstraint(
            "length(btrim(title)) > 0",
            name="ck_tasks_title_nonempty",
        ),
        CheckConstraint(
            "description IS NULL OR length(description) <= 5000",
            name="ck_tasks_description_length",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "project_id"],
            ["projects.workspace_id", "projects.id"],
            name="fk_tasks_project_workspace",
            ondelete="CASCADE",
        ),
        Index(
            "ix_tasks_workspace_project_created_at_id",
            "workspace_id",
            "project_id",
            "created_at",
            "id",
        ),
        Index(
            "ix_tasks_workspace_project_status",
            "workspace_id",
            "project_id",
            "status",
        ),
        Index(
            "ix_tasks_workspace_project_priority",
            "workspace_id",
            "project_id",
            "priority",
        ),
        Index(
            "ix_tasks_workspace_project_due_date",
            "workspace_id",
            "project_id",
            "due_date",
        ),
        Index("ix_tasks_workspace_assigned_to", "workspace_id", "assigned_to"),
        Index("ix_tasks_created_by", "created_by"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    project_id: Mapped[UUID] = mapped_column(nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="todo",
        server_default="todo",
    )
    priority: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="medium",
        server_default="medium",
    )
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    assigned_to: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "users.id",
            name="fk_tasks_assigned_to_users",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    created_by: Mapped[UUID] = mapped_column(
        ForeignKey(
            "users.id",
            name="fk_tasks_created_by_users",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        server_default=func.now(),
    )

    project: Mapped["Project"] = relationship(back_populates="tasks")
    comments: Mapped[list["Comment"]] = relationship(
        back_populates="task",
        passive_deletes="all",
    )
    assignee: Mapped["User | None"] = relationship(
        back_populates="assigned_tasks",
        foreign_keys=[assigned_to],
    )
    creator: Mapped["User"] = relationship(
        back_populates="created_tasks",
        foreign_keys=[created_by],
    )
