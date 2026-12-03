"""Comment business rules, authorization, and transaction boundaries."""

import logging
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.events import publish_project_event
from app.core.exceptions import ApplicationError
from app.models.activity_log import ActivityLog
from app.models.comment import Comment
from app.models.user import User
from app.repositories.activity_log import ActivityLogRepository
from app.repositories.comment import CommentRepository
from app.services.task_access import require_task_access
from app.services.workspace_access import lock_workspace_and_actor

logger = logging.getLogger(__name__)


def comment_not_found() -> ApplicationError:
    """Hide comments absent from the requested task."""
    return ApplicationError(
        status_code=404,
        code="COMMENT_NOT_FOUND",
        message="Comment was not found",
    )


def comment_forbidden() -> ApplicationError:
    """Return a generic error when editing another author's comment."""
    return ApplicationError(
        status_code=403,
        code="COMMENT_FORBIDDEN",
        message="Only the comment author may modify this comment",
    )


class CommentService:
    """Create, list, edit, and delete comments on accessible tasks."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.comments = CommentRepository(session)
        self.activities = ActivityLogRepository(session)

    def create(
        self,
        workspace_id: UUID,
        project_id: UUID,
        task_id: UUID,
        actor_id: UUID,
        content: str,
    ) -> tuple[Comment, User]:
        """Create a comment after locking and authorizing its parent task."""
        with self.session.begin():
            lock_workspace_and_actor(self.session, workspace_id, actor_id)
            require_task_access(
                self.session,
                workspace_id,
                project_id,
                task_id,
                actor_id,
                for_update=True,
            )
            comment = self.comments.add(
                Comment(
                    task_id=task_id,
                    author_id=actor_id,
                    content=content,
                )
            )
            result = self.comments.get_for_task(task_id, comment.id)
            if result is None:
                raise comment_not_found()

            self.activities.add(
                ActivityLog(
                    workspace_id=workspace_id,
                    actor_id=actor_id,
                    action="comment.created",
                    resource_type="comment",
                    resource_id=comment.id,
                )
            )

        logger.info("Comment created successfully")
        publish_project_event(
            self.session,
            "comment.created",
            workspace_id,
            project_id,
            comment.id,
            task_id=task_id,
        )
        return result

    def list_for_user(
        self,
        workspace_id: UUID,
        project_id: UUID,
        task_id: UUID,
        actor_id: UUID,
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[Comment, User]], int]:
        """List comments only after checking current access to the parent task."""
        with self.session.begin():
            require_task_access(
                self.session,
                workspace_id,
                project_id,
                task_id,
                actor_id,
            )
            return self.comments.list_for_task(
                task_id,
                limit=limit,
                offset=offset,
            )

    def update(
        self,
        workspace_id: UUID,
        project_id: UUID,
        task_id: UUID,
        comment_id: UUID,
        actor_id: UUID,
        content: str,
    ) -> tuple[Comment, User]:
        """Edit only an author's comment after rechecking current task access."""
        with self.session.begin():
            lock_workspace_and_actor(self.session, workspace_id, actor_id)
            require_task_access(
                self.session,
                workspace_id,
                project_id,
                task_id,
                actor_id,
                for_update=True,
            )
            result = self.comments.get_for_task(
                task_id,
                comment_id,
                for_update=True,
            )
            if result is None:
                raise comment_not_found()
            comment, author = result
            if comment.author_id != actor_id:
                raise comment_forbidden()
            comment.content = content
            changed = self.session.is_modified(comment, include_collections=False)
            if changed:
                self.activities.add(
                    ActivityLog(
                        workspace_id=workspace_id,
                        actor_id=actor_id,
                        action="comment.updated",
                        resource_type="comment",
                        resource_id=comment_id,
                    )
                )
            self.session.flush()

        logger.info("Comment updated successfully")
        if changed:
            publish_project_event(
                self.session,
                "comment.updated",
                workspace_id,
                project_id,
                comment_id,
                task_id=task_id,
            )
        return comment, author

    def delete(
        self,
        workspace_id: UUID,
        project_id: UUID,
        task_id: UUID,
        comment_id: UUID,
        actor_id: UUID,
    ) -> None:
        """Delete only an author's comment under the parent-task locks."""
        with self.session.begin():
            lock_workspace_and_actor(self.session, workspace_id, actor_id)
            require_task_access(
                self.session,
                workspace_id,
                project_id,
                task_id,
                actor_id,
                for_update=True,
            )
            result = self.comments.get_for_task(
                task_id,
                comment_id,
                for_update=True,
            )
            if result is None:
                raise comment_not_found()
            comment, _ = result
            if comment.author_id != actor_id:
                raise comment_forbidden()
            self.session.delete(comment)
            self.session.flush()
            self.activities.add(
                ActivityLog(
                    workspace_id=workspace_id,
                    actor_id=actor_id,
                    action="comment.deleted",
                    resource_type="comment",
                    resource_id=comment_id,
                )
            )

        logger.info("Comment deleted successfully")
        publish_project_event(
            self.session,
            "comment.deleted",
            workspace_id,
            project_id,
            comment_id,
            task_id=task_id,
        )
