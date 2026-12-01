"""Database access for workspace records."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.workspace import Workspace
from app.models.workspace_member import WorkspaceMember


class WorkspaceRepository:
    """Workspace queries, including resource-scoped membership lookups."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, workspace: Workspace) -> Workspace:
        """Add and flush a workspace in the caller's transaction."""
        self.session.add(workspace)
        self.session.flush()
        return workspace

    def lock_by_id(self, workspace_id: UUID) -> Workspace | None:
        """Lock a workspace row before any authorization-sensitive mutation."""
        statement = (
            select(Workspace)
            .where(Workspace.id == workspace_id)
            .with_for_update(of=Workspace)
        )
        return self.session.scalar(statement)

    def get_for_member(
        self,
        workspace_id: UUID,
        user_id: UUID,
    ) -> tuple[Workspace, str] | None:
        """Fetch a workspace only when the requested user is a member."""
        statement = (
            select(Workspace, WorkspaceMember.role)
            .join(
                WorkspaceMember,
                WorkspaceMember.workspace_id == Workspace.id,
            )
            .where(
                Workspace.id == workspace_id,
                WorkspaceMember.user_id == user_id,
            )
        )
        row = self.session.execute(statement).one_or_none()
        if row is None:
            return None
        workspace, role = row
        return workspace, role

    def list_for_member(self, user_id: UUID) -> list[tuple[Workspace, str]]:
        """List only a user's workspaces in deterministic order."""
        statement = (
            select(Workspace, WorkspaceMember.role)
            .join(
                WorkspaceMember,
                WorkspaceMember.workspace_id == Workspace.id,
            )
            .where(WorkspaceMember.user_id == user_id)
            .order_by(Workspace.created_at.desc(), Workspace.id.asc())
        )
        return [
            (workspace, role) for workspace, role in self.session.execute(statement)
        ]
