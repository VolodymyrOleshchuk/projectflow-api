"""Best-effort enqueueing after task business transactions commit."""

import logging
from uuid import UUID

from app.core.celery_app import ASSIGNMENT_EMAIL_TASK, celery_app
from app.core.config import get_settings

logger = logging.getLogger(__name__)


def enqueue_task_assignment(task_id: UUID, recipient_id: UUID) -> None:
    if not get_settings().email_notifications_enabled:
        return
    try:
        celery_app.send_task(
            ASSIGNMENT_EMAIL_TASK,
            args=[str(task_id), str(recipient_id)],
            retry=False,
        )
    except Exception:
        # The database already committed; never expose broker errors or fail HTTP.
        logger.warning("Assignment notification could not be enqueued")
