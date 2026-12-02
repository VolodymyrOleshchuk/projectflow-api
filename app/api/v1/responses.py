"""Reusable OpenAPI documentation for centralized error responses."""

from typing import Any

from app.schemas.common import ErrorResponse

_ERROR_DOCUMENTATION: dict[int | str, dict[str, Any]] = {
    400: {
        "model": ErrorResponse,
        "description": "The request could not be processed.",
    },
    401: {
        "model": ErrorResponse,
        "description": "Authentication is required or the credentials are invalid.",
        "headers": {
            "WWW-Authenticate": {
                "description": "Bearer authentication challenge.",
                "schema": {"type": "string"},
            }
        },
    },
    403: {
        "model": ErrorResponse,
        "description": "The authenticated user lacks permission.",
    },
    404: {
        "model": ErrorResponse,
        "description": "The requested resource was not found or is inaccessible.",
    },
    409: {
        "model": ErrorResponse,
        "description": "The request conflicts with existing data.",
    },
    422: {
        "model": ErrorResponse,
        "description": "Request validation failed.",
    },
    500: {
        "model": ErrorResponse,
        "description": "An unexpected server error occurred.",
    },
    429: {
        "model": ErrorResponse,
        "description": (
            "The endpoint's client IP request limit was exceeded (RATE_LIMIT_EXCEEDED)."
        ),
        "headers": {
            "Retry-After": {
                "description": "Seconds until the current rate-limit window expires.",
                "schema": {"type": "integer", "minimum": 1},
            }
        },
    },
}


def error_responses(*status_codes: int) -> dict[int | str, dict[str, Any]]:
    """Return OpenAPI response documentation for selected error statuses."""
    return {
        status_code: _ERROR_DOCUMENTATION[status_code] for status_code in status_codes
    }
