"""Reusable request dependencies for workspace membership and role checks."""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from sqlalchemy.orm import Session

from app.dependencies.auth import get_current_active_user
from app.dependencies.database import get_db
from app.models.user import User
from app.models.workspace_member import WorkspaceMember
from app.repositories.workspace_member import WorkspaceMemberRepository
from app.services.workspace_access import require_roles, workspace_not_found


def workspace_role_required(
    *allowed_roles: str,
) -> Callable[..., WorkspaceMember]:
    """Build a dependency that hides workspaces from non-members."""

    def dependency(
        workspace_id: UUID,
        current_user: Annotated[User, Depends(get_current_active_user)],
        db: Annotated[Session, Depends(get_db)],
    ) -> WorkspaceMember:
        with db.begin():
            membership = WorkspaceMemberRepository(db).get(
                workspace_id,
                current_user.id,
            )
            if membership is None:
                raise workspace_not_found()
            require_roles(membership, allowed_roles)
        return membership

    return dependency


require_workspace_member = workspace_role_required("owner", "admin", "member")
require_workspace_owner = workspace_role_required("owner")
require_workspace_owner_or_admin = workspace_role_required("owner", "admin")
