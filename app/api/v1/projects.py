"""Workspace-scoped project routes."""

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
from app.models.project import Project
from app.models.workspace_member import WorkspaceMember
from app.schemas.common import SortOrder
from app.schemas.project import (
    ProjectCreate,
    ProjectDeleteResponse,
    ProjectPage,
    ProjectResponse,
    ProjectSortBy,
    ProjectStatus,
    ProjectStatusUpdate,
    ProjectUpdate,
)
from app.services.project import ProjectService

router = APIRouter(prefix="/workspaces/{workspace_id}/projects")
DatabaseSession = Annotated[Session, Depends(get_db)]
WorkspaceMemberAccess = Annotated[
    WorkspaceMember,
    Depends(require_workspace_member),
]
WorkspaceManagerAccess = Annotated[
    WorkspaceMember,
    Depends(require_workspace_owner_or_admin),
]


def _project_response(project: Project) -> ProjectResponse:
    """Convert a persistence model to its explicit public response schema."""
    return ProjectResponse.model_validate(project)


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(401, 403, 404, 422, 500),
)
def create_project(
    workspace_id: UUID,
    request: ProjectCreate,
    actor: WorkspaceManagerAccess,
    db: DatabaseSession,
) -> ProjectResponse:
    """Create a project with the authenticated user as its immutable creator."""
    project = ProjectService(db).create(workspace_id, actor.user_id, request)
    return _project_response(project)


@router.get(
    "",
    response_model=ProjectPage,
    responses=error_responses(401, 404, 422, 500),
)
def list_projects(
    workspace_id: UUID,
    actor: WorkspaceMemberAccess,
    db: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    status_filter: Annotated[ProjectStatus | None, Query(alias="status")] = None,
    search: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    member_id: UUID | None = None,
    sort_by: ProjectSortBy = "created_at",
    sort_order: SortOrder = "desc",
) -> ProjectPage:
    """List a SQL-filtered page of projects readable by this workspace member."""
    projects, total = ProjectService(db).list_for_user(
        workspace_id,
        actor.user_id,
        status=status_filter,
        search=search,
        member_id=member_id,
        sort_by=sort_by,
        sort_order=sort_order,
        limit=limit,
        offset=offset,
    )
    return ProjectPage(
        items=[_project_response(project) for project in projects],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{project_id}",
    response_model=ProjectResponse,
    responses=error_responses(401, 404, 422, 500),
)
def get_project(
    workspace_id: UUID,
    project_id: UUID,
    actor: WorkspaceMemberAccess,
    db: DatabaseSession,
) -> ProjectResponse:
    """Retrieve a project only when it belongs to this workspace and is readable."""
    project = ProjectService(db).get_for_user(workspace_id, project_id, actor.user_id)
    return _project_response(project)


@router.patch(
    "/{project_id}",
    response_model=ProjectResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def update_project(
    workspace_id: UUID,
    project_id: UUID,
    request: ProjectUpdate,
    actor: WorkspaceManagerAccess,
    db: DatabaseSession,
) -> ProjectResponse:
    """Partially update a project without changing its workspace or creator."""
    project = ProjectService(db).update(
        workspace_id,
        project_id,
        actor.user_id,
        request,
    )
    return _project_response(project)


@router.patch(
    "/{project_id}/status",
    response_model=ProjectResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def change_project_status(
    workspace_id: UUID,
    project_id: UUID,
    request: ProjectStatusUpdate,
    actor: WorkspaceManagerAccess,
    db: DatabaseSession,
) -> ProjectResponse:
    """Set any supported project status; no transition restrictions are imposed."""
    project = ProjectService(db).change_status(
        workspace_id,
        project_id,
        actor.user_id,
        request.status,
    )
    return _project_response(project)


@router.delete(
    "/{project_id}",
    response_model=ProjectDeleteResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def delete_project(
    workspace_id: UUID,
    project_id: UUID,
    actor: WorkspaceManagerAccess,
    db: DatabaseSession,
) -> ProjectDeleteResponse:
    """Delete a project and its project assignments only."""
    ProjectService(db).delete(workspace_id, project_id, actor.user_id)
    return ProjectDeleteResponse()
