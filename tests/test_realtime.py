"""PostgreSQL authorization, committed events, and real Redis Pub/Sub delivery."""

import asyncio
import json
import logging
import os
import time
from collections.abc import Iterator
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from threading import get_ident
from unittest.mock import Mock
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import delete, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from starlette.websockets import WebSocketDisconnect

from app.core.config import Settings, get_settings
from app.core.events import EventPublisher, project_channel
from app.core.exceptions import ApplicationError
from app.core.logging import configure_logging
from app.core.realtime import RealtimeConnections
from app.core.security import create_access_token, generate_refresh_token, hash_password
from app.dependencies.database import get_db
from app.main import create_app
from app.models.project import Project
from app.models.project_member import ProjectMember
from app.models.task import Task
from app.models.user import User
from app.models.workspace_member import WorkspaceMember
from app.schemas.realtime import ProjectEvent
from app.schemas.task import TaskCreate, TaskUpdate
from app.services.comment import CommentService
from app.services.task import TaskService
from tests.test_tasks import PASSWORD, _cleanup_seeded_rows, _seed_task, bearer

Context = tuple[sessionmaker[Session], UUID, UUID, UUID, UUID, UUID]


@pytest.fixture
def context(test_engine: Engine) -> Iterator[Context]:
    rows = _seed_task(test_engine)
    try:
        yield rows
    finally:
        _, owner, target, workspace, _, _ = rows
        _cleanup_seeded_rows(test_engine, (owner, target), workspace)


def application(context: Context, redis_client: Redis, **options) -> FastAPI:
    factory = context[0]
    settings = get_settings().model_copy(
        update={
            "redis_url": os.environ["TEST_REDIS_URL"],
            "websocket_auth_timeout_seconds": 1,
            "websocket_access_check_interval_seconds": 0.1,
            **options,
        }
    )
    app = create_app()
    app.state.response_cache.enabled = False
    app.state.rate_limiter.enabled = False
    app.state.event_publisher = EventPublisher(settings)
    app.state.realtime = RealtimeConnections(settings, factory)

    def database():
        with factory() as session:
            session.info["event_publisher"] = app.state.event_publisher
            yield session

    app.dependency_overrides[get_db] = database
    return app


@pytest.fixture
def ws_client(context: Context, redis_client: Redis) -> Iterator[TestClient]:
    with TestClient(application(context, redis_client)) as client:
        yield client


def path(context: Context) -> str:
    return f"/api/v1/workspaces/{context[3]}/projects/{context[4]}"


def token(context: Context, *, member: bool = False, version: int = 0) -> str:
    return create_access_token(context[2] if member else context[1], version)


def receive(ws):
    """Bound test waits so a missing delivery fails instead of hanging the suite."""

    async def bounded():
        return await asyncio.wait_for(ws._send_rx.receive(), timeout=4)

    message = ws.portal.call(bounded)
    if message["type"] == "websocket.close":
        raise WebSocketDisconnect(message["code"])
    return json.loads(message["text"])


def ready(ws, access_token: str | None = None):
    if access_token is not None:
        ws.send_json({"type": "auth", "access_token": access_token})
    assert receive(ws) == {"type": "ready"}


def assert_unsubscribed(redis_client: Redis, channel: str) -> None:
    deadline = time.monotonic() + 1
    while redis_client.pubsub_numsub(channel)[0][1] != 0:
        assert time.monotonic() < deadline, "Subscription was not released"
        time.sleep(0.01)


@pytest.mark.parametrize("role", ["owner", "admin", "member"])
def test_current_role_and_initial_or_header_authentication(
    context: Context, ws_client: TestClient, role: str
) -> None:
    factory, owner, target, workspace, _, _ = context
    if role == "admin":
        with factory.begin() as session:
            session.get(WorkspaceMember, (workspace, target)).role = "admin"
    access = token(context, member=role != "owner")
    headers = bearer(access) if role == "admin" else {}
    with ws_client.websocket_connect(path(context) + "/ws", headers=headers) as ws:
        ready(ws, None if role == "admin" else access)
    assert owner != target


@pytest.mark.parametrize(
    "kind", ["invalid", "expired", "version", "refresh", "issuer", "audience"]
)
def test_invalid_credentials_receive_no_business_data(
    context: Context, ws_client: TestClient, kind: str
) -> None:
    access = token(context)
    if kind == "invalid":
        access = "invalid-token"
    elif kind == "refresh":
        access = generate_refresh_token()
    elif kind == "version":
        access = token(context, version=99)
    else:
        settings = get_settings()
        claims = jwt.decode(access, options={"verify_signature": False})
        claims.update(
            {
                "exp": datetime.now(UTC) - timedelta(seconds=1)
                if kind == "expired"
                else datetime.now(UTC) + timedelta(minutes=1),
                "iss": "other" if kind == "issuer" else settings.jwt_issuer,
                "aud": "other" if kind == "audience" else settings.jwt_audience,
            }
        )
        access = jwt.encode(
            claims, settings.jwt_secret.get_secret_value(), algorithm="HS256"
        )
    with ws_client.websocket_connect(path(context) + "/ws") as ws:
        ws.send_json({"type": "auth", "access_token": access})
        with pytest.raises(WebSocketDisconnect) as exc:
            receive(ws)
        assert exc.value.code == 4401


def test_authentication_timeout(context: Context, ws_client: TestClient) -> None:
    with ws_client.websocket_connect(path(context) + "/ws") as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            receive(ws)
        assert exc.value.code == 4401


@pytest.mark.parametrize("scope", ["outsider", "workspace", "project", "unassigned"])
def test_unavailable_and_cross_scope_projects_are_hidden(
    context: Context, ws_client: TestClient, scope: str
) -> None:
    factory, _, target, workspace, project, _ = context
    url = path(context)
    with factory.begin() as session:
        if scope == "outsider":
            session.execute(
                delete(WorkspaceMember).where(WorkspaceMember.user_id == target)
            )
        elif scope == "unassigned":
            session.execute(
                delete(ProjectMember).where(ProjectMember.user_id == target)
            )
    if scope == "workspace":
        url = url.replace(str(workspace), str(uuid4()))
    if scope == "project":
        url = url.replace(str(project), str(uuid4()))
    with ws_client.websocket_connect(
        url + "/ws", headers=bearer(token(context, member=True))
    ) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            receive(ws)
        assert exc.value.code == 4403


def test_all_task_and_comment_events_follow_committed_rest_operations(
    context: Context, ws_client: TestClient
) -> None:
    base = path(context)
    headers = bearer(token(context))
    with ws_client.websocket_connect(base + "/ws", headers=headers) as ws:
        ready(ws)
        created = ws_client.post(
            base + "/tasks",
            headers=headers,
            json={"title": "Not in events", "description": "Private task contents"},
        )
        assert created.status_code == 201
        task = created.json()["id"]
        operations = [
            ("task.created", None),
            ("task.updated", ("patch", f"/tasks/{task}", {"title": "Updated"})),
            (
                "task.status_changed",
                ("patch", f"/tasks/{task}/status", {"status": "done"}),
            ),
            (
                "task.priority_changed",
                ("patch", f"/tasks/{task}/priority", {"priority": "urgent"}),
            ),
            (
                "task.assignment_changed",
                (
                    "patch",
                    f"/tasks/{task}/assignment",
                    {"assigned_to": str(context[2])},
                ),
            ),
        ]
        start = datetime.now(UTC) - timedelta(seconds=1)
        identifiers = set()
        for expected, operation in operations:
            if operation is not None:
                method, suffix, body = operation
                assert (
                    ws_client.request(
                        method, base + suffix, headers=headers, json=body
                    ).status_code
                    == 200
                )
            payload = receive(ws)
            event = ProjectEvent.model_validate(payload)
            assert event.type == expected and event.resource_id == UUID(task)
            assert event.workspace_id == context[3] and event.project_id == context[4]
            assert start <= event.timestamp <= datetime.now(UTC)
            identifiers.add(event.id)
            assert set(payload) == {
                "id",
                "type",
                "workspace_id",
                "project_id",
                "resource_type",
                "resource_id",
                "timestamp",
            }
        assert len(identifiers) == 5
        comments = base + f"/tasks/{task}/comments"
        result = ws_client.post(
            comments, headers=headers, json={"content": "Private comment"}
        )
        assert result.status_code == 201
        comment = result.json()["id"]
        for expected, method, suffix, body in [
            ("comment.created", None, "", None),
            ("comment.updated", "patch", f"/{comment}", {"content": "Still private"}),
            ("comment.deleted", "delete", f"/{comment}", None),
        ]:
            if method:
                assert ws_client.request(
                    method, comments + suffix, headers=headers, json=body
                ).status_code in (200, 204)
            payload = receive(ws)
            assert payload["type"] == expected and payload["task_id"] == task
            assert payload["resource_id"] == comment
            assert set(payload) == {
                "id",
                "type",
                "workspace_id",
                "project_id",
                "resource_type",
                "resource_id",
                "timestamp",
                "task_id",
            }
        assert (
            ws_client.delete(base + f"/tasks/{task}", headers=headers).status_code
            == 200
        )
        assert receive(ws)["type"] == "task.deleted"


@pytest.mark.parametrize(
    "change,expected",
    [
        ("membership", 4403),
        ("project_access", 4403),
        ("demotion", 4403),
        ("password", 4401),
        ("inactive", 4401),
        ("project", 4403),
    ],
)
def test_idle_authorization_changes_disconnect(
    context: Context, ws_client: TestClient, change: str, expected: int
) -> None:
    factory, _, target, workspace, project, _ = context
    if change == "demotion":
        with factory.begin() as session:
            session.get(WorkspaceMember, (workspace, target)).role = "admin"
            session.execute(
                delete(ProjectMember).where(ProjectMember.user_id == target)
            )
    with ws_client.websocket_connect(
        path(context) + "/ws", headers=bearer(token(context, member=True))
    ) as ws:
        ready(ws)
        with factory.begin() as session:
            if change == "membership":
                session.execute(
                    delete(WorkspaceMember).where(WorkspaceMember.user_id == target)
                )
            elif change == "project_access":
                session.execute(
                    delete(ProjectMember).where(ProjectMember.user_id == target)
                )
            elif change == "demotion":
                session.get(WorkspaceMember, (workspace, target)).role = "member"
            elif change == "password":
                session.get(User, target).token_version += 1
            elif change == "inactive":
                session.get(User, target).is_active = False
            else:
                session.execute(delete(Project).where(Project.id == project))
        with pytest.raises(WebSocketDisconnect) as exc:
            receive(ws)
        assert exc.value.code == expected


def test_expiry_during_idle_connection(context: Context, ws_client: TestClient) -> None:
    settings = get_settings()
    claims = jwt.decode(token(context), options={"verify_signature": False})
    claims["exp"] = datetime.now(UTC) + timedelta(seconds=2)
    access = jwt.encode(
        claims, settings.jwt_secret.get_secret_value(), algorithm="HS256"
    )
    with ws_client.websocket_connect(
        path(context) + "/ws", headers=bearer(access)
    ) as ws:
        ready(ws)
        with pytest.raises(WebSocketDisconnect) as exc:
            receive(ws)
        assert exc.value.code == 4401


def test_password_change_through_rest_revokes_connection(
    context: Context, ws_client: TestClient
) -> None:
    with context[0].begin() as session:
        session.get(User, context[1]).hashed_password = hash_password(PASSWORD)
    headers = bearer(token(context))
    with ws_client.websocket_connect(path(context) + "/ws", headers=headers) as ws:
        ready(ws)
        response = ws_client.post(
            "/api/v1/users/me/change-password",
            headers=headers,
            json={"current_password": PASSWORD, "new_password": PASSWORD + "-new"},
        )
        assert response.status_code == 200
        with pytest.raises(WebSocketDisconnect) as exc:
            receive(ws)
        assert exc.value.code == 4401


def project_event(context: Context, **changes) -> ProjectEvent:
    return ProjectEvent(
        **{
            "id": uuid4(),
            "timestamp": datetime.now(UTC),
            "type": "task.updated",
            "workspace_id": context[3],
            "project_id": context[4],
            "resource_type": "task",
            "resource_id": context[5],
            **changes,
        }
    )


def test_cross_instance_fanout_and_scoped_channels(
    context: Context, ws_client: TestClient, redis_client: Redis
) -> None:
    with TestClient(application(context, redis_client)) as other, ExitStack() as stack:
        sockets = [
            stack.enter_context(
                client.websocket_connect(
                    path(context) + "/ws", headers=bearer(token(context))
                )
            )
            for client in (ws_client, other)
        ]
        for ws in sockets:
            ready(ws)
        # Another workspace/project channel must never reach these subscribers.
        unrelated = project_event(context, workspace_id=uuid4(), project_id=uuid4())
        redis_client.publish(
            project_channel(unrelated.workspace_id, unrelated.project_id),
            unrelated.model_dump_json(),
        )
        response = other.patch(
            path(context) + f"/tasks/{context[5]}",
            headers=bearer(token(context)),
            json={"title": "Cross-instance update"},
        )
        assert response.status_code == 200
        received = [receive(ws) for ws in sockets]
        assert received[0] == received[1]
        assert received[0]["type"] == "task.updated"
        assert received[0]["id"] != str(unrelated.id)


def test_authorization_is_rechecked_before_delivery_not_only_on_idle(
    context: Context, redis_client: Redis
) -> None:
    with TestClient(
        application(context, redis_client, websocket_access_check_interval_seconds=60)
    ) as client:
        with client.websocket_connect(
            path(context) + "/ws", headers=bearer(token(context, member=True))
        ) as ws:
            ready(ws)
            with context[0].begin() as session:
                session.execute(
                    delete(ProjectMember).where(ProjectMember.user_id == context[2])
                )
            redis_client.publish(
                project_channel(context[3], context[4]),
                project_event(context).model_dump_json(),
            )
            with pytest.raises(WebSocketDisconnect) as exc:
                receive(ws)
            assert exc.value.code == 4403


def test_invalid_redis_messages_are_ignored_without_leaking_payloads(
    context: Context, ws_client: TestClient, redis_client: Redis, caplog
) -> None:
    channel = project_channel(context[3], context[4])
    valid = project_event(context)
    invalid = [
        "not-json-private-content",
        b"\xff",
        "x" * 8193,
        json.dumps({"type": "task.updated"}),
        valid.model_copy(update={"project_id": uuid4()}).model_dump_json(),
        valid.model_copy(update={"workspace_id": uuid4()}).model_dump_json(),
        json.dumps({**valid.model_dump(mode="json"), "description": "Secret content"}),
    ]
    with ws_client.websocket_connect(
        path(context) + "/ws", headers=bearer(token(context))
    ) as ws:
        ready(ws)
        for payload in invalid:
            redis_client.publish(channel, payload)
        redis_client.publish(channel, valid.model_dump_json())
        assert receive(ws)["id"] == str(valid.id)
    assert "Invalid real-time event ignored" in caplog.text
    assert "Secret content" not in caplog.text
    assert "not-json-private-content" not in caplog.text


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("json", 1008),
        ("binary", 1008),
        ("oversized", 1009),
        ("query", 1008),
        ("header", 4401),
        ("mutation", 1008),
    ],
)
def test_client_protocol_is_receive_only(
    context: Context, ws_client: TestClient, kind: str, expected: int
) -> None:
    url = (
        path(context)
        + "/ws"
        + ("?access_token=not-accepted" if kind == "query" else "")
    )
    headers = {"Authorization": "Basic unsupported"} if kind == "header" else {}
    with ws_client.websocket_connect(url, headers=headers) as ws:
        if kind == "json":
            ws.send_text("{")
        elif kind == "binary":
            ws.send_bytes(b"auth")
        elif kind == "oversized":
            ws.send_text("x" * 8193)
        elif kind == "mutation":
            ready(ws, token(context))
            ws.send_json({"type": "task.deleted", "resource_id": str(context[5])})
        with pytest.raises(WebSocketDisconnect) as exc:
            receive(ws)
        assert exc.value.code == expected
    with context[0]() as session:
        assert session.get(Task, context[5]) is not None


def test_disabled_websockets_do_not_open_redis(
    context: Context, redis_client: Redis
) -> None:
    with TestClient(
        application(context, redis_client, websocket_enabled=False)
    ) as client:
        assert client.app.state.realtime.client is None
        assert client.app.state.event_publisher.client is None
        with client.websocket_connect(path(context) + "/ws") as ws:
            with pytest.raises(WebSocketDisconnect) as exc:
                receive(ws)
            assert exc.value.code == 1008


def test_unavailable_redis_preserves_rest_and_new_connection_recovers(
    context: Context, redis_client: Redis, caplog
) -> None:
    app = application(context, redis_client, redis_url="redis://127.0.0.1:1/0")
    with TestClient(app) as client:
        with client.websocket_connect(
            path(context) + "/ws", headers=bearer(token(context))
        ) as ws:
            with pytest.raises(WebSocketDisconnect) as exc:
                receive(ws)
            assert exc.value.code == 1013
        response = client.patch(
            path(context) + f"/tasks/{context[5]}",
            headers=bearer(token(context)),
            json={"title": "Committed despite outage"},
        )
        assert response.status_code == 200
    assert "Real-time event publication failed" in caplog.text
    assert "redis://" not in caplog.text
    with TestClient(application(context, redis_client)) as client:
        with client.websocket_connect(
            path(context) + "/ws", headers=bearer(token(context))
        ) as ws:
            ready(ws)


def test_disconnect_and_shutdown_release_subscriptions(
    context: Context, ws_client: TestClient, redis_client: Redis
) -> None:
    channel = project_channel(context[3], context[4])
    with ws_client.websocket_connect(
        path(context) + "/ws", headers=bearer(token(context))
    ) as ws:
        ready(ws)
        assert redis_client.pubsub_numsub(channel)[0][1] == 1
        ws.portal.call(ws_client.app.state.realtime.close)
        with pytest.raises(WebSocketDisconnect) as exc:
            receive(ws)
        assert exc.value.code == 1001
    assert_unsubscribed(redis_client, channel)
    assert not ws_client.app.state.realtime.connections


def test_no_connection_lifetime_transaction_and_checks_run_in_threads(
    context: Context, redis_client: Redis, monkeypatch
) -> None:
    from app.services.realtime import check_project_subscription

    threads = []

    def checked(*args):
        threads.append(get_ident())
        return check_project_subscription(*args)

    monkeypatch.setattr("app.core.realtime.check_project_subscription", checked)
    app = application(context, redis_client, websocket_access_check_interval_seconds=60)
    with TestClient(app) as client:
        with client.websocket_connect(
            path(context) + "/ws", headers=bearer(token(context))
        ) as ws:
            ready(ws)
            assert context[0].kw["bind"].pool.checkedout() == 0
            loop_thread = ws.portal.call(get_ident)
            assert threads and all(thread != loop_thread for thread in threads)


def test_unchanged_operations_and_failures_never_publish(context: Context) -> None:
    factory, owner, target, workspace, project, task = context
    publisher = Mock()
    with factory() as session:
        session.info["event_publisher"] = publisher
        service = TaskService(session)
        service.update(workspace, project, task, owner, TaskUpdate(title="Task Race"))
        service.change_assignment(workspace, project, task, owner, None)
        service.change_status(workspace, project, task, owner, "todo")
        service.change_priority(workspace, project, task, owner, "medium")
        with pytest.raises(ApplicationError):
            service.update(
                workspace, project, task, target, TaskUpdate(title="Forbidden")
            )

        def fail_commit(_session):
            raise RuntimeError("Simulated rollback")

        event.listen(session, "before_commit", fail_commit)
        with pytest.raises(RuntimeError, match="Simulated rollback"):
            service.create(workspace, project, owner, TaskCreate(title="Rolled back"))
    publisher.publish.assert_not_called()
    with factory() as session:
        assert session.get(Task, task).title == "Task Race"


def test_comment_rollback_and_unchanged_updates_never_publish(context: Context) -> None:
    factory, owner, _, workspace, project, task = context
    publisher = Mock()
    with factory() as session:
        session.info["event_publisher"] = publisher
        service = CommentService(session)
        comment, _ = service.create(workspace, project, task, owner, "Private content")
        publisher.reset_mock()
        service.update(workspace, project, task, comment.id, owner, "Private content")

        def fail_commit(_session):
            raise RuntimeError("Simulated rollback")

        event.listen(session, "before_commit", fail_commit)
        with pytest.raises(RuntimeError):
            service.delete(workspace, project, task, comment.id, owner)
    publisher.publish.assert_not_called()


def test_publish_happens_after_commit(context: Context) -> None:
    factory, owner, _, workspace, project, _ = context
    publisher = Mock()

    def inspect_committed(payload):
        with factory() as independent:
            assert independent.get(Task, payload.resource_id) is not None

    publisher.publish.side_effect = inspect_committed
    with factory() as session:
        session.info["event_publisher"] = publisher
        TaskService(session).create(
            workspace, project, owner, TaskCreate(title="Committed")
        )
    publisher.publish.assert_called_once()


@pytest.mark.parametrize(
    "field,value",
    [
        ("websocket_auth_timeout_seconds", 0),
        ("websocket_auth_timeout_seconds", -1),
        ("websocket_access_check_interval_seconds", 0),
        ("websocket_access_check_interval_seconds", 61),
    ],
)
def test_positive_bounded_configuration(field, value) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: value})


@pytest.mark.parametrize(
    "changes",
    [
        {"type": "unknown"},
        {"resource_type": "comment"},
        {"task_id": uuid4()},
        {"timestamp": datetime.now()},
    ],
)
def test_event_schema_rejects_invalid_envelopes(context: Context, changes) -> None:
    with pytest.raises(ValidationError):
        project_event(context, **changes)


def test_slow_client_is_disconnected_without_queuing_events(
    context: Context, ws_client: TestClient, redis_client: Redis, monkeypatch
) -> None:
    original = WebSocket.send_json

    async def stalled(self, data, **kwargs):
        if data["type"] != "ready":
            await asyncio.sleep(10)
        await original(self, data, **kwargs)

    monkeypatch.setattr(WebSocket, "send_json", stalled)
    monkeypatch.setattr("app.core.realtime.SEND_TIMEOUT_SECONDS", 0.05)
    with ws_client.websocket_connect(
        path(context) + "/ws", headers=bearer(token(context))
    ) as ws:
        ready(ws)
        redis_client.publish(
            project_channel(context[3], context[4]),
            project_event(context).model_dump_json(),
        )
        with pytest.raises(WebSocketDisconnect) as exc:
            receive(ws)
        assert exc.value.code == 1013
    assert (
        redis_client.pubsub_numsub(project_channel(context[3], context[4]))[0][1] == 0
    )


def test_idle_redis_failure_closes_and_normal_disconnect_releases_subscription(
    context: Context, ws_client: TestClient, redis_client: Redis, monkeypatch, caplog
) -> None:
    channel = project_channel(context[3], context[4])
    with ws_client.websocket_connect(
        path(context) + "/ws", headers=bearer(token(context))
    ) as ws:
        ready(ws)
    assert_unsubscribed(redis_client, channel)

    async def unavailable():
        raise RedisConnectionError("Must not expose connection details")

    with ws_client.websocket_connect(
        path(context) + "/ws", headers=bearer(token(context))
    ) as ws:
        ready(ws)
        monkeypatch.setattr(ws_client.app.state.realtime.client, "ping", unavailable)
        with pytest.raises(WebSocketDisconnect) as exc:
            receive(ws)
        assert exc.value.code == 1013
    assert_unsubscribed(redis_client, channel)
    assert "Must not expose" not in caplog.text


def test_publisher_and_subscriber_initialization_failures_are_safe(
    context: Context, redis_client: Redis, caplog
) -> None:
    app = application(context, redis_client, redis_url="invalid://not-a-redis-url")
    with TestClient(app) as client:
        assert app.state.event_publisher.client is None
        with client.websocket_connect(
            path(context) + "/ws", headers=bearer(token(context))
        ) as ws:
            with pytest.raises(WebSocketDisconnect) as exc:
                receive(ws)
            assert exc.value.code == 1013
    assert "invalid://" not in caplog.text


def test_transport_logs_cannot_expose_auth_frames_or_query_tokens(caplog) -> None:
    configure_logging("DEBUG")
    transport = logging.getLogger("uvicorn.error")
    with caplog.at_level(logging.DEBUG, logger="uvicorn.error"):
        transport.debug("< TEXT %s", "SECRET_AUTH_FRAME")
        transport.info(
            '%s - "WebSocket %s" [accepted]', "client", "/ws?token=SECRET_URL"
        )
        transport.warning("Safe connection warning")
    assert "SECRET_AUTH_FRAME" not in caplog.text
    assert "SECRET_URL" not in caplog.text
    assert "Safe connection warning" in caplog.text
    configure_logging("INFO")
