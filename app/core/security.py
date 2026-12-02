"""Password hashing, JWT access tokens, and opaque refresh token helpers."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from pwdlib import PasswordHash

from app.core.config import Settings, get_settings

_password_hash = PasswordHash.recommended()
_dummy_password_hash = _password_hash.hash("projectflow-dummy-password-not-for-use")


def generate_refresh_token() -> str:
    """Generate an opaque bearer secret with 256 bits of random entropy."""
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    """Hash a high-entropy token for indexed lookup without retaining its secret."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    """Hash a password with the configured recommended Argon2id hasher."""
    return _password_hash.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Return whether a password matches an Argon2id hash."""
    return _password_hash.verify(password, password_hash)


def verify_dummy_password(password: str) -> None:
    """Perform a password hash verification when an account was not found."""
    _password_hash.verify(password, _dummy_password_hash)


def create_access_token(
    user_id: UUID,
    token_version: int,
    settings: Settings | None = None,
) -> str:
    """Create a signed HS256 token with bounded lifetime and identifying claims."""
    active_settings = settings or get_settings()
    now = datetime.now(UTC)
    secret = active_settings.jwt_secret
    if secret is None:
        raise RuntimeError("JWT secret was not initialized")
    return jwt.encode(
        {
            "sub": str(user_id),
            "tv": token_version,
            "iat": now,
            "exp": now
            + timedelta(minutes=active_settings.access_token_lifetime_minutes),
            "iss": active_settings.jwt_issuer,
            "aud": active_settings.jwt_audience,
        },
        secret.get_secret_value(),
        algorithm="HS256",
    )


def decode_access_token(
    token: str,
    settings: Settings | None = None,
) -> tuple[UUID, int]:
    """Verify access token signature, claims, issuer, audience, and expiry."""
    active_settings = settings or get_settings()
    secret = active_settings.jwt_secret
    if secret is None:
        raise RuntimeError("JWT secret was not initialized")
    claims = jwt.decode(
        token,
        secret.get_secret_value(),
        algorithms=["HS256"],
        issuer=active_settings.jwt_issuer,
        audience=active_settings.jwt_audience,
        options={"require": ["sub", "tv", "iat", "exp", "iss", "aud"]},
    )
    subject = claims["sub"]
    if not isinstance(subject, str):
        raise jwt.InvalidTokenError("Invalid token subject")
    user_id = UUID(subject)
    token_version = claims["tv"]
    if isinstance(token_version, bool) or not isinstance(token_version, int):
        raise jwt.InvalidTokenError("Invalid token version")
    return user_id, token_version
