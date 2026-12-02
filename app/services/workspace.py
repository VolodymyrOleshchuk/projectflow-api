"""Workspace business logic and transactions."""

import logging
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.cache import cache_for_session
from app.models.activity_log import ActivityLog
from app.models.workspace import Workspace
from app.models.workspace_member import WorkspaceMember
from app.repositories.activity_log import ActivityLogRepository
from app.repositories.workspace import WorkspaceRepository
from app.repositories.workspace_member import WorkspaceMemberRepository
from app.schemas.workspace import WorkspaceCreate, WorkspaceUpdate
from app.services.workspace_access import (
    lock_workspace_and_actor,
    require_roles,
    workspace_not_found,
)

logger = logging.getLogger(__name__)


class WorkspaceService:
    """Create, list, retrieve, update, and delete workspaces."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.workspaces = WorkspaceRepository(session)
        self.members = WorkspaceMemberRepository(session)
        self.activities = ActivityLogRepository(session)

    def create(self, creator_id: UUID, request: WorkspaceCreate) -> Workspace:
        """Create a workspace and its owner membership atomically."""
        with self.session.begin():
            workspace = self.workspaces.add(
                Workspace(
                    name=request.name,
                    description=request.description,
                    created_by=creator_id,
                )
            )
            self.members.add(
                WorkspaceMember(
                    workspace_id=workspace.id,
                    user_id=creator_id,
                    role="owner",
                )
            )

        logger.info("Workspace created successfully")
        return workspace

    def list_for_user(self, user_id: UUID) -> list[tuple[Workspace, str]]:
        """List workspaces available to the user with their current roles."""
        with self.session.begin():
            return self.workspaces.list_for_member(user_id)

    def get_for_user(
        self,
        workspace_id: UUID,
        user_id: UUID,
    ) -> tuple[Workspace, str]:
        """Return a workspace only when the user has a membership."""
        with self.session.begin():
            result = self.workspaces.get_for_member(workspace_id, user_id)
            if result is None:
                raise workspace_not_found()
            return result

    def update(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        changes: WorkspaceUpdate,
    ) -> Workspace:
        """Update workspace fields after locking and rechecking the owner role."""
        with self.session.begin():
            workspace, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner",))
            for field, value in changes.model_dump(exclude_unset=True).items():
                setattr(workspace, field, value)
            if self.session.is_modified(workspace, include_collections=False):
                self.activities.add(
                    ActivityLog(
                        workspace_id=workspace_id,
                        actor_id=actor_id,
                        action="workspace.updated",
                        resource_type="workspace",
                        resource_id=workspace_id,
                    )
                )
            self.session.flush()

        logger.info("Workspace updated successfully")
        return workspace

    def delete(self, workspace_id: UUID, actor_id: UUID) -> None:
        """Delete a workspace and let PostgreSQL cascade only its memberships."""
        with self.session.begin():
            workspace, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner",))
            self.session.delete(workspace)
            self.session.flush()

        cache_for_session(self.session).invalidate_workspace(workspace_id)
        logger.info("Workspace deleted successfully")
