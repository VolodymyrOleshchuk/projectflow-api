"""PostgreSQL integration tests for task comments and scoped authorization."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import ApplicationError
from app.models.comment import Comment
from app.models.project import Project
from app.models.project_member import ProjectMember
from app.models.task import Task
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_member import WorkspaceMember
from app.services.comment import CommentService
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
    name: str = "Comment workspace",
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
    name: str = "Comment project",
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
    title: str = "Comment task",
) -> Any:
    return client.post(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks",
        headers=bearer(token),
        json={"title": title},
    )


def comments_path(workspace_id: str, project_id: str, task_id: str) -> str:
    return (
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/"
        f"{task_id}/comments"
    )


def create_comment(
    client: TestClient,
    token: str,
    workspace_id: str,
    project_id: str,
    task_id: str,
    content: str,
) -> Any:
    return client.post(
        comments_path(workspace_id, project_id, task_id),
        headers=bearer(token),
        json={"content": content},
    )


def _seed_comment(
    test_engine: Engine,
) -> tuple[sessionmaker[Session], UUID, UUID, UUID, UUID, UUID]:
    """Commit disposable rows for tests using independent database sessions."""
    suffix = uuid4().hex
    factory = sessionmaker(test_engine, expire_on_commit=False)
    with factory.begin() as session:
        owner = User(
            email=f"owner-{suffix}@example.com",
            full_name="Comment Race Owner",
            hashed_password="not-used-in-this-test",
        )
        member = User(
            email=f"member-{suffix}@example.com",
            full_name="Comment Race Member",
            hashed_password="not-used-in-this-test",
        )
        session.add_all([owner, member])
        session.flush()
        workspace = Workspace(
            name=f"Comment Race Workspace {suffix}",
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
                    role="member",
                ),
            ]
        )
        session.flush()
        project = Project(
            workspace_id=workspace.id,
            created_by=owner.id,
            name="Comment Race Project",
        )
        session.add(project)
        session.flush()
        session.add(
            ProjectMember(
                workspace_id=workspace.id,
                project_id=project.id,
                user_id=member.id,
            )
        )
        task = Task(
            workspace_id=workspace.id,
            project_id=project.id,
            title="Comment Race Task",
            created_by=owner.id,
        )
        session.add(task)
        session.flush()
        return factory, owner.id, member.id, workspace.id, project.id, task.id


def _cleanup_seeded_rows(
    test_engine: Engine,
    user_ids: tuple[UUID, UUID],
    workspace_id: UUID,
) -> None:
    with test_engine.begin() as connection:
        connection.execute(delete(Workspace).where(Workspace.id == workspace_id))
        connection.execute(delete(User).where(User.id.in_(user_ids)))


def test_comment_openapi_documents_bearer_routes_and_response_schemas(
    client: TestClient,
) -> None:
    response = client.get("/openapi.json")

    assert response.status_code == 200
    spec = response.json()
    path = (
        "/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/"
        "{task_id}/comments"
    )
    create_operation = spec["paths"][path]["post"]
    list_operation = spec["paths"][path]["get"]
    update_operation = spec["paths"][f"{path}/{{comment_id}}"]["patch"]
    delete_operation = spec["paths"][f"{path}/{{comment_id}}"]["delete"]

    assert create_operation["security"] == [{"HTTPBearer": []}]
    assert (
        create_operation["responses"]["201"]["content"]["application/json"]["schema"][
            "$ref"
        ]
        == "#/components/schemas/CommentResponse"
    )
    assert (
        list_operation["responses"]["200"]["content"]["application/json"]["schema"][
            "$ref"
        ]
        == "#/components/schemas/CommentPage"
    )
    assert "403" in update_operation["responses"]
    assert (
        delete_operation["responses"]["200"]["content"]["application/json"]["schema"][
            "$ref"
        ]
        == "#/components/schemas/CommentDeleteResponse"
    )
    author_schema = spec["components"]["schemas"]["CommentAuthorSummary"]["properties"]
    assert set(author_schema) == {"id", "full_name"}


def test_owner_admin_and_member_comment_crud_is_safe_and_author_only(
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
            "admin",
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
    task_id = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
    ).json()["id"]
    path = comments_path(workspace_id, project_id, task_id)
    member_content = "  First line\n\tIndented second line  \n"

    owner_comment = create_comment(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        task_id,
        "Owner comment",
    )
    admin_comment = create_comment(
        auth_client,
        admin_token,
        workspace_id,
        project_id,
        task_id,
        "Admin comment",
    )
    member_comment = create_comment(
        auth_client,
        member_token,
        workspace_id,
        project_id,
        task_id,
        member_content,
    )
    listing = auth_client.get(path, headers=bearer(member_token))

    assert (
        owner_comment.status_code
        == admin_comment.status_code
        == member_comment.status_code
        == 201
    )
    assert owner_comment.json()["author_id"] == str(owner_id)
    assert admin_comment.json()["author_id"] == str(admin_id)
    assert member_comment.json()["author_id"] == str(member_id)
    assert member_comment.json()["task_id"] == task_id
    assert member_comment.json()["content"] == member_content
    assert member_comment.json()["author"] == {
        "id": str(member_id),
        "full_name": "member",
    }
    assert "email" not in member_comment.json()["author"]
    assert "hashed_password" not in member_comment.json()
    assert listing.status_code == 200
    assert listing.json()["total"] == 3
    order_keys = [
        (datetime.fromisoformat(item["created_at"]), item["id"])
        for item in listing.json()["items"]
    ]
    assert order_keys == sorted(order_keys)

    member_comment_id = member_comment.json()["id"]
    owner_cannot_edit_member = auth_client.patch(
        f"{path}/{member_comment_id}",
        headers=bearer(owner_token),
        json={"content": "Impersonated edit"},
    )
    admin_cannot_edit_member = auth_client.patch(
        f"{path}/{member_comment_id}",
        headers=bearer(admin_token),
        json={"content": "Admin edit"},
    )
    member_cannot_edit_admin = auth_client.patch(
        f"{path}/{admin_comment.json()['id']}",
        headers=bearer(member_token),
        json={"content": "Member edit"},
    )
    owner_cannot_delete_admin = auth_client.delete(
        f"{path}/{admin_comment.json()['id']}",
        headers=bearer(owner_token),
    )
    member_cannot_delete_owner = auth_client.delete(
        f"{path}/{owner_comment.json()['id']}",
        headers=bearer(member_token),
    )

    assert owner_cannot_edit_member.status_code == 403
    assert admin_cannot_edit_member.status_code == 403
    assert member_cannot_edit_admin.status_code == 403
    assert owner_cannot_delete_admin.status_code == 403
    assert member_cannot_delete_owner.status_code == 403

    created_at = member_comment.json()["created_at"]
    member_comment_uuid = UUID(member_comment_id)
    db_session.expire_all()
    old_updated_at = db_session.get(Comment, member_comment_uuid).updated_at
    updated = auth_client.patch(
        f"{path}/{member_comment_id}",
        headers=bearer(member_token),
        json={"content": "Updated by author\nwith preserved line break"},
    )
    assert updated.status_code == 200
    assert updated.json()["content"] == "Updated by author\nwith preserved line break"
    assert updated.json()["created_at"] == created_at
    updated_at = datetime.fromisoformat(updated.json()["updated_at"])
    assert updated_at > old_updated_at
    assert updated_at > datetime.fromisoformat(created_at)

    owner_edit = auth_client.patch(
        f"{path}/{owner_comment.json()['id']}",
        headers=bearer(owner_token),
        json={"content": "Owner edited their own comment"},
    )
    admin_delete = auth_client.delete(
        f"{path}/{admin_comment.json()['id']}",
        headers=bearer(admin_token),
    )
    member_delete = auth_client.delete(
        f"{path}/{member_comment_id}",
        headers=bearer(member_token),
    )

    assert owner_edit.status_code == 200
    assert admin_delete.status_code == member_delete.status_code == 200
    assert member_delete.json() == {"status": "deleted"}
    db_session.expire_all()
    assert db_session.get(Comment, member_comment_uuid) is None
    assert db_session.get(Task, UUID(task_id)) is not None
    assert db_session.get(Project, UUID(project_id)) is not None
    assert db_session.get(Workspace, UUID(workspace_id)) is not None
    assert db_session.get(User, member_id) is not None


def test_comment_validation_and_task_scoped_pagination(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
    ).json()["id"]
    task_id = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
    ).json()["id"]
    other_task_id = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        "Other task",
    ).json()["id"]
    path = comments_path(workspace_id, project_id, task_id)
    other_task_comment = create_comment(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        other_task_id,
        "Must not leak into this task",
    )
    comments = [
        create_comment(
            auth_client,
            owner_token,
            workspace_id,
            project_id,
            task_id,
            f"Comment {index:02}",
        )
        for index in range(23)
    ]
    assert all(response.status_code == 201 for response in comments)

    first_page = auth_client.get(path, headers=bearer(owner_token))
    repeated_page = auth_client.get(path, headers=bearer(owner_token))
    second_page = auth_client.get(
        f"{path}?limit=20&offset=20",
        headers=bearer(owner_token),
    )
    assert first_page.status_code == repeated_page.status_code == 200
    assert first_page.json() == repeated_page.json()
    assert first_page.json()["total"] == 23
    assert first_page.json()["limit"] == 20
    assert first_page.json()["offset"] == 0
    assert len(first_page.json()["items"]) == 20
    assert len(second_page.json()["items"]) == 3
    ids = [item["id"] for item in first_page.json()["items"]]
    ids.extend(item["id"] for item in second_page.json()["items"])
    assert len(set(ids)) == 23
    assert set(ids) == {response.json()["id"] for response in comments}
    assert other_task_comment.json()["id"] not in ids
    order_keys = [
        (datetime.fromisoformat(item["created_at"]), item["id"])
        for item in first_page.json()["items"] + second_page.json()["items"]
    ]
    assert order_keys == sorted(order_keys)

    invalid_requests = [
        {},
        {"content": ""},
        {"content": " \t\r\n "},
        {"content": "x" * 5001},
        {"content": "valid", "author_id": str(uuid4())},
        {"content": "valid", "task_id": str(uuid4())},
        {"content": "valid", "extra": True},
    ]
    assert all(
        auth_client.post(path, headers=bearer(owner_token), json=payload).status_code
        == 422
        for payload in invalid_requests
    )
    assert (
        auth_client.patch(
            f"{path}/{comments[0].json()['id']}",
            headers=bearer(owner_token),
            json={"content": "valid", "author_id": str(uuid4())},
        ).status_code
        == 422
    )
    assert (
        auth_client.patch(
            f"{path}/{comments[0].json()['id']}",
            headers=bearer(owner_token),
            json={"content": "valid", "task_id": str(uuid4())},
        ).status_code
        == 422
    )
    invalid_pagination = [
        "?limit=0",
        "?limit=101",
        "?offset=-1",
    ]
    assert all(
        auth_client.get(f"{path}{query}", headers=bearer(owner_token)).status_code
        == 422
        for query in invalid_pagination
    )
    assert (
        auth_client.patch(
            f"{path}/not-a-uuid",
            headers=bearer(owner_token),
            json={"content": "valid"},
        ).status_code
        == 422
    )


def test_comment_access_tracks_membership_and_hides_substituted_resources(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    owner_id, owner_token = create_account(auth_client, "owner@example.com")
    member_id, member_token = create_account(auth_client, "member@example.com")
    _, outsider_token = create_account(auth_client, "outsider@example.com")
    workspace_a = create_workspace(auth_client, owner_token, "Workspace A")
    workspace_b = create_workspace(auth_client, owner_token, "Workspace B")
    assert (
        add_workspace_member(
            auth_client,
            owner_token,
            workspace_a,
            "member@example.com",
        ).status_code
        == 201
    )
    project_a = create_project(
        auth_client,
        owner_token,
        workspace_a,
        "Assigned project",
    ).json()["id"]
    project_unassigned = create_project(
        auth_client,
        owner_token,
        workspace_a,
        "Unassigned project",
    ).json()["id"]
    project_b = create_project(
        auth_client,
        owner_token,
        workspace_b,
        "Other workspace project",
    ).json()["id"]
    assert (
        assign_project_member(
            auth_client,
            owner_token,
            workspace_a,
            project_a,
            member_id,
        ).status_code
        == 201
    )
    task_a = create_task(
        auth_client,
        owner_token,
        workspace_a,
        project_a,
    ).json()["id"]
    task_a2 = create_task(
        auth_client,
        owner_token,
        workspace_a,
        project_a,
        "Second task",
    ).json()["id"]
    task_unassigned = create_task(
        auth_client,
        owner_token,
        workspace_a,
        project_unassigned,
    ).json()["id"]
    task_b = create_task(
        auth_client,
        owner_token,
        workspace_b,
        project_b,
    ).json()["id"]
    comment = create_comment(
        auth_client,
        member_token,
        workspace_a,
        project_a,
        task_a,
        "Historical comment",
    ).json()
    member_path = comments_path(workspace_a, project_a, task_a)

    no_authentication = auth_client.get(member_path)
    outsider_access = auth_client.get(
        member_path,
        headers=bearer(outsider_token),
    )
    wrong_task_path = comments_path(workspace_a, project_a, task_a2)
    substituted_update = auth_client.patch(
        f"{wrong_task_path}/{comment['id']}",
        headers=bearer(member_token),
        json={"content": "ID substitution"},
    )
    substituted_delete = auth_client.delete(
        f"{wrong_task_path}/{comment['id']}",
        headers=bearer(member_token),
    )
    unassigned_project_access = auth_client.get(
        comments_path(workspace_a, project_unassigned, task_unassigned),
        headers=bearer(member_token),
    )
    cross_workspace_path = auth_client.get(
        comments_path(workspace_b, project_b, task_b),
        headers=bearer(member_token),
    )
    wrong_project_hierarchy = auth_client.get(
        comments_path(workspace_a, project_b, task_b),
        headers=bearer(member_token),
    )

    assert no_authentication.status_code == 401
    assert no_authentication.headers["www-authenticate"] == "Bearer"
    assert outsider_access.status_code == 404
    assert substituted_update.status_code == substituted_delete.status_code == 404
    assert unassigned_project_access.status_code == 404
    assert (
        cross_workspace_path.status_code == wrong_project_hierarchy.status_code == 404
    )

    removed_project_access = auth_client.delete(
        f"/api/v1/workspaces/{workspace_a}/projects/{project_a}/members/{member_id}",
        headers=bearer(owner_token),
    )
    after_project_removal = auth_client.get(
        member_path,
        headers=bearer(member_token),
    )
    edit_after_project_removal = auth_client.patch(
        f"{member_path}/{comment['id']}",
        headers=bearer(member_token),
        json={"content": "Author should not bypass revoked access"},
    )
    delete_after_project_removal = auth_client.delete(
        f"{member_path}/{comment['id']}",
        headers=bearer(member_token),
    )
    db_session.expire_all()
    assert removed_project_access.status_code == 200
    assert after_project_removal.status_code == 404
    assert edit_after_project_removal.status_code == 404
    assert delete_after_project_removal.status_code == 404
    assert db_session.get(Comment, UUID(comment["id"])) is not None

    assert (
        assign_project_member(
            auth_client,
            owner_token,
            workspace_a,
            project_a,
            member_id,
        ).status_code
        == 201
    )
    restored_access = auth_client.get(member_path, headers=bearer(member_token))
    removed_workspace_access = auth_client.delete(
        f"/api/v1/workspaces/{workspace_a}/members/{member_id}",
        headers=bearer(owner_token),
    )
    after_workspace_removal = auth_client.get(
        member_path,
        headers=bearer(member_token),
    )
    owner_can_still_read = auth_client.get(
        member_path,
        headers=bearer(owner_token),
    )

    assert restored_access.status_code == 200
    assert removed_workspace_access.status_code == 200
    assert after_workspace_removal.status_code == 404
    assert owner_can_still_read.status_code == 200
    assert db_session.get(Comment, UUID(comment["id"])) is not None
    assert db_session.get(User, owner_id) is not None


def test_database_constraints_and_parent_cascades_preserve_authors(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    owner_id, owner_token = create_account(auth_client, "owner@example.com")
    author_id, author_token = create_account(auth_client, "author@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    assert (
        add_workspace_member(
            auth_client,
            owner_token,
            workspace_id,
            "author@example.com",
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
            author_id,
        ).status_code
        == 201
    )
    task_id = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
    ).json()["id"]

    for invalid_content in (" \t\n ", "x" * 5001):
        with pytest.raises(IntegrityError):
            with db_session.begin_nested():
                db_session.add(
                    Comment(
                        task_id=UUID(task_id),
                        author_id=author_id,
                        content=invalid_content,
                    )
                )
                db_session.flush()
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                Comment(
                    task_id=uuid4(),
                    author_id=author_id,
                    content="Missing task",
                )
            )
            db_session.flush()
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                Comment(
                    task_id=UUID(task_id),
                    author_id=uuid4(),
                    content="Missing author",
                )
            )
            db_session.flush()

    valid = create_comment(
        auth_client,
        author_token,
        workspace_id,
        project_id,
        task_id,
        "Retained history",
    ).json()
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            author = db_session.get(User, author_id)
            assert author is not None
            db_session.delete(author)
            db_session.flush()
    db_session.expire_all()
    assert db_session.get(Comment, UUID(valid["id"])) is not None
    assert db_session.get(User, author_id) is not None

    comment_id = UUID(valid["id"])
    delete_task = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}",
        headers=bearer(owner_token),
    )
    assert delete_task.status_code == 200
    db_session.expire_all()
    assert db_session.get(Comment, comment_id) is None
    assert db_session.get(Project, UUID(project_id)) is not None
    assert db_session.get(Workspace, UUID(workspace_id)) is not None
    assert db_session.get(User, owner_id) is not None
    assert db_session.get(User, author_id) is not None


def test_project_and_workspace_deletion_cascade_comments(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    owner_id, owner_token = create_account(auth_client, "owner@example.com")
    workspace_id = create_workspace(auth_client, owner_token)
    project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
    ).json()["id"]
    task_id = create_task(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
    ).json()["id"]
    comment = create_comment(
        auth_client,
        owner_token,
        workspace_id,
        project_id,
        task_id,
        "Project cascade",
    ).json()

    delete_project = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=bearer(owner_token),
    )
    assert delete_project.status_code == 200
    db_session.expire_all()
    assert db_session.get(Comment, UUID(comment["id"])) is None
    assert db_session.get(Task, UUID(task_id)) is None
    assert db_session.get(User, owner_id) is not None

    second_project_id = create_project(
        auth_client,
        owner_token,
        workspace_id,
        "Workspace cascade project",
    ).json()["id"]
    second_task_id = create_task(
        auth_client,
        owner_token,
        workspace_id,
        second_project_id,
    ).json()["id"]
    second_comment = create_comment(
        auth_client,
        owner_token,
        workspace_id,
        second_project_id,
        second_task_id,
        "Workspace cascade",
    ).json()
    delete_workspace = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}",
        headers=bearer(owner_token),
    )

    assert delete_workspace.status_code == 200
    db_session.expire_all()
    assert db_session.get(Comment, UUID(second_comment["id"])) is None
    assert db_session.get(Task, UUID(second_task_id)) is None
    assert db_session.get(Project, UUID(second_project_id)) is None
    assert db_session.get(Workspace, UUID(workspace_id)) is None
    assert db_session.get(User, owner_id) is not None


def test_concurrent_membership_removal_and_comment_creation_preserve_history(
    test_engine: Engine,
) -> None:
    factory, owner_id, member_id, workspace_id, project_id, task_id = _seed_comment(
        test_engine,
    )
    barrier = Barrier(2)

    def remove_member() -> int:
        with factory() as session:
            barrier.wait(timeout=10)
            MembershipService(session).remove_member(
                workspace_id,
                owner_id,
                member_id,
            )
        return 200

    def create_member_comment() -> int:
        with factory() as session:
            barrier.wait(timeout=10)
            try:
                CommentService(session).create(
                    workspace_id,
                    project_id,
                    task_id,
                    member_id,
                    "Concurrent historical comment",
                )
                return 201
            except ApplicationError as error:
                return error.status_code

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            removal, creation = (
                executor.submit(remove_member),
                executor.submit(create_member_comment),
            )
            assert removal.result(timeout=20) == 200
            assert creation.result(timeout=20) in (201, 404)
        with factory() as session:
            assert session.get(Task, task_id) is not None
            assert session.get(WorkspaceMember, (workspace_id, member_id)) is None
            comments = list(
                session.scalars(select(Comment).where(Comment.task_id == task_id))
            )
            assert len(comments) in (0, 1)
            if comments:
                assert comments[0].author_id == member_id
                assert comments[0].content == "Concurrent historical comment"
    finally:
        _cleanup_seeded_rows(test_engine, (owner_id, member_id), workspace_id)


def test_concurrent_task_deletion_and_comment_creation_leave_no_orphans(
    test_engine: Engine,
) -> None:
    factory, owner_id, member_id, workspace_id, project_id, task_id = _seed_comment(
        test_engine,
    )
    barrier = Barrier(2)

    def delete_task() -> int:
        with factory() as session:
            barrier.wait(timeout=10)
            TaskService(session).delete(
                workspace_id,
                project_id,
                task_id,
                owner_id,
            )
        return 200

    def create_comment() -> int:
        with factory() as session:
            barrier.wait(timeout=10)
            try:
                CommentService(session).create(
                    workspace_id,
                    project_id,
                    task_id,
                    owner_id,
                    "Concurrent comment",
                )
                return 201
            except ApplicationError as error:
                return error.status_code

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            deletion, creation = (
                executor.submit(delete_task),
                executor.submit(create_comment),
            )
            assert deletion.result(timeout=20) == 200
            assert creation.result(timeout=20) in (201, 404)
        with factory() as session:
            assert session.get(Task, task_id) is None
            assert (
                session.scalar(
                    select(func.count(Comment.id)).where(Comment.task_id == task_id)
                )
                == 0
            )
            assert session.get(Project, project_id) is not None
            assert session.get(Workspace, workspace_id) is not None
    finally:
        _cleanup_seeded_rows(test_engine, (owner_id, member_id), workspace_id)
