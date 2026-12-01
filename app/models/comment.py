"""Comment persistence model."""

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.task import Task
    from app.models.user import User


class Comment(Base):
    """Plain-text comment authored on one task."""

    __tablename__ = "comments"
    __table_args__ = (
        CheckConstraint(
            "content ~ '[^[:space:]]'",
            name="ck_comments_content_nonempty",
        ),
        CheckConstraint(
            "length(content) <= 5000",
            name="ck_comments_content_length",
        ),
        Index(
            "ix_comments_task_created_at_id",
            "task_id",
            "created_at",
            "id",
        ),
        Index("ix_comments_author_id", "author_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    task_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "tasks.id",
            name="fk_comments_task",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    author_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "users.id",
            name="fk_comments_author_users",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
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

    task: Mapped["Task"] = relationship(back_populates="comments")
    author: Mapped["User"] = relationship(
        back_populates="authored_comments",
        foreign_keys=[author_id],
    )
