"""Authentication business logic and transactions."""

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import ApplicationError
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_dummy_password,
    verify_password,
)
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.repositories.refresh_token import RefreshTokenRepository
from app.repositories.user import UserRepository
from app.schemas.auth import LoginRequest, RegisterRequest, TokenResponse

logger = logging.getLogger(__name__)


def _duplicate_email_error() -> ApplicationError:
    return ApplicationError(
        status_code=409,
        code="EMAIL_ALREADY_REGISTERED",
        message="An account with this email already exists",
    )


class AuthService:
    """Registration, login, and transactional refresh-session lifecycle."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.users = UserRepository(session)
        self.refresh_tokens = RefreshTokenRepository(session)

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

    def login(self, request: LoginRequest) -> TokenResponse:
        """Verify current credentials under the password-change lock."""
        normalized_email = str(request.email).strip().casefold()
        with self.session.begin():
            user = self.users.get_by_email(normalized_email)
            if user is not None:
                user = self.users.get_by_id(user.id, for_update=True)
            if user is None:
                verify_dummy_password(request.password)
                logger.warning("Login failed: invalid credentials")
                raise self._invalid_credentials()
            if (
                not verify_password(request.password, user.hashed_password)
                or not user.is_active
            ):
                logger.warning("Login failed: invalid credentials")
                raise self._invalid_credentials()
            tokens, _ = self._issue_tokens(user, datetime.now(UTC))

        logger.info("User logged in successfully")
        return tokens

    def refresh(self, raw_token: str) -> TokenResponse:
        """Rotate once; commit family revocation before rejecting token reuse."""
        token_hash = hash_refresh_token(raw_token)
        tokens = None
        with self.session.begin():
            token = self.refresh_tokens.get_by_hash(token_hash)
            if token is None:
                raise self._invalid_refresh_token()
            # All session writes lock the user first, then reload the token.
            user = self.users.get_by_id(token.user_id, for_update=True)
            token = self.refresh_tokens.get_by_hash(token_hash, for_update=True)
            if user is None or token is None:
                raise self._invalid_refresh_token()
            now = datetime.now(UTC)
            if not user.is_active:
                self.refresh_tokens.revoke_for_user(user.id, now)
            elif token.revoked_at is not None:
                if token.replaced_by_id is not None:
                    self.refresh_tokens.revoke_family(user.id, token.family_id, now)
                    logger.warning("Refresh token reuse detected; family revoked")
            elif token.expires_at > now:
                tokens, replacement = self._issue_tokens(
                    user,
                    now,
                    family_id=token.family_id,
                    expires_at=token.expires_at,
                )
                token.revoked_at = now
                token.replaced_by_id = replacement.id
                self.session.flush()

        # Raising inside the transaction would undo security-related revocation.
        if tokens is None:
            raise self._invalid_refresh_token()
        logger.info("Refresh token rotated successfully")
        return tokens

    def logout(self, raw_token: str) -> None:
        """Idempotently revoke this login family, including a rotated descendant."""
        token_hash = hash_refresh_token(raw_token)
        with self.session.begin():
            token = self.refresh_tokens.get_by_hash(token_hash)
            if token is not None:
                user = self.users.get_by_id(token.user_id, for_update=True)
                token = self.refresh_tokens.get_by_hash(token_hash, for_update=True)
                if user is not None and token is not None:
                    self.refresh_tokens.revoke_family(
                        user.id, token.family_id, datetime.now(UTC)
                    )
        logger.info("Refresh session logged out")

    def _issue_tokens(
        self,
        user: User,
        now: datetime,
        *,
        family_id: UUID | None = None,
        expires_at: datetime | None = None,
    ) -> tuple[TokenResponse, RefreshToken]:
        """Issue under the user lock; rotations keep the login's absolute expiry."""
        settings = get_settings()
        raw_token = generate_refresh_token()
        token = self.refresh_tokens.add(
            RefreshToken(
                user_id=user.id,
                token_hash=hash_refresh_token(raw_token),
                family_id=family_id or uuid4(),
                created_at=now,
                expires_at=expires_at
                or now + timedelta(days=settings.refresh_token_lifetime_days),
            )
        )
        return (
            TokenResponse(
                access_token=create_access_token(user.id, user.token_version, settings),
                refresh_token=raw_token,
            ),
            token,
        )

    @staticmethod
    def _invalid_refresh_token() -> ApplicationError:
        return ApplicationError(
            status_code=401,
            code="INVALID_REFRESH_TOKEN",
            message="Refresh token is invalid or no longer usable",
            headers={"WWW-Authenticate": "Bearer"},
        )

    @staticmethod
    def _invalid_credentials() -> ApplicationError:
        return ApplicationError(
            status_code=401,
            code="INVALID_CREDENTIALS",
            message="Email or password is incorrect",
            headers={"WWW-Authenticate": "Bearer"},
        )
