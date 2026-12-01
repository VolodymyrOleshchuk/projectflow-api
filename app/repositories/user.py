"""Database access for user records."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import User


class UserRepository:
    """User-specific queries and persistence operations."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_id(self, user_id: UUID) -> User | None:
        """Find a user by UUID."""
        return self.session.scalar(select(User).where(User.id == user_id))

    def get_by_email(self, email: str) -> User | None:
        """Find a user by normalized email."""
        return self.session.scalar(select(User).where(User.email == email))

    def add(self, user: User) -> User:
        """Add a user to the current transaction."""
        self.session.add(user)
        self.session.flush()
        return user
