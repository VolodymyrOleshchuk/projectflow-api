"""Workspace persistence model."""

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.project import Project
    from app.models.user import User
    from app.models.workspace_member import WorkspaceMember


class Workspace(Base):
    """A collaboration space whose authoritative owner is a membership role."""

    __tablename__ = "workspaces"
    __table_args__ = (
        CheckConstraint(
            "length(btrim(name)) > 0",
            name="ck_workspaces_name_nonempty",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[UUID] = mapped_column(
        ForeignKey(
            "users.id",
            name="fk_workspaces_created_by_users",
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
    creator: Mapped["User"] = relationship(
        back_populates="created_workspaces",
        foreign_keys=[created_by],
    )
    members: Mapped[list["WorkspaceMember"]] = relationship(
        back_populates="workspace",
        passive_deletes="all",
    )
    projects: Mapped[list["Project"]] = relationship(
        back_populates="workspace",
        passive_deletes="all",
    )
