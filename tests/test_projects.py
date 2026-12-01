"""PostgreSQL integration tests for project management and assignments."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Event, Thread, current_thread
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
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_member import WorkspaceMember
from app.repositories.workspace import WorkspaceRepository
from app.repositories.workspace_member import WorkspaceMemberRepository
from app.schemas.project import ProjectUpdate
from app.services.membership import MembershipService
from app.services.project import ProjectService
from app.services.project_membership import ProjectMembershipService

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
    name: str = "Engineering",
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
    name: str = "Project Alpha",
    **fields: object,
) -> Any:
    return client.post(
        f"/api/v1/workspaces/{workspace_id}/projects",
        headers=bearer(token),
        json={"name": name, **fields},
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


def test_project_openapi_documents_bearer_errors_and_response_models(
    client: TestClient,
) -> None:
    response = client.get("/openapi.json")

    assert response.status_code == 200
    spec = response.json()
    projects_path = "/api/v1/workspaces/{workspace_id}/projects"
    create_operation = spec["paths"][projects_path]["post"]
    list_operation = spec["paths"][projects_path]["get"]
    member_path = "/api/v1/workspaces/{workspace_id}/projects/{project_id}/members"
    add_member_operation = spec["paths"][member_path]["post"]

    assert create_operation["security"] == [{"HTTPBearer": []}]
    assert (
        create_operation["responses"]["201"]["content"]["application/json"]["schema"][
            "$ref"
        ]
        == "#/components/schemas/ProjectResponse"
    )
    assert (
        list_operation["responses"]["200"]["content"]["application/json"]["schema"][
            "$ref"
        ]
        == "#/components/schemas/ProjectPage"
    )
    assert {
        parameter["name"]
        for parameter in list_operation["parameters"]
        if parameter["in"] == "query"
    } == {
        "limit",
        "offset",
        "status",
        "search",
        "member_id",
        "sort_by",
        "sort_order",
    }
    assert (
        add_member_operation["responses"]["409"]["content"]["application/json"][
            "schema"
        ]["$ref"]
        == "#/components/schemas/ErrorResponse"
    )


def _seed_workspace_project(
    test_engine: Engine,
    *,
    member_role: str = "member",
) -> tuple[sessionmaker[Session], UUID, UUID, UUID, UUID]:
    """Commit disposable rows for tests that need independent DB sessions."""
    suffix = uuid4().hex
    factory = sessionmaker(test_engine, expire_on_commit=False)
    with factory.begin() as session:
        owner = User(
            email=f"owner-{suffix}@example.com",
            full_name="Race Test Owner",
            hashed_password="not-used-in-this-test",
        )
        member = User(
            email=f"member-{suffix}@example.com",
            full_name="Race Test Member",
            hashed_password="not-used-in-this-test",
        )
        session.add_all([owner, member])
        session.flush()
        workspace = Workspace(
            name=f"Race Test {suffix}",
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
                    user_id=member.id,
                    role=member_role,
                ),
            ]
        )
        session.flush()
        project = Project(
            workspace_id=workspace.id,
            created_by=owner.id,
            name="Race Test Project",
        )
        session.add(project)
        session.flush()
        return factory, owner.id, member.id, workspace.id, project.id


def _cleanup_seeded_rows(
    test_engine: Engine,
    user_ids: tuple[UUID, UUID],
    workspace_id: UUID,
) -> None:
    with test_engine.begin() as connection:
        connection.execute(delete(Workspace).where(Workspace.id == workspace_id))
        connection.execute(delete(User).where(User.id.in_(user_ids)))


def test_owner_and_admin_create_projects_with_server_owned_audit_fields(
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

    owner_project = create_project(
        auth_client,
        owner_token,
        workspace_id,
    )
    admin_project = create_project(
        auth_client,
        admin_token,
        workspace_id,
        name="Admin Project",
        status="active",
    )
    admin_update = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/projects/{admin_project.json()['id']}",
        headers=bearer(admin_token),
        json={"name": "Admin Updated Project"},
    )
    member_project = create_project(
        auth_client,
        member_token,
        workspace_id,
        name="Member Project",
    )
    spoofed_creator = create_project(
        auth_client,
        owner_token,
        workspace_id,
        name="Spoofed Creator",
        created_by=str(member_id),
    )

    assert owner_project.status_code == admin_project.status_code == 201
    assert owner_project.json()["status"] == "planning"
    assert owner_project.json()["created_by"] == str(owner_id)
    assert owner_project.json()["workspace_id"] == workspace_id
    assert admin_project.json()["created_by"] == str(admin_id)
    assert admin_project.json()["status"] == "active"
    assert admin_update.status_code == 200
    assert admin_update.json()["name"] == "Admin Updated Project"
    assert member_project.status_code == 403
    assert spoofed_creator.status_code == 422
    persisted = db_session.get(Project, UUID(owner_project.json()["id"]))
    assert persisted is not None
    assert persisted.created_by == owner_id


def test_project_listing_is_role_scoped_paginated_and_deterministic(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    _, admin_token = create_account(auth_client, "admin@example.com")
    member_id, member_token = create_account(auth_client, "member@example.com")
    _, unassigned_token = create_account(auth_client, "unassigned@example.com")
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
    assert (
        add_workspace_member(
            auth_client,
            owner_token,
            workspace_id,
            "unassigned@example.com",
        ).status_code
        == 201
    )

    project_ids: list[str] = []
    for index in range(23):
        created = create_project(
            auth_client,
            owner_token,
            workspace_id,
            name=f"Project {index:02}",
            status="active" if index % 2 else "planning",
        )
        assert created.status_code == 201
        project_ids.append(created.json()["id"])
        if index in (2, 19):
            assigned = assign_project_member(
                auth_client,
                owner_token,
                workspace_id,
                created.json()["id"],
                member_id,
            )
            assert assigned.status_code == 201

    owner_first_page = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects",
        headers=bearer(owner_token),
    )
    admin_page = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects",
        headers=bearer(admin_token),
    )
    owner_second_page = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects?limit=20&offset=20",
        headers=bearer(owner_token),
    )
    member_page = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects",
        headers=bearer(member_token),
    )
    status_page = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects?status=active&limit=100",
        headers=bearer(owner_token),
    )
    unassigned_page = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects",
        headers=bearer(unassigned_token),
    )

    assert owner_first_page.status_code == admin_page.status_code == 200
    assert owner_first_page.json()["total"] == admin_page.json()["total"] == 23
    assert owner_first_page.json()["limit"] == 20
    assert owner_first_page.json()["offset"] == 0
    first_ids = [item["id"] for item in owner_first_page.json()["items"]]
    second_ids = [item["id"] for item in owner_second_page.json()["items"]]
    assert owner_second_page.json()["total"] == 23
    assert len(second_ids) == 3
    assert set(first_ids).isdisjoint(second_ids)
    assert set(first_ids + second_ids) == set(project_ids)
    assert member_page.json()["total"] == 2
    assert {item["id"] for item in member_page.json()["items"]} == {
        project_ids[2],
        project_ids[19],
    }
    assert status_page.json()["total"] == 11
    assert all(item["status"] == "active" for item in status_page.json()["items"])
    assert unassigned_page.json()["items"] == []
    assert unassigned_page.json()["total"] == 0

    invalid_pagination = [
        "?limit=0",
        "?limit=101",
        "?offset=-1",
        "?status=unknown",
    ]
    for query in invalid_pagination:
        response = auth_client.get(
            f"/api/v1/workspaces/{workspace_id}/projects{query}",
            headers=bearer(owner_token),
        )
        assert response.status_code == 422


def test_project_update_merges_dates_and_rejects_protected_or_empty_changes(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    created = create_project(
        auth_client,
        owner_token,
        workspace_id,
        start_date="2026-02-01",
        deadline="2026-02-20",
    )
    project_id = created.json()["id"]

    invalid_merged_range = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=bearer(owner_token),
        json={"start_date": "2026-02-21"},
    )
    update_dates = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=bearer(owner_token),
        json={"start_date": "2026-02-21", "deadline": None},
    )
    empty_update = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=bearer(owner_token),
        json={},
    )

    assert invalid_merged_range.status_code == 422
    assert invalid_merged_range.json()["error"]["code"] == (
        "INVALID_PROJECT_DATE_RANGE"
    )
    assert update_dates.status_code == 200
    assert update_dates.json()["start_date"] == "2026-02-21"
    assert update_dates.json()["deadline"] is None
    assert empty_update.status_code == 422
    clear_description = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=bearer(owner_token),
        json={"description": None},
    )
    null_name = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=bearer(owner_token),
        json={"name": None},
    )
    assert clear_description.status_code == 200
    assert null_name.status_code == 422

    for protected in ("created_by", "workspace_id", "id", "status"):
        response = auth_client.patch(
            f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
            headers=bearer(owner_token),
            json={protected: "attempted-change"},
        )
        assert response.status_code == 422
        assert "attempted-change" not in response.text


def test_project_status_validation_and_transitions(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    _, member_token = create_account(auth_client, "member@example.com")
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
    project = create_project(auth_client, owner_token, workspace_id).json()
    project_id = project["id"]
    path = f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/status"

    active = auth_client.patch(
        path,
        headers=bearer(owner_token),
        json={"status": "active"},
    )
    completed = auth_client.patch(
        path,
        headers=bearer(owner_token),
        json={"status": "completed"},
    )
    unrestricted_transition = auth_client.patch(
        path,
        headers=bearer(owner_token),
        json={"status": "planning"},
    )
    invalid_status = auth_client.patch(
        path,
        headers=bearer(owner_token),
        json={"status": "paused"},
    )
    member_status = auth_client.patch(
        path,
        headers=bearer(member_token),
        json={"status": "archived"},
    )

    assert active.status_code == completed.status_code == 200
    assert unrestricted_transition.json()["status"] == "planning"
    assert invalid_status.status_code == 422
    assert member_status.status_code == 403


def test_project_date_and_length_validation(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    workspace_id = create_workspace(auth_client, owner_token)

    whitespace_name = create_project(
        auth_client,
        owner_token,
        workspace_id,
        name="   ",
    )
    oversized_name = create_project(
        auth_client,
        owner_token,
        workspace_id,
        name="x" * 201,
    )
    oversized_description = create_project(
        auth_client,
        owner_token,
        workspace_id,
        description="x" * 5001,
    )
    reversed_dates = create_project(
        auth_client,
        owner_token,
        workspace_id,
        start_date="2026-05-02",
        deadline="2026-05-01",
    )

    assert all(
        response.status_code == 422
        for response in (
            whitespace_name,
            oversized_name,
            oversized_description,
            reversed_dates,
        )
    )


def test_database_checks_reject_invalid_status_and_date_range(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    owner_id, owner_token = create_account(auth_client, "owner@example.com")
    workspace_id = UUID(create_workspace(auth_client, owner_token))

    invalid_rows = (
        Project(
            workspace_id=workspace_id,
            created_by=owner_id,
            name="Invalid Status",
            status="paused",
        ),
        Project(
            workspace_id=workspace_id,
            created_by=owner_id,
            name="Invalid Dates",
            start_date=date(2026, 8, 2),
            deadline=date(2026, 8, 1),
        ),
    )
    for project in invalid_rows:
        with pytest.raises(IntegrityError):
            with db_session.begin():
                db_session.add(project)
                db_session.flush()


def test_composite_foreign_key_rejects_cross_workspace_project_assignment(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    member_id, _ = create_account(auth_client, "member@example.com")
    first_workspace_id = create_workspace(auth_client, owner_token, "First")
    second_workspace_id = create_workspace(auth_client, owner_token, "Second")
    assert (
        add_workspace_member(
            auth_client,
            owner_token,
            first_workspace_id,
            "member@example.com",
        ).status_code
        == 201
    )
    first_project_id = create_project(
        auth_client,
        owner_token,
        first_workspace_id,
        name="First Project",
    ).json()["id"]
    second_project_id = create_project(
        auth_client,
        owner_token,
        second_workspace_id,
        name="Second Project",
    ).json()["id"]

    with pytest.raises(IntegrityError):
        with db_session.begin():
            db_session.add(
                ProjectMember(
                    workspace_id=UUID(first_workspace_id),
                    project_id=UUID(second_project_id),
                    user_id=member_id,
                )
            )
            db_session.flush()

    assert db_session.get(Project, UUID(first_project_id)) is not None


def test_project_assignment_is_scoped_and_revokes_read_access(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    _, admin_token = create_account(auth_client, "admin@example.com")
    member_id, member_token = create_account(auth_client, "member@example.com")
    unassigned_id, unassigned_token = create_account(
        auth_client,
        "unassigned@example.com",
    )
    outsider_id, outsider_token = create_account(auth_client, "outsider@example.com")
    inactive_id, _ = create_account(auth_client, "inactive@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    other_workspace_id = create_workspace(
        auth_client,
        owner_token,
        name="Other Workspace",
    )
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
                role=role,
            ).status_code
            == 201
        )
    project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
    ).json()["id"]
    second_project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
        name="Second Project",
    ).json()["id"]
    other_project_id = create_project(
        auth_client,
        owner_token,
        other_workspace_id,
        name="Other Workspace Project",
    ).json()["id"]
    assert (
        add_workspace_member(
            auth_client,
            owner_token,
            other_workspace_id,
            "outsider@example.com",
        ).status_code
        == 201
    )

    with db_session.begin():
        inactive_user = db_session.get(User, inactive_id)
        assert inactive_user is not None
        inactive_user.is_active = False

    owner_assignment = assign_project_member(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        member_id,
    )
    admin_assignment = assign_project_member(
        auth_client,
        admin_token,
        workspace_id,
        second_project_id,
        member_id,
    )
    duplicate = assign_project_member(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        member_id,
    )
    cross_workspace_user = assign_project_member(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        outsider_id,
    )
    inactive_assignment = assign_project_member(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        inactive_id,
    )
    nonmember_cannot_assign = assign_project_member(
        auth_client,
        member_token,
        workspace_id,
        project_id,
        unassigned_id,
    )

    assert owner_assignment.status_code == admin_assignment.status_code == 201
    assert duplicate.status_code == 409
    assert cross_workspace_user.status_code == inactive_assignment.status_code == 404
    assert nonmember_cannot_assign.status_code == 403
    assert outsider_id != unassigned_id

    project_read = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=bearer(member_token),
    )
    unassigned_read = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=bearer(unassigned_token),
    )
    outsider_read = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects",
        headers=bearer(outsider_token),
    )
    cross_workspace_read = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{other_project_id}",
        headers=bearer(owner_token),
    )
    member_list = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/members",
        headers=bearer(member_token),
    )
    owner_member_list = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/members",
        headers=bearer(owner_token),
    )
    admin_member_list = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{second_project_id}/members",
        headers=bearer(admin_token),
    )
    unassigned_member_list = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/members",
        headers=bearer(unassigned_token),
    )

    assert project_read.status_code == member_list.status_code == 200
    assert owner_member_list.status_code == admin_member_list.status_code == 200
    assert unassigned_member_list.status_code == 404
    assert unassigned_read.status_code == cross_workspace_read.status_code == 404
    assert outsider_read.status_code == 404
    assert {item["user_id"] for item in member_list.json()} == {str(member_id)}
    removed = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/members/{member_id}",
        headers=bearer(admin_token),
    )
    access_after_removal = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=bearer(member_token),
    )
    workspace_access_after_assignment_removal = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}",
        headers=bearer(member_token),
    )
    assert removed.status_code == 200
    assert access_after_removal.status_code == 404
    assert workspace_access_after_assignment_removal.status_code == 200
    assert (
        db_session.get(
            WorkspaceMember,
            (UUID(workspace_id), member_id),
        )
        is not None
    )
    assert (
        db_session.get(
            ProjectMember,
            (UUID(project_id), member_id),
        )
        is None
    )


def test_workspace_member_removal_cascades_project_assignment(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    member_id, member_token = create_account(auth_client, "member@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    other_workspace_id = create_workspace(
        auth_client,
        owner_token,
        "Unrelated Workspace",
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
    assert (
        add_workspace_member(
            auth_client,
            owner_token,
            other_workspace_id,
            "member@example.com",
        ).status_code
        == 201
    )
    project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
    ).json()["id"]
    other_project_id = create_project(
        auth_client,
        owner_token,
        other_workspace_id,
        "Unrelated Project",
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
            other_workspace_id,
            other_project_id,
            member_id,
        ).status_code
        == 201
    )

    removed = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}/members/{member_id}",
        headers=bearer(owner_token),
    )

    assert removed.status_code == 200
    assert (
        db_session.get(
            ProjectMember,
            (UUID(project_id), member_id),
        )
        is None
    )
    assert (
        db_session.get(
            ProjectMember,
            (UUID(other_project_id), member_id),
        )
        is not None
    )
    assert db_session.get(User, member_id) is not None
    assert (
        auth_client.get(
            f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
            headers=bearer(member_token),
        ).status_code
        == 404
    )
    assert (
        auth_client.get(
            f"/api/v1/workspaces/{other_workspace_id}/projects/{other_project_id}",
            headers=bearer(member_token),
        ).status_code
        == 200
    )


def test_project_and_workspace_deletion_cascade_only_project_data(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    owner_id, owner_token = create_account(auth_client, "owner@example.com")
    member_id, _ = create_account(auth_client, "member@example.com")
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

    deleted_project = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=bearer(owner_token),
    )

    assert deleted_project.status_code == 200
    assert db_session.get(Project, UUID(project_id)) is None
    assert db_session.get(ProjectMember, (UUID(project_id), member_id)) is None
    assert db_session.get(WorkspaceMember, (UUID(workspace_id), member_id)) is not None
    assert db_session.get(User, member_id) is not None

    second_project_id = UUID(
        create_project(
            auth_client,
            owner_token,
            workspace_id,
            name="Workspace Cascade Project",
        ).json()["id"]
    )
    assert (
        assign_project_member(
            auth_client,
            owner_token,
            workspace_id,
            str(second_project_id),
            member_id,
        ).status_code
        == 201
    )
    deleted_workspace = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}",
        headers=bearer(owner_token),
    )

    assert deleted_workspace.status_code == 200
    assert db_session.get(Project, second_project_id) is None
    assert (
        db_session.get(
            ProjectMember,
            (second_project_id, member_id),
        )
        is None
    )
    assert db_session.get(User, owner_id) is not None
    assert db_session.get(User, member_id) is not None


def test_member_cannot_mutate_project_or_assignments(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    member_id, member_token = create_account(auth_client, "member@example.com")
    other_member_id, _ = create_account(auth_client, "other@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    for email in ("member@example.com", "other@example.com"):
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
            other_member_id,
        ).status_code
        == 201
    )

    project_path = f"/api/v1/workspaces/{workspace_id}/projects/{project_id}"
    forbidden_responses = [
        auth_client.patch(
            project_path,
            headers=bearer(member_token),
            json={"name": "Unauthorized"},
        ),
        auth_client.patch(
            f"{project_path}/status",
            headers=bearer(member_token),
            json={"status": "archived"},
        ),
        auth_client.delete(project_path, headers=bearer(member_token)),
        auth_client.post(
            f"{project_path}/members",
            headers=bearer(member_token),
            json={"user_id": str(other_member_id)},
        ),
        auth_client.delete(
            f"{project_path}/members/{other_member_id}",
            headers=bearer(member_token),
        ),
    ]

    assert [response.status_code for response in forbidden_responses] == [
        403,
        403,
        403,
        403,
        403,
    ]
    assert (
        auth_client.get(
            project_path,
            headers=bearer(owner_token),
        ).json()["name"]
        == "Project Alpha"
    )


def test_admin_can_delete_project_without_project_assignment(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    admin_id, admin_token = create_account(auth_client, "admin@example.com")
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
    project_id = UUID(
        create_project(auth_client, owner_token, workspace_id).json()["id"]
    )

    deleted = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=bearer(admin_token),
    )

    assert deleted.status_code == 200
    assert db_session.get(Project, project_id) is None
    assert db_session.get(WorkspaceMember, (UUID(workspace_id), admin_id)) is not None


def test_workspace_role_changes_take_effect_for_existing_jwt(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    admin_id, admin_token = create_account(auth_client, "admin@example.com")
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
    project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
    ).json()["id"]
    before_change = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects",
        headers=bearer(admin_token),
    )
    assert before_change.json()["total"] == 1

    demoted = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/members/{admin_id}",
        headers=bearer(owner_token),
        json={"role": "member"},
    )
    created_after_demotion = create_project(
        auth_client,
        admin_token,
        workspace_id,
        name="Denied Project",
    )
    list_after_demotion = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects",
        headers=bearer(admin_token),
    )
    detail_after_demotion = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=bearer(admin_token),
    )

    assert demoted.status_code == 200
    assert created_after_demotion.status_code == 403
    assert list_after_demotion.json()["items"] == []
    assert detail_after_demotion.status_code == 404


def test_concurrent_duplicate_project_assignment_conflicts(
    test_engine: Engine,
) -> None:
    factory, owner_id, target_id, workspace_id, project_id = _seed_workspace_project(
        test_engine
    )

    def assign_target(_: int) -> int:
        with factory() as session:
            try:
                ProjectMembershipService(session).add_member(
                    workspace_id,
                    project_id,
                    owner_id,
                    target_id,
                )
                return 201
            except ApplicationError as error:
                if error.status_code == 409:
                    return 409
                raise

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = sorted(executor.map(assign_target, range(2)))
        assert statuses == [201, 409]
        with factory() as session:
            assignment = session.get(ProjectMember, (project_id, target_id))
            assert assignment is not None
    finally:
        _cleanup_seeded_rows(test_engine, (owner_id, target_id), workspace_id)


def test_workspace_removal_lock_prevents_concurrent_project_write(
    test_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, owner_id, member_id, workspace_id, project_id = _seed_workspace_project(
        test_engine,
        member_role="admin",
    )
    member_row_locked = Event()
    project_update_waiting = Event()
    allow_removal = Event()
    outcomes: dict[str, int | str] = {}
    original_member_get = WorkspaceMemberRepository.get
    original_workspace_lock = WorkspaceRepository.lock_by_id

    def gated_member_get(
        repository: WorkspaceMemberRepository,
        requested_workspace_id: UUID,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> WorkspaceMember | None:
        result = original_member_get(
            repository,
            requested_workspace_id,
            user_id,
            for_update=for_update,
        )
        if (
            current_thread().name == "workspace-member-removal"
            and user_id == member_id
            and for_update
        ):
            member_row_locked.set()
            if not allow_removal.wait(timeout=10):
                raise TimeoutError("Timed out waiting to release workspace removal")
        return result

    def signal_project_lock(
        repository: WorkspaceRepository,
        requested_workspace_id: UUID,
    ) -> Workspace | None:
        if current_thread().name == "project-write-after-removal":
            project_update_waiting.set()
        return original_workspace_lock(repository, requested_workspace_id)

    monkeypatch.setattr(WorkspaceMemberRepository, "get", gated_member_get)
    monkeypatch.setattr(WorkspaceRepository, "lock_by_id", signal_project_lock)

    def remove_workspace_member() -> None:
        try:
            with factory() as session:
                MembershipService(session).remove_member(
                    workspace_id,
                    owner_id,
                    member_id,
                )
            outcomes["removal"] = 200
        except Exception as error:
            outcomes["removal"] = f"{type(error).__name__}: {error}"

    def update_project() -> None:
        try:
            with factory() as session:
                ProjectService(session).update(
                    workspace_id,
                    project_id,
                    member_id,
                    ProjectUpdate(name="Should Not Be Applied"),
                )
            outcomes["update"] = 200
        except ApplicationError as error:
            outcomes["update"] = error.status_code
        except Exception as error:
            outcomes["update"] = f"{type(error).__name__}: {error}"

    remover = Thread(target=remove_workspace_member, name="workspace-member-removal")
    updater = Thread(
        target=update_project,
        name="project-write-after-removal",
    )
    try:
        remover.start()
        assert member_row_locked.wait(timeout=10)
        updater.start()
        assert project_update_waiting.wait(timeout=10)
        allow_removal.set()
        remover.join(timeout=15)
        updater.join(timeout=15)
        assert not remover.is_alive()
        assert not updater.is_alive()
        assert outcomes == {"removal": 200, "update": 404}
        with factory() as session:
            project = session.get(Project, project_id)
            assert project is not None
            assert project.name == "Race Test Project"
            assert session.get(WorkspaceMember, (workspace_id, member_id)) is None
    finally:
        allow_removal.set()
        remover.join(timeout=15)
        updater.join(timeout=15)
        _cleanup_seeded_rows(test_engine, (owner_id, member_id), workspace_id)


def test_project_filters_search_sorting_and_accessible_counts(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    _, admin_token = create_account(auth_client, "admin@example.com")
    member_a_id, member_a_token = create_account(auth_client, "member-a@example.com")
    member_b_id, _ = create_account(auth_client, "member-b@example.com")
    outsider_id, _ = create_account(auth_client, "outsider@example.com")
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

    project_specs: list[tuple[str, str, str | None]] = [
        ("Roadmap 100% Done", "active", "2026-03-10"),
        ("Roadmap X Done", "active", "2026-03-10"),
        ("Road_map Backlog", "archived", None),
        ("Needle Project", "active", "2025-01-01"),
        ("Roadmap %' OR 1=1 --", "planning", None),
        ("Roadmap Phase Two", "active", "2026-03-10"),
    ]
    project_ids: list[str] = []
    for name, project_status, deadline in project_specs:
        fields: dict[str, object] = {"status": project_status}
        if deadline is not None:
            fields["deadline"] = deadline
        created = create_project(
            auth_client,
            owner_token,
            workspace_id,
            name,
            **fields,
        )
        assert created.status_code == 201
        project_ids.append(created.json()["id"])

    member_a_project_ids = (project_ids[0], project_ids[2], project_ids[5])
    for project_id in member_a_project_ids:
        assert (
            assign_project_member(
                auth_client,
                owner_token,
                workspace_id,
                project_id,
                member_a_id,
            ).status_code
            == 201
        )
    assert (
        assign_project_member(
            auth_client,
            owner_token,
            workspace_id,
            project_ids[1],
            member_b_id,
        ).status_code
        == 201
    )

    other_workspace_id = create_workspace(
        auth_client,
        owner_token,
        "Other workspace",
    )
    other_workspace_project = create_project(
        auth_client,
        owner_token,
        other_workspace_id,
        "Roadmap 100% Done",
        status="active",
        deadline="2026-03-10",
    )
    assert other_workspace_project.status_code == 201
    path = f"/api/v1/workspaces/{workspace_id}/projects"

    def get_projects(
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

    active = get_projects(owner_token, {"status": "active", "limit": 100})
    assert active["total"] == 4
    assert all(item["status"] == "active" for item in active["items"])

    case_insensitive = get_projects(owner_token, {"search": "rOaDmAp"})
    assert case_insensitive["total"] == 4
    assert {item["id"] for item in case_insensitive["items"]} == {
        project_ids[0],
        project_ids[1],
        project_ids[4],
        project_ids[5],
    }
    assert get_projects(owner_token, {"member_id": str(member_a_id)})["total"] == 3
    assert (
        get_projects(
            admin_token,
            {"status": "active", "search": "roadmap"},
        )["total"]
        == 3
    )

    combined_params: dict[str, str | int] = {
        "status": "active",
        "search": "ROADMAP",
        "member_id": str(member_a_id),
        "sort_by": "deadline",
        "sort_order": "asc",
        "limit": 1,
    }
    first_page = get_projects(owner_token, combined_params)
    second_page = get_projects(
        owner_token,
        {**combined_params, "offset": 1},
    )
    assert first_page["total"] == second_page["total"] == 2
    assert first_page["limit"] == 1
    assert first_page["offset"] == 0
    assert {first_page["items"][0]["id"], second_page["items"][0]["id"]} == {
        project_ids[0],
        project_ids[5],
    }
    assert get_projects(owner_token, combined_params) == first_page

    member_search = get_projects(member_a_token, {"search": "roadmap"})
    assert member_search["total"] == 2
    assert {item["id"] for item in member_search["items"]} == {
        project_ids[0],
        project_ids[5],
    }
    assert get_projects(member_a_token, {"search": "Needle"}) == {
        "items": [],
        "total": 0,
        "limit": 20,
        "offset": 0,
    }
    for hidden_member_id in (member_b_id, outsider_id):
        assert (
            get_projects(
                member_a_token,
                {"member_id": str(hidden_member_id)},
            )["total"]
            == 0
        )

    assert {
        item["id"] for item in get_projects(owner_token, {"search": "%"})["items"]
    } == {project_ids[0], project_ids[4]}
    assert {
        item["id"] for item in get_projects(owner_token, {"search": "_"})["items"]
    } == {project_ids[2]}
    assert {
        item["id"]
        for item in get_projects(
            owner_token,
            {"search": "%' OR 1=1 --"},
        )["items"]
    } == {project_ids[4]}
    assert get_projects(owner_token, {"search": "no matching project"})["total"] == 0

    ascending = get_projects(
        owner_token,
        {"sort_by": "deadline", "sort_order": "asc", "limit": 100},
    )
    descending = get_projects(
        owner_token,
        {"sort_by": "deadline", "sort_order": "desc", "limit": 100},
    )
    ascending_items = ascending["items"]
    descending_items = descending["items"]
    same_deadline_ids = sorted([project_ids[0], project_ids[1], project_ids[5]])
    assert ascending_items[0]["id"] == project_ids[3]
    assert all(item["deadline"] is None for item in ascending_items[-2:])
    assert [
        item["id"] for item in ascending_items if item["deadline"] == "2026-03-10"
    ] == same_deadline_ids
    assert descending_items[0]["id"] == same_deadline_ids[-1]
    assert all(item["deadline"] is None for item in descending_items[-2:])
    assert [
        item["id"] for item in descending_items if item["deadline"] == "2026-03-10"
    ] == list(reversed(same_deadline_ids))

    for sort_order, reverse in (("asc", False), ("desc", True)):
        created_at_page = get_projects(
            owner_token,
            {
                "sort_by": "created_at",
                "sort_order": sort_order,
                "limit": 100,
            },
        )
        keys = [(item["created_at"], item["id"]) for item in created_at_page["items"]]
        assert keys == sorted(keys, reverse=reverse)


def test_project_list_rejects_invalid_filter_sort_and_pagination_values(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    path = f"/api/v1/workspaces/{workspace_id}/projects"
    invalid_parameters: list[dict[str, str | int]] = [
        {"status": "blocked"},
        {"member_id": "not-a-uuid"},
        {"sort_by": "name"},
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
