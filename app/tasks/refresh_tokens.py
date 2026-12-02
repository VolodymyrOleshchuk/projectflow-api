"""Periodic refresh-session retention maintenance."""

import logging
from datetime import UTC, datetime, timedelta

from celery import Task
from sqlalchemy.exc import DBAPIError, OperationalError

from app.core.celery_app import CLEANUP_TASK, celery_app
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.services.refresh_token_cleanup import RefreshTokenCleanupService

logger = logging.getLogger(__name__)


def _is_transient(error: DBAPIError) -> bool:
    code = getattr(error.orig, "sqlstate", None)
    return (
        error.connection_invalidated
        or (isinstance(error, OperationalError) and code is None)
        or (isinstance(code, str) and code.startswith("08"))
        or code
        in {"40001", "40P01", "55P03", "57014", "57P01", "57P02", "57P03", "53300"}
    )


@celery_app.task(bind=True, name=CLEANUP_TASK, max_retries=3, ignore_result=True)
def cleanup_refresh_tokens(self: Task) -> int:
    settings = get_settings()
    if not settings.refresh_token_cleanup_enabled:
        return 0
    cutoff = datetime.now(UTC) - timedelta(days=settings.refresh_token_retention_days)
    try:
        with SessionLocal() as session:
            removed = RefreshTokenCleanupService(session).cleanup(cutoff)
    except DBAPIError as error:
        logger.warning("Refresh token cleanup database operation failed")
        if _is_transient(error) and self.request.retries < self.max_retries:
            raise self.retry(
                exc=RuntimeError("Transient cleanup database failure"),
                countdown=5 * (2**self.request.retries),
                throw=False,
            ) from None
        raise RuntimeError("Refresh token cleanup failed") from None
    except Exception:
        logger.warning("Refresh token cleanup failed")
        raise RuntimeError("Refresh token cleanup failed") from None
    logger.info("Refresh token cleanup removed %d records", removed)
    return removed
