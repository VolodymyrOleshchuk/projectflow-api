"""Workspace activity metadata persistence model."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ActivityLog(Base):
    """Keep business activity identifiers without storing resource content."""

    __tablename__ = "activity_logs"
    __table_args__ = (
        Index(
            "ix_activity_logs_workspace_created_at_id",
            "workspace_id",
            "created_at",
            "id",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "workspaces.id",
            name="fk_activity_logs_workspace",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    actor_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "users.id",
            name="fk_activity_logs_actor",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # No resource foreign key: deletion activities must outlive their resource.
    resource_id: Mapped[UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
