"""Tests for foundation health checks and centralized error handling."""

import logging
from collections.abc import Iterator
from typing import Any

from fastapi import FastAPI, HTTPException
from sqlalchemy.exc import SQLAlchemyError
from starlette.responses import JSONResponse

from app.dependencies.database import get_db


class SuccessfulSession:
    """Minimal session stand-in that accepts the readiness query."""

    def __init__(self) -> None:
        self.queries: list[str] = []

    def execute(self, _statement: Any) -> None:
        self.queries.append(str(_statement))


class UnavailableSession:
    """Minimal session stand-in that simulates a PostgreSQL failure."""

    def execute(self, _statement: Any) -> None:
        if str(_statement) != "SELECT 1":
            raise AssertionError("Readiness must execute SELECT 1")
        raise SQLAlchemyError("sensitive database connection detail")


def test_health_endpoint_returns_ok(client: Any) -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_succeeds_when_database_query_succeeds(
    app: FastAPI,
    client: Any,
) -> None:
    session = SuccessfulSession()

    def override_successful_session() -> Iterator[Any]:
        yield session

    app.dependency_overrides[get_db] = override_successful_session

    response = client.get("/api/v1/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert session.queries == ["SELECT 1"]


def test_readiness_returns_503_when_database_is_unavailable(
    app: FastAPI,
    client: Any,
) -> None:
    def override_unavailable_session() -> Iterator[Any]:
        yield UnavailableSession()

    app.dependency_overrides[get_db] = override_unavailable_session

    response = client.get("/api/v1/ready")

    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "SERVICE_UNAVAILABLE",
            "message": "The service is temporarily unavailable",
            "details": [],
        }
    }
    assert "sensitive database connection detail" not in response.text


def test_openapi_and_swagger_ui_are_available(client: Any) -> None:
    openapi_response = client.get("/openapi.json")
    docs_response = client.get("/docs")
    redoc_response = client.get("/redoc")

    assert openapi_response.status_code == 200
    assert openapi_response.json()["info"]["title"] == "ProjectFlow API"
    bearer_scheme = openapi_response.json()["components"]["securitySchemes"][
        "HTTPBearer"
    ]
    assert bearer_scheme["scheme"] == "bearer"
    assert openapi_response.json()["paths"]["/api/v1/users/me"]["get"]["security"]
    assert docs_response.status_code == 200
    assert "swagger-ui" in docs_response.text
    assert redoc_response.status_code == 200


def test_http_errors_use_envelope_and_preserve_auth_headers(
    app: FastAPI,
    client: Any,
) -> None:
    @app.get("/_test/auth-error")
    def auth_error() -> JSONResponse:
        raise HTTPException(
            status_code=401,
            detail="must not be exposed",
            headers={"WWW-Authenticate": "Bearer"},
        )

    response = client.get("/_test/auth-error")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {
        "error": {
            "code": "UNAUTHORIZED",
            "message": "Authentication is required",
            "details": [],
        }
    }
    assert "must not be exposed" not in response.text


def test_validation_response_does_not_echo_submitted_values(
    app: FastAPI,
    client: Any,
) -> None:
    @app.post("/_test/validation")
    def validate_password(password: int) -> dict[str, str]:
        return {"status": str(password)}

    response = client.post(
        "/_test/validation",
        json={"password": "do-not-return-this-value"},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "do-not-return-this-value" not in response.text
    assert "input" not in response.text


def test_unexpected_error_is_safe_in_response_and_logs(
    app: FastAPI,
    client: Any,
    caplog: Any,
) -> None:
    @app.get("/_test/unexpected")
    def unexpected() -> None:
        raise RuntimeError("password=do-not-log-this")

    with caplog.at_level(logging.ERROR):
        response = client.get("/_test/unexpected")

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "INTERNAL_SERVER_ERROR",
            "message": "An unexpected error occurred",
            "details": [],
        }
    }
    assert "do-not-log-this" not in response.text
    assert "do-not-log-this" not in caplog.text
