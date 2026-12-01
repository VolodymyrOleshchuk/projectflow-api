"""PostgreSQL integration tests for workspace and membership access."""

from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import delete, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import ApplicationError
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_member import WorkspaceMember
from app.repositories.workspace_member import WorkspaceMemberRepository
from app.schemas.member import MemberCreate
from app.services.membership import MembershipService

PASSWORD = "correct-horse-battery-42"


def create_account(
    client: TestClient,
    email: str,
    full_name: str | None = None,
) -> tuple[UUID, str]:
    registration = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "full_name": full_name or email.split("@", maxsplit=1)[0],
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


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def create_workspace(
    client: TestClient,
    token: str,
    name: str = "Engineering",
) -> Any:
    return client.post(
        "/api/v1/workspaces",
        headers=auth(token),
        json={"name": name, "description": "Team workspace"},
    )


def add_member(
    client: TestClient,
    token: str,
    workspace_id: str,
    email: str,
    role: str = "member",
) -> Any:
    return client.post(
        f"/api/v1/workspaces/{workspace_id}/members",
        headers=auth(token),
        json={"email": email, "role": role},
    )


def test_workspace_creation_assigns_creator_as_owner_atomically(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    user_id, token = create_account(auth_client, "owner@example.com")

    response = create_workspace(auth_client, token)

    assert response.status_code == 201
    body = response.json()
    workspace_id = UUID(body["id"])
    assert body["created_by"] == str(user_id)
    assert body["current_user_role"] == "owner"
    assert body["name"] == "Engineering"
    workspace = db_session.get(Workspace, workspace_id)
    membership = db_session.get(WorkspaceMember, (workspace_id, user_id))
    assert workspace is not None
    assert membership is not None
    assert membership.role == "owner"

    listing = auth_client.get("/api/v1/workspaces", headers=auth(token))
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == [str(workspace_id)]


def test_workspace_lists_are_isolated_and_nonmembers_are_notified_as_not_found(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    _, outsider_token = create_account(auth_client, "outsider@example.com")
    workspace = create_workspace(auth_client, owner_token).json()

    outsider_list = auth_client.get(
        "/api/v1/workspaces",
        headers=auth(outsider_token),
    )
    detail = auth_client.get(
        f"/api/v1/workspaces/{workspace['id']}",
        headers=auth(outsider_token),
    )
    members = auth_client.get(
        f"/api/v1/workspaces/{workspace['id']}/members",
        headers=auth(outsider_token),
    )

    assert outsider_list.status_code == 200
    assert outsider_list.json() == []
    assert detail.status_code == members.status_code == 404
    assert detail.json()["error"]["code"] == "WORKSPACE_NOT_FOUND"


def test_owner_can_add_members_and_duplicate_adds_conflict(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    member_id, _ = create_account(auth_client, "member@example.com")
    workspace = create_workspace(auth_client, owner_token).json()
    workspace_id = workspace["id"]

    added = add_member(
        auth_client,
        owner_token,
        workspace_id,
        "member@example.com",
        role="admin",
    )
    duplicate = add_member(
        auth_client,
        owner_token,
        workspace_id,
        "member@example.com",
    )

    assert added.status_code == 201
    assert added.json()["role"] == "admin"
    assert added.json()["user_id"] == str(member_id)
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "MEMBERSHIP_ALREADY_EXISTS"


def test_only_active_registered_accounts_can_be_added(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    inactive_id, _ = create_account(auth_client, "inactive@example.com")
    workspace_id = create_workspace(auth_client, owner_token).json()["id"]
    with db_session.begin():
        inactive_user = db_session.get(User, inactive_id)
        assert inactive_user is not None
        inactive_user.is_active = False

    unknown = add_member(
        auth_client,
        owner_token,
        workspace_id,
        "unknown@example.com",
    )
    inactive = add_member(
        auth_client,
        owner_token,
        workspace_id,
        "inactive@example.com",
    )

    assert unknown.status_code == inactive.status_code == 404
    assert unknown.json()["error"]["code"] == "ACTIVE_USER_NOT_FOUND"


def test_admin_can_add_members_but_cannot_grant_admin_role(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    _, admin_token = create_account(auth_client, "admin@example.com")
    _, member_token = create_account(auth_client, "member@example.com")
    workspace_id = create_workspace(auth_client, owner_token).json()["id"]
    assert (
        add_member(
            auth_client,
            owner_token,
            workspace_id,
            "admin@example.com",
            role="admin",
        ).status_code
        == 201
    )

    added = add_member(
        auth_client,
        admin_token,
        workspace_id,
        "member@example.com",
    )
    escalation = add_member(
        auth_client,
        admin_token,
        workspace_id,
        "member@example.com",
        role="admin",
    )

    assert added.status_code == 201
    assert escalation.status_code == 403
    assert escalation.json()["error"]["code"] == "WORKSPACE_FORBIDDEN"
    members = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}/members",
        headers=auth(member_token),
    )
    assert members.status_code == 200
    assert {item["email"] for item in members.json()} == {
        "owner@example.com",
        "admin@example.com",
        "member@example.com",
    }


def test_owner_only_operations_and_owner_protection(
    auth_client: TestClient,
) -> None:
    owner_id, owner_token = create_account(auth_client, "owner@example.com")
    _, admin_token = create_account(auth_client, "admin@example.com")
    _, member_token = create_account(auth_client, "member@example.com")
    workspace_id = create_workspace(auth_client, owner_token).json()["id"]
    assert (
        add_member(
            auth_client,
            owner_token,
            workspace_id,
            "admin@example.com",
            role="admin",
        ).status_code
        == 201
    )
    assert (
        add_member(
            auth_client,
            owner_token,
            workspace_id,
            "member@example.com",
        ).status_code
        == 201
    )

    forbidden_update = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}",
        headers=auth(admin_token),
        json={"name": "Changed"},
    )
    owner_change = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/members/{owner_id}",
        headers=auth(owner_token),
        json={"role": "member"},
    )
    admin_cannot_change_role = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/members/{owner_id}",
        headers=auth(admin_token),
        json={"role": "member"},
    )
    member_cannot_update = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}",
        headers=auth(member_token),
        json={"name": "Changed"},
    )
    owner_cannot_remove_self = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}/members/{owner_id}",
        headers=auth(owner_token),
    )

    assert forbidden_update.status_code == 403
    assert owner_change.status_code == 403
    assert admin_cannot_change_role.status_code == 403
    assert member_cannot_update.status_code == 403
    assert owner_cannot_remove_self.status_code == 403


def test_owner_can_update_workspace_and_empty_updates_are_rejected(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    workspace_id = create_workspace(auth_client, owner_token).json()["id"]

    updated = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}",
        headers=auth(owner_token),
        json={"name": "Platform", "description": None},
    )
    empty_update = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}",
        headers=auth(owner_token),
        json={},
    )

    assert updated.status_code == 200
    assert updated.json()["name"] == "Platform"
    assert updated.json()["description"] is None
    assert empty_update.status_code == 422


def test_owner_can_change_non_owner_roles_and_membership_changes_revoke_access(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    member_id, member_token = create_account(auth_client, "member@example.com")
    workspace_id = create_workspace(auth_client, owner_token).json()["id"]
    assert (
        add_member(
            auth_client,
            owner_token,
            workspace_id,
            "member@example.com",
        ).status_code
        == 201
    )

    assert (
        auth_client.get(
            f"/api/v1/workspaces/{workspace_id}",
            headers=auth(member_token),
        ).status_code
        == 200
    )
    changed = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/members/{member_id}",
        headers=auth(owner_token),
        json={"role": "admin"},
    )
    assert changed.status_code == 200
    assert changed.json()["role"] == "admin"

    removed = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}/members/{member_id}",
        headers=auth(owner_token),
    )
    access_after_removal = auth_client.get(
        f"/api/v1/workspaces/{workspace_id}",
        headers=auth(member_token),
    )

    assert removed.status_code == 200
    assert access_after_removal.status_code == 404


def test_admin_cannot_remove_other_admin_or_change_roles(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    admin_id, admin_token = create_account(auth_client, "admin@example.com")
    _, peer_admin_token = create_account(auth_client, "peer@example.com")
    workspace_id = create_workspace(auth_client, owner_token).json()["id"]
    assert (
        add_member(
            auth_client,
            owner_token,
            workspace_id,
            "admin@example.com",
            role="admin",
        ).status_code
        == 201
    )
    assert (
        add_member(
            auth_client,
            owner_token,
            workspace_id,
            "peer@example.com",
            role="admin",
        ).status_code
        == 201
    )

    remove_admin = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}/members/{admin_id}",
        headers=auth(peer_admin_token),
    )
    change_role = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/members/{admin_id}",
        headers=auth(admin_token),
        json={"role": "member"},
    )

    assert remove_admin.status_code == 403
    assert change_role.status_code == 403


def test_workspace_delete_removes_memberships_but_not_users(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    owner_id, owner_token = create_account(auth_client, "owner@example.com")
    member_id, _ = create_account(auth_client, "member@example.com")
    workspace_id = UUID(create_workspace(auth_client, owner_token).json()["id"])
    assert (
        add_member(
            auth_client,
            owner_token,
            str(workspace_id),
            "member@example.com",
        ).status_code
        == 201
    )

    deleted = auth_client.delete(
        f"/api/v1/workspaces/{workspace_id}",
        headers=auth(owner_token),
    )

    assert deleted.status_code == 200
    assert db_session.get(Workspace, workspace_id) is None
    assert db_session.get(WorkspaceMember, (workspace_id, owner_id)) is None
    assert db_session.get(WorkspaceMember, (workspace_id, member_id)) is None


def test_member_cannot_promote_self(
    auth_client: TestClient,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    member_id, member_token = create_account(auth_client, "member@example.com")
    workspace_id = create_workspace(auth_client, owner_token).json()["id"]
    assert (
        add_member(
            auth_client,
            owner_token,
            workspace_id,
            "member@example.com",
        ).status_code
        == 201
    )

    add_self_as_admin = auth_client.post(
        f"/api/v1/workspaces/{workspace_id}/members",
        headers=auth(member_token),
        json={"email": "member@example.com", "role": "admin"},
    )
    promote_self = auth_client.patch(
        f"/api/v1/workspaces/{workspace_id}/members/{member_id}",
        headers=auth(member_token),
        json={"role": "admin"},
    )

    assert add_self_as_admin.status_code == promote_self.status_code == 403


def test_membership_mutations_cannot_cross_workspace_boundaries(
    auth_client: TestClient,
) -> None:
    _, first_owner_token = create_account(auth_client, "first@example.com")
    _, second_owner_token = create_account(auth_client, "second@example.com")
    target_id, _ = create_account(auth_client, "target@example.com")
    first_workspace_id = create_workspace(
        auth_client,
        first_owner_token,
        "First",
    ).json()["id"]
    second_workspace_id = create_workspace(
        auth_client,
        second_owner_token,
        "Second",
    ).json()["id"]
    assert (
        add_member(
            auth_client,
            second_owner_token,
            second_workspace_id,
            "target@example.com",
        ).status_code
        == 201
    )

    change_in_other_workspace = auth_client.patch(
        f"/api/v1/workspaces/{first_workspace_id}/members/{target_id}",
        headers=auth(first_owner_token),
        json={"role": "admin"},
    )
    remove_from_other_workspace = auth_client.delete(
        f"/api/v1/workspaces/{first_workspace_id}/members/{target_id}",
        headers=auth(first_owner_token),
    )
    second_workspace_members = auth_client.get(
        f"/api/v1/workspaces/{second_workspace_id}/members",
        headers=auth(second_owner_token),
    )

    assert change_in_other_workspace.status_code == 404
    assert remove_from_other_workspace.status_code == 404
    target = next(
        member
        for member in second_workspace_members.json()
        if member["user_id"] == str(target_id)
    )
    assert target["role"] == "member"


def test_concurrent_duplicate_workspace_membership_creation_conflicts(
    test_engine: Engine,
) -> None:
    suffix = uuid4().hex
    owner_email = f"owner-{suffix}@example.com"
    target_email = f"target-{suffix}@example.com"
    factory = sessionmaker(test_engine, expire_on_commit=False)
    with factory.begin() as session:
        owner = User(
            email=owner_email,
            full_name="Concurrent Owner",
            hashed_password="not-used-in-this-test",
        )
        target = User(
            email=target_email,
            full_name="Concurrent Target",
            hashed_password="not-used-in-this-test",
        )
        session.add_all([owner, target])
        session.flush()
        workspace = Workspace(name=f"Concurrent {suffix}", created_by=owner.id)
        session.add(workspace)
        session.flush()
        session.add(
            WorkspaceMember(
                workspace_id=workspace.id,
                user_id=owner.id,
                role="owner",
            )
        )
        session.flush()
        owner_id = owner.id
        workspace_id = workspace.id
        target_id = target.id

    def add_target(_: int) -> int:
        with factory() as session:
            try:
                MembershipService(session).add_member(
                    workspace_id,
                    owner_id,
                    MemberCreate(email=target_email, role="member"),
                )
                return 201
            except ApplicationError as error:
                if error.status_code == 409:
                    return 409
                raise

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = sorted(executor.map(add_target, range(2)))
        assert statuses == [201, 409]
        with factory() as session:
            membership = session.get(
                WorkspaceMember,
                (workspace_id, target_id),
            )
            assert membership is not None
            assert membership.role == "member"
    finally:
        with test_engine.begin() as connection:
            connection.execute(delete(Workspace).where(Workspace.id == workspace_id))
            connection.execute(delete(User).where(User.id.in_((owner_id, target_id))))


def test_locked_membership_refreshes_role(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    _, owner_token = create_account(auth_client, "owner@example.com")
    admin_id, _ = create_account(auth_client, "admin@example.com")

    workspace = create_workspace(auth_client, owner_token)
    assert workspace.status_code == 201

    workspace_id = UUID(workspace.json()["id"])

    response = add_member(
        auth_client,
        owner_token,
        str(workspace_id),
        "admin@example.com",
        role="admin",
    )
    assert response.status_code == 201

    repository = WorkspaceMemberRepository(db_session)

    membership = repository.get(workspace_id, admin_id)
    assert membership is not None
    assert membership.role == "admin"

    db_session.execute(
        update(WorkspaceMember)
        .where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == admin_id,
        )
        .values(role="member")
        .execution_options(synchronize_session=False)
    )

    assert membership.role == "admin"

    refreshed = repository.get(workspace_id, admin_id, for_update=True)

    assert refreshed is not None
    assert refreshed.role == "member"
