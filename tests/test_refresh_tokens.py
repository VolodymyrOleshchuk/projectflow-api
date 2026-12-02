"""PostgreSQL integration coverage for refresh sessions and atomic revocation."""

import logging
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier, Event, current_thread
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import delete, event, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.exceptions import ApplicationError
from app.core.security import decode_access_token, hash_refresh_token, verify_password
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.repositories.refresh_token import RefreshTokenRepository
from app.repositories.user import UserRepository
from app.schemas.auth import LoginRequest, RegisterRequest, TokenResponse
from app.schemas.user import ChangePasswordRequest
from app.services.auth import AuthService
from app.services.user import UserService
from tests.test_auth import PASSWORD, bearer, login, register

NEW_PASSWORD = "new-refresh-session-password-42"


def refresh(client: TestClient, token: str) -> Any:
    return client.post("/api/v1/auth/refresh", json={"refresh_token": token})


def logout(client: TestClient, token: str) -> Any:
    return client.post("/api/v1/auth/logout", json={"refresh_token": token})


@pytest.fixture
def token_pair(auth_client: TestClient) -> dict[str, str]:
    assert register(auth_client).status_code == 201
    response = login(auth_client)
    assert response.status_code == 200
    return response.json()


def test_login_stores_only_digest_and_keeps_existing_access_claims(
    auth_client: TestClient,
    db_session: Session,
    token_pair: dict[str, str],
) -> None:
    assert set(token_pair) == {"access_token", "refresh_token", "token_type"}
    assert token_pair["token_type"] == "bearer"
    raw = token_pair["refresh_token"]
    assert len(raw) == 43
    assert "." not in raw
    user_id, version = decode_access_token(token_pair["access_token"])
    assert version == 0
    with db_session.begin():
        stored = db_session.scalars(select(RefreshToken)).one()
        assert stored.user_id == user_id
        assert stored.token_hash == hash_refresh_token(raw)
        assert stored.token_hash != raw
        assert len(stored.token_hash) == 64
        assert raw not in str(vars(stored))
        assert stored.created_at.tzinfo is not None
        assert stored.expires_at.tzinfo is not None
        assert stored.expires_at - stored.created_at == timedelta(days=7)
        assert stored.revoked_at is stored.replaced_by_id is None
    response = login(auth_client)
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    assert response.json()["refresh_token"] != raw
    assert (
        auth_client.get(
            "/api/v1/users/me", headers=bearer(token_pair["access_token"])
        ).status_code
        == 200
    )


def test_refresh_rotates_atomically_and_preserves_family_expiration(
    auth_client: TestClient,
    db_session: Session,
    token_pair: dict[str, str],
) -> None:
    response = refresh(auth_client, token_pair["refresh_token"])
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    new_pair = response.json()
    assert set(new_pair) == set(token_pair)
    assert new_pair["refresh_token"] != token_pair["refresh_token"]
    assert decode_access_token(new_pair["access_token"]) == decode_access_token(
        token_pair["access_token"]
    )
    with db_session.begin():
        rows = db_session.scalars(
            select(RefreshToken).order_by(RefreshToken.created_at)
        ).all()
        assert len(rows) == 2
        old, new = rows
        assert old.revoked_at is not None
        assert old.revoked_at.tzinfo is not None
        assert old.replaced_by_id == new.id
        assert old.family_id == new.family_id
        assert old.expires_at == new.expires_at
        assert new.token_hash == hash_refresh_token(new_pair["refresh_token"])
        assert new.revoked_at is None
    assert (
        auth_client.get(
            "/api/v1/users/me", headers=bearer(new_pair["access_token"])
        ).status_code
        == 200
    )


def test_reuse_commits_family_revocation_and_preserves_other_sessions_and_users(
    auth_client: TestClient,
    db_session: Session,
    token_pair: dict[str, str],
) -> None:
    independent = login(auth_client).json()
    assert register(auth_client, email="other@example.com").status_code == 201
    other = login(auth_client, email="other@example.com").json()
    child = refresh(auth_client, token_pair["refresh_token"]).json()
    descendant = refresh(auth_client, child["refresh_token"]).json()

    reuse = refresh(auth_client, token_pair["refresh_token"])
    assert reuse.status_code == 401
    assert reuse.headers["www-authenticate"] == "Bearer"
    assert reuse.json()["error"]["code"] == "INVALID_REFRESH_TOKEN"
    with db_session.begin():
        original = RefreshTokenRepository(db_session).get_by_hash(
            hash_refresh_token(token_pair["refresh_token"])
        )
        assert original is not None
        family = db_session.scalars(
            select(RefreshToken).where(RefreshToken.family_id == original.family_id)
        ).all()
        assert len(family) == 3
        assert all(row.revoked_at is not None for row in family)
    assert refresh(auth_client, descendant["refresh_token"]).status_code == 401
    assert refresh(auth_client, independent["refresh_token"]).status_code == 200
    assert refresh(auth_client, other["refresh_token"]).status_code == 200


@pytest.mark.parametrize("state", ["unknown", "expired", "revoked", "inactive"])
def test_unusable_refresh_tokens_share_safe_errors(
    auth_client: TestClient,
    db_session: Session,
    token_pair: dict[str, str],
    state: str,
) -> None:
    raw = token_pair["refresh_token"]
    with db_session.begin():
        stored = RefreshTokenRepository(db_session).get_by_hash(hash_refresh_token(raw))
        assert stored is not None
        if state == "expired":
            stored.created_at = datetime.now(UTC) - timedelta(days=8)
            stored.expires_at = datetime.now(UTC) - timedelta(days=1)
        elif state == "revoked":
            stored.revoked_at = datetime.now(UTC)
        elif state == "inactive":
            user = db_session.get(User, stored.user_id)
            assert user is not None
            user.is_active = False
    if state == "unknown":
        raw = "unknown-refresh-secret"
    response = refresh(auth_client, raw)
    assert response.status_code == 401
    assert response.json() == {
        "error": {
            "code": "INVALID_REFRESH_TOKEN",
            "message": "Refresh token is invalid or no longer usable",
            "details": [],
        }
    }
    assert raw not in response.text
    assert hash_refresh_token(raw) not in response.text
    if state == "inactive":
        with db_session.begin():
            assert db_session.scalar(select(RefreshToken.revoked_at)) is not None


@pytest.mark.parametrize("path", ["refresh", "logout"])
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"refresh_token": ""},
        {"refresh_token": "sensitive" * 100},
        {"refresh_token": "sensitive", "user_id": "other"},
    ],
)
def test_refresh_input_validation_does_not_echo_secrets(
    client: TestClient, path: str, payload: dict[str, str]
) -> None:
    response = client.post(f"/api/v1/auth/{path}", json=payload)
    assert response.status_code == 422
    assert "sensitive" not in response.text


@pytest.mark.parametrize("rotated", [False, True])
def test_logout_is_idempotent_and_revokes_family_without_invalidating_access(
    auth_client: TestClient,
    token_pair: dict[str, str],
    rotated: bool,
) -> None:
    independent = login(auth_client).json()
    current = (
        refresh(auth_client, token_pair["refresh_token"]).json()
        if rotated
        else token_pair
    )
    for raw in (
        token_pair["refresh_token"],
        token_pair["refresh_token"],
        "unknown-secret",
    ):
        response = logout(auth_client, raw)
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
    assert refresh(auth_client, current["refresh_token"]).status_code == 401
    assert refresh(auth_client, independent["refresh_token"]).status_code == 200
    assert (
        auth_client.get(
            "/api/v1/users/me", headers=bearer(current["access_token"])
        ).status_code
        == 200
    )


def test_password_change_revokes_all_user_sessions_and_old_access_tokens(
    auth_client: TestClient,
    db_session: Session,
    token_pair: dict[str, str],
) -> None:
    second = login(auth_client).json()
    rotated = refresh(auth_client, token_pair["refresh_token"]).json()
    assert register(auth_client, email="other@example.com").status_code == 201
    other = login(auth_client, email="other@example.com").json()
    response = auth_client.post(
        "/api/v1/users/me/change-password",
        headers=bearer(rotated["access_token"]),
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert response.status_code == 200
    user_id, _ = decode_access_token(token_pair["access_token"])
    with db_session.begin():
        rows = db_session.scalars(
            select(RefreshToken).where(RefreshToken.user_id == user_id)
        ).all()
        assert len(rows) == 3
        assert all(row.revoked_at is not None for row in rows)
    for pair in (token_pair, second, rotated):
        assert refresh(auth_client, pair["refresh_token"]).status_code == 401
        assert (
            auth_client.get(
                "/api/v1/users/me", headers=bearer(pair["access_token"])
            ).status_code
            == 401
        )
    assert refresh(auth_client, other["refresh_token"]).status_code == 200
    assert login(auth_client).status_code == 401
    new_login = login(auth_client, password=NEW_PASSWORD)
    assert new_login.status_code == 200
    assert refresh(auth_client, new_login.json()["refresh_token"]).status_code == 200


@pytest.mark.parametrize(
    "current,new", [("wrong-password", NEW_PASSWORD), (PASSWORD, PASSWORD)]
)
def test_failed_password_change_preserves_refresh_session(
    auth_client: TestClient,
    token_pair: dict[str, str],
    current: str,
    new: str,
) -> None:
    response = auth_client.post(
        "/api/v1/users/me/change-password",
        headers=bearer(token_pair["access_token"]),
        json={"current_password": current, "new_password": new},
    )
    assert response.status_code == 400
    assert refresh(auth_client, token_pair["refresh_token"]).status_code == 200


@pytest.mark.parametrize("operation", ["login", "refresh"])
def test_issuance_failure_rolls_back_insert_and_rotation(
    auth_client: TestClient,
    db_session: Session,
    token_pair: dict[str, str],
    operation: str,
) -> None:
    def fail_commit(session: Session) -> None:
        raise RuntimeError("Simulated failure after all token writes")

    event.listen(db_session, "before_commit", fail_commit, once=True)
    with pytest.raises(RuntimeError, match="Simulated failure"):
        service = AuthService(db_session)
        if operation == "login":
            service.login(LoginRequest(email="alice@example.com", password=PASSWORD))
        else:
            service.refresh(token_pair["refresh_token"])
    with db_session.begin():
        stored = db_session.scalars(select(RefreshToken)).one()
        assert stored.revoked_at is None
        assert stored.replaced_by_id is None
    assert refresh(auth_client, token_pair["refresh_token"]).status_code == 200


def test_expired_rotated_token_still_revokes_its_active_descendant(
    auth_client: TestClient,
    db_session: Session,
    token_pair: dict[str, str],
) -> None:
    child = refresh(auth_client, token_pair["refresh_token"]).json()
    with db_session.begin():
        parent = RefreshTokenRepository(db_session).get_by_hash(
            hash_refresh_token(token_pair["refresh_token"])
        )
        assert parent is not None
        parent.created_at = datetime.now(UTC) - timedelta(days=8)
        parent.expires_at = datetime.now(UTC) - timedelta(days=1)
    assert refresh(auth_client, token_pair["refresh_token"]).status_code == 401
    assert refresh(auth_client, child["refresh_token"]).status_code == 401


def test_password_and_token_revocation_rollback_together(
    auth_client: TestClient,
    db_session: Session,
    token_pair: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = RefreshTokenRepository.revoke_for_user

    def revoke_then_fail(
        repository: RefreshTokenRepository, user_id: UUID, now: datetime
    ) -> None:
        original(repository, user_id, now)
        raise RuntimeError("Simulated failure after revocation")

    with monkeypatch.context() as patch:
        patch.setattr(RefreshTokenRepository, "revoke_for_user", revoke_then_fail)
        response = auth_client.post(
            "/api/v1/users/me/change-password",
            headers=bearer(token_pair["access_token"]),
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        )
        assert response.status_code == 500
    with db_session.begin():
        user_id, _ = decode_access_token(token_pair["access_token"])
        user = db_session.get(User, user_id)
        assert user is not None
        assert user.token_version == 0
        assert verify_password(PASSWORD, user.hashed_password)
        assert db_session.scalars(select(RefreshToken)).one().revoked_at is None
    assert refresh(auth_client, token_pair["refresh_token"]).status_code == 200


def test_tokens_and_hashes_are_absent_from_logs_and_error_responses(
    auth_client: TestClient,
    caplog: pytest.LogCaptureFixture,
    token_pair: dict[str, str],
) -> None:
    with caplog.at_level(logging.INFO, logger="app"):
        child = refresh(auth_client, token_pair["refresh_token"]).json()
        reuse = refresh(auth_client, token_pair["refresh_token"])
        assert logout(auth_client, child["refresh_token"]).status_code == 200
    assert reuse.status_code == 401
    for pair in (token_pair, child):
        for secret in (
            pair["access_token"],
            pair["refresh_token"],
            hash_refresh_token(pair["refresh_token"]),
            PASSWORD,
        ):
            assert secret not in caplog.text
            assert secret not in reuse.text


def test_refresh_lifetime_is_configurable_and_must_be_positive(
    auth_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Settings().refresh_token_lifetime_days == 7
    with pytest.raises(ValidationError, match="REFRESH_TOKEN_LIFETIME_DAYS"):
        Settings(refresh_token_lifetime_days=0)
    settings = get_settings().model_copy(update={"refresh_token_lifetime_days": 2})
    monkeypatch.setattr("app.services.auth.get_settings", lambda: settings)
    assert register(auth_client).status_code == 201
    assert login(auth_client).status_code == 200
    with db_session.begin():
        row = db_session.scalars(select(RefreshToken)).one()
        assert row.expires_at - row.created_at == timedelta(days=2)


@pytest.fixture
def committed_session(
    test_engine: Engine,
) -> Iterator[tuple[sessionmaker[Session], UUID, str, TokenResponse]]:
    """Use committed disposable rows for independent concurrent transactions."""
    factory = sessionmaker(test_engine, expire_on_commit=False)
    email = f"refresh-race-{uuid4().hex}@example.com"
    with factory() as session:
        user = AuthService(session).register(
            RegisterRequest(email=email, full_name="Refresh race", password=PASSWORD)
        )
        user_id = user.id
        tokens = AuthService(session).login(
            LoginRequest(email=email, password=PASSWORD)
        )
    try:
        yield factory, user_id, email, tokens
    finally:
        with factory.begin() as session:
            session.execute(delete(User).where(User.id == user_id))


def test_concurrent_refresh_has_one_winner_and_reuse_revokes_its_replacement(
    committed_session: tuple[sessionmaker[Session], UUID, str, TokenResponse],
) -> None:
    factory, user_id, _, tokens = committed_session
    barrier = Barrier(2)

    def rotate() -> tuple[int, TokenResponse | None]:
        with factory() as session:
            barrier.wait(timeout=10)
            try:
                return 200, AuthService(session).refresh(tokens.refresh_token)
            except ApplicationError as error:
                assert error.code == "INVALID_REFRESH_TOKEN"
                return error.status_code, None

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: rotate(), range(2)))
    assert sorted(code for code, _ in results) == [200, 401]
    with factory() as session:
        rows = session.scalars(
            select(RefreshToken).where(RefreshToken.user_id == user_id)
        ).all()
        assert len(rows) == 2
        assert all(row.revoked_at is not None for row in rows)
    replacement = next(pair for _, pair in results if pair is not None)
    with factory() as session, pytest.raises(ApplicationError):
        AuthService(session).refresh(replacement.refresh_token)


@pytest.mark.parametrize("operation", ["login", "refresh"])
@pytest.mark.parametrize("first", ["password", "issuance"])
def test_password_change_serializes_with_token_issuance(
    committed_session: tuple[sessionmaker[Session], UUID, str, TokenResponse],
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    first: str,
) -> None:
    factory, user_id, email, tokens = committed_session
    reached_lock = Event()
    release_issuer = Event()
    password_started = Event()
    original = UserRepository.get_by_id

    def pause_issuer(
        repository: UserRepository, requested_id: UUID, *, for_update: bool = False
    ) -> User | None:
        if current_thread().name.startswith("refresh-issuer") and for_update:
            if first == "issuance":
                user = original(repository, requested_id, for_update=True)
                reached_lock.set()
                assert release_issuer.wait(timeout=10)
                return user
            reached_lock.set()
            assert release_issuer.wait(timeout=10)
        return original(repository, requested_id, for_update=for_update)

    monkeypatch.setattr(UserRepository, "get_by_id", pause_issuer)

    def issue() -> int:
        with factory() as session:
            try:
                service = AuthService(session)
                if operation == "login":
                    service.login(LoginRequest(email=email, password=PASSWORD))
                else:
                    service.refresh(tokens.refresh_token)
                return 200
            except ApplicationError as error:
                return error.status_code

    def change_password() -> None:
        password_started.set()
        with factory() as session:
            UserService(session).change_password(
                user_id,
                ChangePasswordRequest(
                    current_password=PASSWORD, new_password=NEW_PASSWORD
                ),
            )

    with ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="refresh-issuer"
    ) as issuer_executor:
        issued = issuer_executor.submit(issue)
        try:
            assert reached_lock.wait(timeout=10)
            if first == "password":
                change_password()
                release_issuer.set()
                assert issued.result(timeout=10) == 401
            else:
                with ThreadPoolExecutor(max_workers=1) as password_executor:
                    changed = password_executor.submit(change_password)
                    try:
                        assert password_started.wait(timeout=10)
                    finally:
                        release_issuer.set()
                    assert issued.result(timeout=10) == 200
                    changed.result(timeout=10)
        finally:
            release_issuer.set()
    with factory() as session:
        rows = session.scalars(
            select(RefreshToken).where(RefreshToken.user_id == user_id)
        ).all()
        assert all(row.revoked_at is not None for row in rows)
        user = session.get(User, user_id)
        assert user is not None and user.token_version == 1


def test_refresh_openapi_has_body_schemas_and_no_access_token_dependency(
    client: TestClient,
) -> None:
    spec = client.get("/openapi.json").json()
    for path in ("refresh", "logout"):
        operation = spec["paths"][f"/api/v1/auth/{path}"]["post"]
        assert operation.get("security", []) == []
        assert (
            operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
            == "#/components/schemas/RefreshTokenRequest"
        )
    assert set(spec["components"]["schemas"]["TokenResponse"]["properties"]) == {
        "access_token",
        "refresh_token",
        "token_type",
    }
