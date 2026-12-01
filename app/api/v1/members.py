"""Workspace membership routes."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.v1.responses import error_responses
from app.dependencies.database import get_db
from app.dependencies.permissions import (
    require_workspace_member,
    require_workspace_owner,
    require_workspace_owner_or_admin,
)
from app.models.user import User
from app.models.workspace_member import WorkspaceMember
from app.schemas.member import (
    MemberCreate,
    MemberRemovalResponse,
    MemberResponse,
    MemberRoleUpdate,
)
from app.schemas.workspace import workspace_role_value
from app.services.membership import MembershipService

router = APIRouter(prefix="/workspaces")
DatabaseSession = Annotated[Session, Depends(get_db)]
WorkspaceMemberAccess = Annotated[
    WorkspaceMember,
    Depends(require_workspace_member),
]
WorkspaceOwnerAccess = Annotated[
    WorkspaceMember,
    Depends(require_workspace_owner),
]
WorkspaceOwnerOrAdminAccess = Annotated[
    WorkspaceMember,
    Depends(require_workspace_owner_or_admin),
]


def _member_response(member: WorkspaceMember, user: User) -> MemberResponse:
    """Serialize an association object with its safe user profile."""
    return MemberResponse(
        workspace_id=member.workspace_id,
        user_id=member.user_id,
        email=user.email,
        full_name=user.full_name,
        role=workspace_role_value(member.role),
        joined_at=member.joined_at,
    )


@router.get(
    "/{workspace_id}/members",
    response_model=list[MemberResponse],
    responses=error_responses(401, 404, 422, 500),
)
def list_members(
    workspace_id: UUID,
    access: WorkspaceMemberAccess,
    db: DatabaseSession,
) -> list[MemberResponse]:
    """List members only for a workspace the caller currently belongs to."""
    members = MembershipService(db).list_members(workspace_id, access.user_id)
    return [_member_response(member, user) for member, user in members]


@router.post(
    "/{workspace_id}/members",
    response_model=MemberResponse,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(401, 403, 404, 409, 422, 500),
)
def add_member(
    workspace_id: UUID,
    request: MemberCreate,
    access: WorkspaceOwnerOrAdminAccess,
    db: DatabaseSession,
) -> MemberResponse:
    """Add an existing active user according to the caller's current role."""
    member, user = MembershipService(db).add_member(
        workspace_id,
        access.user_id,
        request,
    )
    return _member_response(member, user)


@router.patch(
    "/{workspace_id}/members/{user_id}",
    response_model=MemberResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def change_member_role(
    workspace_id: UUID,
    user_id: UUID,
    request: MemberRoleUpdate,
    owner: WorkspaceOwnerAccess,
    db: DatabaseSession,
) -> MemberResponse:
    """Change a non-owner role; ownership cannot be transferred here."""
    member, user = MembershipService(db).change_role(
        workspace_id,
        owner.user_id,
        user_id,
        request.role,
    )
    return _member_response(member, user)


@router.delete(
    "/{workspace_id}/members/{user_id}",
    response_model=MemberRemovalResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def remove_member(
    workspace_id: UUID,
    user_id: UUID,
    access: WorkspaceOwnerOrAdminAccess,
    db: DatabaseSession,
) -> MemberRemovalResponse:
    """Remove an allowed member without changing their user account."""
    MembershipService(db).remove_member(
        workspace_id,
        access.user_id,
        user_id,
    )
    return MemberRemovalResponse()
