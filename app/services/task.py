"""Task business rules, authorization, and transaction boundaries."""

import logging
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.cache import cache_for_session
from app.core.events import publish_project_event
from app.core.exceptions import ApplicationError
from app.core.notifications import enqueue_task_assignment
from app.models.activity_log import ActivityLog
from app.models.task import Task
from app.models.task_status_history import TaskStatusHistory
from app.models.user import User
from app.repositories.activity_log import ActivityLogRepository
from app.repositories.project import ProjectRepository
from app.repositories.project_member import ProjectMemberRepository
from app.repositories.task import TaskRepository
from app.repositories.task_status_history import TaskStatusHistoryRepository
from app.repositories.user import UserRepository
from app.repositories.workspace_member import WorkspaceMemberRepository
from app.schemas.common import SortOrder
from app.schemas.task import (
    TaskCreate,
    TaskPage,
    TaskPriority,
    TaskResponse,
    TaskSortBy,
    TaskStatus,
    TaskUpdate,
)
from app.services.project_access import (
    project_not_found,
    require_project_access,
)
from app.services.task_access import require_task_access, task_not_found
from app.services.workspace_access import (
    lock_workspace_and_actor,
    require_roles,
)

logger = logging.getLogger(__name__)


def task_forbidden() -> ApplicationError:
    """Return a generic error for insufficient task permissions."""
    return ApplicationError(
        status_code=403,
        code="TASK_FORBIDDEN",
        message="You are not allowed to perform this task operation",
    )


def task_assignee_not_eligible() -> ApplicationError:
    """Avoid disclosing whether an unrelated user account exists."""
    return ApplicationError(
        status_code=400,
        code="TASK_ASSIGNEE_NOT_ELIGIBLE",
        message="The selected user cannot be assigned to this task",
    )


class TaskService:
    """Manage tasks while preserving workspace and project authorization."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.tasks = TaskRepository(session)
        self.status_history = TaskStatusHistoryRepository(session)
        self.projects = ProjectRepository(session)
        self.workspace_members = WorkspaceMemberRepository(session)
        self.project_members = ProjectMemberRepository(session)
        self.users = UserRepository(session)
        self.activities = ActivityLogRepository(session)

    def create(
        self,
        workspace_id: UUID,
        project_id: UUID,
        actor_id: UUID,
        request: TaskCreate,
    ) -> Task:
        """Create a manager-owned task, validating any requested assignee."""
        with self.session.begin():
            _, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner", "admin"))
            if self.projects.lock_by_id(workspace_id, project_id) is None:
                raise project_not_found()
            if request.assigned_to is not None:
                self._require_eligible_assignee(
                    workspace_id,
                    project_id,
                    request.assigned_to,
                )
            task = self.tasks.add(
                Task(
                    workspace_id=workspace_id,
                    project_id=project_id,
                    title=request.title,
                    description=request.description,
                    status=request.status,
                    priority=request.priority,
                    due_date=request.due_date,
                    assigned_to=request.assigned_to,
                    created_by=actor_id,
                )
            )
            self.activities.add(
                ActivityLog(
                    workspace_id=workspace_id,
                    actor_id=actor_id,
                    action="task.created",
                    resource_type="task",
                    resource_id=task.id,
                )
            )

        cache_for_session(self.session).invalidate_workspace(workspace_id)
        publish_project_event(
            self.session, "task.created", workspace_id, project_id, task.id
        )
        logger.info("Task created successfully")
        if task.assigned_to is not None:
            enqueue_task_assignment(task.id, task.assigned_to)
        return task

    def list_for_user(
        self,
        workspace_id: UUID,
        project_id: UUID,
        actor_id: UUID,
        *,
        limit: int,
        offset: int,
        status: TaskStatus | None = None,
        priority: TaskPriority | None = None,
        search: str | None = None,
        assigned_to: UUID | None = None,
        sort_by: TaskSortBy = "created_at",
        sort_order: SortOrder = "desc",
    ) -> TaskPage:
        """List tasks only after database-backed access to their project."""
        with self.session.begin():
            require_project_access(
                self.session,
                workspace_id,
                project_id,
                actor_id,
            )
            cache = cache_for_session(self.session)
            key = cache.key(
                workspace_id,
                "tasks",
                actor_id,
                {
                    "status": status,
                    "priority": priority,
                    "search": search,
                    "assigned_to": assigned_to,
                    "sort_by": sort_by,
                    "sort_order": sort_order,
                    "limit": limit,
                    "offset": offset,
                },
                project_id=project_id,
            )
            cached = cache.get(key, TaskPage)
            if cached is not None:
                if (
                    cached.limit == limit
                    and cached.offset == offset
                    and cached.total >= 0
                    and len(cached.items) <= limit
                    and all(
                        item.workspace_id == workspace_id
                        and item.project_id == project_id
                        for item in cached.items
                    )
                ):
                    return cached
                cache.discard(key)
            tasks, total = self.tasks.list_for_project(
                workspace_id,
                project_id,
                limit=limit,
                offset=offset,
                status=status,
                priority=priority,
                search=search,
                assigned_to=assigned_to,
                sort_by=sort_by,
                sort_order=sort_order,
            )
            page = TaskPage(
                items=[TaskResponse.model_validate(task) for task in tasks],
                total=total,
                limit=limit,
                offset=offset,
            )
        cache.put(key, page)
        return page

    def get_for_user(
        self,
        workspace_id: UUID,
        project_id: UUID,
        task_id: UUID,
        actor_id: UUID,
    ) -> Task:
        """Read a task only after verifying all three resource identifiers."""
        with self.session.begin():
            return require_task_access(
                self.session,
                workspace_id,
                project_id,
                task_id,
                actor_id,
            )

    def update(
        self,
        workspace_id: UUID,
        project_id: UUID,
        task_id: UUID,
        actor_id: UUID,
        changes: TaskUpdate,
    ) -> Task:
        """Update only editable task fields under the workspace write lock."""
        with self.session.begin():
            _, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner", "admin"))
            self._lock_project(workspace_id, project_id)
            task = self._lock_task(workspace_id, project_id, task_id)
            for field, value in changes.model_dump(exclude_unset=True).items():
                setattr(task, field, value)
            changed = self.session.is_modified(task, include_collections=False)
            if changed:
                self.activities.add(
                    ActivityLog(
                        workspace_id=workspace_id,
                        actor_id=actor_id,
                        action="task.updated",
                        resource_type="task",
                        resource_id=task_id,
                    )
                )
            self.session.flush()

        cache_for_session(self.session).invalidate_workspace(workspace_id)
        logger.info("Task updated successfully")
        if changed:
            publish_project_event(
                self.session, "task.updated", workspace_id, project_id, task_id
            )
        return task

    def change_assignment(
        self,
        workspace_id: UUID,
        project_id: UUID,
        task_id: UUID,
        actor_id: UUID,
        assigned_to: UUID | None,
    ) -> Task:
        """Assign or unassign a task after validating current project access."""
        with self.session.begin():
            _, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner", "admin"))
            self._lock_project(workspace_id, project_id)
            task = self._lock_task(workspace_id, project_id, task_id)
            if assigned_to is not None:
                self._require_eligible_assignee(
                    workspace_id,
                    project_id,
                    assigned_to,
                )
            previous_assignee = task.assigned_to
            task.assigned_to = assigned_to
            if self.session.is_modified(task, include_collections=False):
                self.activities.add(
                    ActivityLog(
                        workspace_id=workspace_id,
                        actor_id=actor_id,
                        action="task.assignment_changed",
                        resource_type="task",
                        resource_id=task_id,
                    )
                )
            self.session.flush()

        cache_for_session(self.session).invalidate_workspace(workspace_id)
        logger.info("Task assignment changed successfully")
        if assigned_to != previous_assignee:
            publish_project_event(
                self.session,
                "task.assignment_changed",
                workspace_id,
                project_id,
                task_id,
            )
        if assigned_to is not None and assigned_to != previous_assignee:
            enqueue_task_assignment(task_id, assigned_to)
        return task

    def change_status(
        self,
        workspace_id: UUID,
        project_id: UUID,
        task_id: UUID,
        actor_id: UUID,
        status: TaskStatus,
    ) -> Task:
        """Allow members to change only their own assigned tasks' status."""
        with self.session.begin():
            _, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            self._lock_project(workspace_id, project_id)
            require_project_access(
                self.session,
                workspace_id,
                project_id,
                actor_id,
            )
            task = self._lock_task(workspace_id, project_id, task_id)
            if actor_membership.role == "member":
                if task.assigned_to != actor_id:
                    raise task_forbidden()
            elif actor_membership.role not in ("owner", "admin"):
                raise task_forbidden()
            old_status = task.status

            if old_status != status:
                task.status = status

                self.status_history.add(
                    TaskStatusHistory(
                        task_id=task_id,
                        old_status=old_status,
                        new_status=status,
                        changed_by=actor_id,
                    )
                )
                self.activities.add(
                    ActivityLog(
                        workspace_id=workspace_id,
                        actor_id=actor_id,
                        action="task.status_changed",
                        resource_type="task",
                        resource_id=task_id,
                    )
                )

        if old_status != status:
            cache_for_session(self.session).invalidate_workspace(workspace_id)
            publish_project_event(
                self.session, "task.status_changed", workspace_id, project_id, task_id
            )
            logger.info("Task status changed to %s", status)

        return task

    def change_priority(
        self,
        workspace_id: UUID,
        project_id: UUID,
        task_id: UUID,
        actor_id: UUID,
        priority: TaskPriority,
    ) -> Task:
        """Change priority only for a current workspace owner or admin."""
        with self.session.begin():
            _, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner", "admin"))
            self._lock_project(workspace_id, project_id)
            task = self._lock_task(workspace_id, project_id, task_id)
            old_priority = task.priority
            task.priority = priority
            if self.session.is_modified(task, include_collections=False):
                self.activities.add(
                    ActivityLog(
                        workspace_id=workspace_id,
                        actor_id=actor_id,
                        action="task.updated",
                        resource_type="task",
                        resource_id=task_id,
                    )
                )
            self.session.flush()

        cache_for_session(self.session).invalidate_workspace(workspace_id)
        logger.info("Task priority changed to %s", priority)
        if old_priority != priority:
            publish_project_event(
                self.session, "task.priority_changed", workspace_id, project_id, task_id
            )
        return task

    def delete(
        self,
        workspace_id: UUID,
        project_id: UUID,
        task_id: UUID,
        actor_id: UUID,
    ) -> None:
        """Delete a task without cascading to users or parent resources."""
        with self.session.begin():
            _, actor_membership = lock_workspace_and_actor(
                self.session,
                workspace_id,
                actor_id,
            )
            require_roles(actor_membership, ("owner", "admin"))
            self._lock_project(workspace_id, project_id)
            task = self._lock_task(workspace_id, project_id, task_id)
            self.session.delete(task)
            self.session.flush()
            self.activities.add(
                ActivityLog(
                    workspace_id=workspace_id,
                    actor_id=actor_id,
                    action="task.deleted",
                    resource_type="task",
                    resource_id=task_id,
                )
            )

        cache_for_session(self.session).invalidate_workspace(workspace_id)
        logger.info("Task deleted successfully")
        publish_project_event(
            self.session, "task.deleted", workspace_id, project_id, task_id
        )

    def list_status_history(
        self,
        workspace_id: UUID,
        project_id: UUID,
        task_id: UUID,
        actor_id: UUID,
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[TaskStatusHistory], int]:
        """Return status history only for an accessible task."""
        with self.session.begin():
            require_task_access(
                self.session,
                workspace_id,
                project_id,
                task_id,
                actor_id,
            )
            return self.status_history.list_for_task(
                task_id,
                limit=limit,
                offset=offset,
            )

    def _lock_project(self, workspace_id: UUID, project_id: UUID) -> None:
        if self.projects.lock_by_id(workspace_id, project_id) is None:
            raise project_not_found()

    def _lock_task(
        self,
        workspace_id: UUID,
        project_id: UUID,
        task_id: UUID,
    ) -> Task:
        task = self.tasks.get_for_project(
            workspace_id,
            project_id,
            task_id,
            for_update=True,
        )
        if task is None:
            raise task_not_found()
        return task

    def _require_eligible_assignee(
        self,
        workspace_id: UUID,
        project_id: UUID,
        user_id: UUID,
    ) -> User:
        membership = self.workspace_members.get(
            workspace_id,
            user_id,
            for_update=True,
        )
        user = self.users.get_by_id(user_id)
        if membership is None or user is None or not user.is_active:
            raise task_assignee_not_eligible()
        if membership.role not in ("owner", "admin"):
            project_assignment = self.project_members.get(
                workspace_id,
                project_id,
                user_id,
                for_update=True,
            )
            if project_assignment is None:
                raise task_assignee_not_eligible()
        return user
