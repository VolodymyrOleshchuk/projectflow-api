"""Shared API response schemas."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

SortOrder = Literal["asc", "desc"]


class HealthResponse(BaseModel):
    """Health check response."""

    status: str


class ErrorBody(BaseModel):
    """Error information shared by all API error responses."""

    code: str
    message: str
    details: list[dict[str, str]]


class ErrorResponse(BaseModel):
    """Consistent API error envelope."""

    model_config = ConfigDict(extra="forbid")

    error: ErrorBody
