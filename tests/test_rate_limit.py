"""Real Redis counters and PostgreSQL authentication integration coverage."""

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic, sleep
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis import Redis
from redis.exceptions import ConnectionError

from app.core.config import Settings, get_settings
from app.core.exceptions import ApplicationError
from app.core.rate_limit import AuthEndpoint, RateLimiter
from app.services.auth import AuthService
from tests.test_auth import PASSWORD, bearer, login, register
from tests.test_tasks import create_project, create_task, create_workspace


@pytest.fixture
def limiter(app: FastAPI, redis_client: Redis) -> Iterator[RateLimiter]:
    settings = get_settings().model_copy(
        update={
            "rate_limit_enabled": True,
            "rate_limit_login_requests": 2,
            "rate_limit_register_requests": 2,
            "rate_limit_refresh_requests": 2,
            "redis_url": os.environ["TEST_REDIS_URL"],
        }
    )
    component = RateLimiter(
        settings, namespace=f"projectflow:test-rate-limit:{uuid4().hex}"
    )
    component.start()
    app.state.rate_limiter = component
    try:
        yield component
    finally:
        component.close()
        keys = list(redis_client.scan_iter(match=f"{component.namespace}:*"))
        if keys:
            redis_client.unlink(*keys)


@pytest.fixture
def limited_client(limiter: RateLimiter, auth_client: TestClient) -> TestClient:
    return auth_client


def assert_limited(response: Any, window: int = 60) -> None:
    assert response.status_code == 429
    assert 1 <= int(response.headers["retry-after"]) <= window
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "error": {
            "code": "RATE_LIMIT_EXCEEDED",
            "message": "Too many requests; try again later",
            "details": [],
        }
    }


@pytest.mark.parametrize("endpoint", ["login", "register", "refresh"])
def test_attempts_count_and_block_before_auth_service(
    limited_client: TestClient,
    limiter: RateLimiter,
    redis_client: Redis,
    endpoint: AuthEndpoint,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies = {
        "login": {"email": "unknown@example.com", "password": PASSWORD},
        "register": {
            "email": "new@example.com",
            "password": PASSWORD,
            "full_name": "Test",
        },
        "refresh": {"refresh_token": "private-refresh-secret"},
    }
    path = f"/api/v1/auth/{endpoint}"
    codes = [
        limited_client.post(path, json=bodies[endpoint]).status_code for _ in range(2)
    ]
    assert codes == ([201, 409] if endpoint == "register" else [401, 401])
    service = Mock(side_effect=AssertionError("Must stop before service operations"))
    monkeypatch.setattr(AuthService, endpoint, service)
    response = limited_client.post(path, json=bodies[endpoint])
    assert_limited(response)
    service.assert_not_called()
    key = limiter.key(endpoint, "testclient")
    assert redis_client.get(key) == "3"
    assert 0 < redis_client.pttl(key) <= 60_000
    assert (
        PASSWORD not in response.text and "private-refresh-secret" not in response.text
    )
    assert "example.com" not in key and "private-refresh-secret" not in key


def test_successful_login_and_rotation_also_count(limited_client: TestClient) -> None:
    assert register(limited_client).status_code == 201
    first = login(limited_client)
    second = login(limited_client)
    assert first.status_code == second.status_code == 200
    assert_limited(login(limited_client))
    refresh = first.json()["refresh_token"]
    for _ in range(2):
        response = limited_client.post(
            "/api/v1/auth/refresh", json={"refresh_token": refresh}
        )
        assert response.status_code == 200
        refresh = response.json()["refresh_token"]
    assert_limited(
        limited_client.post("/api/v1/auth/refresh", json={"refresh_token": refresh})
    )


def test_each_endpoint_has_an_independent_limit(
    limited_client: TestClient, limiter: RateLimiter
) -> None:
    limiter.limits = {"login": 1, "register": 2, "refresh": 3}
    for endpoint, limit in limiter.limits.items():
        # Valid JSON reaches the dependency before Pydantic rejects missing fields.
        for _ in range(limit):
            assert (
                limited_client.post(f"/api/v1/auth/{endpoint}", json={}).status_code
                == 422
            )
        assert_limited(limited_client.post(f"/api/v1/auth/{endpoint}", json={}))


def test_client_ips_are_independent_and_forwarding_headers_are_ignored(
    app: FastAPI, limiter: RateLimiter, redis_client: Redis
) -> None:
    for address in ("192.0.2.10", "192.0.2.11"):
        with TestClient(app, client=(address, 12345)) as client:
            for index in range(2):
                response = client.post(
                    "/api/v1/auth/refresh",
                    json={},
                    headers={
                        "X-Forwarded-For": f"198.51.100.{index}",
                        "X-Real-IP": f"203.0.113.{index}",
                        "Forwarded": f"for=203.0.113.{index}",
                    },
                )
                assert response.status_code == 422
            assert_limited(client.post("/api/v1/auth/refresh", json={}))
        assert redis_client.get(limiter.key("refresh", address)) == "3"
    assert len(list(redis_client.scan_iter(match=f"{limiter.namespace}:*"))) == 2


def test_window_expiration_does_not_extend_on_rejected_requests(
    limited_client: TestClient, limiter: RateLimiter, redis_client: Redis
) -> None:
    limiter.window_seconds = 1
    limiter.limits["refresh"] = 1
    path = "/api/v1/auth/refresh"
    assert limited_client.post(path, json={}).status_code == 422
    key = limiter.key("refresh", "testclient")
    sleep(0.1)
    before = redis_client.pttl(key)
    assert_limited(limited_client.post(path, json={}), window=1)
    assert 0 < redis_client.pttl(key) <= before < 1000
    deadline = monotonic() + 3
    while redis_client.exists(key) and monotonic() < deadline:
        sleep(0.02)
    assert not redis_client.exists(key)
    assert limited_client.post(path, json={}).status_code == 422
    assert redis_client.get(key) == "1"


def test_concurrent_http_requests_cannot_exceed_limit(
    app: FastAPI,
    limiter: RateLimiter,
    monkeypatch: pytest.MonkeyPatch,
    redis_client: Redis,
) -> None:
    limiter.limits["refresh"] = 7
    barrier = Barrier(20)

    def reject(_self: AuthService, _token: str) -> None:
        raise ApplicationError(
            status_code=401, code="UNAUTHORIZED", message="Invalid token"
        )

    monkeypatch.setattr(AuthService, "refresh", reject)
    with TestClient(app) as client:

        def request(_index: int) -> int:
            barrier.wait(timeout=10)
            return client.post(
                "/api/v1/auth/refresh", json={"refresh_token": "invalid"}
            ).status_code

        with ThreadPoolExecutor(max_workers=20) as executor:
            codes = list(executor.map(request, range(20)))
    assert codes.count(401) == 7
    assert codes.count(429) == 13
    assert redis_client.get(limiter.key("refresh", "testclient")) == "20"


def test_disabled_limiting_does_not_contact_redis(
    limited_client: TestClient, limiter: RateLimiter, monkeypatch: pytest.MonkeyPatch
) -> None:
    limiter.enabled = False
    query = Mock(side_effect=AssertionError("Disabled limiter must bypass Redis"))
    monkeypatch.setattr(limiter.client, "eval", query)
    for _ in range(4):
        assert limited_client.post("/api/v1/auth/refresh", json={}).status_code == 422
    query.assert_not_called()


def test_redis_failure_keeps_auth_operational_and_recovers(
    app: FastAPI,
    limited_client: TestClient,
    limiter: RateLimiter,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert not app.state.response_cache.enabled
    assert register(limited_client).status_code == 201
    with monkeypatch.context() as patch:
        patch.setattr(
            limiter.client,
            "eval",
            Mock(
                side_effect=ConnectionError(
                    "redis://private:password@host; token=secret"
                )
            ),
        )
        for _ in range(3):
            assert login(limited_client).status_code == 200
        assert login(limited_client, password="wrong-password").status_code == 401
    assert "Redis rate limiter unavailable; allowing request" in caplog.text
    assert "private:password" not in caplog.text and "token=secret" not in caplog.text
    assert login(limited_client).status_code == 200
    assert login(limited_client).status_code == 200
    assert_limited(login(limited_client))


def test_auth_limits_do_not_block_logout_health_docs_or_business(
    limited_client: TestClient,
) -> None:
    assert register(limited_client).status_code == 201
    tokens = login(limited_client).json()
    for endpoint in ("login", "register", "refresh"):
        for _ in range(3):
            limited_client.post(f"/api/v1/auth/{endpoint}", json={})
        assert_limited(limited_client.post(f"/api/v1/auth/{endpoint}", json={}))
    for _ in range(3):
        assert (
            limited_client.post(
                "/api/v1/auth/logout", json={"refresh_token": tokens["refresh_token"]}
            ).status_code
            == 200
        )
        for path in ("/api/v1/health", "/api/v1/ready", "/docs", "/openapi.json"):
            assert limited_client.get(path).status_code == 200
        assert (
            limited_client.get(
                "/api/v1/users/me", headers=bearer(tokens["access_token"])
            ).status_code
            == 200
        )
    workspace = create_workspace(limited_client, tokens["access_token"])
    project = create_project(limited_client, tokens["access_token"], workspace)
    assert project.status_code == 201
    assert (
        create_task(
            limited_client, tokens["access_token"], workspace, project.json()["id"]
        ).status_code
        == 201
    )


def test_openapi_documents_only_limited_endpoints(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    for endpoint in ("login", "register", "refresh"):
        response = paths[f"/api/v1/auth/{endpoint}"]["post"]["responses"]["429"]
        assert "RATE_LIMIT_EXCEEDED" in response["description"]
        assert response["headers"]["Retry-After"]["schema"]["minimum"] == 1
        assert response["content"]["application/json"]["schema"]["$ref"].endswith(
            "/ErrorResponse"
        )
    for path in ("/api/v1/auth/logout", "/api/v1/health", "/api/v1/ready"):
        method = "post" if path.endswith("logout") else "get"
        assert "429" not in paths[path][method]["responses"]


@pytest.mark.parametrize(
    "field",
    [
        "rate_limit_window_seconds",
        "rate_limit_login_requests",
        "rate_limit_register_requests",
        "rate_limit_refresh_requests",
    ],
)
@pytest.mark.parametrize("value", [0, -1])
def test_configuration_requires_positive_values(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: value})


def test_default_configuration() -> None:
    settings = Settings(_env_file=None)
    assert settings.rate_limit_enabled
    assert settings.rate_limit_window_seconds == 60
    assert RateLimiter(settings).limits == {"login": 10, "register": 5, "refresh": 30}


def test_unavailable_startup_retries_on_next_request(
    limiter: RateLimiter,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    limiter.close()
    with monkeypatch.context() as patch:
        patch.setattr(Redis, "ping", Mock(side_effect=ConnectionError("sensitive")))
        limiter.start()
    assert limiter.client is not None
    limiter.check("login", "192.0.2.1")
    limiter.check("login", "192.0.2.1")
    with pytest.raises(ApplicationError) as error:
        limiter.check("login", "192.0.2.1")
    assert error.value.status_code == 429
    assert "sensitive" not in caplog.text


def test_invalid_url_and_disabled_startup_are_safe(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = get_settings().model_copy(
        update={"rate_limit_enabled": True, "redis_url": "private-invalid-url"}
    )
    limiter = RateLimiter(settings)
    limiter.start()
    assert limiter.client is None
    limiter.check("login", "192.0.2.1")
    limiter.close()
    assert "private-invalid-url" not in caplog.text
    disabled = RateLimiter(settings.model_copy(update={"rate_limit_enabled": False}))
    disabled.start()
    disabled.close()
    assert disabled.client is None
