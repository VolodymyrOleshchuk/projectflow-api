"""Task status change history persistence model."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class TaskStatusHistory(Base):
    """Store changes to task statuses."""

    __tablename__ = "task_status_history"
    __table_args__ = (
        CheckConstraint(
            "old_status IN ('todo', 'in_progress', 'review', 'done')",
            name="ck_task_status_history_old_status",
        ),
        CheckConstraint(
            "new_status IN ('todo', 'in_progress', 'review', 'done')",
            name="ck_task_status_history_new_status",
        ),
        CheckConstraint(
            "old_status != new_status",
            name="ck_task_status_history_status_changed",
        ),
        Index(
            "ix_task_status_history_task_changed_at",
            "task_id",
            "changed_at",
            "id",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)

    task_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "tasks.id",
            name="fk_task_status_history_task",
            ondelete="CASCADE",
        ),
        nullable=False,
    )

    old_status: Mapped[str] = mapped_column(String(20), nullable=False)
    new_status: Mapped[str] = mapped_column(String(20), nullable=False)

    changed_by: Mapped[UUID] = mapped_column(
        ForeignKey(
            "users.id",
            name="fk_task_status_history_user",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )

    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
