"""Database access for task-scoped comments."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.comment import Comment
from app.models.user import User


class CommentRepository:
    """Comment persistence and joined safe-author queries."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, comment: Comment) -> Comment:
        """Insert a comment inside the caller's transaction."""
        self.session.add(comment)
        self.session.flush()
        return comment

    def get_for_task(
        self,
        task_id: UUID,
        comment_id: UUID,
        *,
        for_update: bool = False,
    ) -> tuple[Comment, User] | None:
        """Load a comment only within its parent task and include its author."""
        statement = (
            select(Comment, User)
            .join(User, User.id == Comment.author_id)
            .where(
                Comment.task_id == task_id,
                Comment.id == comment_id,
            )
        )
        if for_update:
            statement = statement.with_for_update(of=Comment)
        row = self.session.execute(statement).one_or_none()
        if row is None:
            return None
        comment, author = row
        return comment, author

    def list_for_task(
        self,
        task_id: UUID,
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[Comment, User]], int]:
        """Return chronologically ordered comments and authors in one query."""
        total = self.session.scalar(
            select(func.count(Comment.id)).where(Comment.task_id == task_id)
        )
        statement = (
            select(Comment, User)
            .join(User, User.id == Comment.author_id)
            .where(Comment.task_id == task_id)
            .order_by(Comment.created_at.asc(), Comment.id.asc())
            .limit(limit)
            .offset(offset)
        )
        items = [
            (comment, author) for comment, author in self.session.execute(statement)
        ]
        return items, total or 0
