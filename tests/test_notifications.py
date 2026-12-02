"""Assignment transactions, worker authorization, SMTP safety, and delivery retries."""

import smtplib
import socket
import ssl
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, Mock
from uuid import UUID, uuid4

import pytest
from celery.exceptions import Retry
from kombu.exceptions import OperationalError
from pydantic import ValidationError
from sqlalchemy import delete, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.celery_app import ASSIGNMENT_EMAIL_TASK, celery_app
from app.core.config import Settings, get_settings
from app.core.email import SmtpEmailService
from app.core.exceptions import ApplicationError
from app.models.project_member import ProjectMember
from app.models.task import Task
from app.models.user import User
from app.models.workspace_member import WorkspaceMember
from app.schemas.task import TaskCreate, TaskUpdate
from app.services.task import TaskService
from app.tasks.notifications import send_task_assignment_email
from tests.test_tasks import _cleanup_seeded_rows, _seed_task

Context = tuple[sessionmaker[Session], UUID, UUID, UUID, UUID, UUID]


@pytest.fixture
def context(test_engine: Engine) -> Iterator[Context]:
    rows = _seed_task(test_engine, assigned=True)
    try:
        yield rows
    finally:
        _, owner, target, workspace, _, _ = rows
        _cleanup_seeded_rows(test_engine, (owner, target), workspace)


@pytest.fixture
def enabled_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    settings = get_settings().model_copy(update={"email_notifications_enabled": True})
    monkeypatch.setattr("app.core.notifications.get_settings", lambda: settings)
    monkeypatch.setattr("app.tasks.notifications.get_settings", lambda: settings)
    return settings


@pytest.fixture
def publisher(enabled_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Mock:
    mock = Mock()
    monkeypatch.setattr(celery_app, "send_task", mock)
    return mock


def assign(context: Context, recipient: UUID | None, *, actor: UUID | None = None):
    factory, owner, _, workspace, project, task = context
    with factory() as session:
        return TaskService(session).change_assignment(
            workspace, project, task, actor or owner, recipient
        )


def test_create_with_assignee_enqueues_only_after_commit(
    context: Context,
    publisher: Mock,
) -> None:
    factory, owner, target, workspace, project, _ = context

    def verify_committed(name: str, **kwargs: Any) -> None:
        assert name == ASSIGNMENT_EMAIL_TASK
        task_id, recipient = kwargs["args"]
        with factory() as independent:
            persisted = independent.get(Task, UUID(task_id))
            assert persisted is not None and persisted.assigned_to == UUID(recipient)

    publisher.side_effect = verify_committed
    with factory() as session:
        task = TaskService(session).create(
            workspace,
            project,
            owner,
            TaskCreate(title="Assignment test", assigned_to=target),
        )
    publisher.assert_called_once_with(
        ASSIGNMENT_EMAIL_TASK, args=[str(task.id), str(target)], retry=False
    )
    assert "example.com" not in str(publisher.call_args)
    assert "Assignment test" not in str(publisher.call_args)


def test_assignment_and_reassignment_enqueue_once_each(
    context: Context,
    publisher: Mock,
) -> None:
    _, owner, target, _, _, task = context
    assign(context, None)
    publisher.assert_not_called()
    assign(context, target)
    assign(context, owner)
    assert publisher.call_count == 2
    assert [call.kwargs["args"] for call in publisher.call_args_list] == [
        [str(task), str(target)],
        [str(task), str(owner)],
    ]


def test_unchanged_unassigned_and_unrelated_updates_do_not_enqueue(
    context: Context,
    publisher: Mock,
) -> None:
    factory, owner, target, workspace, project, task = context
    assign(context, target)
    assign(context, None)
    assign(context, None)
    with factory() as session:
        TaskService(session).update(
            workspace, project, task, owner, TaskUpdate(title="Updated")
        )
    with factory() as session:
        TaskService(session).create(
            workspace, project, owner, TaskCreate(title="Unassigned")
        )
    publisher.assert_not_called()


def test_validation_authorization_and_rollback_do_not_enqueue(
    context: Context,
    publisher: Mock,
) -> None:
    factory, owner, target, workspace, project, task = context
    for recipient, actor in ((uuid4(), owner), (owner, target)):
        with pytest.raises(ApplicationError):
            assign(context, recipient, actor=actor)
    with factory() as session:

        def fail_commit(_session: Session) -> None:
            raise RuntimeError("simulated commit failure")

        event.listen(session, "before_commit", fail_commit)
        with pytest.raises(RuntimeError, match="simulated commit failure"):
            TaskService(session).change_assignment(
                workspace, project, task, owner, owner
            )
    with factory() as session:
        assert session.get(Task, task).assigned_to == target
    publisher.assert_not_called()


def test_disabled_enqueue_and_broker_failure_preserve_business_writes(
    context: Context,
    publisher: Mock,
    enabled_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    factory, owner, target, _, _, task = context
    monkeypatch.setattr(
        "app.core.notifications.get_settings",
        lambda: enabled_settings.model_copy(
            update={"email_notifications_enabled": False}
        ),
    )
    assign(context, owner)
    publisher.assert_not_called()
    monkeypatch.setattr("app.core.notifications.get_settings", lambda: enabled_settings)
    publisher.side_effect = OperationalError(
        "redis://private:password@host; secret@example.com"
    )
    assert assign(context, target).assigned_to == target
    with factory() as session:
        assert session.get(Task, task).assigned_to == target
    assert "Assignment notification could not be enqueued" in caplog.text
    assert "password" not in caplog.text and "secret@example.com" not in caplog.text


@pytest.fixture
def worker(
    context: Context, enabled_settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    factory, _, target, _, _, task = context
    sessions = []

    def create_session():
        session = factory()
        sessions.append(session)
        return session

    monkeypatch.setattr("app.tasks.notifications.SessionLocal", create_session)
    smtp = Mock()
    monkeypatch.setattr(SmtpEmailService, "send", smtp)
    return str(task), str(target), smtp, sessions


def test_worker_reads_current_data_using_independent_sessions(
    context: Context,
    worker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    task_id, recipient_id, smtp, sessions = worker
    factory, _, target, _, _, task = context
    with factory.begin() as session:
        session.get(Task, task).description = "Private task description"
        email = session.get(User, target).email
    assert send_task_assignment_email.run(task_id, recipient_id)
    assert send_task_assignment_email.run(task_id, recipient_id)
    assert sessions[0] is not sessions[1]
    recipient, subject, body = smtp.call_args.args
    assert recipient == email
    assert subject == "ProjectFlow: task assigned to you"
    assert "Task Race" in body and "Task Race Project" in body
    assert "Private task description" not in body
    assert email not in caplog.text and "Private task description" not in caplog.text


@pytest.mark.parametrize(
    "change",
    [
        "deleted",
        "reassigned",
        "unassigned",
        "inactive",
        "workspace_access",
        "project_access",
    ],
)
def test_worker_skips_obsolete_or_unauthorized_notifications(
    context: Context, worker, change: str
) -> None:
    factory, owner, target, workspace, project, task = context
    with factory.begin() as session:
        if change == "deleted":
            session.delete(session.get(Task, task))
        elif change in {"reassigned", "unassigned"}:
            session.get(Task, task).assigned_to = (
                owner if change == "reassigned" else None
            )
        elif change == "inactive":
            session.get(User, target).is_active = False
        elif change == "workspace_access":
            session.execute(
                delete(WorkspaceMember).where(
                    WorkspaceMember.workspace_id == workspace,
                    WorkspaceMember.user_id == target,
                )
            )
        else:
            session.execute(
                delete(ProjectMember).where(
                    ProjectMember.project_id == project, ProjectMember.user_id == target
                )
            )
    task_id, recipient_id, smtp, _ = worker
    assert not send_task_assignment_email.run(task_id, recipient_id)
    smtp.assert_not_called()


def test_worker_uses_current_role_and_does_not_require_manager_project_membership(
    context: Context, worker
) -> None:
    factory, _, target, workspace, project, _ = context
    task_id, recipient_id, smtp, _ = worker
    with factory.begin() as session:
        session.get(WorkspaceMember, (workspace, target)).role = "admin"
        session.execute(
            delete(ProjectMember).where(
                ProjectMember.project_id == project, ProjectMember.user_id == target
            )
        )
    assert send_task_assignment_email.run(task_id, recipient_id)
    smtp.reset_mock()
    with factory.begin() as session:
        session.get(WorkspaceMember, (workspace, target)).role = "member"
    assert not send_task_assignment_email.run(task_id, recipient_id)
    smtp.assert_not_called()


def test_disabled_worker_does_not_open_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings().model_copy(update={"email_notifications_enabled": False})
    monkeypatch.setattr("app.tasks.notifications.get_settings", lambda: settings)
    factory = Mock(side_effect=AssertionError("Disabled task opened database"))
    monkeypatch.setattr("app.tasks.notifications.SessionLocal", factory)
    assert not send_task_assignment_email.run(str(uuid4()), str(uuid4()))
    factory.assert_not_called()


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("private SMTP data"),
        ConnectionRefusedError("private SMTP data"),
        smtplib.SMTPServerDisconnected("private SMTP data"),
        smtplib.SMTPDataError(451, b"private SMTP data"),
        smtplib.SMTPRecipientsRefused(
            {"secret@example.com": (450, b"private SMTP data")}
        ),
        socket.gaierror(socket.EAI_AGAIN, "private SMTP data"),
    ],
)
def test_transient_delivery_errors_retry_with_backoff(
    worker,
    error: Exception,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    task_id, recipient_id, smtp, _ = worker
    smtp.side_effect = error
    retry = Mock(return_value=Retry("safe retry"))
    monkeypatch.setattr(send_task_assignment_email, "retry", retry)
    send_task_assignment_email.push_request(retries=1)
    try:
        with pytest.raises(Retry):
            send_task_assignment_email.run(task_id, recipient_id)
    finally:
        send_task_assignment_email.pop_request()
    assert retry.call_args.kwargs["countdown"] == 10
    assert (
        str(retry.call_args.kwargs["exc"])
        == "Transient assignment email delivery failure"
    )
    assert (
        "private SMTP data" not in caplog.text
        and "secret@example.com" not in caplog.text
    )


@pytest.mark.parametrize(
    "error",
    [
        smtplib.SMTPAuthenticationError(454, b"private SMTP data"),
        smtplib.SMTPDataError(550, b"private SMTP data"),
        smtplib.SMTPRecipientsRefused(
            {"secret@example.com": (550, b"private SMTP data")}
        ),
        smtplib.SMTPNotSupportedError("private SMTP data"),
        ssl.SSLCertVerificationError("private SMTP data"),
        socket.gaierror(socket.EAI_NONAME, "private SMTP data"),
        ValueError("private SMTP data"),
    ],
)
def test_permanent_errors_do_not_retry(
    worker,
    error: Exception,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    task_id, recipient_id, smtp, _ = worker
    smtp.side_effect = error
    retry = Mock()
    monkeypatch.setattr(send_task_assignment_email, "retry", retry)
    with pytest.raises(RuntimeError, match="^Assignment email delivery failed$"):
        send_task_assignment_email.run(task_id, recipient_id)
    retry.assert_not_called()
    assert (
        "private SMTP data" not in caplog.text
        and "secret@example.com" not in caplog.text
    )


def test_retries_are_bounded_and_recheck_changed_assignment(
    context: Context, worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id, recipient_id, smtp, _ = worker
    smtp.side_effect = TimeoutError("private SMTP data")
    retry = Mock()
    monkeypatch.setattr(send_task_assignment_email, "retry", retry)
    send_task_assignment_email.push_request(retries=3)
    try:
        with pytest.raises(RuntimeError, match="^Assignment email delivery failed$"):
            send_task_assignment_email.run(task_id, recipient_id)
    finally:
        send_task_assignment_email.pop_request()
    retry.assert_not_called()
    factory, _, _, _, _, task = context
    with factory.begin() as session:
        session.get(Task, task).assigned_to = None
    smtp.reset_mock()
    assert not send_task_assignment_email.run(task_id, recipient_id)
    smtp.assert_not_called()


@pytest.mark.parametrize(
    "settings",
    [
        {"smtp_port": 0},
        {"smtp_port": 65536},
        {"smtp_timeout_seconds": 0},
        {"smtp_timeout_seconds": 11},
        {"smtp_timeout_seconds": float("nan")},
        {"smtp_host": ""},
        {"smtp_host": "mail\r\nhost"},
        {"smtp_from_email": "sender@example.com\r\nBcc: victim@example.com"},
        {"smtp_ssl": True, "smtp_starttls": True},
        {"smtp_username": "private-user"},
        {"smtp_password": "private-password"},
        {"smtp_username": "private-user", "smtp_password": "private-password"},
    ],
)
def test_invalid_smtp_configuration(settings: dict[str, object]) -> None:
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, **settings)
    assert "private-password" not in str(error.value)


@pytest.mark.parametrize("transport", ["plain", "starttls", "ssl"])
def test_smtp_message_headers_content_and_security(
    transport: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    authenticated = transport != "plain"
    settings = Settings(
        _env_file=None,
        smtp_ssl=transport == "ssl",
        smtp_starttls=transport == "starttls",
        smtp_username="private-user" if authenticated else "",
        smtp_password="private-password" if authenticated else "",
    )
    constructor = MagicMock()
    monkeypatch.setattr(
        "app.core.email.smtplib.SMTP_SSL"
        if transport == "ssl"
        else "app.core.email.smtplib.SMTP",
        constructor,
    )
    smtp = constructor.return_value.__enter__.return_value
    SmtpEmailService(settings).send(
        "recipient@example.com", "Assignment", "Task: Example\nProject: Demo\n"
    )
    message = smtp.send_message.call_args.args[0]
    assert message["To"] == "recipient@example.com"
    assert message["From"] == "projectflow@example.com"
    assert message["Subject"] == "Assignment"
    assert (
        message.get_content_type() == "text/plain"
        and "Project: Demo" in message.get_content()
    )
    assert not message.is_multipart() and message["Bcc"] is None
    assert constructor.call_args.kwargs["timeout"] == 5
    if authenticated:
        smtp.login.assert_called_once_with("private-user", "private-password")
    if transport == "starttls":
        assert smtp.method_calls[0][0] == "starttls"
        assert (
            smtp.starttls.call_args.kwargs["context"].verify_mode == ssl.CERT_REQUIRED
        )
    if transport == "ssl":
        assert constructor.call_args.kwargs["context"].check_hostname


@pytest.mark.parametrize(
    "recipient,subject",
    [
        ("invalid", "Assignment"),
        ("recipient@example.com\r\nBcc: victim@example.com", "Assignment"),
        ("recipient@example.com", "Assignment\nBcc: victim@example.com"),
    ],
)
def test_header_injection_is_rejected_before_connecting(
    recipient: str, subject: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    smtp = Mock()
    monkeypatch.setattr("app.core.email.smtplib.SMTP", smtp)
    with pytest.raises(ValueError):
        SmtpEmailService(Settings(_env_file=None)).send(recipient, subject, "Body")
    smtp.assert_not_called()
