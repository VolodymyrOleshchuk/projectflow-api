"""PostgreSQL integration tests for project-scoped task management."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import ApplicationError
from app.models.project import Project
from app.models.project_member import ProjectMember
from app.models.task import Task
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_member import WorkspaceMember
from app.services.membership import MembershipService
from app.services.task import TaskService

PASSWORD = "correct-horse-battery-42"


def create_account(
    client: TestClient,
    email: str,
) -> tuple[UUID, str]:
    registration = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "full_name": email.split("@", maxsplit=1)[0],
            "password": PASSWORD,
        },
    )
    assert registration.status_code == 201
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": PASSWORD},
    )
    assert login.status_code == 200
    return UUID(registration.json()["id"]), login.json()["access_token"]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def create_workspace(
    client: TestClient,
    token: str,
    name: str = "Task workspace",
) -> str:
    response = client.post(
        "/api/v1/workspaces",
        headers=bearer(token),
        json={"name": name},
    )
    assert response.status_code == 201
    return response.json()["id"]


def add_workspace_member(
    client: TestClient,
    token: str,
    workspace_id: str,
    email: str,
    role: str = "member",
) -> Any:
    return client.post(
        f"/api/v1/workspaces/{workspace_id}/members",
        headers=bearer(token),
        json={"email": email, "role": role},
    )


def create_project(
    client: TestClient,
    token: str,
    workspace_id: str,
    name: str = "Task project",
) -> Any:
    return client.post(
        f"/api/v1/workspaces/{workspace_id}/projects",
        headers=bearer(token),
        json={"name": name},
    )


def assign_project_member(
    client: TestClient,
    token: str,
    workspace_id: str,
    project_id: str,
    user_id: UUID,
) -> Any:
    return client.post(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/members",
        headers=bearer(token),
        json={"user_id": str(user_id)},
    )


def create_task(
    client: TestClient,
    token: str,
    workspace_id: str,
    project_id: str,
    **fields: object,
) -> Any:
    return client.post(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks",
        headers=bearer(token),
        json={"title": "Task", **fields},
    )


def _seed_task(
    test_engine: Engine,
    *,
    target_role: str = "member",
    project_assignment: bool = True,
    assigned: bool = False,
) -> tuple[sessionmaker[Session], UUID, UUID, UUID, UUID, UUID]:
    """Commit disposable rows for tests using independent database sessions."""
    suffix = uuid4().hex
    factory = sessionmaker(test_engine, expire_on_commit=False)
    with factory.begin() as session:
        owner = User(
            email=f"owner-{suffix}@example.com",
            full_name="Task Race Owner",
            hashed_password="not-used-in-this-test",
        )
        target = User(
            email=f"target-{suffix}@example.com",
            full_name="Task Race Target",
            hashed_password="not-used-in-this-test",
        )
        session.add_all([owner, target])
        session.flush()
        workspace = Workspace(
            name=f"Task Race Workspace {suffix}",
            created_by=owner.id,
        )
        session.add(workspace)
        session.flush()
        session.add_all(
            [
                WorkspaceMember(
                    workspace_id=workspace.id,
                    user_id=owner.id,
                    role="owner",
                ),
                WorkspaceMember(
                    workspace_id=workspace.id,
                    user_id=target.id,
                    role=target_role,
                ),
            ]
        )
        session.flush()
        project = Project(
            workspace_id=workspace.id,
            created_by=owner.id,
            name="Task Race Project",
        )
        session.add(project)
        session.flush()
        if project_assignment:
            session.add(
                ProjectMember(
                    workspace_id=workspace.id,
                    project_id=project.id,
                    user_id=target.id,
                )
            )
        task = Task(
            workspace_id=workspace.id,
            project_id=project.id,
            title="Task Race",
            assigned_to=target.id if assigned else None,
            created_by=owner.id,
        )
        session.add(task)
        session.flush()
        return factory, owner.id, target.id, workspace.id, project.id, task.id


def _cleanup_seeded_rows(
    test_engine: Engine,
    user_ids: tuple[UUID, UUID],
    workspace_id: UUID,
) -> None:
    with test_engine.begin() as connection:
        connection.execute(delete(Workspace).where(Workspace.id == workspace_id))
        connection.execute(delete(User).where(User.id.in_(user_ids)))


def test_task_openapi_documents_routes_security_and_schemas(
    client: TestClient,
) -> None:
    response = client.get("/openapi.json")

    assert response.status_code == 200
    spec = response.json()
    path = "/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks"
    create_operation = spec["paths"][path]["post"]
    list_operation = spec["paths"][path]["get"]
    assignment_operation = spec["paths"][f"{path}/{{task_id}}/assignment"]["patch"]

    assert create_operation["security"] == [{"HTTPBearer": []}]
    assert (
        create_operation["responses"]["201"]["content"]["application/json"]["schema"][
            "$ref"
        ]
        == "#/components/schemas/TaskResponse"
    )
    assert (
        list_operation["responses"]["200"]["content"]["application/json"]["schema"][
            "$ref"
        ]
        == "#/components/schemas/TaskPage"
    )
    assert {
        parameter["name"]
        for parameter in list_operation["parameters"]
        if parameter["in"] == "query"
    } == {
        "limit",
        "offset",
        "status",
        "priority",
        "search",
        "assigned_to",
        "sort_by",
        "sort_order",
    }
    assert "400" in assignment_operation["responses"]
    assert spec["components"]["schemas"]["TaskStatusUpdate"]["properties"]["status"][
        "enum"
    ] == ["todo", "in_progress", "review", "done"]
    assert spec["components"]["schemas"]["TaskPriorityUpdate"]["properties"][
        "priority"
    ]["enum"] == ["low", "medium", "high", "urgent"]


def test_owner_and_admin_can_create_and_update_tasks_safely(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    owner_id, owner_token = create_account(auth_client, "owner@example.com")
    admin_id, admin_token = create_account(auth_client, "admin@example.com")
    member_id, member_token = create_account(auth_client, "member@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    assert (
        add_workspace_member(
            auth_client,
            owner_token,
            workspace_id,
            "admin@example.com",
            role="admin",
        ).status_code
        == 201
    )
    assert (
        add_workspace_member(
            auth_client,
            owner_token,
            workspace_id,
            "member@example.com",
        ).status_code
        == 201
    )
    project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
    ).json()["id"]

    owner_task = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        title="  Prepare release  ",
        description="  Draft notes  ",
        due_date="2027-01-15",
    )
    admin_task = create_task(
        auth_client,
        admin_token,
        workspace_id,
        project_id,
        title="Admin task",
        status="review",
        priority="high",
    )
    member_task = create_task(
        auth_client,
        member_token,
        workspace_id,
        project_id,
        title="Forbidden task",
    )

    assert owner_task.status_code == admin_task.status_code == 201
    assert member_task.status_code == 403
    assert owner_task.json()["title"] == "Prepare release"
    assert owner_task.json()["description"] == "Draft notes"
    assert owner_task.json()["status"] == "todo"
    assert owner_task.json()["priority"] == "medium"
    assert owner_task.json()["created_by"] == str(owner_id)
    assert admin_task.json()["created_by"] == str(admin_id)
    task_id = owner_task.json()["id"]
    update = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}",
        headers=bearer(admin_token),
        json={"title": "Release notes", "due_date": None},
    )
    empty_update = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}",
        headers=bearer(owner_token),
        json={},
    )
    spoofed_creator = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        created_by=str(member_id),
    )
    moved_task = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}",
        headers=bearer(owner_token),
        json={"project_id": str(uuid4())},
    )
    empty_title = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        title="  ",
    )
    invalid_due_date = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        due_date="tomorrow",
    )
    invalid_assignee_uuid = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        assigned_to="not-a-uuid",
    )
    deleted = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}",
        headers=bearer(admin_token),
    )

    assert update.status_code == 200
    assert update.json()["title"] == "Release notes"
    assert update.json()["due_date"] is None
    assert empty_update.status_code == 422
    assert spoofed_creator.status_code == moved_task.status_code == 422
    assert (
        empty_title.status_code
        == invalid_due_date.status_code
        == invalid_assignee_uuid.status_code
        == 422
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"status": "deleted"}
    persisted = db_session.get(Task, UUID(task_id))
    assert persisted is None
    assert db_session.get(Project, UUID(project_id)) is not None


def test_task_read_paths_require_project_scope_and_pagination_is_stable(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    member_id, member_token = create_account(auth_client, "member@example.com")
    _, outsider_token = create_account(auth_client, "outsider@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    assert (
        add_workspace_member(
            auth_client,
            owner_token,
            workspace_id,
            "member@example.com",
        ).status_code
        == 201
    )
    assigned_project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
        "Assigned project",
    ).json()["id"]
    hidden_project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
        "Unassigned project",
    ).json()["id"]
    other_workspace_id = create_workspace(
        auth_client,
        owner_token,
        "Other workspace",
    )
    other_project_id = create_project(
        auth_client,
        owner_token,
        other_workspace_id,
        "Other workspace project",
    ).json()["id"]
    assert (
        assign_project_member(
            auth_client,
            owner_token,
            workspace_id,
            assigned_project_id,
            member_id,
        ).status_code
        == 201
    )
    task_ids = [
        create_task(
            auth_client,
            owner_token,
            workspace_id,
            assigned_project_id,
            title=f"Task {index:02}",
        ).json()["id"]
        for index in range(23)
    ]
    hidden_task_id = create_task(
        auth_client,
        owner_token,
        workspace_id,
        hidden_project_id,
    ).json()["id"]
    base = f"/api/v1/workspaces/{workspace_id}/projects/{assigned_project_id}/tasks"

    first_page = auth_client.get(base, headers=bearer(member_token))
    repeat_first_page = auth_client.get(base, headers=bearer(member_token))
    second_page = auth_client.get(
        f"{base}?limit=20&offset=20",
        headers=bearer(member_token),
    )
    invalid_offset = auth_client.get(
        f"{base}?offset=-1",
        headers=bearer(member_token),
    )
    invalid_task_uuid = auth_client.get(
        f"{base}/not-a-uuid",
        headers=bearer(member_token),
    )
    invalid_limit = auth_client.get(
        f"{base}?limit=101",
        headers=bearer(member_token),
    )
    inaccessible_project = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{hidden_project_id}/tasks",
        headers=bearer(member_token),
    )
    cross_workspace_project = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{other_project_id}/tasks",
        headers=bearer(member_token),
    )
    cross_project_task = auth_client.get(
        f"{base}/{hidden_task_id}",
        headers=bearer(member_token),
    )
    outsider_list = auth_client.get(base, headers=bearer(outsider_token))

    assert first_page.status_code == repeat_first_page.status_code == 200
    assert first_page.json() == repeat_first_page.json()
    assert first_page.json()["total"] == 23
    assert first_page.json()["limit"] == 20
    assert first_page.json()["offset"] == 0
    assert len(first_page.json()["items"]) == 20
    assert len(second_page.json()["items"]) == 3
    listed_ids = [item["id"] for item in first_page.json()["items"]]
    listed_ids.extend(item["id"] for item in second_page.json()["items"])
    assert len(set(listed_ids)) == 23
    assert set(listed_ids) == set(task_ids)
    assert invalid_limit.status_code == 422
    assert invalid_offset.status_code == invalid_task_uuid.status_code == 422
    assert inaccessible_project.status_code == 404
    assert cross_workspace_project.status_code == 404
    assert cross_project_task.status_code == 404
    assert outsider_list.status_code == 404


def test_task_assignment_eligibility_and_role_permissions(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    owner_id, owner_token = create_account(auth_client, "owner@example.com")
    admin_id, admin_token = create_account(auth_client, "admin@example.com")
    member_id, member_token = create_account(auth_client, "member@example.com")
    unassigned_member_id, _ = create_account(auth_client, "unassigned@example.com")
    inactive_id, _ = create_account(auth_client, "inactive@example.com")
    outsider_id, _ = create_account(auth_client, "outsider@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    for email, role in (
        ("admin@example.com", "admin"),
        ("member@example.com", "member"),
        ("unassigned@example.com", "member"),
        ("inactive@example.com", "member"),
    ):
        assert (
            add_workspace_member(
                auth_client,
                owner_token,
                workspace_id,
                email,
                role,
            ).status_code
            == 201
        )
    other_workspace_id = create_workspace(
        auth_client,
        owner_token,
        "Different workspace",
    )
    assert (
        add_workspace_member(
            auth_client,
            owner_token,
            other_workspace_id,
            "outsider@example.com",
        ).status_code
        == 201
    )
    project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
    ).json()["id"]
    assert (
        assign_project_member(
            auth_client,
            owner_token,
            workspace_id,
            project_id,
            member_id,
        ).status_code
        == 201
    )
    assert (
        assign_project_member(
            auth_client,
            owner_token,
            workspace_id,
            project_id,
            inactive_id,
        ).status_code
        == 201
    )
    with db_session.begin():
        inactive = db_session.get(User, inactive_id)
        assert inactive is not None
        inactive.is_active = False

    member_task = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        assigned_to=str(member_id),
    )
    owner_task = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        assigned_to=str(owner_id),
    )
    admin_task = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        assigned_to=str(admin_id),
    )
    unassigned_task = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
    )
    ineligible_targets = [
        unassigned_member_id,
        inactive_id,
        outsider_id,
    ]
    unassigned_task_path = (
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/"
        f"{unassigned_task.json()['id']}"
    )
    invalid_assignments = [
        auth_client.patch(
            f"{unassigned_task_path}/assignment",
            headers=bearer(owner_token),
            json={"assigned_to": str(user_id)},
        )
        for user_id in ineligible_targets
    ]
    assigned_member_status = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/"
        f"{member_task.json()['id']}/status",
        headers=bearer(member_token),
        json={"status": "review"},
    )
    member_changes_other_status = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/"
        f"{admin_task.json()['id']}/status",
        headers=bearer(member_token),
        json={"status": "done"},
    )
    member_priority = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/"
        f"{member_task.json()['id']}/priority",
        headers=bearer(member_token),
        json={"priority": "urgent"},
    )
    member_assignment = auth_client.patch(
        f"{unassigned_task_path}/assignment",
        headers=bearer(member_token),
        json={"assigned_to": str(member_id)},
    )
    member_update = auth_client.patch(
        unassigned_task_path,
        headers=bearer(member_token),
        json={"due_date": "2027-01-01"},
    )
    member_delete = auth_client.delete(
        unassigned_task_path,
        headers=bearer(member_token),
    )
    invalid_status = auth_client.patch(
        f"{unassigned_task_path}/status",
        headers=bearer(owner_token),
        json={"status": "blocked"},
    )
    invalid_priority = auth_client.patch(
        f"{unassigned_task_path}/priority",
        headers=bearer(owner_token),
        json={"priority": "critical"},
    )
    valid_assignment = auth_client.patch(
        f"{unassigned_task_path}/assignment",
        headers=bearer(owner_token),
        json={"assigned_to": str(member_id)},
    )
    unassigned = auth_client.patch(
        f"{unassigned_task_path}/assignment",
        headers=bearer(owner_token),
        json={"assigned_to": None},
    )
    changed_priority = auth_client.patch(
        f"{unassigned_task_path}/priority",
        headers=bearer(admin_token),
        json={"priority": "urgent"},
    )

    assert (
        member_task.status_code
        == owner_task.status_code
        == admin_task.status_code
        == 201
    )
    assert owner_task.json()["assigned_to"] == str(owner_id)
    assert unassigned_task.status_code == 201
    assert all(response.status_code == 400 for response in invalid_assignments)
    assert assigned_member_status.status_code == 200
    assert assigned_member_status.json()["status"] == "review"
    assert member_changes_other_status.status_code == 403
    assert member_priority.status_code == member_assignment.status_code == 403
    assert member_update.status_code == member_delete.status_code == 403
    assert invalid_status.status_code == invalid_priority.status_code == 422
    assert valid_assignment.status_code == 200
    assert valid_assignment.json()["assigned_to"] == str(member_id)
    assert unassigned.status_code == 200
    assert unassigned.json()["assigned_to"] is None
    assert changed_priority.status_code == 200
    assert changed_priority.json()["priority"] == "urgent"
    assert db_session.get(User, owner_id) is not None


def test_workspace_removal_unassigns_only_local_tasks_and_preserves_creator(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    owner_id, owner_token = create_account(auth_client, "owner@example.com")
    member_id, member_token = create_account(auth_client, "member@example.com")
    workspace_a = create_workspace(auth_client, owner_token, "Workspace A")
    workspace_b = create_workspace(auth_client, owner_token, "Workspace B")
    for workspace_id in (workspace_a, workspace_b):
        assert (
            add_workspace_member(
                auth_client,
                owner_token,
                workspace_id,
                "member@example.com",
            ).status_code
            == 201
        )
    project_a = create_project(auth_client, owner_token, workspace_a).json()["id"]
    project_b = create_project(auth_client, owner_token, workspace_b).json()["id"]
    for workspace_id, project_id in (
        (workspace_a, project_a),
        (workspace_b, project_b),
    ):
        assert (
            assign_project_member(
                auth_client,
                owner_token,
                workspace_id,
                project_id,
                member_id,
            ).status_code
            == 201
        )
    task_a = create_task(
        auth_client,
        owner_token,
        workspace_a,
        project_a,
        assigned_to=str(member_id),
    ).json()
    task_b = create_task(
        auth_client,
        owner_token,
        workspace_b,
        project_b,
        assigned_to=str(member_id),
    ).json()

    removed = auth_client.delete(
        f"/api/v1/workspaces/{workspace_a}/members/{member_id}",
        headers=bearer(owner_token),
    )

    assert removed.status_code == 200
    persisted_a = db_session.get(Task, UUID(task_a["id"]))
    persisted_b = db_session.get(Task, UUID(task_b["id"]))
    assert persisted_a is not None and persisted_a.assigned_to is None
    assert persisted_a.created_by == owner_id
    assert persisted_b is not None and persisted_b.assigned_to == member_id
    assert db_session.get(User, member_id) is not None
    assert (
        auth_client.get(
            f"/api/v1/workspaces/{workspace_a}/projects/{project_a}/tasks",
            headers=bearer(member_token),
        ).status_code
        == 404
    )


def test_project_removal_and_role_demotion_clear_only_lost_access(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    owner_id, owner_token = create_account(auth_client, "owner@example.com")
    admin_id, _ = create_account(auth_client, "admin@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    assert (
        add_workspace_member(
            auth_client,
            owner_token,
            workspace_id,
            "admin@example.com",
            role="admin",
        ).status_code
        == 201
    )
    project_a = create_project(
        auth_client,
        owner_token,
        workspace_id,
        "Assigned project",
    ).json()["id"]
    project_b = create_project(
        auth_client,
        owner_token,
        workspace_id,
        "Unassigned project",
    ).json()["id"]
    assert (
        assign_project_member(
            auth_client,
            owner_token,
            workspace_id,
            project_a,
            admin_id,
        ).status_code
        == 201
    )
    task_a = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_a,
        assigned_to=str(admin_id),
    ).json()
    task_b = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_b,
        assigned_to=str(admin_id),
    ).json()

    demoted = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/members/{admin_id}",
        headers=bearer(owner_token),
        json={"role": "member"},
    )
    assert demoted.status_code == 200
    db_session.expire_all()

    stored_task_a = db_session.get(Task, UUID(task_a["id"]))
    stored_task_b = db_session.get(Task, UUID(task_b["id"]))

    assert stored_task_a is not None
    assert stored_task_b is not None
    assert stored_task_a.assigned_to == admin_id
    assert stored_task_b.assigned_to is None

    removed_project_access = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_a}/members/{admin_id}",
        headers=bearer(owner_token),
    )

    db_session.expire_all()

    stored_task_a = db_session.get(Task, UUID(task_a["id"]))
    stored_task_b = db_session.get(Task, UUID(task_b["id"]))

    assert stored_task_a is not None
    assert stored_task_b is not None
    assert stored_task_a.assigned_to is None
    assert stored_task_b.assigned_to is None
    assert removed_project_access.status_code == 200

    assert db_session.get(User, owner_id) is not None
    assert db_session.get(User, admin_id) is not None


def test_database_constraints_and_parent_deletes_preserve_users(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    owner_id, owner_token = create_account(auth_client, "owner@example.com")
    workspace_a = create_workspace(auth_client, owner_token, "Workspace A")
    workspace_b = create_workspace(auth_client, owner_token, "Workspace B")
    project_a = create_project(auth_client, owner_token, workspace_a).json()["id"]
    project_b = create_project(auth_client, owner_token, workspace_b).json()["id"]

    def insert_invalid_task(**values: object) -> None:
        title = str(values.pop("title", "Valid title"))
        task = Task(
            workspace_id=UUID(workspace_a),
            project_id=UUID(project_a),
            title=title,
            created_by=owner_id,
            **values,
        )
        with db_session.begin_nested():
            db_session.add(task)
            db_session.flush()

    with pytest.raises(IntegrityError):
        insert_invalid_task(status="blocked")
    with pytest.raises(IntegrityError):
        insert_invalid_task(priority="critical")
    with pytest.raises(IntegrityError):
        insert_invalid_task(title="   ")

    cross_workspace = Task(
        workspace_id=UUID(workspace_b),
        project_id=UUID(project_a),
        title="Cross workspace",
        created_by=owner_id,
    )
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(cross_workspace)
            db_session.flush()

    task_a = create_task(
        auth_client,
        owner_token,
        workspace_a,
        project_a,
    ).json()
    delete_project = auth_client.delete(
        f"/api/v1/workspaces/{workspace_a}/projects/{project_a}",
        headers=bearer(owner_token),
    )
    assert delete_project.status_code == 200
    assert db_session.get(Task, UUID(task_a["id"])) is None
    assert db_session.get(User, owner_id) is not None

    task_b = create_task(
        auth_client,
        owner_token,
        workspace_b,
        project_b,
    ).json()
    delete_workspace = auth_client.delete(
        f"/api/v1/workspaces/{workspace_b}",
        headers=bearer(owner_token),
    )
    assert delete_workspace.status_code == 200
    assert db_session.get(Task, UUID(task_b["id"])) is None
    assert db_session.get(Project, UUID(project_b)) is None
    assert db_session.get(User, owner_id) is not None


def test_concurrent_membership_removal_and_assignment_preserve_integrity(
    test_engine: Engine,
) -> None:
    factory, owner_id, target_id, workspace_id, project_id, task_id = _seed_task(
        test_engine,
    )
    barrier = Barrier(2)

    def remove_member() -> int:
        with factory() as session:
            barrier.wait(timeout=10)
            MembershipService(session).remove_member(
                workspace_id,
                owner_id,
                target_id,
            )
        return 200

    def assign_task() -> int:
        with factory() as session:
            barrier.wait(timeout=10)
            try:
                TaskService(session).change_assignment(
                    workspace_id,
                    project_id,
                    task_id,
                    owner_id,
                    target_id,
                )
                return 200
            except ApplicationError as error:
                return error.status_code

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            removal, assignment = (
                executor.submit(remove_member),
                executor.submit(assign_task),
            )
            assert removal.result(timeout=20) == 200
            assert assignment.result(timeout=20) in (200, 400)
        with factory() as session:
            task = session.get(Task, task_id)
            assert task is not None and task.assigned_to is None
            assert session.get(WorkspaceMember, (workspace_id, target_id)) is None
            assert session.get(ProjectMember, (project_id, target_id)) is None
    finally:
        _cleanup_seeded_rows(test_engine, (owner_id, target_id), workspace_id)


def test_concurrent_role_demotion_and_manager_write_recheck_current_role(
    test_engine: Engine,
) -> None:
    factory, owner_id, admin_id, workspace_id, project_id, task_id = _seed_task(
        test_engine,
        target_role="admin",
        project_assignment=False,
        assigned=True,
    )
    barrier = Barrier(2)

    def demote_admin() -> int:
        with factory() as session:
            barrier.wait(timeout=10)
            MembershipService(session).change_role(
                workspace_id,
                owner_id,
                admin_id,
                "member",
            )
        return 200

    def change_priority() -> int:
        with factory() as session:
            barrier.wait(timeout=10)
            try:
                TaskService(session).change_priority(
                    workspace_id,
                    project_id,
                    task_id,
                    admin_id,
                    "urgent",
                )
                return 200
            except ApplicationError as error:
                return error.status_code

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            demotion, priority = (
                executor.submit(demote_admin),
                executor.submit(change_priority),
            )
            assert demotion.result(timeout=20) == 200
            assert priority.result(timeout=20) in (200, 403)
        with factory() as session:
            task = session.get(Task, task_id)
            membership = session.get(WorkspaceMember, (workspace_id, admin_id))
            assert task is not None and task.assigned_to is None
            assert membership is not None and membership.role == "member"
            assert task.priority in ("medium", "urgent")
    finally:
        _cleanup_seeded_rows(test_engine, (owner_id, admin_id), workspace_id)


def test_task_filters_search_sorting_and_project_scoped_counts(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    member_a_id, member_a_token = create_account(auth_client, "member-a@example.com")
    member_b_id, _ = create_account(auth_client, "member-b@example.com")
    outsider_id, _ = create_account(auth_client, "outsider@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    for email in ("member-a@example.com", "member-b@example.com"):
        assert (
            add_workspace_member(
                auth_client,
                owner_token,
                workspace_id,
                email,
            ).status_code
            == 201
        )
    project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
    ).json()["id"]
    for user_id in (member_a_id, member_b_id):
        assert (
            assign_project_member(
                auth_client,
                owner_token,
                workspace_id,
                project_id,
                user_id,
            ).status_code
            == 201
        )

    task_specs: list[dict[str, str | None]] = [
        {
            "title": "Release 100% checklist",
            "status": "in_progress",
            "priority": "high",
            "due_date": "2026-02-01",
            "assigned_to": str(member_a_id),
        },
        {
            "title": "Release X checklist",
            "status": "in_progress",
            "priority": "high",
            "due_date": "2026-02-01",
            "assigned_to": str(member_b_id),
        },
        {
            "title": "follow_up review",
            "status": "review",
            "priority": "urgent",
            "due_date": None,
            "assigned_to": str(member_a_id),
        },
        {
            "title": "Spec: %' OR 1=1 --",
            "status": "done",
            "priority": "low",
            "due_date": "2025-12-01",
        },
        {
            "title": "Release phase two",
            "status": "in_progress",
            "priority": "high",
            "due_date": "2026-02-01",
            "assigned_to": str(member_a_id),
        },
    ]
    task_ids: list[str] = []
    for task_spec in task_specs:
        created = create_task(
            auth_client,
            owner_token,
            workspace_id,
            project_id,
            **task_spec,
        )
        assert created.status_code == 201
        task_ids.append(created.json()["id"])

    other_project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
        "Other project",
    ).json()["id"]
    same_workspace_task = create_task(
        auth_client,
        owner_token,
        workspace_id,
        other_project_id,
        title="Release 100% checklist",
        status="in_progress",
        priority="high",
    )
    assert same_workspace_task.status_code == 201
    other_workspace_id = create_workspace(
        auth_client,
        owner_token,
        "Other workspace",
    )
    other_workspace_project_id = create_project(
        auth_client,
        owner_token,
        other_workspace_id,
        "Other workspace project",
    ).json()["id"]
    other_workspace_task = create_task(
        auth_client,
        owner_token,
        other_workspace_id,
        other_workspace_project_id,
        title="Release 100% checklist",
        status="in_progress",
        priority="high",
    )
    assert other_workspace_task.status_code == 201

    path = f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks"

    def get_tasks(
        token: str,
        params: dict[str, str | int] | None = None,
    ) -> Any:
        response = auth_client.get(
            path,
            headers=bearer(token),
            params=params,
        )
        assert response.status_code == 200
        return response.json()

    assert get_tasks(owner_token, {"status": "in_progress"})["total"] == 3
    assert get_tasks(owner_token, {"priority": "high"})["total"] == 3
    assert (
        get_tasks(
            owner_token,
            {"assigned_to": str(member_a_id)},
        )["total"]
        == 3
    )
    assert get_tasks(owner_token, {"search": "rElEaSe"})["total"] == 3

    combined_params: dict[str, str | int] = {
        "status": "in_progress",
        "priority": "high",
        "assigned_to": str(member_a_id),
        "search": "RELEASE",
        "sort_by": "due_date",
        "sort_order": "asc",
        "limit": 1,
    }
    first_page = get_tasks(member_a_token, combined_params)
    second_page = get_tasks(
        member_a_token,
        {**combined_params, "offset": 1},
    )
    assert first_page["total"] == second_page["total"] == 2
    assert first_page["limit"] == 1
    assert first_page["offset"] == 0
    assert {first_page["items"][0]["id"], second_page["items"][0]["id"]} == {
        task_ids[0],
        task_ids[4],
    }
    assert get_tasks(member_a_token, combined_params) == first_page
    assert (
        get_tasks(
            member_a_token,
            {"assigned_to": str(member_b_id)},
        )["total"]
        == 1
    )
    assert (
        get_tasks(
            member_a_token,
            {"assigned_to": str(outsider_id)},
        )["total"]
        == 0
    )

    assert {
        item["id"] for item in get_tasks(owner_token, {"search": "100%"})["items"]
    } == {task_ids[0]}
    assert {
        item["id"] for item in get_tasks(owner_token, {"search": "_"})["items"]
    } == {task_ids[2]}
    assert {
        item["id"]
        for item in get_tasks(
            owner_token,
            {"search": "%' OR 1=1 --"},
        )["items"]
    } == {task_ids[3]}
    assert get_tasks(owner_token, {"search": "missing task"})["total"] == 0

    ascending = get_tasks(
        owner_token,
        {"sort_by": "due_date", "sort_order": "asc", "limit": 100},
    )
    descending = get_tasks(
        owner_token,
        {"sort_by": "due_date", "sort_order": "desc", "limit": 100},
    )
    ascending_items = ascending["items"]
    descending_items = descending["items"]
    same_due_date_ids = sorted([task_ids[0], task_ids[1], task_ids[4]])
    assert ascending_items[0]["id"] == task_ids[3]
    assert ascending_items[-1]["due_date"] is None
    assert [
        item["id"] for item in ascending_items if item["due_date"] == "2026-02-01"
    ] == same_due_date_ids
    assert descending_items[0]["id"] == same_due_date_ids[-1]
    assert descending_items[-1]["due_date"] is None
    assert [
        item["id"] for item in descending_items if item["due_date"] == "2026-02-01"
    ] == list(reversed(same_due_date_ids))

    for sort_order, reverse in (("asc", False), ("desc", True)):
        created_at_page = get_tasks(
            owner_token,
            {
                "sort_by": "created_at",
                "sort_order": sort_order,
                "limit": 100,
            },
        )
        keys = [(item["created_at"], item["id"]) for item in created_at_page["items"]]
        assert keys == sorted(keys, reverse=reverse)


def test_task_list_rejects_invalid_filter_sort_and_pagination_values(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
    ).json()["id"]
    path = f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks"
    invalid_parameters: list[dict[str, str | int]] = [
        {"status": "blocked"},
        {"priority": "critical"},
        {"assigned_to": "not-a-uuid"},
        {"sort_by": "title"},
        {"sort_order": "sideways"},
        {"search": ""},
        {"search": "x" * 101},
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
    ]
    for params in invalid_parameters:
        response = auth_client.get(path, headers=bearer(owner_token), params=params)
        assert response.status_code == 422, params


def test_task_status_history_records_changes(
    auth_client: TestClient,
) -> None:
    owner_id, token = create_account(auth_client, "history-owner@example.com")
    workspace_id = create_workspace(auth_client, token)

    project = create_project(auth_client, token, workspace_id)
    assert project.status_code == 201
    project_id = project.json()["id"]

    task = create_task(auth_client, token, workspace_id, project_id)
    assert task.status_code == 201
    task_id = task.json()["id"]

    url = f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}"
    headers = bearer(token)

    response = auth_client.get(f"{url}/status-history", headers=headers)
    assert response.status_code == 200
    assert response.json()["total"] == 0

    for new_status in ("in_progress", "review", "done"):
        response = auth_client.patch(
            f"{url}/status",
            headers=headers,
            json={"status": new_status},
        )
        assert response.status_code == 200

    response = auth_client.get(f"{url}/status-history", headers=headers)
    assert response.status_code == 200

    body = response.json()
    assert body["total"] == 3

    assert [(item["old_status"], item["new_status"]) for item in body["items"]] == [
        ("review", "done"),
        ("in_progress", "review"),
        ("todo", "in_progress"),
    ]

    assert all(item["changed_by"] == str(owner_id) for item in body["items"])

    response = auth_client.get(
        f"{url}/status-history",
        headers=headers,
        params={"limit": 1, "offset": 1},
    )
    assert response.status_code == 200
    assert response.json()["total"] == 3
    assert len(response.json()["items"]) == 1
    assert response.json()["items"][0]["new_status"] == "review"

    response = auth_client.patch(
        f"{url}/status",
        headers=headers,
        json={"status": "done"},
    )
    assert response.status_code == 200

    response = auth_client.get(f"{url}/status-history", headers=headers)
    assert response.status_code == 200
    assert response.json()["total"] == 3


def test_task_status_history_requires_access(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "history-admin@example.com")
    member_id, member_token = create_account(auth_client, "history-member@example.com")
    _, outsider_token = create_account(auth_client, "history-outsider@example.com")

    workspace_id = create_workspace(auth_client, owner_token)

    project = create_project(auth_client, owner_token, workspace_id)
    assert project.status_code == 201
    project_id = project.json()["id"]

    task = create_task(auth_client, owner_token, workspace_id, project_id)
    assert task.status_code == 201
    task_id = task.json()["id"]

    url = f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}"

    response = auth_client.get(f"{url}/status-history")
    assert response.status_code == 401

    response = auth_client.get(
        f"{url}/status-history",
        headers=bearer(outsider_token),
    )
    assert response.status_code == 404

    response = add_workspace_member(
        auth_client,
        owner_token,
        workspace_id,
        "history-member@example.com",
    )
    assert response.status_code == 201

    response = auth_client.get(
        f"{url}/status-history",
        headers=bearer(member_token),
    )
    assert response.status_code == 404

    response = assign_project_member(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        member_id,
    )
    assert response.status_code == 201

    response = auth_client.get(
        f"{url}/status-history",
        headers=bearer(member_token),
    )
    assert response.status_code == 200

    response = auth_client.patch(
        f"{url}/status",
        headers=bearer(member_token),
        json={"status": "done"},
    )
    assert response.status_code == 403

    response = auth_client.get(
        f"{url}/status-history",
        headers=bearer(owner_token),
    )
    assert response.status_code == 200
    assert response.json()["total"] == 0
