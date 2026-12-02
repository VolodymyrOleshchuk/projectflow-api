"""Workspace membership authorization and mutation transactions."""

import logging
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.cache import cache_for_session
from app.core.exceptions import ApplicationError
from app.models.activity_log import ActivityLog
from app.models.user import User
from app.models.workspace_member import WorkspaceMember
from app.repositories.activity_log import ActivityLogRepository
from app.repositories.task import TaskRepository
from app.repositories.user import UserRepository
from app.repositories.workspace_member import WorkspaceMemberRepository
from app.schemas.member import ManagedWorkspaceRole, MemberCreate
from app.services.workspace_access import (
    lock_workspace_and_actor,
    require_roles,
    workspace_forbidden,
    workspace_member_not_found,
    workspace_not_found,
)

logger = logging.getLogger(__name__)

_MEMBERSHIP_PRIMARY_KEY = "pk_workspace_members"


def _duplicate_membership_error() -> ApplicationError:
    return ApplicationError(
        status_code=409,
        code="MEMBERSHIP_ALREADY_EXISTS",
        message="The user is already a member of this workspace",
    )


def _active_user_not_found() -> ApplicationError:
    return ApplicationError(
        status_code=404,
        code="ACTIVE_USER_NOT_FOUND",
        message="An active registered user with this email was not found",
    )


def _is_membership_duplicate(exc: IntegrityError) -> bool:
    diagnostic = getattr(exc.orig, "diag", None)
    return getattr(diagnostic, "constraint_name", None) == _MEMBERSHIP_PRIMARY_KEY


class MembershipService:
    """Manage a workspace's user-role association records."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.members = WorkspaceMemberRepository(session)
        self.tasks = TaskRepository(session)
        self.users = UserRepository(session)
        self.activities = ActivityLogRepository(session)

    def list_members(
        self,
        workspace_id: UUID,
        actor_id: UUID,
    ) -> list[tuple[WorkspaceMember, User]]:
        """List members only after checking the actor's current membership."""
        with self.session.begin():
            if self.members.get(workspace_id, actor_id) is None:
                raise workspace_not_found()
            return self.members.list_for_workspace(workspace_id)

    def add_member(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        request: MemberCreate,
    ) -> tuple[WorkspaceMember, User]:
        """Add an active existing user, serializing writes per workspace."""
        try:
            with self.session.begin():
                _, actor_membership = lock_workspace_and_actor(
                    self.session,
                    workspace_id,
                    actor_id,
                )
                self._authorize_add(actor_membership.role, request.role)

                email = str(request.email).strip().casefold()
                target_user = self.users.get_by_email(email)
                if target_user is None or not target_user.is_active:
                    raise _active_user_not_found()
                if (
                    self.members.get(
                        workspace_id,
                        target_user.id,
                        for_update=True,
                    )
                    is not None
                ):
                    raise _duplicate_membership_error()

                membership = self.members.add(
                    WorkspaceMember(
                        workspace_id=workspace_id,
                        user_id=target_user.id,
                        role=request.role,
                    )
                )
                self.activities.add(
                    ActivityLog(
                        workspace_id=workspace_id,
                        actor_id=actor_id,
                        action="workspace_member.added",
                        resource_type="workspace_member",
                        resource_id=target_user.id,
                    )
                )

            cache_for_session(self.session).invalidate_workspace(workspace_id)
            logger.info("Workspace member added successfully")
            return membership, target_user
        except IntegrityError as exc:
            if _is_membership_duplicate(exc):
                raise _duplicate_membership_error() from None
            raise

    def change_role(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        target_user_id: UUID,
        role: ManagedWorkspaceRole,
    ) -> tuple[WorkspaceMember, User]:
        """Allow only an owner to change non-owner roles."""
        with self.session.begin():
            _, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner",))
            target_membership = self.members.get(
                workspace_id,
                target_user_id,
                for_update=True,
            )
            if target_membership is None:
                raise workspace_member_not_found()
            if target_membership.role == "owner":
                raise workspace_forbidden()

            was_manager = target_membership.role in ("owner", "admin")
            role_changed = target_membership.role != role
            target_membership.role = role
            self.session.flush()
            if was_manager and role == "member":
                unassigned_task_ids = self.tasks.unassign_user_without_project_access(
                    workspace_id,
                    target_user_id,
                )
                self._record_unassignments(workspace_id, actor_id, unassigned_task_ids)
            target_user = self.users.get_by_id(target_user_id)
            if target_user is None:
                raise workspace_member_not_found()
            if role_changed:
                self.activities.add(
                    ActivityLog(
                        workspace_id=workspace_id,
                        actor_id=actor_id,
                        action="workspace_member.role_changed",
                        resource_type="workspace_member",
                        resource_id=target_user_id,
                    )
                )

        cache_for_session(self.session).invalidate_workspace(workspace_id)
        logger.info("Workspace member role changed successfully")
        return target_membership, target_user

    def remove_member(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        target_user_id: UUID,
    ) -> None:
        """Remove a member subject to owner and admin target protections."""
        with self.session.begin():
            _, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner", "admin"))
            target_membership = self.members.get(
                workspace_id,
                target_user_id,
                for_update=True,
            )
            if target_membership is None:
                raise workspace_member_not_found()
            if target_membership.role == "owner":
                raise workspace_forbidden()
            if actor_membership.role == "admin" and target_membership.role != "member":
                raise workspace_forbidden()

            unassigned_task_ids = self.tasks.unassign_user_from_workspace(
                workspace_id, target_user_id
            )
            self._record_unassignments(workspace_id, actor_id, unassigned_task_ids)
            self.session.delete(target_membership)
            self.session.flush()
            self.activities.add(
                ActivityLog(
                    workspace_id=workspace_id,
                    actor_id=actor_id,
                    action="workspace_member.removed",
                    resource_type="workspace_member",
                    resource_id=target_user_id,
                )
            )

        cache_for_session(self.session).invalidate_workspace(workspace_id)
        logger.info("Workspace member removed successfully")

    def _record_unassignments(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        task_ids: list[UUID],
    ) -> None:
        """Attribute automatic unassignments to the membership operation's actor."""
        for task_id in task_ids:
            self.activities.add(
                ActivityLog(
                    workspace_id=workspace_id,
                    actor_id=actor_id,
                    action="task.assignment_changed",
                    resource_type="task",
                    resource_id=task_id,
                )
            )

    @staticmethod
    def _authorize_add(actor_role: str, requested_role: str) -> None:
        if requested_role not in ("admin", "member"):
            raise workspace_forbidden()
        if actor_role == "owner":
            return
        if actor_role == "admin" and requested_role == "member":
            return
        raise workspace_forbidden()
