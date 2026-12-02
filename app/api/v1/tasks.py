"""Workspace- and project-scoped task routes."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.v1.responses import error_responses
from app.dependencies.database import get_db
from app.dependencies.permissions import (
    require_workspace_member,
    require_workspace_owner_or_admin,
)
from app.models.task import Task
from app.models.workspace_member import WorkspaceMember
from app.schemas.common import SortOrder
from app.schemas.task import (
    TaskAssignmentUpdate,
    TaskCreate,
    TaskDeleteResponse,
    TaskPage,
    TaskPriority,
    TaskPriorityUpdate,
    TaskResponse,
    TaskSortBy,
    TaskStatus,
    TaskStatusHistoryPage,
    TaskStatusHistoryResponse,
    TaskStatusUpdate,
    TaskUpdate,
)
from app.services.task import TaskService

router = APIRouter(
    prefix="/workspaces/{workspace_id}/projects/{project_id}/tasks",
)
DatabaseSession = Annotated[Session, Depends(get_db)]
WorkspaceMemberAccess = Annotated[
    WorkspaceMember,
    Depends(require_workspace_member),
]
WorkspaceManagerAccess = Annotated[
    WorkspaceMember,
    Depends(require_workspace_owner_or_admin),
]


def _task_response(task: Task) -> TaskResponse:
    """Convert a persistence model to its explicit public response schema."""
    return TaskResponse.model_validate(task)


@router.post(
    "",
    response_model=TaskResponse,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(400, 401, 403, 404, 422, 500),
)
def create_task(
    workspace_id: UUID,
    project_id: UUID,
    request: TaskCreate,
    actor: WorkspaceManagerAccess,
    db: DatabaseSession,
) -> TaskResponse:
    """Create a task with the authenticated user as its immutable creator."""
    task = TaskService(db).create(
        workspace_id,
        project_id,
        actor.user_id,
        request,
    )
    return _task_response(task)


@router.get(
    "",
    response_model=TaskPage,
    responses=error_responses(401, 404, 422, 500),
)
def list_tasks(
    workspace_id: UUID,
    project_id: UUID,
    actor: WorkspaceMemberAccess,
    db: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    status_filter: Annotated[
        TaskStatus | None,
        Query(alias="status"),
    ] = None,
    priority_filter: Annotated[
        TaskPriority | None,
        Query(alias="priority"),
    ] = None,
    search: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    assigned_to: UUID | None = None,
    sort_by: TaskSortBy = "created_at",
    sort_order: SortOrder = "desc",
) -> TaskPage:
    """Return a stable database-paginated page for an accessible project."""
    tasks, total = TaskService(db).list_for_user(
        workspace_id,
        project_id,
        actor.user_id,
        status=status_filter,
        priority=priority_filter,
        search=search,
        assigned_to=assigned_to,
        sort_by=sort_by,
        sort_order=sort_order,
        limit=limit,
        offset=offset,
    )
    return TaskPage(
        items=[_task_response(task) for task in tasks],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{task_id}",
    response_model=TaskResponse,
    responses=error_responses(401, 404, 422, 500),
)
def get_task(
    workspace_id: UUID,
    project_id: UUID,
    task_id: UUID,
    actor: WorkspaceMemberAccess,
    db: DatabaseSession,
) -> TaskResponse:
    """Retrieve a task only through its authorized workspace/project path."""
    task = TaskService(db).get_for_user(
        workspace_id,
        project_id,
        task_id,
        actor.user_id,
    )
    return _task_response(task)


@router.patch(
    "/{task_id}",
    response_model=TaskResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def update_task(
    workspace_id: UUID,
    project_id: UUID,
    task_id: UUID,
    request: TaskUpdate,
    actor: WorkspaceManagerAccess,
    db: DatabaseSession,
) -> TaskResponse:
    """Partially update editable task details as a workspace manager."""
    task = TaskService(db).update(
        workspace_id,
        project_id,
        task_id,
        actor.user_id,
        request,
    )
    return _task_response(task)


@router.delete(
    "/{task_id}",
    response_model=TaskDeleteResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def delete_task(
    workspace_id: UUID,
    project_id: UUID,
    task_id: UUID,
    actor: WorkspaceManagerAccess,
    db: DatabaseSession,
) -> TaskDeleteResponse:
    """Delete one scoped task while preserving parent resources and users."""
    TaskService(db).delete(workspace_id, project_id, task_id, actor.user_id)
    return TaskDeleteResponse()


@router.patch(
    "/{task_id}/assignment",
    response_model=TaskResponse,
    responses=error_responses(400, 401, 403, 404, 422, 500),
)
def change_task_assignment(
    workspace_id: UUID,
    project_id: UUID,
    task_id: UUID,
    request: TaskAssignmentUpdate,
    actor: WorkspaceManagerAccess,
    db: DatabaseSession,
) -> TaskResponse:
    """Assign an eligible user or clear the existing assignment."""
    task = TaskService(db).change_assignment(
        workspace_id,
        project_id,
        task_id,
        actor.user_id,
        request.assigned_to,
    )
    return _task_response(task)


@router.patch(
    "/{task_id}/status",
    response_model=TaskResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def change_task_status(
    workspace_id: UUID,
    project_id: UUID,
    task_id: UUID,
    request: TaskStatusUpdate,
    actor: WorkspaceMemberAccess,
    db: DatabaseSession,
) -> TaskResponse:
    """Allow managers or the assigned member to set any valid status."""
    task = TaskService(db).change_status(
        workspace_id,
        project_id,
        task_id,
        actor.user_id,
        request.status,
    )
    return _task_response(task)


@router.patch(
    "/{task_id}/priority",
    response_model=TaskResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def change_task_priority(
    workspace_id: UUID,
    project_id: UUID,
    task_id: UUID,
    request: TaskPriorityUpdate,
    actor: WorkspaceManagerAccess,
    db: DatabaseSession,
) -> TaskResponse:
    """Set a supported priority as a workspace owner or admin."""
    task = TaskService(db).change_priority(
        workspace_id,
        project_id,
        task_id,
        actor.user_id,
        request.priority,
    )
    return _task_response(task)


@router.get(
    "/{task_id}/status-history",
    response_model=TaskStatusHistoryPage,
    responses=error_responses(401, 404, 422, 500),
)
def list_task_status_history(
    workspace_id: UUID,
    project_id: UUID,
    task_id: UUID,
    actor: WorkspaceMemberAccess,
    db: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TaskStatusHistoryPage:
    """Return the status change history of an accessible task."""
    history, total = TaskService(db).list_status_history(
        workspace_id,
        project_id,
        task_id,
        actor.user_id,
        limit=limit,
        offset=offset,
    )
    return TaskStatusHistoryPage(
        items=[TaskStatusHistoryResponse.model_validate(item) for item in history],
        total=total,
        limit=limit,
        offset=offset,
    )
