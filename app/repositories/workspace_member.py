"""Database access for workspace membership association records."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import User
from app.models.workspace_member import WorkspaceMember


class WorkspaceMemberRepository:
    """Queries that always scope memberships to their workspace."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get(
        self,
        workspace_id: UUID,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> WorkspaceMember | None:
        """Find a specific membership, optionally taking a row lock."""
        statement = select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
        )
        if for_update:
            statement = statement.with_for_update()
            statement = statement.execution_options(populate_existing=True)
        return self.session.scalar(statement)

    def add(self, member: WorkspaceMember) -> WorkspaceMember:
        """Add and flush a membership in the caller's transaction."""
        self.session.add(member)
        self.session.flush()
        return member

    def list_for_workspace(
        self,
        workspace_id: UUID,
    ) -> list[tuple[WorkspaceMember, User]]:
        """Fetch members and safe profile records with one joined query."""
        statement = (
            select(WorkspaceMember, User)
            .join(User, User.id == WorkspaceMember.user_id)
            .where(WorkspaceMember.workspace_id == workspace_id)
            .order_by(WorkspaceMember.joined_at.asc(), WorkspaceMember.user_id.asc())
        )
        return [(member, user) for member, user in self.session.execute(statement)]
