"""PostgreSQL integration tests for registration and JWT authentication."""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import delete
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.exceptions import ApplicationError
from app.core.security import verify_password
from app.models.user import User
from app.repositories.user import UserRepository
from app.schemas.auth import RegisterRequest
from app.schemas.user import ChangePasswordRequest
from app.services.auth import AuthService
from app.services.user import UserService

PASSWORD = "correct-horse-battery-42"


def register(
    client: TestClient,
    email: str = "alice@example.com",
    password: str = PASSWORD,
) -> Any:
    return client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "full_name": "Alice Example",
            "password": password,
        },
    )


def login(
    client: TestClient,
    email: str = "alice@example.com",
    password: str = PASSWORD,
) -> Any:
    return client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def signed_test_token(
    user_id: UUID,
    *,
    secret: str | None = None,
    issuer: str | None = None,
    audience: str | None = None,
    expires_at: datetime | None = None,
) -> str:
    settings = get_settings()
    jwt_secret = settings.jwt_secret
    assert jwt_secret is not None
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": str(user_id),
            "tv": 0,
            "iat": now,
            "exp": expires_at or now + timedelta(minutes=5),
            "iss": issuer or settings.jwt_issuer,
            "aud": audience or settings.jwt_audience,
        },
        secret or jwt_secret.get_secret_value(),
        algorithm="HS256",
    )


def test_registration_returns_safe_profile_and_hashes_password(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    response = register(auth_client)

    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "alice@example.com"
    assert body["full_name"] == "Alice Example"
    assert "hashed_password" not in body
    assert "token_version" not in body
    user = db_session.get(User, UUID(body["id"]))
    assert user is not None
    assert user.hashed_password.startswith("$argon2id$")
    assert user.hashed_password != PASSWORD
    assert verify_password(PASSWORD, user.hashed_password)


@pytest.mark.parametrize(
    ("email", "password", "expected_status"),
    [
        ("not-an-email", PASSWORD, 422),
        ("alice@example.com", "weak", 422),
        ("alice@example.com", "x" * 129, 422),
    ],
)
def test_registration_rejects_invalid_email_and_weak_password(
    auth_client: TestClient,
    email: str,
    password: str,
    expected_status: int,
) -> None:
    response = register(auth_client, email=email, password=password)

    assert response.status_code == expected_status
    assert password.casefold() not in response.text.casefold()


def test_duplicate_registration_returns_conflict(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201

    response = register(auth_client)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"


def test_email_uniqueness_is_case_insensitive(auth_client: TestClient) -> None:
    assert register(auth_client, email="Alice@Example.com").status_code == 201

    response = register(auth_client, email="ALICE@example.COM")

    assert response.status_code == 409


def test_concurrent_duplicate_registration_is_translated_to_conflict(
    test_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email = f"{uuid4().hex}@example.com"
    barrier = threading.Barrier(2)
    original_get_by_email = UserRepository.get_by_email

    def wait_for_both_initial_lookups(
        repository: UserRepository,
        requested_email: str,
    ) -> User | None:
        found = original_get_by_email(repository, requested_email)
        if requested_email == email and found is None:
            barrier.wait(timeout=10)
        return found

    monkeypatch.setattr(UserRepository, "get_by_email", wait_for_both_initial_lookups)
    factory = sessionmaker(test_engine, expire_on_commit=False)

    def attempt_registration() -> int:
        with factory() as session:
            try:
                AuthService(session).register(
                    RegisterRequest(
                        email=email,
                        full_name="Concurrent User",
                        password=PASSWORD,
                    )
                )
                return 201
            except Exception as error:
                if getattr(error, "status_code", None) == 409:
                    return 409
                raise

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(attempt_registration) for _ in range(2)]
            statuses = sorted(future.result() for future in futures)

        assert statuses == [201, 409]
    finally:
        with test_engine.begin() as connection:
            connection.execute(delete(User).where(User.email == email))


def test_login_returns_bearer_token(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201

    response = login(auth_client)

    assert response.status_code == 200
    assert response.json()["token_type"] == "bearer"
    claims = jwt.decode(
        response.json()["access_token"],
        get_settings().jwt_secret.get_secret_value(),  # type: ignore[union-attr]
        algorithms=["HS256"],
        issuer=get_settings().jwt_issuer,
        audience=get_settings().jwt_audience,
    )
    UUID(claims["sub"])
    assert "iat" in claims
    assert "exp" in claims


@pytest.mark.parametrize(
    "email,password",
    [
        ("alice@example.com", "incorrect-password"),
        ("unknown@example.com", PASSWORD),
    ],
)
def test_wrong_and_unknown_credentials_share_generic_response(
    auth_client: TestClient,
    email: str,
    password: str,
) -> None:
    if email == "alice@example.com":
        assert register(auth_client).status_code == 201

    response = login(auth_client, email=email, password=password)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == "INVALID_CREDENTIALS"
    assert password.casefold() not in response.text.casefold()


def test_inactive_user_cannot_login(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    registration = register(auth_client)
    assert registration.status_code == 201
    token = login(auth_client).json()["access_token"]
    with db_session.begin():
        user = db_session.get(User, UUID(registration.json()["id"]))
        assert user is not None
        user.is_active = False

    response = login(auth_client)
    profile = auth_client.get("/api/v1/users/me", headers=bearer(token))

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_CREDENTIALS"
    assert profile.status_code == 401


@pytest.mark.parametrize(
    "token_kind",
    ["malformed", "bad_signature", "expired", "wrong_issuer", "wrong_audience"],
)
def test_invalid_access_tokens_are_rejected(
    auth_client: TestClient,
    token_kind: str,
) -> None:
    registration = register(auth_client)
    user_id = UUID(registration.json()["id"])
    settings = get_settings()
    secret = settings.jwt_secret
    assert secret is not None
    if token_kind == "malformed":
        token = "not-a-jwt"
    elif token_kind == "bad_signature":
        token = signed_test_token(user_id, secret="x" * 32)
    elif token_kind == "expired":
        token = signed_test_token(
            user_id,
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        )
    elif token_kind == "wrong_issuer":
        token = signed_test_token(user_id, issuer="wrong-issuer")
    else:
        token = signed_test_token(user_id, audience="wrong-audience")

    response = auth_client.get("/api/v1/users/me", headers=bearer(token))

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_protected_profile_requires_token(auth_client: TestClient) -> None:
    response = auth_client.get("/api/v1/users/me")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_profile_access_and_update(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    token = login(auth_client).json()["access_token"]

    profile = auth_client.get("/api/v1/users/me", headers=bearer(token))
    update = auth_client.patch(
        "/api/v1/users/me",
        headers=bearer(token),
        json={"full_name": "Alice Updated", "email": "ALICE.NEW@example.com"},
    )

    assert profile.status_code == 200
    assert profile.json()["email"] == "alice@example.com"
    assert "hashed_password" not in profile.json()
    assert update.status_code == 200
    assert update.json()["full_name"] == "Alice Updated"
    assert update.json()["email"] == "alice.new@example.com"


def test_profile_update_rejects_duplicate_email(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    assert register(auth_client, email="bob@example.com").status_code == 201
    token = login(auth_client).json()["access_token"]

    response = auth_client.patch(
        "/api/v1/users/me",
        headers=bearer(token),
        json={"email": "BOB@example.com"},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"


@pytest.mark.parametrize(
    "protected_field",
    ["id", "is_active", "token_version", "hashed_password"],
)
def test_profile_update_rejects_protected_fields(
    auth_client: TestClient,
    protected_field: str,
) -> None:
    assert register(auth_client).status_code == 201
    token = login(auth_client).json()["access_token"]

    response = auth_client.patch(
        "/api/v1/users/me",
        headers=bearer(token),
        json={protected_field: "attempted-change"},
    )

    assert response.status_code == 422
    assert "attempted-change" not in response.text


def test_profile_update_rejects_empty_or_null_values(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201
    token = login(auth_client).json()["access_token"]

    for payload in ({"full_name": " "}, {"email": None}, {}):
        response = auth_client.patch(
            "/api/v1/users/me",
            headers=bearer(token),
            json=payload,
        )
        assert response.status_code == 422


def test_password_change_revokes_old_tokens_and_password(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201
    old_token = login(auth_client).json()["access_token"]
    new_password = "new-secure-password-54"

    changed = auth_client.post(
        "/api/v1/users/me/change-password",
        headers=bearer(old_token),
        json={"current_password": PASSWORD, "new_password": new_password},
    )

    assert changed.status_code == 200
    assert changed.json() == {"status": "ok"}
    assert (
        auth_client.get(
            "/api/v1/users/me",
            headers=bearer(old_token),
        ).status_code
        == 401
    )
    assert login(auth_client, password=PASSWORD).status_code == 401
    new_login = login(auth_client, password=new_password)
    assert new_login.status_code == 200
    assert (
        auth_client.get(
            "/api/v1/users/me",
            headers=bearer(new_login.json()["access_token"]),
        ).status_code
        == 200
    )


def test_password_change_rejects_wrong_current_password(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201
    token = login(auth_client).json()["access_token"]

    response = auth_client.post(
        "/api/v1/users/me/change-password",
        headers=bearer(token),
        json={
            "current_password": "incorrect-current-password",
            "new_password": "new-secure-password-54",
        },
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_CURRENT_PASSWORD"


def test_password_change_rejects_unchanged_password(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201
    token = login(auth_client).json()["access_token"]

    response = auth_client.post(
        "/api/v1/users/me/change-password",
        headers=bearer(token),
        json={"current_password": PASSWORD, "new_password": PASSWORD},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "PASSWORD_UNCHANGED"


def test_non_development_requires_a_strong_explicit_jwt_secret() -> None:
    with pytest.raises(ValidationError):
        Settings(environment="production", jwt_secret=None)
    with pytest.raises(ValidationError):
        Settings(environment="production", jwt_secret=SecretStr("short"))


def test_production_rejects_debug_mode() -> None:
    with pytest.raises(ValidationError, match="DEBUG must be disabled"):
        Settings(
            environment="production",
            jwt_secret=SecretStr("a" * 32),
            debug=True,
        )


def test_production_allows_disabled_debug() -> None:
    settings = Settings(
        environment="production",
        jwt_secret=SecretStr("a" * 32),
        debug=False,
    )

    assert settings.debug is False


def test_persisted_user_timestamps_are_timezone_aware(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    response = register(auth_client)
    user = db_session.get(User, UUID(response.json()["id"]))

    assert user is not None
    assert user.created_at.tzinfo is not None
    assert user.updated_at.tzinfo is not None


def test_concurrent_password_changes(test_engine: Engine) -> None:
    email = f"{uuid4().hex}@example.com"
    factory = sessionmaker(test_engine, expire_on_commit=False)
    barrier = threading.Barrier(2)

    with factory() as session:
        user = AuthService(session).register(
            RegisterRequest(
                email=email,
                full_name="Test User",
                password=PASSWORD,
            )
        )
        user_id = user.id

    def change_password(new_password: str) -> int:
        with factory() as session:
            with session.begin():
                user = session.get(User, user_id)
                assert user is not None
                assert user.token_version == 0

            barrier.wait(timeout=10)

            try:
                UserService(session).change_password(
                    user_id,
                    ChangePasswordRequest(
                        current_password=PASSWORD,
                        new_password=new_password,
                    ),
                )
                return 200
            except ApplicationError as error:
                assert error.code == "INVALID_CURRENT_PASSWORD"
                return error.status_code

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    change_password,
                    ["new-password-first", "new-password-second"],
                )
            )

        assert sorted(results) == [200, 400]

        with factory() as session:
            user = session.get(User, user_id)
            assert user is not None
            assert user.token_version == 1
            assert not verify_password(PASSWORD, user.hashed_password)
    finally:
        with test_engine.begin() as connection:
            connection.execute(delete(User).where(User.id == user_id))


def test_registration_logs_success(
    auth_client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger="app.services.auth"):
        response = register(auth_client)

    assert response.status_code == 201
    assert "User registered successfully" in caplog.text
    assert PASSWORD not in caplog.text
    assert "alice@example.com" not in caplog.text


def test_login_logs_success_without_credentials(
    auth_client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert register(auth_client).status_code == 201
    caplog.clear()

    with caplog.at_level(logging.INFO, logger="app.services.auth"):
        response = login(auth_client)

    assert response.status_code == 200
    assert "User logged in successfully" in caplog.text
    assert PASSWORD not in caplog.text
    assert "alice@example.com" not in caplog.text
    assert response.json()["access_token"] not in caplog.text


def test_failed_login_logs_warning(
    auth_client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert register(auth_client).status_code == 201
    caplog.clear()

    with caplog.at_level(logging.INFO, logger="app.services.auth"):
        response = login(auth_client, password="incorrect-password")

    assert response.status_code == 401
    assert any(
        record.levelno == logging.WARNING
        and record.getMessage() == "Login failed: invalid credentials"
        for record in caplog.records
    )
    assert "User logged in successfully" not in caplog.text
    assert "incorrect-password" not in caplog.text
    assert "alice@example.com" not in caplog.text
