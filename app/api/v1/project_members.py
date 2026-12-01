"""Project assignment routes."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.v1.responses import error_responses
from app.dependencies.database import get_db
from app.dependencies.permissions import (
    require_workspace_member,
    require_workspace_owner_or_admin,
)
from app.models.project_member import ProjectMember
from app.models.user import User
from app.models.workspace_member import WorkspaceMember
from app.schemas.project_member import (
    ProjectMemberCreate,
    ProjectMemberRemovalResponse,
    ProjectMemberResponse,
)
from app.services.project_membership import ProjectMembershipService

router = APIRouter(prefix="/workspaces/{workspace_id}/projects/{project_id}/members")
DatabaseSession = Annotated[Session, Depends(get_db)]
WorkspaceMemberAccess = Annotated[
    WorkspaceMember,
    Depends(require_workspace_member),
]
WorkspaceManagerAccess = Annotated[
    WorkspaceMember,
    Depends(require_workspace_owner_or_admin),
]


def _member_response(
    assignment: ProjectMember,
    user: User,
) -> ProjectMemberResponse:
    """Serialize a project assignment and its safe user profile."""
    return ProjectMemberResponse(
        project_id=assignment.project_id,
        workspace_id=assignment.workspace_id,
        user_id=assignment.user_id,
        email=user.email,
        full_name=user.full_name,
        assigned_at=assignment.assigned_at,
    )


@router.get(
    "",
    response_model=list[ProjectMemberResponse],
    responses=error_responses(401, 404, 422, 500),
)
def list_project_members(
    workspace_id: UUID,
    project_id: UUID,
    actor: WorkspaceMemberAccess,
    db: DatabaseSession,
) -> list[ProjectMemberResponse]:
    """List assigned users when the caller can read the project."""
    assignments = ProjectMembershipService(db).list_members(
        workspace_id,
        project_id,
        actor.user_id,
    )
    return [_member_response(assignment, user) for assignment, user in assignments]


@router.post(
    "",
    response_model=ProjectMemberResponse,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(401, 403, 404, 409, 422, 500),
)
def add_project_member(
    workspace_id: UUID,
    project_id: UUID,
    request: ProjectMemberCreate,
    actor: WorkspaceManagerAccess,
    db: DatabaseSession,
) -> ProjectMemberResponse:
    """Assign an active member of this workspace to the project."""
    assignment, user = ProjectMembershipService(db).add_member(
        workspace_id,
        project_id,
        actor.user_id,
        request.user_id,
    )
    return _member_response(assignment, user)


@router.delete(
    "/{user_id}",
    response_model=ProjectMemberRemovalResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def remove_project_member(
    workspace_id: UUID,
    project_id: UUID,
    user_id: UUID,
    actor: WorkspaceManagerAccess,
    db: DatabaseSession,
) -> ProjectMemberRemovalResponse:
    """Remove project access without removing workspace membership."""
    ProjectMembershipService(db).remove_member(
        workspace_id,
        project_id,
        actor.user_id,
        user_id,
    )
    return ProjectMemberRemovalResponse()
