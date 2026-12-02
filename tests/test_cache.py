"""Real Redis and PostgreSQL coverage for isolated, optional list caching."""

import json
import logging
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Event, current_thread
from time import monotonic, sleep
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis import Redis
from redis.exceptions import ConnectionError
from sqlalchemy import delete, event
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.cache import ResponseCache
from app.core.config import get_settings
from app.models.project import Project
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_member import WorkspaceMember
from app.repositories.project import ProjectRepository
from app.repositories.task import TaskRepository
from app.schemas.project import ProjectPage, ProjectUpdate
from app.services.project import ProjectService
from tests.test_activity_logs import ActivityContext
from tests.test_tasks import (
    add_workspace_member,
    assign_project_member,
    bearer,
    create_account,
    create_project,
    create_task,
    create_workspace,
)


@pytest.fixture(scope="session")
def redis_client() -> Iterator[Redis]:
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.fail(
            "Set TEST_REDIS_URL to the isolated Redis test service; see README.md"
        )
    client = Redis.from_url(
        url, decode_responses=True, socket_timeout=1, socket_connect_timeout=1
    )
    assert client.ping()
    try:
        yield client
    finally:
        client.close()


@pytest.fixture
def cache(app: FastAPI, redis_client: Redis) -> Iterator[ResponseCache]:
    settings = get_settings().model_copy(
        update={
            "cache_enabled": True,
            "redis_url": os.environ["TEST_REDIS_URL"],
        }
    )
    component = ResponseCache(
        settings, namespace=f"projectflow:test-cache:{uuid4().hex}"
    )
    component.start()
    app.state.response_cache = component
    try:
        yield component
    finally:
        component.close()
        # Only this test's random namespace; no shared database or keyspace clearing.
        keys = list(redis_client.scan_iter(match=f"{component.namespace}:*"))
        if keys:
            redis_client.unlink(*keys)


@pytest.fixture
def cached_client(cache: ResponseCache, auth_client: TestClient) -> TestClient:
    return auth_client


@pytest.fixture
def context(cached_client: TestClient) -> ActivityContext:
    owner_id, token = create_account(cached_client, "cache-owner@example.com")
    workspace_id = create_workspace(cached_client, token)
    project = create_project(cached_client, token, workspace_id)
    assert project.status_code == 201
    project_id = project.json()["id"]
    task = create_task(cached_client, token, workspace_id, project_id)
    assert task.status_code == 201
    return ActivityContext(owner_id, token, workspace_id, project_id, task.json()["id"])


def page_path(ctx: ActivityContext, resource: str) -> str:
    return (
        f"{ctx.workspace_path}/projects"
        if resource == "projects"
        else f"{ctx.project_path}/tasks"
    )


def data_keys(client: Redis, cache: ResponseCache, resource: str) -> list[str]:
    return list(client.scan_iter(match=f"{cache.namespace}:*:{resource}:*"))


@pytest.mark.parametrize("resource", ["projects", "tasks"])
def test_miss_then_hit_skips_list_query(
    cached_client: TestClient,
    context: ActivityContext,
    resource: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository, method = (
        (ProjectRepository, "list_accessible")
        if resource == "projects"
        else (TaskRepository, "list_for_project")
    )
    original = getattr(repository, method)
    query = Mock(side_effect=original)
    monkeypatch.setattr(
        repository, method, lambda self, *args, **kwargs: query(self, *args, **kwargs)
    )
    path = page_path(context, resource)
    first = cached_client.get(path, headers=bearer(context.token))
    second = cached_client.get(path, headers=bearer(context.token))
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["total"] == 1
    assert query.call_count == 1


def test_real_redis_ttl_expires_and_refills(
    cached_client: TestClient,
    context: ActivityContext,
    cache: ResponseCache,
    redis_client: Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache.ttl = 1
    path = page_path(context, "projects")
    assert cached_client.get(path, headers=bearer(context.token)).status_code == 200
    key = data_keys(redis_client, cache, "projects")[0]
    assert 0 < redis_client.pttl(key) <= 1000
    deadline = monotonic() + 3
    while redis_client.exists(key) and monotonic() < deadline:
        sleep(0.03)
    assert not redis_client.exists(key)
    original = ProjectRepository.list_accessible
    query = Mock(side_effect=original)
    monkeypatch.setattr(
        ProjectRepository,
        "list_accessible",
        lambda self, *args, **kw: query(self, *args, **kw),
    )
    assert cached_client.get(path, headers=bearer(context.token)).status_code == 200
    assert query.call_count == 1
    assert redis_client.exists(key)


@pytest.mark.parametrize("resource", ["projects", "tasks"])
def test_every_filter_sort_and_pagination_parameter_has_separate_keys(
    cached_client: TestClient,
    context: ActivityContext,
    cache: ResponseCache,
    redis_client: Redis,
    resource: str,
) -> None:
    filters = [
        {},
        {"status": "active" if resource == "projects" else "done"},
        {"search": "literal!%_search"},
        {"sort_order": "asc"},
        {"sort_by": "deadline" if resource == "projects" else "due_date"},
        {"limit": 1},
        {"offset": 1},
        {
            "member_id" if resource == "projects" else "assigned_to": str(
                context.owner_id
            )
        },
    ]
    if resource == "tasks":
        filters.append({"priority": "high"})
    for parameters in filters:
        response = cached_client.get(
            page_path(context, resource),
            headers=bearer(context.token),
            params=parameters,
        )
        assert response.status_code == 200
    keys = data_keys(redis_client, cache, resource)
    assert len(keys) == len(filters)
    assert all("literal!%_search" not in key for key in keys)
    workspace = UUID(context.workspace_id)
    assert cache.key(
        workspace, resource, context.owner_id, {"limit": 2, "offset": 1}
    ) == cache.key(workspace, resource, context.owner_id, {"offset": 1, "limit": 2})


def test_workspace_user_visibility_and_authentication_on_hits(
    cached_client: TestClient,
    context: ActivityContext,
    cache: ResponseCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = context
    member_id, member_token = create_account(cached_client, "cache-member@example.com")
    _, outsider_token = create_account(cached_client, "cache-outsider@example.com")
    assert (
        add_workspace_member(
            cached_client, ctx.token, ctx.workspace_id, "cache-member@example.com"
        ).status_code
        == 201
    )
    assert (
        assign_project_member(
            cached_client, ctx.token, ctx.workspace_id, ctx.project_id, member_id
        ).status_code
        == 201
    )
    private = create_project(
        cached_client, ctx.token, ctx.workspace_id, name="Private project"
    )
    assert private.status_code == 201
    other_workspace = create_workspace(
        cached_client, ctx.token, name="Separate workspace"
    )
    other_project = create_project(cached_client, ctx.token, other_workspace)
    assert other_project.status_code == 201
    path = page_path(ctx, "projects")
    for _ in range(2):
        owner_page = cached_client.get(path, headers=bearer(ctx.token)).json()
        member_page = cached_client.get(path, headers=bearer(member_token)).json()
        assert owner_page["total"] == 2
        assert [item["id"] for item in member_page["items"]] == [ctx.project_id]
        other_page = cached_client.get(
            f"/api/v1/workspaces/{other_workspace}/projects", headers=bearer(ctx.token)
        ).json()
        assert [item["id"] for item in other_page["items"]] == [
            other_project.json()["id"]
        ]
    assert (
        cached_client.get(
            page_path(ctx, "tasks"), headers=bearer(member_token)
        ).status_code
        == 200
    )
    access = Mock(wraps=cache.get)
    monkeypatch.setattr(cache, "get", access)
    for path in (page_path(ctx, "projects"), page_path(ctx, "tasks")):
        assert cached_client.get(path).status_code == 401
        assert (
            cached_client.get(path, headers=bearer(outsider_token)).status_code == 404
        )
    access.assert_not_called()


@pytest.mark.parametrize(
    "change", ["workspace_removal", "role_demotion", "project_removal"]
)
def test_revoked_visibility_cannot_use_old_pages_even_if_invalidation_is_missed(
    cached_client: TestClient,
    context: ActivityContext,
    cache: ResponseCache,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    ctx = context
    member_id, member_token = create_account(cached_client, "cache-member@example.com")
    role = "admin" if change == "role_demotion" else "member"
    assert (
        add_workspace_member(
            cached_client,
            ctx.token,
            ctx.workspace_id,
            "cache-member@example.com",
            role=role,
        ).status_code
        == 201
    )
    if role == "member":
        assert (
            assign_project_member(
                cached_client, ctx.token, ctx.workspace_id, ctx.project_id, member_id
            ).status_code
            == 201
        )
    for path in (page_path(ctx, "projects"), page_path(ctx, "tasks")):
        for _ in range(2):
            assert (
                cached_client.get(path, headers=bearer(member_token)).status_code == 200
            )
    monkeypatch.setattr(cache, "invalidate_workspace", lambda _: None)
    if change == "role_demotion":
        response = cached_client.patch(
            f"{ctx.workspace_path}/members/{member_id}",
            headers=bearer(ctx.token),
            json={"role": "member"},
        )
    else:
        parent = (
            ctx.workspace_path if change == "workspace_removal" else ctx.project_path
        )
        response = cached_client.delete(
            f"{parent}/members/{member_id}", headers=bearer(ctx.token)
        )
    assert response.status_code == 200
    assert (
        cached_client.get(
            page_path(ctx, "tasks"), headers=bearer(member_token)
        ).status_code
        == 404
    )
    projects = cached_client.get(
        page_path(ctx, "projects"), headers=bearer(member_token)
    )
    if change == "workspace_removal":
        assert projects.status_code == 404
    else:
        assert projects.status_code == 200 and projects.json()["total"] == 0


@pytest.mark.parametrize(
    "operation",
    [
        "project_create",
        "project_update",
        "project_status",
        "project_delete",
        "task_create",
        "task_update",
        "task_assignment",
        "task_priority",
        "task_status",
        "task_delete",
        "member_add",
        "member_role",
        "member_remove",
        "project_member_add",
        "project_member_remove",
        "workspace_delete",
    ],
)
def test_successful_writes_invalidate_workspace_generations(
    cached_client: TestClient,
    context: ActivityContext,
    cache: ResponseCache,
    redis_client: Redis,
    operation: str,
) -> None:
    ctx = context
    target_id = uuid4()
    if "member" in operation:
        target_id, _ = create_account(cached_client, "cache-target@example.com")
        if operation != "member_add":
            assert (
                add_workspace_member(
                    cached_client,
                    ctx.token,
                    ctx.workspace_id,
                    "cache-target@example.com",
                ).status_code
                == 201
            )
        if operation == "project_member_remove":
            assert (
                assign_project_member(
                    cached_client,
                    ctx.token,
                    ctx.workspace_id,
                    ctx.project_id,
                    target_id,
                ).status_code
                == 201
            )
    for resource in ("projects", "tasks"):
        assert (
            cached_client.get(
                page_path(ctx, resource), headers=bearer(ctx.token)
            ).status_code
            == 200
        )
    before = redis_client.get(cache.generation_key(UUID(ctx.workspace_id)))
    assert before
    operations = {
        "project_create": (
            "POST",
            f"{ctx.workspace_path}/projects",
            {"name": "Second"},
            201,
        ),
        "project_update": ("PATCH", ctx.project_path, {"name": "Updated"}, 200),
        "project_status": (
            "PATCH",
            f"{ctx.project_path}/status",
            {"status": "active"},
            200,
        ),
        "project_delete": ("DELETE", ctx.project_path, None, 200),
        "task_create": ("POST", f"{ctx.project_path}/tasks", {"title": "Second"}, 201),
        "task_update": ("PATCH", ctx.task_path, {"title": "Updated"}, 200),
        "task_assignment": (
            "PATCH",
            f"{ctx.task_path}/assignment",
            {"assigned_to": str(ctx.owner_id)},
            200,
        ),
        "task_priority": (
            "PATCH",
            f"{ctx.task_path}/priority",
            {"priority": "high"},
            200,
        ),
        "task_status": ("PATCH", f"{ctx.task_path}/status", {"status": "done"}, 200),
        "task_delete": ("DELETE", ctx.task_path, None, 200),
        "member_add": (
            "POST",
            f"{ctx.workspace_path}/members",
            {"email": "cache-target@example.com"},
            201,
        ),
        "member_role": (
            "PATCH",
            f"{ctx.workspace_path}/members/{target_id}",
            {"role": "admin"},
            200,
        ),
        "member_remove": (
            "DELETE",
            f"{ctx.workspace_path}/members/{target_id}",
            None,
            200,
        ),
        "project_member_add": (
            "POST",
            f"{ctx.project_path}/members",
            {"user_id": str(target_id)},
            201,
        ),
        "project_member_remove": (
            "DELETE",
            f"{ctx.project_path}/members/{target_id}",
            None,
            200,
        ),
        "workspace_delete": ("DELETE", ctx.workspace_path, None, 200),
    }
    method, path, payload, expected = operations[operation]
    response = cached_client.request(
        method, path, headers=bearer(ctx.token), json=payload
    )
    assert response.status_code == expected
    assert redis_client.get(cache.generation_key(UUID(ctx.workspace_id))) != before
    if operation == "workspace_delete":
        assert (
            cached_client.get(
                page_path(ctx, "projects"), headers=bearer(ctx.token)
            ).status_code
            == 404
        )
    elif operation == "project_delete":
        assert (
            cached_client.get(
                page_path(ctx, "projects"), headers=bearer(ctx.token)
            ).json()["total"]
            == 0
        )
    else:
        resource = "tasks" if operation.startswith("task_") else "projects"
        page = cached_client.get(page_path(ctx, resource), headers=bearer(ctx.token))
        assert page.status_code == 200
        if operation.endswith("_create"):
            assert page.json()["total"] == 2
        if operation in ("task_update", "project_update"):
            assert (
                page.json()["items"][0]["title" if resource == "tasks" else "name"]
                == "Updated"
            )
        if operation == "task_status":
            assert page.json()["items"][0]["status"] == "done"


def test_rollback_preserves_cache_and_invalidation_occurs_after_commit(
    cached_client: TestClient,
    context: ActivityContext,
    cache: ResponseCache,
    redis_client: Redis,
    test_connection: Connection,
) -> None:
    ctx = context
    assert (
        cached_client.get(
            page_path(ctx, "projects"), headers=bearer(ctx.token)
        ).status_code
        == 200
    )
    generation_key = cache.generation_key(UUID(ctx.workspace_id))
    original_generation = redis_client.get(generation_key)
    with Session(
        test_connection,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
        info={"response_cache": cache},
    ) as session:

        def fail_commit(_: Session) -> None:
            raise RuntimeError("Simulated transaction failure")

        event.listen(session, "before_commit", fail_commit, once=True)
        with pytest.raises(RuntimeError):
            ProjectService(session).update(
                UUID(ctx.workspace_id),
                UUID(ctx.project_id),
                ctx.owner_id,
                ProjectUpdate(name="Rolled back"),
            )
        assert redis_client.get(generation_key) == original_generation
        unchanged = cached_client.get(
            page_path(ctx, "projects"), headers=bearer(ctx.token)
        )
        assert unchanged.json()["items"][0]["name"] == "Task project"

        def check_commit(_: Session) -> None:
            assert redis_client.get(generation_key) == original_generation

        event.listen(session, "after_commit", check_commit, once=True)
        ProjectService(session).update(
            UUID(ctx.workspace_id),
            UUID(ctx.project_id),
            ctx.owner_id,
            ProjectUpdate(name="Committed"),
        )
        assert redis_client.get(generation_key) != original_generation


@pytest.mark.parametrize("resource", ["projects", "tasks"])
@pytest.mark.parametrize("corruption", ["json", "schema", "unicode", "scope"])
def test_corrupted_pages_fall_back_without_exposing_other_workspaces(
    cached_client: TestClient,
    context: ActivityContext,
    cache: ResponseCache,
    redis_client: Redis,
    resource: str,
    corruption: str,
) -> None:
    path = page_path(context, resource)
    original = cached_client.get(path, headers=bearer(context.token))
    key = data_keys(redis_client, cache, resource)[0]
    if corruption == "scope":
        payload = original.json()
        payload["items"][0]["workspace_id"] = str(uuid4())
        raw = json.dumps(payload)
    else:
        raw = {"json": "{", "schema": '{"items":"bad"}', "unicode": b"\xff"}[corruption]
    redis_client.set(key, raw, ex=60)
    repaired = cached_client.get(path, headers=bearer(context.token))
    assert repaired.status_code == 200 and repaired.json() == original.json()
    assert json.loads(redis_client.get(key)) == original.json()


def test_disabled_cache_never_contacts_redis(
    cached_client: TestClient,
    context: ActivityContext,
    cache: ResponseCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache.enabled = False
    assert cache.client is not None
    monkeypatch.setattr(
        cache.client,
        "get",
        Mock(side_effect=AssertionError("Redis must not be called")),
    )
    query = Mock(side_effect=ProjectRepository.list_accessible)
    monkeypatch.setattr(
        ProjectRepository,
        "list_accessible",
        lambda self, *args, **kw: query(self, *args, **kw),
    )
    for _ in range(2):
        assert (
            cached_client.get(
                page_path(context, "projects"), headers=bearer(context.token)
            ).status_code
            == 200
        )
    assert query.call_count == 2


def test_unavailable_redis_is_bounded_safe_and_preserves_postgresql_writes(
    cached_client: TestClient,
    context: ActivityContext,
    app: FastAPI,
    caplog: pytest.LogCaptureFixture,
) -> None:
    unavailable = ResponseCache(
        get_settings().model_copy(
            update={
                "cache_enabled": True,
                "redis_url": "redis://private-user:private-secret@127.0.0.1:1/0?socket_timeout=90",
            }
        )
    )
    with caplog.at_level(logging.WARNING, logger="app.core.cache"):
        unavailable.start()
        assert unavailable.client is not None
        assert (
            unavailable.client.connection_pool.connection_kwargs["socket_timeout"]
            == 0.2
        )
        assert (
            unavailable.client.connection_pool.connection_kwargs[
                "socket_connect_timeout"
            ]
            == 0.2
        )
        app.state.response_cache = unavailable
        try:
            for resource in ("projects", "tasks"):
                page = cached_client.get(
                    page_path(context, resource), headers=bearer(context.token)
                )
                assert page.status_code == 200 and page.json()["total"] == 1
            response = cached_client.patch(
                context.task_path,
                headers=bearer(context.token),
                json={"title": "Fallback write"},
            )
            assert response.status_code == 200
            assert (
                cached_client.get(
                    page_path(context, "tasks"), headers=bearer(context.token)
                ).json()["items"][0]["title"]
                == "Fallback write"
            )
        finally:
            unavailable.close()
    assert "Redis cache unavailable" in caplog.text
    assert "private-secret" not in caplog.text and "private-user" not in caplog.text


def test_redis_write_and_delete_failures_do_not_break_reads_or_commits(
    cached_client: TestClient,
    context: ActivityContext,
    cache: ResponseCache,
    redis_client: Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (
        cached_client.get(
            page_path(context, "projects"), headers=bearer(context.token)
        ).status_code
        == 200
    )
    key = data_keys(redis_client, cache, "projects")[0]
    redis_client.set(key, "{", ex=60)
    assert cache.client is not None
    with monkeypatch.context() as patch:
        patch.setattr(
            cache.client,
            "delete",
            Mock(side_effect=ConnectionError("hidden connection")),
        )
        patch.setattr(
            cache.client, "set", Mock(side_effect=ConnectionError("hidden connection"))
        )
        assert (
            cached_client.get(
                page_path(context, "projects"), headers=bearer(context.token)
            ).status_code
            == 200
        )
        assert (
            cached_client.patch(
                context.project_path,
                headers=bearer(context.token),
                json={"name": "Written"},
            ).status_code
            == 200
        )


def test_generation_expiration_cannot_resurrect_an_old_fill(
    cache: ResponseCache, redis_client: Redis
) -> None:
    workspace_id, user_id = uuid4(), uuid4()
    old_key = cache.key(workspace_id, "projects", user_id, {})
    redis_client.delete(cache.generation_key(workspace_id))
    new_key = cache.key(workspace_id, "projects", user_id, {})
    assert old_key != new_key
    cache.put(old_key, ProjectPage(items=[], total=0, limit=20, offset=0))
    assert cache.get(new_key, ProjectPage) is None


def test_concurrent_fill_stays_in_old_generation_after_committed_invalidation(
    cache: ResponseCache,
    redis_client: Redis,
    test_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = sessionmaker(
        test_engine, expire_on_commit=False, info={"response_cache": cache}
    )
    with factory.begin() as session:
        user = User(
            email=f"cache-race-{uuid4().hex}@example.com",
            full_name="Cache race",
            hashed_password="unused",
        )
        session.add(user)
        session.flush()
        workspace = Workspace(name="Cache race", created_by=user.id)
        session.add(workspace)
        session.flush()
        session.add(
            WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="owner")
        )
        project = Project(workspace_id=workspace.id, created_by=user.id, name="Before")
        session.add(project)
        session.flush()
        user_id, workspace_id, project_id = user.id, workspace.id, project.id
    read_old_data, release_fill = Event(), Event()
    original = ProjectRepository.list_accessible

    def paused_query(repository: ProjectRepository, *args: Any, **kwargs: Any):
        result = original(repository, *args, **kwargs)
        if current_thread().name.startswith("cache-fill"):
            read_old_data.set()
            assert release_fill.wait(timeout=10)
        return result

    monkeypatch.setattr(ProjectRepository, "list_accessible", paused_query)

    def fill() -> ProjectPage:
        with factory() as session:
            return ProjectService(session).list_for_user(
                workspace_id, user_id, limit=20, offset=0
            )

    try:
        with ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="cache-fill"
        ) as executor:
            old_read = executor.submit(fill)
            try:
                assert read_old_data.wait(timeout=10)
                old_generation = redis_client.get(cache.generation_key(workspace_id))
                with factory() as session:
                    ProjectService(session).update(
                        workspace_id, project_id, user_id, ProjectUpdate(name="After")
                    )
                assert (
                    redis_client.get(cache.generation_key(workspace_id))
                    != old_generation
                )
            finally:
                release_fill.set()
            assert old_read.result(timeout=10).items[0].name == "Before"
        assert fill().items[0].name == "After"
        keys = data_keys(redis_client, cache, "projects")
        assert len(keys) == 2
    finally:
        release_fill.set()
        with factory.begin() as session:
            session.execute(delete(Workspace).where(Workspace.id == workspace_id))
            session.execute(delete(User).where(User.id == user_id))


def test_invalid_url_and_disabled_startup_are_safe(
    caplog: pytest.LogCaptureFixture,
) -> None:
    invalid = ResponseCache(
        get_settings().model_copy(
            update={"cache_enabled": True, "redis_url": "private-invalid-url"}
        )
    )
    invalid.start()
    assert invalid.client is None and "private-invalid-url" not in caplog.text
    disabled = ResponseCache(get_settings().model_copy(update={"cache_enabled": False}))
    disabled.start()
    disabled.close()
    assert disabled.client is None
