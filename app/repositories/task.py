"""Database access for workspace- and project-scoped tasks."""

from typing import Any
from uuid import UUID

from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import InstrumentedAttribute

from app.models.project_member import ProjectMember
from app.models.task import Task
from app.repositories.search import literal_contains_pattern
from app.schemas.common import SortOrder
from app.schemas.task import TaskPriority, TaskSortBy, TaskStatus


class TaskRepository:
    """Task persistence, scoped reads, and assignment cleanup queries."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, task: Task) -> Task:
        """Insert a task inside the caller's transaction."""
        self.session.add(task)
        self.session.flush()
        return task

    def get_by_id(self, task_id: UUID) -> Task | None:
        """Background callers must recheck current recipient access before use."""
        return self.session.scalar(select(Task).where(Task.id == task_id))

    def get_for_project(
        self,
        workspace_id: UUID,
        project_id: UUID,
        task_id: UUID,
        *,
        for_update: bool = False,
    ) -> Task | None:
        """Load a task only through its complete workspace/project scope."""
        statement = select(Task).where(
            Task.workspace_id == workspace_id,
            Task.project_id == project_id,
            Task.id == task_id,
        )
        if for_update:
            statement = statement.with_for_update(of=Task)
        return self.session.scalar(statement)

    def list_for_project(
        self,
        workspace_id: UUID,
        project_id: UUID,
        *,
        limit: int,
        offset: int,
        status: TaskStatus | None = None,
        priority: TaskPriority | None = None,
        search: str | None = None,
        assigned_to: UUID | None = None,
        sort_by: TaskSortBy = "created_at",
        sort_order: SortOrder = "desc",
    ) -> tuple[list[Task], int]:
        """Return a stable page and count within one workspace project."""
        conditions = [
            Task.workspace_id == workspace_id,
            Task.project_id == project_id,
        ]
        if status is not None:
            conditions.append(Task.status == status)
        if priority is not None:
            conditions.append(Task.priority == priority)
        if search is not None:
            conditions.append(
                Task.title.ilike(
                    literal_contains_pattern(search),
                    escape="!",
                )
            )
        if assigned_to is not None:
            conditions.append(Task.assigned_to == assigned_to)

        total = self.session.scalar(select(func.count(Task.id)).where(*conditions))
        sort_columns: dict[TaskSortBy, InstrumentedAttribute[Any]] = {
            "created_at": Task.created_at,
            "due_date": Task.due_date,
        }
        sort_column = sort_columns[sort_by]
        primary_order = sort_column.asc() if sort_order == "asc" else sort_column.desc()
        if sort_by == "due_date":
            primary_order = primary_order.nulls_last()
        tie_breaker = Task.id.asc() if sort_order == "asc" else Task.id.desc()
        statement = (
            select(Task)
            .where(*conditions)
            .order_by(primary_order, tie_breaker)
            .limit(limit)
            .offset(offset)
        )
        return list(self.session.scalars(statement)), total or 0

    def unassign_user_from_workspace(
        self,
        workspace_id: UUID,
        user_id: UUID,
    ) -> list[UUID]:
        """Clear assignments in one workspace when membership is removed."""
        statement = (
            update(Task)
            .where(
                Task.workspace_id == workspace_id,
                Task.assigned_to == user_id,
            )
            .values(assigned_to=None, updated_at=func.now())
            .returning(Task.id)
            .execution_options(synchronize_session=False)
        )
        return list(self.session.scalars(statement))

    def unassign_user_from_project(
        self,
        workspace_id: UUID,
        project_id: UUID,
        user_id: UUID,
    ) -> list[UUID]:
        """Clear assignments in one project when its membership is removed."""
        statement = (
            update(Task)
            .where(
                Task.workspace_id == workspace_id,
                Task.project_id == project_id,
                Task.assigned_to == user_id,
            )
            .values(assigned_to=None, updated_at=func.now())
            .returning(Task.id)
            .execution_options(synchronize_session=False)
        )
        return list(self.session.scalars(statement))

    def unassign_user_without_project_access(
        self,
        workspace_id: UUID,
        user_id: UUID,
    ) -> list[UUID]:
        """Clear assignments lacking explicit access after a role demotion."""
        project_access = exists().where(
            ProjectMember.workspace_id == Task.workspace_id,
            ProjectMember.project_id == Task.project_id,
            ProjectMember.user_id == user_id,
        )
        statement = (
            update(Task)
            .where(
                Task.workspace_id == workspace_id,
                Task.assigned_to == user_id,
                ~project_access,
            )
            .values(assigned_to=None, updated_at=func.now())
            .returning(Task.id)
            .execution_options(synchronize_session=False)
        )
        return list(self.session.scalars(statement))
