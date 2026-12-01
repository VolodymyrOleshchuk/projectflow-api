"""Database access for workspace-scoped projects."""

from typing import Any
from uuid import UUID

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement

from app.models.project import Project
from app.models.project_member import ProjectMember
from app.models.workspace_member import WorkspaceMember
from app.repositories.search import literal_contains_pattern
from app.schemas.common import SortOrder
from app.schemas.project import ProjectSortBy, ProjectStatus


class ProjectRepository:
    """Project persistence and database-enforced reader scoping."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @staticmethod
    def _read_access_condition(user_id: UUID) -> ColumnElement[bool]:
        manager_access = exists().where(
            WorkspaceMember.workspace_id == Project.workspace_id,
            WorkspaceMember.user_id == user_id,
            WorkspaceMember.role.in_(("owner", "admin")),
        )
        assigned_access = exists().where(
            ProjectMember.workspace_id == Project.workspace_id,
            ProjectMember.project_id == Project.id,
            ProjectMember.user_id == user_id,
        )
        return or_(manager_access, assigned_access)

    def add(self, project: Project) -> Project:
        """Insert a project in the caller's transaction."""
        self.session.add(project)
        self.session.flush()
        return project

    def get_accessible(
        self,
        workspace_id: UUID,
        project_id: UUID,
        user_id: UUID,
    ) -> Project | None:
        """Load a project only when workspace role or assignment permits access."""
        statement = select(Project).where(
            Project.workspace_id == workspace_id,
            Project.id == project_id,
            self._read_access_condition(user_id),
        )
        return self.session.scalar(statement)

    def lock_by_id(
        self,
        workspace_id: UUID,
        project_id: UUID,
    ) -> Project | None:
        """Lock a project only after its owning workspace has been locked."""
        statement = (
            select(Project)
            .where(
                Project.workspace_id == workspace_id,
                Project.id == project_id,
            )
            .with_for_update(of=Project)
        )
        return self.session.scalar(statement)

    def list_accessible(
        self,
        workspace_id: UUID,
        user_id: UUID,
        *,
        limit: int,
        offset: int,
        status: ProjectStatus | None = None,
        search: str | None = None,
        member_id: UUID | None = None,
        sort_by: ProjectSortBy = "created_at",
        sort_order: SortOrder = "desc",
    ) -> tuple[list[Project], int]:
        """Count and page only projects readable by this workspace user."""
        conditions = [
            Project.workspace_id == workspace_id,
            self._read_access_condition(user_id),
        ]
        if status is not None:
            conditions.append(Project.status == status)
        if search is not None:
            conditions.append(
                Project.name.ilike(
                    literal_contains_pattern(search),
                    escape="!",
                )
            )
        if member_id is not None:
            conditions.append(
                exists().where(
                    ProjectMember.workspace_id == Project.workspace_id,
                    ProjectMember.project_id == Project.id,
                    ProjectMember.user_id == member_id,
                )
            )

        total = self.session.scalar(select(func.count(Project.id)).where(*conditions))
        sort_columns: dict[ProjectSortBy, InstrumentedAttribute[Any]] = {
            "created_at": Project.created_at,
            "deadline": Project.deadline,
        }
        sort_column = sort_columns[sort_by]
        primary_order = sort_column.asc() if sort_order == "asc" else sort_column.desc()
        if sort_by == "deadline":
            primary_order = primary_order.nulls_last()
        tie_breaker = Project.id.asc() if sort_order == "asc" else Project.id.desc()
        statement = (
            select(Project)
            .where(*conditions)
            .order_by(primary_order, tie_breaker)
            .limit(limit)
            .offset(offset)
        )
        items = list(self.session.scalars(statement))
        return items, total or 0
