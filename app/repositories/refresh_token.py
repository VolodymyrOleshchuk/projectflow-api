"""Refresh token lookups and scoped revocations inside caller transactions."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select, tuple_, update
from sqlalchemy.orm import Session

from app.models.refresh_token import RefreshToken


class RefreshTokenRepository:
    """Persist token hashes; never accept or store plaintext token values."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, token: RefreshToken) -> RefreshToken:
        self.session.add(token)
        self.session.flush()
        return token

    def expired_families(
        self, cutoff: datetime, *, limit: int
    ) -> list[tuple[UUID, UUID]]:
        """Bound the number of candidate families, never individual chain records."""
        rows = self.session.execute(
            select(RefreshToken.user_id, RefreshToken.family_id)
            .group_by(RefreshToken.user_id, RefreshToken.family_id)
            .having(func.max(RefreshToken.expires_at) < cutoff)
            .order_by(
                func.max(RefreshToken.expires_at),
                RefreshToken.user_id,
                RefreshToken.family_id,
            )
            .limit(limit)
        )
        return [(row.user_id, row.family_id) for row in rows]

    def delete_expired_families(
        self, families: list[tuple[UUID, UUID]], cutoff: datetime
    ) -> int:
        """Recheck whole-family expiry after the caller locks the parent users."""
        eligible = (
            select(RefreshToken.user_id, RefreshToken.family_id)
            .where(tuple_(RefreshToken.user_id, RefreshToken.family_id).in_(families))
            .group_by(RefreshToken.user_id, RefreshToken.family_id)
            .having(func.max(RefreshToken.expires_at) < cutoff)
        )
        result = self.session.execute(
            delete(RefreshToken).where(
                tuple_(RefreshToken.user_id, RefreshToken.family_id).in_(eligible)
            ),
            execution_options={"synchronize_session": False},
        )
        return result.rowcount

    def get_by_hash(
        self,
        token_hash: str,
        *,
        for_update: bool = False,
    ) -> RefreshToken | None:
        """Reload token state after the service locks its parent user."""
        statement = select(RefreshToken).where(RefreshToken.token_hash == token_hash)
        if for_update:
            statement = statement.with_for_update().execution_options(
                populate_existing=True
            )
        return self.session.scalar(statement)

    def revoke_for_user(self, user_id: UUID, revoked_at: datetime) -> None:
        """Revoke all sessions after locking the user, including rotated children."""
        self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=revoked_at)
        )

    def revoke_family(
        self,
        user_id: UUID,
        family_id: UUID,
        revoked_at: datetime,
    ) -> None:
        """Revoke only this user's affected login session."""
        self.session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.family_id == family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
        )
