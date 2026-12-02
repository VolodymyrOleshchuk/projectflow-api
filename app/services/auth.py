"""Authentication business logic and transactions."""

import logging

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import ApplicationError
from app.core.security import (
    create_access_token,
    hash_password,
    verify_dummy_password,
    verify_password,
)
from app.models.user import User
from app.repositories.user import UserRepository
from app.schemas.auth import LoginRequest, RegisterRequest

logger = logging.getLogger(__name__)


def _duplicate_email_error() -> ApplicationError:
    return ApplicationError(
        status_code=409,
        code="EMAIL_ALREADY_REGISTERED",
        message="An account with this email already exists",
    )


class AuthService:
    """Registration and credential verification rules."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.users = UserRepository(session)

    def register(self, request: RegisterRequest) -> User:
        """Create a user, translating concurrent email conflicts to HTTP 409."""
        normalized_email = str(request.email).strip().casefold()
        hashed_password = hash_password(request.password)
        try:
            with self.session.begin():
                if self.users.get_by_email(normalized_email) is not None:
                    raise _duplicate_email_error()
                user = User(
                    email=normalized_email,
                    full_name=request.full_name,
                    hashed_password=hashed_password,
                )
                user = self.users.add(user)

            logger.info("User registered successfully")
            return user
        except IntegrityError:
            if self.users.get_by_email(normalized_email) is not None:
                raise _duplicate_email_error() from None
            raise

    def login(self, request: LoginRequest) -> str:
        """Verify credentials generically and return a signed access token."""
        normalized_email = str(request.email).strip().casefold()
        user = self.users.get_by_email(normalized_email)

        if user is None:
            verify_dummy_password(request.password)
            logger.warning("Login failed: invalid credentials")
            raise self._invalid_credentials()

        if not verify_password(request.password, user.hashed_password):
            logger.warning("Login failed: invalid credentials")
            raise self._invalid_credentials()

        if not user.is_active:
            logger.warning("Login failed: invalid credentials")
            raise self._invalid_credentials()

        token = create_access_token(
            user.id,
            user.token_version,
            get_settings(),
        )

        logger.info("User logged in successfully")
        return token

    @staticmethod
    def _invalid_credentials() -> ApplicationError:
        return ApplicationError(
            status_code=401,
            code="INVALID_CREDENTIALS",
            message="Email or password is incorrect",
            headers={"WWW-Authenticate": "Bearer"},
        )
