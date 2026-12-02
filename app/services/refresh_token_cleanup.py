"""Transactional cleanup of fully expired refresh-token families."""

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.repositories.refresh_token import RefreshTokenRepository
from app.repositories.user import UserRepository


class RefreshTokenCleanupService:
    """One bounded batch under the same parent lock used by authentication."""

    BATCH_SIZE = 100

    def __init__(self, session: Session) -> None:
        self.session = session
        self.tokens = RefreshTokenRepository(session)
        self.users = UserRepository(session)

    def cleanup(self, cutoff: datetime) -> int:
        with self.session.begin():
            self.session.execute(text("SET LOCAL statement_timeout = '10s'"))
            self.session.execute(text("SET LOCAL lock_timeout = '1s'"))
            families = self.tokens.expired_families(cutoff, limit=self.BATCH_SIZE)
            if not families:
                return 0
            locked_users = self.users.lock_available_ids(
                sorted({user_id for user_id, _ in families})
            )
            families = [pair for pair in families if pair[0] in locked_users]
            if not families:
                return 0
            return self.tokens.delete_expired_families(families, cutoff)
