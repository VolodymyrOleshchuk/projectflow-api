"""Assignment email delivery with bounded retries and fresh database reads."""

import logging
import smtplib
import socket
import ssl
from uuid import UUID

from celery import Task

from app.core.celery_app import ASSIGNMENT_EMAIL_TASK, celery_app
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.email import SmtpEmailService
from app.services.notifications import AssignmentNotificationService

logger = logging.getLogger(__name__)


def _is_transient(error: Exception) -> bool:
    if isinstance(
        error, (smtplib.SMTPAuthenticationError, smtplib.SMTPNotSupportedError)
    ):
        return False
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return any(400 <= code < 500 for code, _ in error.recipients.values())
    if isinstance(error, smtplib.SMTPResponseException):
        return 400 <= error.smtp_code < 500
    if isinstance(error, smtplib.SMTPServerDisconnected):
        return True
    if isinstance(error, (smtplib.SMTPException, ssl.SSLError)):
        return False
    if isinstance(error, socket.gaierror):
        return error.errno == socket.EAI_AGAIN
    return isinstance(error, OSError)


@celery_app.task(
    bind=True, name=ASSIGNMENT_EMAIL_TASK, max_retries=3, ignore_result=True
)
def send_task_assignment_email(self: Task, task_id: str, recipient_id: str) -> bool:
    settings = get_settings()
    if not settings.email_notifications_enabled:
        return False
    try:
        with SessionLocal() as session:
            assignment = AssignmentNotificationService(session).load(
                UUID(task_id), UUID(recipient_id)
            )
        if assignment is None:
            logger.info("Obsolete or unauthorized assignment notification skipped")
            return False
        SmtpEmailService(settings).send(
            assignment.recipient,
            "ProjectFlow: task assigned to you",
            "You have been assigned a task in ProjectFlow.\n\n"
            f"Task: {assignment.task_title}\n"
            f"Project: {assignment.project_name}\n",
        )
    except Exception as error:
        logger.warning("Assignment email delivery failed")
        if _is_transient(error) and self.request.retries < self.max_retries:
            raise self.retry(
                exc=RuntimeError("Transient assignment email delivery failure"),
                countdown=5 * (2**self.request.retries),
                throw=False,
            ) from None
        raise RuntimeError("Assignment email delivery failed") from None
    logger.info("Assignment email delivered")
    return True
