"""Workspace CRUD routes."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.v1.responses import error_responses
from app.dependencies.auth import get_current_active_user
from app.dependencies.database import get_db
from app.dependencies.permissions import (
    require_workspace_member,
    require_workspace_owner,
)
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_member import WorkspaceMember
from app.schemas.workspace import (
    WorkspaceCreate,
    WorkspaceDeleteResponse,
    WorkspaceResponse,
    WorkspaceRoleValue,
    WorkspaceUpdate,
    workspace_role_value,
)
from app.services.workspace import WorkspaceService

router = APIRouter(prefix="/workspaces")
CurrentUser = Annotated[User, Depends(get_current_active_user)]
DatabaseSession = Annotated[Session, Depends(get_db)]
WorkspaceMemberAccess = Annotated[
    WorkspaceMember,
    Depends(require_workspace_member),
]
WorkspaceOwnerAccess = Annotated[
    WorkspaceMember,
    Depends(require_workspace_owner),
]


def _workspace_response(
    workspace: Workspace,
    current_user_role: WorkspaceRoleValue,
) -> WorkspaceResponse:
    """Serialize a workspace without exposing ORM relationship details."""
    return WorkspaceResponse(
        id=workspace.id,
        name=workspace.name,
        description=workspace.description,
        created_by=workspace.created_by,
        current_user_role=current_user_role,
        created_at=workspace.created_at,
        updated_at=workspace.updated_at,
    )


@router.post(
    "",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(401, 422, 500),
)
def create_workspace(
    request: WorkspaceCreate,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> WorkspaceResponse:
    """Create a workspace and assign the authenticated user as its owner."""
    workspace = WorkspaceService(db).create(current_user.id, request)
    return _workspace_response(workspace, "owner")


@router.get(
    "",
    response_model=list[WorkspaceResponse],
    responses=error_responses(401, 500),
)
def list_workspaces(
    current_user: CurrentUser,
    db: DatabaseSession,
) -> list[WorkspaceResponse]:
    """List only the workspaces the authenticated user can access."""
    workspaces = WorkspaceService(db).list_for_user(current_user.id)
    return [
        _workspace_response(workspace, workspace_role_value(role))
        for workspace, role in workspaces
    ]


@router.get(
    "/{workspace_id}",
    response_model=WorkspaceResponse,
    responses=error_responses(401, 404, 422, 500),
)
def get_workspace(
    workspace_id: UUID,
    access: WorkspaceMemberAccess,
    db: DatabaseSession,
) -> WorkspaceResponse:
    """Retrieve workspace details for a current member."""
    workspace, role = WorkspaceService(db).get_for_user(
        workspace_id,
        access.user_id,
    )
    return _workspace_response(workspace, workspace_role_value(role))


@router.patch(
    "/{workspace_id}",
    response_model=WorkspaceResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def update_workspace(
    workspace_id: UUID,
    request: WorkspaceUpdate,
    owner: WorkspaceOwnerAccess,
    db: DatabaseSession,
) -> WorkspaceResponse:
    """Update workspace information; only its current owner is authorized."""
    workspace = WorkspaceService(db).update(
        workspace_id,
        owner.user_id,
        request,
    )
    return _workspace_response(workspace, "owner")


@router.delete(
    "/{workspace_id}",
    response_model=WorkspaceDeleteResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def delete_workspace(
    workspace_id: UUID,
    owner: WorkspaceOwnerAccess,
    db: DatabaseSession,
) -> WorkspaceDeleteResponse:
    """Delete a workspace and its memberships without deleting user accounts."""
    WorkspaceService(db).delete(workspace_id, owner.user_id)
    return WorkspaceDeleteResponse()
