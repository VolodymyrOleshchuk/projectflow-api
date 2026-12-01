"""Reusable task-level authorization within a workspace project."""

from uuid import UUID

from sqlalchemy.orm import Session

from app.core.exceptions import ApplicationError
from app.models.task import Task
from app.repositories.project import ProjectRepository
from app.repositories.task import TaskRepository
from app.services.project_access import (
    project_not_found,
    require_project_access,
)


def task_not_found() -> ApplicationError:
    """Hide missing and out-of-scope task identifiers uniformly."""
    return ApplicationError(
        status_code=404,
        code="TASK_NOT_FOUND",
        message="Task was not found",
    )


def require_task_access(
    session: Session,
    workspace_id: UUID,
    project_id: UUID,
    task_id: UUID,
    user_id: UUID,
    *,
    for_update: bool = False,
) -> Task:
    """Verify project access and load a task through its complete resource path."""
    projects = ProjectRepository(session)
    if for_update and projects.lock_by_id(workspace_id, project_id) is None:
        raise project_not_found()

    require_project_access(session, workspace_id, project_id, user_id)
    task = TaskRepository(session).get_for_project(
        workspace_id,
        project_id,
        task_id,
        for_update=for_update,
    )
    if task is None:
        raise task_not_found()
    return task
