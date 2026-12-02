"""PostgreSQL integration tests for transactional workspace activity logs."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ApplicationError
from app.models.activity_log import ActivityLog
from app.models.comment import Comment
from app.models.project import Project
from app.models.task import Task
from app.models.task_status_history import TaskStatusHistory
from app.repositories.activity_log import ActivityLogRepository
from app.schemas.project import ProjectCreate
from app.services.activity_log import ActivityLogService
from app.services.project import ProjectService
from tests.test_tasks import (
    add_workspace_member,
    assign_project_member,
    bearer,
    create_account,
    create_project,
    create_task,
    create_workspace,
)


@dataclass(frozen=True)
class ActivityContext:
    owner_id: UUID
    token: str
    workspace_id: str
    project_id: str
    task_id: str

    @property
    def workspace_path(self) -> str:
        return f"/api/v1/workspaces/{self.workspace_id}"

    @property
    def project_path(self) -> str:
        return f"{self.workspace_path}/projects/{self.project_id}"

    @property
    def task_path(self) -> str:
        return f"{self.project_path}/tasks/{self.task_id}"

    @property
    def logs_path(self) -> str:
        return f"{self.workspace_path}/activity-logs"


@pytest.fixture
def activity_context(auth_client: TestClient) -> ActivityContext:
    owner_id, token = create_account(auth_client, "activity-owner@example.com")
    workspace_id = create_workspace(auth_client, token)
    project = create_project(auth_client, token, workspace_id)
    assert project.status_code == 201
    project_id = project.json()["id"]
    task = create_task(auth_client, token, workspace_id, project_id)
    assert task.status_code == 201
    return ActivityContext(owner_id, token, workspace_id, project_id, task.json()["id"])


def test_activity_records_business_operations_and_keeps_deleted_resource_ids(
    auth_client: TestClient,
    db_session: Session,
    activity_context: ActivityContext,
) -> None:
    ctx = activity_context
    headers = bearer(ctx.token)
    member_id, _ = create_account(auth_client, "activity-member@example.com")
    expected = [
        ("project.created", "project", ctx.project_id),
        ("task.created", "task", ctx.task_id),
    ]
    operations = [
        (
            ctx.workspace_path,
            {"name": "Renamed workspace"},
            "workspace.updated",
            "workspace",
            ctx.workspace_id,
        ),
        (
            ctx.project_path,
            {"name": "Renamed project"},
            "project.updated",
            "project",
            ctx.project_id,
        ),
        (
            f"{ctx.project_path}/status",
            {"status": "active"},
            "project.updated",
            "project",
            ctx.project_id,
        ),
        (ctx.task_path, {"title": "Renamed task"}, "task.updated", "task", ctx.task_id),
        (
            f"{ctx.task_path}/priority",
            {"priority": "urgent"},
            "task.updated",
            "task",
            ctx.task_id,
        ),
        (
            f"{ctx.task_path}/assignment",
            {"assigned_to": str(ctx.owner_id)},
            "task.assignment_changed",
            "task",
            ctx.task_id,
        ),
        (
            f"{ctx.task_path}/assignment",
            {"assigned_to": None},
            "task.assignment_changed",
            "task",
            ctx.task_id,
        ),
        (
            f"{ctx.task_path}/status",
            {"status": "done"},
            "task.status_changed",
            "task",
            ctx.task_id,
        ),
    ]
    for path, payload, action, resource_type, resource_id in operations:
        assert auth_client.patch(path, headers=headers, json=payload).status_code == 200
        expected.append((action, resource_type, resource_id))

    assert (
        add_workspace_member(
            auth_client, ctx.token, ctx.workspace_id, "activity-member@example.com"
        ).status_code
        == 201
    )
    expected.append(("workspace_member.added", "workspace_member", str(member_id)))
    member_path = f"{ctx.workspace_path}/members/{member_id}"
    assert (
        auth_client.patch(
            member_path, headers=headers, json={"role": "admin"}
        ).status_code
        == 200
    )
    expected.append(
        ("workspace_member.role_changed", "workspace_member", str(member_id))
    )
    assert auth_client.delete(member_path, headers=headers).status_code == 200
    expected.append(("workspace_member.removed", "workspace_member", str(member_id)))

    private_content = "Private comment text that must never enter the activity log"
    comment = auth_client.post(
        f"{ctx.task_path}/comments", headers=headers, json={"content": private_content}
    )
    assert comment.status_code == 201
    comment_id = comment.json()["id"]
    comment_path = f"{ctx.task_path}/comments/{comment_id}"
    expected.append(("comment.created", "comment", comment_id))
    assert (
        auth_client.patch(
            comment_path, headers=headers, json={"content": f"Edited {private_content}"}
        ).status_code
        == 200
    )
    expected.append(("comment.updated", "comment", comment_id))
    assert auth_client.delete(comment_path, headers=headers).status_code == 200
    expected.append(("comment.deleted", "comment", comment_id))
    assert auth_client.delete(ctx.task_path, headers=headers).status_code == 200
    expected.append(("task.deleted", "task", ctx.task_id))
    assert auth_client.delete(ctx.project_path, headers=headers).status_code == 200
    expected.append(("project.deleted", "project", ctx.project_id))

    response = auth_client.get(ctx.logs_path, headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == len(expected)
    assert (body["limit"], body["offset"]) == (20, 0)
    assert [
        (item["action"], item["resource_type"], item["resource_id"])
        for item in body["items"]
    ] == list(reversed(expected))
    for item in body["items"]:
        assert set(item) == {
            "id",
            "workspace_id",
            "actor_id",
            "action",
            "resource_type",
            "resource_id",
            "created_at",
        }
        assert item["workspace_id"] == ctx.workspace_id
        assert item["actor_id"] == str(ctx.owner_id)
        assert datetime.fromisoformat(item["created_at"]).tzinfo is not None
    assert private_content not in response.text
    assert ctx.token not in response.text
    assert set(ActivityLog.__table__.columns.keys()) == set(body["items"][0])
    with db_session.begin():
        rows = db_session.scalars(select(ActivityLog)).all()
        assert len(rows) == len(expected)
        assert all(private_content not in str(vars(row)) for row in rows)


def test_activity_pagination_is_newest_first_stable_and_workspace_scoped(
    auth_client: TestClient,
    db_session: Session,
    activity_context: ActivityContext,
) -> None:
    ctx = activity_context
    other_workspace = create_workspace(auth_client, ctx.token, name="Other workspace")
    assert create_project(auth_client, ctx.token, other_workspace).status_code == 201
    shared_time = datetime(2026, 1, 1, tzinfo=UTC)
    older_id = UUID(int=1)
    newer_id = UUID(int=2)
    with db_session.begin():
        db_session.execute(
            update(ActivityLog)
            .where(ActivityLog.workspace_id == UUID(ctx.workspace_id))
            .values(created_at=shared_time - timedelta(days=1))
        )
        for activity_id in (older_id, newer_id):
            db_session.add(
                ActivityLog(
                    id=activity_id,
                    workspace_id=UUID(ctx.workspace_id),
                    actor_id=ctx.owner_id,
                    action="workspace.updated",
                    resource_type="workspace",
                    resource_id=UUID(ctx.workspace_id),
                    created_at=shared_time,
                )
            )

    first = auth_client.get(
        ctx.logs_path, headers=bearer(ctx.token), params={"limit": 1}
    )
    second = auth_client.get(
        ctx.logs_path, headers=bearer(ctx.token), params={"limit": 1, "offset": 1}
    )
    empty = auth_client.get(
        ctx.logs_path, headers=bearer(ctx.token), params={"offset": 4}
    )
    assert first.status_code == second.status_code == empty.status_code == 200
    assert first.json()["items"][0]["id"] == str(newer_id)
    assert second.json()["items"][0]["id"] == str(older_id)
    assert second.json()["limit"] == second.json()["offset"] == 1
    assert first.json()["total"] == second.json()["total"] == empty.json()["total"] == 4
    assert empty.json()["items"] == []
    all_items = auth_client.get(ctx.logs_path, headers=bearer(ctx.token)).json()[
        "items"
    ]
    assert {item["workspace_id"] for item in all_items} == {ctx.workspace_id}


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"limit": "invalid"}]
)
def test_activity_pagination_rejects_invalid_values(
    auth_client: TestClient,
    activity_context: ActivityContext,
    params: dict[str, object],
) -> None:
    assert (
        auth_client.get(
            activity_context.logs_path,
            headers=bearer(activity_context.token),
            params=params,
        ).status_code
        == 422
    )


def test_activity_permissions_use_current_roles_and_hide_other_workspaces(
    auth_client: TestClient,
    activity_context: ActivityContext,
) -> None:
    ctx = activity_context
    admin_id, admin_token = create_account(auth_client, "activity-admin@example.com")
    _, member_token = create_account(auth_client, "activity-member@example.com")
    _, outsider_token = create_account(auth_client, "activity-outsider@example.com")
    for email, role in (
        ("activity-admin@example.com", "admin"),
        ("activity-member@example.com", "member"),
    ):
        assert (
            add_workspace_member(
                auth_client, ctx.token, ctx.workspace_id, email, role=role
            ).status_code
            == 201
        )
    assert auth_client.get(ctx.logs_path).status_code == 401
    assert (
        auth_client.get(ctx.logs_path, headers=bearer("invalid-token")).status_code
        == 401
    )
    assert (
        auth_client.get(ctx.logs_path, headers=bearer(member_token)).status_code == 403
    )
    for token in (ctx.token, admin_token):
        assert auth_client.get(ctx.logs_path, headers=bearer(token)).status_code == 200
    outsider_workspace = create_workspace(auth_client, outsider_token)
    assert (
        auth_client.get(ctx.logs_path, headers=bearer(outsider_token)).status_code
        == 404
    )
    assert (
        auth_client.get(
            f"/api/v1/workspaces/{outsider_workspace}/activity-logs",
            headers=bearer(ctx.token),
        ).status_code
        == 404
    )
    assert (
        auth_client.get(
            f"/api/v1/workspaces/{uuid4()}/activity-logs", headers=bearer(ctx.token)
        ).status_code
        == 404
    )
    assert (
        auth_client.patch(
            f"{ctx.workspace_path}/members/{admin_id}",
            headers=bearer(ctx.token),
            json={"role": "member"},
        ).status_code
        == 200
    )
    assert (
        auth_client.get(ctx.logs_path, headers=bearer(admin_token)).status_code == 403
    )
    assert (
        auth_client.delete(
            f"{ctx.workspace_path}/members/{admin_id}", headers=bearer(ctx.token)
        ).status_code
        == 200
    )
    assert (
        auth_client.get(ctx.logs_path, headers=bearer(admin_token)).status_code == 404
    )


def test_activity_service_enforces_permissions_without_router_dependencies(
    auth_client: TestClient,
    db_session: Session,
    activity_context: ActivityContext,
) -> None:
    ctx = activity_context
    member_id, _ = create_account(auth_client, "activity-member@example.com")
    outsider_id, _ = create_account(auth_client, "activity-outsider@example.com")
    assert (
        add_workspace_member(
            auth_client, ctx.token, ctx.workspace_id, "activity-member@example.com"
        ).status_code
        == 201
    )
    service = ActivityLogService(db_session)
    for user_id, expected_status in ((member_id, 403), (outsider_id, 404)):
        with pytest.raises(ApplicationError) as error:
            service.list_for_user(UUID(ctx.workspace_id), user_id, limit=20, offset=0)
        assert error.value.status_code == expected_status


def test_activity_attributes_member_actions_to_member_and_admin_actions_to_admin(
    auth_client: TestClient,
    activity_context: ActivityContext,
) -> None:
    ctx = activity_context
    member_id, member_token = create_account(auth_client, "activity-member@example.com")
    admin_id, admin_token = create_account(auth_client, "activity-admin@example.com")
    for email, role in (
        ("activity-member@example.com", "member"),
        ("activity-admin@example.com", "admin"),
    ):
        assert (
            add_workspace_member(
                auth_client, ctx.token, ctx.workspace_id, email, role=role
            ).status_code
            == 201
        )
    assert (
        assign_project_member(
            auth_client, ctx.token, ctx.workspace_id, ctx.project_id, member_id
        ).status_code
        == 201
    )
    assert (
        auth_client.patch(
            f"{ctx.task_path}/assignment",
            headers=bearer(admin_token),
            json={"assigned_to": str(member_id)},
        ).status_code
        == 200
    )
    assert (
        auth_client.patch(
            f"{ctx.task_path}/status",
            headers=bearer(member_token),
            json={"status": "review"},
        ).status_code
        == 200
    )
    comment = auth_client.post(
        f"{ctx.task_path}/comments",
        headers=bearer(member_token),
        json={"content": "Private"},
    )
    assert comment.status_code == 201
    items = auth_client.get(ctx.logs_path, headers=bearer(ctx.token)).json()["items"]
    assert [(item["action"], item["actor_id"]) for item in items[:3]] == [
        ("comment.created", str(member_id)),
        ("task.status_changed", str(member_id)),
        ("task.assignment_changed", str(admin_id)),
    ]


def test_failed_operations_do_not_record_activities(
    auth_client: TestClient,
    activity_context: ActivityContext,
) -> None:
    ctx = activity_context
    _, member_token = create_account(auth_client, "activity-member@example.com")
    assert (
        add_workspace_member(
            auth_client, ctx.token, ctx.workspace_id, "activity-member@example.com"
        ).status_code
        == 201
    )
    headers = bearer(ctx.token)
    before = auth_client.get(ctx.logs_path, headers=headers).json()
    assert (
        auth_client.patch(
            ctx.workspace_path, headers=bearer(member_token), json={"name": "Forbidden"}
        ).status_code
        == 403
    )
    assert (
        auth_client.patch(
            f"{ctx.task_path}/assignment",
            headers=headers,
            json={"assigned_to": str(uuid4())},
        ).status_code
        == 400
    )
    assert (
        auth_client.patch(
            f"{ctx.task_path}/status", headers=headers, json={"status": "invalid"}
        ).status_code
        == 422
    )
    assert (
        auth_client.delete(
            f"{ctx.project_path}/tasks/{uuid4()}", headers=headers
        ).status_code
        == 404
    )
    assert (
        add_workspace_member(
            auth_client, ctx.token, ctx.workspace_id, "activity-member@example.com"
        ).status_code
        == 409
    )
    assert auth_client.get(ctx.logs_path, headers=headers).json() == before


@pytest.mark.parametrize(
    "operation",
    [
        "project_create",
        "project_update",
        "project_delete",
        "task_status",
        "comment_create",
    ],
)
def test_activity_and_business_changes_rollback_together_on_late_failure(
    auth_client: TestClient,
    db_session: Session,
    activity_context: ActivityContext,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    ctx = activity_context
    headers = bearer(ctx.token)
    before = auth_client.get(ctx.logs_path, headers=headers).json()
    original_add = ActivityLogRepository.add

    def add_then_fail(
        repository: ActivityLogRepository, activity: ActivityLog
    ) -> ActivityLog:
        original_add(repository, activity)
        raise RuntimeError(
            "Simulated failure after flushing activity and business rows"
        )

    monkeypatch.setattr(ActivityLogRepository, "add", add_then_fail)
    if operation == "project_create":
        response = create_project(
            auth_client, ctx.token, ctx.workspace_id, "Rolled back"
        )
    elif operation == "project_update":
        response = auth_client.patch(
            ctx.project_path, headers=headers, json={"name": "Rolled back"}
        )
    elif operation == "project_delete":
        response = auth_client.delete(ctx.project_path, headers=headers)
    elif operation == "task_status":
        response = auth_client.patch(
            f"{ctx.task_path}/status", headers=headers, json={"status": "done"}
        )
    else:
        response = auth_client.post(
            f"{ctx.task_path}/comments",
            headers=headers,
            json={"content": "Rolled back"},
        )
    assert response.status_code == 500
    assert auth_client.get(ctx.logs_path, headers=headers).json() == before
    with db_session.begin():
        projects = db_session.scalars(
            select(Project).where(Project.workspace_id == UUID(ctx.workspace_id))
        ).all()
        assert len(projects) == 1
        assert projects[0].name == "Task project"
        task = db_session.get(Task, UUID(ctx.task_id))
        assert task is not None
        assert task.status == "todo"
        assert (
            db_session.scalars(
                select(TaskStatusHistory).where(TaskStatusHistory.task_id == task.id)
            ).all()
            == []
        )
        assert (
            db_session.scalars(select(Comment).where(Comment.task_id == task.id)).all()
            == []
        )


def test_activity_insert_failure_rolls_back_business_operation(
    db_session: Session,
    activity_context: ActivityContext,
    auth_client: TestClient,
) -> None:
    ctx = activity_context
    service = ProjectService(db_session)

    def invalid_actor(activity: ActivityLog) -> ActivityLog:
        activity.actor_id = uuid4()
        return ActivityLogRepository(db_session).add(activity)

    service.activities.add = invalid_actor

    with pytest.raises(IntegrityError):
        service.create(
            UUID(ctx.workspace_id),
            ctx.owner_id,
            ProjectCreate(name="Failed insert"),
        )
    listing = auth_client.get(
        f"{ctx.workspace_path}/projects", headers=bearer(ctx.token)
    )
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert (
        auth_client.get(ctx.logs_path, headers=bearer(ctx.token)).json()["total"] == 2
    )


def test_unchanged_updates_do_not_create_duplicate_activities(
    auth_client: TestClient,
    activity_context: ActivityContext,
) -> None:
    ctx = activity_context
    member_id, _ = create_account(auth_client, "activity-member@example.com")
    assert (
        add_workspace_member(
            auth_client, ctx.token, ctx.workspace_id, "activity-member@example.com"
        ).status_code
        == 201
    )
    headers = bearer(ctx.token)
    comment = auth_client.post(
        f"{ctx.task_path}/comments", headers=headers, json={"content": "Unchanged"}
    )
    assert comment.status_code == 201
    before = auth_client.get(ctx.logs_path, headers=headers).json()
    for path, payload in (
        (ctx.workspace_path, {"name": "Task workspace"}),
        (ctx.project_path, {"name": "Task project"}),
        (f"{ctx.project_path}/status", {"status": "planning"}),
        (ctx.task_path, {"title": "Task"}),
        (f"{ctx.task_path}/priority", {"priority": "medium"}),
        (f"{ctx.task_path}/assignment", {"assigned_to": None}),
        (f"{ctx.task_path}/status", {"status": "todo"}),
        (f"{ctx.workspace_path}/members/{member_id}", {"role": "member"}),
        (f"{ctx.task_path}/comments/{comment.json()['id']}", {"content": "Unchanged"}),
    ):
        assert auth_client.patch(path, headers=headers, json=payload).status_code == 200
    assert auth_client.get(ctx.logs_path, headers=headers).json() == before


@pytest.mark.parametrize(
    "access_change", ["workspace_removal", "role_demotion", "project_removal"]
)
def test_automatic_unassignments_record_the_initiating_actor(
    auth_client: TestClient,
    activity_context: ActivityContext,
    access_change: str,
) -> None:
    ctx = activity_context
    member_id, _ = create_account(auth_client, "activity-member@example.com")
    role = "admin" if access_change == "role_demotion" else "member"
    assert (
        add_workspace_member(
            auth_client,
            ctx.token,
            ctx.workspace_id,
            "activity-member@example.com",
            role=role,
        ).status_code
        == 201
    )
    if access_change != "role_demotion":
        assert (
            assign_project_member(
                auth_client, ctx.token, ctx.workspace_id, ctx.project_id, member_id
            ).status_code
            == 201
        )
    headers = bearer(ctx.token)
    assert (
        auth_client.patch(
            f"{ctx.task_path}/assignment",
            headers=headers,
            json={"assigned_to": str(member_id)},
        ).status_code
        == 200
    )
    before = auth_client.get(ctx.logs_path, headers=headers).json()["total"]
    if access_change == "workspace_removal":
        response = auth_client.delete(
            f"{ctx.workspace_path}/members/{member_id}", headers=headers
        )
    elif access_change == "role_demotion":
        response = auth_client.patch(
            f"{ctx.workspace_path}/members/{member_id}",
            headers=headers,
            json={"role": "member"},
        )
    else:
        response = auth_client.delete(
            f"{ctx.project_path}/members/{member_id}", headers=headers
        )
    assert response.status_code == 200
    logs = auth_client.get(ctx.logs_path, headers=headers).json()
    expected_added = 1 if access_change == "project_removal" else 2
    assert logs["total"] == before + expected_added
    assignment_logs = [
        item
        for item in logs["items"][:expected_added]
        if item["action"] == "task.assignment_changed"
    ]
    assert len(assignment_logs) == 1
    assert assignment_logs[0]["actor_id"] == str(ctx.owner_id)
    assert assignment_logs[0]["resource_id"] == ctx.task_id
    assert auth_client.get(ctx.task_path, headers=headers).json()["assigned_to"] is None


def test_workspace_deletion_cascades_only_its_activity_logs(
    auth_client: TestClient,
    db_session: Session,
    activity_context: ActivityContext,
) -> None:
    ctx = activity_context
    other_workspace = create_workspace(auth_client, ctx.token)
    assert create_project(auth_client, ctx.token, other_workspace).status_code == 201
    assert (
        auth_client.delete(ctx.workspace_path, headers=bearer(ctx.token)).status_code
        == 200
    )
    assert auth_client.get(ctx.logs_path, headers=bearer(ctx.token)).status_code == 404
    with db_session.begin():
        remaining = db_session.scalars(select(ActivityLog)).all()
        assert len(remaining) == 1
        assert remaining[0].workspace_id == UUID(other_workspace)


def test_activity_openapi_documents_security_pagination_and_response(
    client: TestClient,
) -> None:
    operation = client.get("/openapi.json").json()["paths"][
        "/api/v1/workspaces/{workspace_id}/activity-logs"
    ]["get"]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert {
        parameter["name"]
        for parameter in operation["parameters"]
        if parameter["in"] == "query"
    } == {"limit", "offset"}
    assert (
        operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/ActivityLogPage"
    )
    assert {"401", "403", "404", "422", "500"} <= set(operation["responses"])
