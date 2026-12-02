"""Application exception types and consistent JSON error handlers."""

import logging
import re
from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.schemas.common import ErrorResponse

logger = logging.getLogger(__name__)

_STATUS_ERRORS: dict[int, tuple[str, str]] = {
    400: ("BAD_REQUEST", "The request could not be processed"),
    401: ("UNAUTHORIZED", "Authentication is required"),
    403: ("FORBIDDEN", "You are not allowed to perform this action"),
    404: ("NOT_FOUND", "The requested resource was not found"),
    409: ("CONFLICT", "The request conflicts with the current resource state"),
    422: ("VALIDATION_ERROR", "Request validation failed"),
    429: ("RATE_LIMIT_EXCEEDED", "Too many requests; try again later"),
    500: ("INTERNAL_SERVER_ERROR", "An unexpected error occurred"),
    503: ("SERVICE_UNAVAILABLE", "The service is temporarily unavailable"),
}
_SAFE_CODE = re.compile(r"^[a-zA-Z0-9_.-]{1,80}$")


class ApplicationError(Exception):
    """A safe, expected application error with an HTTP status and error code."""

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        details: list[dict[str, str]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or []
        self.headers = headers


def _error_payload(
    code: str,
    message: str,
    details: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return ErrorResponse(
        error={"code": code, "message": message, "details": details or []}
    ).model_dump()


async def http_exception_handler(
    _: Request,
    exc: StarletteHTTPException,
) -> JSONResponse:
    """Return a safe error envelope while preserving status and headers."""
    code, message = _STATUS_ERRORS.get(
        exc.status_code,
        ("HTTP_ERROR", "The request could not be processed"),
    )
    return JSONResponse(
        status_code=exc.status_code,
        content=_error_payload(code, message),
        headers=exc.headers,
    )


async def request_validation_exception_handler(
    _: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    """Return validation codes only; never echo input or validator context."""
    details: list[dict[str, str]] = []
    for error in exc.errors():
        raw_code = str(error.get("type", "invalid_request"))
        code = raw_code if _SAFE_CODE.fullmatch(raw_code) else "invalid_request"
        details.append({"code": code})
    return JSONResponse(
        status_code=422,
        content=_error_payload(
            "VALIDATION_ERROR",
            "Request validation failed",
            details,
        ),
    )


async def application_error_handler(
    _: Request,
    exc: ApplicationError,
) -> JSONResponse:
    """Serialize a known application error."""
    return JSONResponse(
        status_code=exc.status_code,
        content=_error_payload(exc.code, exc.message, exc.details),
        headers=exc.headers,
    )


async def unexpected_exception_handler(
    _: Request,
    _exc: Exception,
) -> JSONResponse:
    """Log only a generic event and return a non-sensitive server error."""
    logger.error("Unhandled application error (%s)", type(_exc).__name__)
    return JSONResponse(
        status_code=500,
        content=_error_payload(
            "INTERNAL_SERVER_ERROR",
            "An unexpected error occurred",
        ),
    )
