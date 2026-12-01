"""Shared workspace authorization rules for transactional service methods."""

from uuid import UUID

from sqlalchemy.orm import Session

from app.core.exceptions import ApplicationError
from app.models.workspace import Workspace
from app.models.workspace_member import WorkspaceMember
from app.repositories.workspace import WorkspaceRepository
from app.repositories.workspace_member import WorkspaceMemberRepository


def workspace_not_found() -> ApplicationError:
    """Return the same response for absent and inaccessible workspaces."""
    return ApplicationError(
        status_code=404,
        code="WORKSPACE_NOT_FOUND",
        message="Workspace was not found",
    )


def workspace_member_not_found() -> ApplicationError:
    """Return a safe error for a membership absent from this workspace."""
    return ApplicationError(
        status_code=404,
        code="WORKSPACE_MEMBER_NOT_FOUND",
        message="Workspace member was not found",
    )


def workspace_forbidden() -> ApplicationError:
    """Return a generic workspace permission failure."""
    return ApplicationError(
        status_code=403,
        code="WORKSPACE_FORBIDDEN",
        message="You are not allowed to perform this workspace operation",
    )


def lock_workspace_and_actor(
    session: Session,
    workspace_id: UUID,
    actor_id: UUID,
) -> tuple[Workspace, WorkspaceMember]:
    """Lock workspace first, then actor membership, for serialized writes."""
    workspace = WorkspaceRepository(session).lock_by_id(workspace_id)
    if workspace is None:
        raise workspace_not_found()
    actor_membership = WorkspaceMemberRepository(session).get(
        workspace_id,
        actor_id,
        for_update=True,
    )
    if actor_membership is None:
        raise workspace_not_found()
    return workspace, actor_membership


def require_roles(
    membership: WorkspaceMember,
    allowed_roles: tuple[str, ...],
) -> None:
    """Require one of the supplied current database membership roles."""
    if membership.role not in allowed_roles:
        raise workspace_forbidden()
