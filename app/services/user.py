"""User profile and password management business logic."""

import logging
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ApplicationError
from app.core.security import hash_password, verify_password
from app.models.user import User
from app.repositories.refresh_token import RefreshTokenRepository
from app.repositories.user import UserRepository
from app.schemas.user import ChangePasswordRequest, UserProfileUpdate

logger = logging.getLogger(__name__)


class UserService:
    """Profile updates and password changes with explicit transactions."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.users = UserRepository(session)
        self.refresh_tokens = RefreshTokenRepository(session)

    def get_profile(self, user_id: UUID) -> User:
        """Return a user's public profile source record."""
        user = self.users.get_by_id(user_id)
        if user is None:
            raise self._not_found()
        return user

    def update_profile(self, user_id: UUID, update: UserProfileUpdate) -> User:
        """Apply allowed changes and safely handle duplicate email races."""
        changes = update.model_dump(exclude_unset=True)
        if "email" in changes:
            changes["email"] = str(changes["email"]).strip().casefold()
        try:
            with self.session.begin():
                user = self.users.get_by_id(user_id)
                if user is None:
                    raise self._not_found()
                if (
                    "email" in changes
                    and self.users.get_by_email(changes["email"]) is not None
                    and changes["email"] != user.email
                ):
                    raise self._duplicate_email_error()
                for field, value in changes.items():
                    setattr(user, field, value)
                self.session.flush()

            logger.info("User profile updated successfully")
            return user
        except IntegrityError:
            if (
                "email" in changes
                and self.users.get_by_email(changes["email"]) is not None
            ):
                raise self._duplicate_email_error() from None
            raise

    def change_password(
        self,
        user_id: UUID,
        request: ChangePasswordRequest,
    ) -> None:
        """Replace a password and revoke access and refresh tokens atomically."""
        with self.session.begin():
            user = self.users.get_by_id(user_id, for_update=True)
            if user is None:
                raise self._not_found()
            if not verify_password(request.current_password, user.hashed_password):
                raise ApplicationError(
                    status_code=400,
                    code="INVALID_CURRENT_PASSWORD",
                    message="Current password is incorrect",
                )
            if request.current_password == request.new_password:
                raise ApplicationError(
                    status_code=400,
                    code="PASSWORD_UNCHANGED",
                    message="New password must differ from the current password",
                )
            user.hashed_password = hash_password(request.new_password)
            user.token_version += 1
            self.session.flush()
            self.refresh_tokens.revoke_for_user(user_id, datetime.now(UTC))

        logger.info("User password changed successfully")

    @staticmethod
    def _not_found() -> ApplicationError:
        return ApplicationError(
            status_code=404,
            code="USER_NOT_FOUND",
            message="User was not found",
        )

    @staticmethod
    def _duplicate_email_error() -> ApplicationError:
        return ApplicationError(
            status_code=409,
            code="EMAIL_ALREADY_REGISTERED",
            message="An account with this email already exists",
        )
