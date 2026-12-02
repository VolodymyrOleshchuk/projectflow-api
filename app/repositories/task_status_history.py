"""Database operations for task status history."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.task_status_history import TaskStatusHistory


class TaskStatusHistoryRepository:
    """Store and retrieve task status changes."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, history: TaskStatusHistory) -> TaskStatusHistory:
        self.session.add(history)
        self.session.flush()
        return history

    def list_for_task(
        self,
        task_id: UUID,
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[TaskStatusHistory], int]:
        statement = (
            select(TaskStatusHistory)
            .where(TaskStatusHistory.task_id == task_id)
            .order_by(
                TaskStatusHistory.changed_at.desc(),
                TaskStatusHistory.id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )

        count_statement = (
            select(func.count())
            .select_from(TaskStatusHistory)
            .where(TaskStatusHistory.task_id == task_id)
        )

        history = list(self.session.scalars(statement).all())
        total = self.session.scalar(count_statement) or 0

        return history, total
