"""Project business logic and transactions."""

import logging
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.exceptions import ApplicationError
from app.models.activity_log import ActivityLog
from app.models.project import Project
from app.repositories.activity_log import ActivityLogRepository
from app.repositories.project import ProjectRepository
from app.schemas.common import SortOrder
from app.schemas.project import (
    ProjectCreate,
    ProjectSortBy,
    ProjectStatus,
    ProjectUpdate,
    has_valid_date_range,
)
from app.services.project_access import project_not_found, require_project_access
from app.services.workspace_access import (
    lock_workspace_and_actor,
    require_roles,
)

logger = logging.getLogger(__name__)


def _invalid_date_range() -> ApplicationError:
    return ApplicationError(
        status_code=422,
        code="INVALID_PROJECT_DATE_RANGE",
        message="The deadline cannot precede the start date",
    )


class ProjectService:
    """Create, retrieve, update, and delete workspace projects."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.projects = ProjectRepository(session)
        self.activities = ActivityLogRepository(session)

    def create(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        request: ProjectCreate,
    ) -> Project:
        """Create a project only for a current owner or admin."""
        with self.session.begin():
            _, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner", "admin"))
            project = self.projects.add(
                Project(
                    workspace_id=workspace_id,
                    created_by=actor_id,
                    name=request.name,
                    description=request.description,
                    status=request.status,
                    start_date=request.start_date,
                    deadline=request.deadline,
                )
            )
            self.activities.add(
                ActivityLog(
                    workspace_id=workspace_id,
                    actor_id=actor_id,
                    action="project.created",
                    resource_type="project",
                    resource_id=project.id,
                )
            )
        logger.info("Project created successfully")
        return project

    def list_for_user(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        *,
        limit: int,
        offset: int,
        status: ProjectStatus | None = None,
        search: str | None = None,
        member_id: UUID | None = None,
        sort_by: ProjectSortBy = "created_at",
        sort_order: SortOrder = "desc",
    ) -> tuple[list[Project], int]:
        """Return a paginated, SQL-filtered view of projects the user may read."""
        with self.session.begin():
            return self.projects.list_accessible(
                workspace_id,
                actor_id,
                status=status,
                limit=limit,
                offset=offset,
                search=search,
                member_id=member_id,
                sort_by=sort_by,
                sort_order=sort_order,
            )

    def get_for_user(
        self,
        workspace_id: UUID,
        project_id: UUID,
        actor_id: UUID,
    ) -> Project:
        """Return a project only when it belongs to the workspace and is readable."""
        with self.session.begin():
            return require_project_access(
                self.session,
                workspace_id,
                project_id,
                actor_id,
            )

    def update(
        self,
        workspace_id: UUID,
        project_id: UUID,
        actor_id: UUID,
        changes: ProjectUpdate,
    ) -> Project:
        """Apply partial changes after locking and validating the merged dates."""
        with self.session.begin():
            _, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner", "admin"))
            project = self.projects.lock_by_id(workspace_id, project_id)
            if project is None:
                raise project_not_found()

            updated_start_date = (
                changes.start_date
                if "start_date" in changes.model_fields_set
                else project.start_date
            )
            updated_deadline = (
                changes.deadline
                if "deadline" in changes.model_fields_set
                else project.deadline
            )
            if not has_valid_date_range(updated_start_date, updated_deadline):
                raise _invalid_date_range()

            for field, value in changes.model_dump(exclude_unset=True).items():
                setattr(project, field, value)
            if self.session.is_modified(project, include_collections=False):
                self.activities.add(
                    ActivityLog(
                        workspace_id=workspace_id,
                        actor_id=actor_id,
                        action="project.updated",
                        resource_type="project",
                        resource_id=project_id,
                    )
                )
            self.session.flush()

        logger.info("Project updated successfully")
        return project

    def change_status(
        self,
        workspace_id: UUID,
        project_id: UUID,
        actor_id: UUID,
        status: ProjectStatus,
    ) -> Project:
        """Set any supported status; transitions are intentionally unrestricted."""
        with self.session.begin():
            _, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner", "admin"))
            project = self.projects.lock_by_id(workspace_id, project_id)
            if project is None:
                raise project_not_found()
            project.status = status
            if self.session.is_modified(project, include_collections=False):
                self.activities.add(
                    ActivityLog(
                        workspace_id=workspace_id,
                        actor_id=actor_id,
                        action="project.updated",
                        resource_type="project",
                        resource_id=project_id,
                    )
                )
            self.session.flush()

        logger.info("Project status changed to %s", status)
        return project

    def delete(
        self,
        workspace_id: UUID,
        project_id: UUID,
        actor_id: UUID,
    ) -> None:
        """Delete a project and cascade only its project assignments."""
        with self.session.begin():
            _, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner", "admin"))
            project = self.projects.lock_by_id(workspace_id, project_id)
            if project is None:
                raise project_not_found()
            self.session.delete(project)
            self.session.flush()
            self.activities.add(
                ActivityLog(
                    workspace_id=workspace_id,
                    actor_id=actor_id,
                    action="project.deleted",
                    resource_type="project",
                    resource_id=project_id,
                )
            )

        logger.info("Project deleted successfully")
