"""Reusable project-scoped read authorization."""

from uuid import UUID

from sqlalchemy.orm import Session

from app.core.exceptions import ApplicationError
from app.models.project import Project
from app.repositories.project import ProjectRepository


def project_not_found() -> ApplicationError:
    """Hide absent, cross-workspace, and unassigned projects uniformly."""
    return ApplicationError(
        status_code=404,
        code="PROJECT_NOT_FOUND",
        message="Project was not found",
    )


def require_project_access(
    session: Session,
    workspace_id: UUID,
    project_id: UUID,
    user_id: UUID,
) -> Project:
    """Require a current workspace role or project assignment in SQL."""
    project = ProjectRepository(session).get_accessible(
        workspace_id,
        project_id,
        user_id,
    )
    if project is None:
        raise project_not_found()
    return project
