"""Project assignment business logic and transactions."""

import logging
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.cache import cache_for_session
from app.core.exceptions import ApplicationError
from app.models.activity_log import ActivityLog
from app.models.project_member import ProjectMember
from app.models.user import User
from app.repositories.activity_log import ActivityLogRepository
from app.repositories.project import ProjectRepository
from app.repositories.project_member import ProjectMemberRepository
from app.repositories.task import TaskRepository
from app.repositories.user import UserRepository
from app.repositories.workspace_member import WorkspaceMemberRepository
from app.services.project_access import (
    project_not_found,
    require_project_access,
)
from app.services.workspace_access import (
    lock_workspace_and_actor,
    require_roles,
    workspace_member_not_found,
)

logger = logging.getLogger(__name__)

_PROJECT_MEMBER_PRIMARY_KEY = "pk_project_members"


def _assignment_exists() -> ApplicationError:
    return ApplicationError(
        status_code=409,
        code="PROJECT_MEMBERSHIP_ALREADY_EXISTS",
        message="The user is already assigned to this project",
    )


def _is_duplicate_assignment(error: IntegrityError) -> bool:
    diagnostic = getattr(error.orig, "diag", None)
    return getattr(diagnostic, "constraint_name", None) == _PROJECT_MEMBER_PRIMARY_KEY


class ProjectMembershipService:
    """Assign and remove project access without introducing project roles."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.projects = ProjectRepository(session)
        self.project_members = ProjectMemberRepository(session)
        self.tasks = TaskRepository(session)
        self.workspace_members = WorkspaceMemberRepository(session)
        self.users = UserRepository(session)
        self.activities = ActivityLogRepository(session)

    def list_members(
        self,
        workspace_id: UUID,
        project_id: UUID,
        actor_id: UUID,
    ) -> list[tuple[ProjectMember, User]]:
        """List assignments only when the project is accessible to this user."""
        with self.session.begin():
            require_project_access(
                self.session,
                workspace_id,
                project_id,
                actor_id,
            )
            return self.project_members.list_for_project(workspace_id, project_id)

    def add_member(
        self,
        workspace_id: UUID,
        project_id: UUID,
        actor_id: UUID,
        target_user_id: UUID,
    ) -> tuple[ProjectMember, User]:
        """Assign an active member of this workspace to its scoped project."""
        try:
            with self.session.begin():
                _, actor_membership = lock_workspace_and_actor(
                    self.session,
                    workspace_id,
                    actor_id,
                )
                require_roles(actor_membership, ("owner", "admin"))
                if self.projects.lock_by_id(workspace_id, project_id) is None:
                    raise project_not_found()

                target_membership = self.workspace_members.get(
                    workspace_id,
                    target_user_id,
                    for_update=True,
                )
                if target_membership is None:
                    raise workspace_member_not_found()
                target_user = self.users.get_by_id(target_user_id)
                if target_user is None or not target_user.is_active:
                    raise workspace_member_not_found()

                if (
                    self.project_members.get(
                        workspace_id,
                        project_id,
                        target_user_id,
                        for_update=True,
                    )
                    is not None
                ):
                    raise _assignment_exists()

                assignment = self.project_members.add(
                    ProjectMember(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        user_id=target_user_id,
                    )
                )

            cache_for_session(self.session).invalidate_workspace(workspace_id)
            logger.info("Project member added successfully")
            return assignment, target_user
        except IntegrityError as error:
            if _is_duplicate_assignment(error):
                raise _assignment_exists() from None
            raise

    def remove_member(
        self,
        workspace_id: UUID,
        project_id: UUID,
        actor_id: UUID,
        target_user_id: UUID,
    ) -> None:
        """Remove only the project assignment; keep workspace membership intact."""
        with self.session.begin():
            _, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner", "admin"))
            if self.projects.lock_by_id(workspace_id, project_id) is None:
                raise project_not_found()
            unassigned_task_ids = self.tasks.unassign_user_from_project(
                workspace_id,
                project_id,
                target_user_id,
            )
            assignment = self.project_members.get(
                workspace_id,
                project_id,
                target_user_id,
                for_update=True,
            )
            if assignment is None:
                raise project_not_found()
            self.session.delete(assignment)
            self.session.flush()
            for task_id in unassigned_task_ids:
                self.activities.add(
                    ActivityLog(
                        workspace_id=workspace_id,
                        actor_id=actor_id,
                        action="task.assignment_changed",
                        resource_type="task",
                        resource_id=task_id,
                    )
                )

        cache_for_session(self.session).invalidate_workspace(workspace_id)
        logger.info("Project member removed successfully")
