"""Project assignment association model."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import (
    DateTime,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ProjectMember(Base):
    """Assign a workspace member to one project without a separate role."""

    __tablename__ = "project_members"
    __table_args__ = (
        PrimaryKeyConstraint(
            "project_id",
            "user_id",
            name="pk_project_members",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "project_id"],
            ["projects.workspace_id", "projects.id"],
            name="fk_project_members_project_workspace",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "user_id"],
            ["workspace_members.workspace_id", "workspace_members.user_id"],
            name="fk_project_members_workspace_member",
            ondelete="CASCADE",
        ),
        Index(
            "ix_project_members_workspace_project",
            "workspace_id",
            "project_id",
        ),
        Index(
            "ix_project_members_workspace_user",
            "workspace_id",
            "user_id",
        ),
    )

    project_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    user_id: Mapped[UUID] = mapped_column(primary_key=True, nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
