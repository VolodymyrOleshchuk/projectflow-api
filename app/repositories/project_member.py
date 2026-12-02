"""Database access for project assignments."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.project_member import ProjectMember
from app.models.user import User


class ProjectMemberRepository:
    """Project-member queries, always scoped by workspace and project."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get(
        self,
        workspace_id: UUID,
        project_id: UUID,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> ProjectMember | None:
        """Find one project assignment, optionally locking the row."""
        statement = select(ProjectMember).where(
            ProjectMember.workspace_id == workspace_id,
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user_id,
        )
        if for_update:
            statement = statement.with_for_update()
        return self.session.scalar(statement)

    def add(self, assignment: ProjectMember) -> ProjectMember:
        """Insert and flush an assignment inside the caller's transaction."""
        self.session.add(assignment)
        self.session.flush()
        return assignment

    def project_ids_for_user(self, workspace_id: UUID, user_id: UUID) -> list[UUID]:
        """Read the current visibility scope; this authorization data is not cached."""
        return list(
            self.session.scalars(
                select(ProjectMember.project_id)
                .where(
                    ProjectMember.workspace_id == workspace_id,
                    ProjectMember.user_id == user_id,
                )
                .order_by(ProjectMember.project_id)
            )
        )

    def list_for_project(
        self,
        workspace_id: UUID,
        project_id: UUID,
    ) -> list[tuple[ProjectMember, User]]:
        """Load safe user profiles and assignments in deterministic order."""
        statement = (
            select(ProjectMember, User)
            .join(User, User.id == ProjectMember.user_id)
            .where(
                ProjectMember.workspace_id == workspace_id,
                ProjectMember.project_id == project_id,
            )
            .order_by(ProjectMember.user_id.asc())
        )
        return [
            (assignment, user) for assignment, user in self.session.execute(statement)
        ]
