"""Project persistence model."""

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.task import Task
    from app.models.user import User
    from app.models.workspace import Workspace


class Project(Base):
    """A project scoped to a workspace."""

    __tablename__ = "projects"
    __table_args__ = (
        CheckConstraint(
            "status IN ('planning', 'active', 'completed', 'archived')",
            name="ck_projects_status",
        ),
        CheckConstraint(
            "length(btrim(name)) > 0",
            name="ck_projects_name_nonempty",
        ),
        CheckConstraint(
            "description IS NULL OR length(description) <= 5000",
            name="ck_projects_description_length",
        ),
        CheckConstraint(
            "deadline IS NULL OR start_date IS NULL OR deadline >= start_date",
            name="ck_projects_date_range",
        ),
        UniqueConstraint(
            "workspace_id",
            "id",
            name="uq_projects_workspace_id_id",
        ),
        Index(
            "ix_projects_workspace_created_at",
            "workspace_id",
            "created_at",
            "id",
        ),
        Index("ix_projects_workspace_status", "workspace_id", "status"),
        Index(
            "ix_projects_workspace_deadline",
            "workspace_id",
            "deadline",
            "id",
        ),
        Index("ix_projects_created_by", "created_by"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "workspaces.id",
            name="fk_projects_workspace",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    created_by: Mapped[UUID] = mapped_column(
        ForeignKey(
            "users.id",
            name="fk_projects_created_by_users",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="planning",
        server_default="planning",
    )
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    deadline: Mapped[date | None] = mapped_column(Date, nullable=True)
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

    workspace: Mapped["Workspace"] = relationship(back_populates="projects")
    creator: Mapped["User"] = relationship(back_populates="created_projects")
    tasks: Mapped[list["Task"]] = relationship(
        back_populates="project",
        passive_deletes="all",
    )
