"""Database access for user records."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import User


class UserRepository:
    """User-specific queries and persistence operations."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_id(
        self,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> User | None:
        statement = select(User).where(User.id == user_id)

        if for_update:
            statement = statement.with_for_update()
            statement = statement.execution_options(populate_existing=True)

        return self.session.scalar(statement)

    def get_by_email(self, email: str) -> User | None:
        """Find a user by normalized email."""
        return self.session.scalar(select(User).where(User.email == email))

    def lock_available_ids(self, user_ids: Sequence[UUID]) -> set[UUID]:
        """Maintenance skips users currently involved in authentication writes."""
        return set(
            self.session.scalars(
                select(User.id)
                .where(User.id.in_(user_ids))
                .order_by(User.id)
                .with_for_update(skip_locked=True)
            )
        )

    def add(self, user: User) -> User:
        """Add a user to the current transaction."""
        self.session.add(user)
        self.session.flush()
        return user
