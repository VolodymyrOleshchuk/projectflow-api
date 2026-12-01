"""Database access for workspace- and project-scoped tasks."""

from uuid import UUID

from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import Session

from app.models.project_member import ProjectMember
from app.models.task import Task


class TaskRepository:
    """Task persistence, scoped reads, and assignment cleanup queries."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, task: Task) -> Task:
        """Insert a task inside the caller's transaction."""
        self.session.add(task)
        self.session.flush()
        return task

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
    ) -> tuple[list[Task], int]:
        """Return a stable page and count within one workspace project."""
        conditions = (
            Task.workspace_id == workspace_id,
            Task.project_id == project_id,
        )
        total = self.session.scalar(select(func.count(Task.id)).where(*conditions))
        statement = (
            select(Task)
            .where(*conditions)
            .order_by(Task.created_at.desc(), Task.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(self.session.scalars(statement)), total or 0

    def unassign_user_from_workspace(
        self,
        workspace_id: UUID,
        user_id: UUID,
    ) -> None:
        """Clear assignments in one workspace when membership is removed."""
        statement = (
            update(Task)
            .where(
                Task.workspace_id == workspace_id,
                Task.assigned_to == user_id,
            )
            .values(assigned_to=None, updated_at=func.now())
            .execution_options(synchronize_session=False)
        )
        self.session.execute(statement)

    def unassign_user_from_project(
        self,
        workspace_id: UUID,
        project_id: UUID,
        user_id: UUID,
    ) -> None:
        """Clear assignments in one project when its membership is removed."""
        statement = (
            update(Task)
            .where(
                Task.workspace_id == workspace_id,
                Task.project_id == project_id,
                Task.assigned_to == user_id,
            )
            .values(assigned_to=None, updated_at=func.now())
            .execution_options(synchronize_session=False)
        )
        self.session.execute(statement)

    def unassign_user_without_project_access(
        self,
        workspace_id: UUID,
        user_id: UUID,
    ) -> None:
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
            .execution_options(synchronize_session=False)
        )
        self.session.execute(statement)
