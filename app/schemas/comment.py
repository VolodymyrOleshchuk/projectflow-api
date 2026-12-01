"""Comment request, response, and pagination schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CommentCreate(BaseModel):
    """Content accepted when creating a comment."""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=5000)

    @field_validator("content")
    @classmethod
    def reject_whitespace_only(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Comment content cannot be empty")
        return value


class CommentUpdate(BaseModel):
    """Content accepted when editing an existing comment."""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=5000)

    @field_validator("content")
    @classmethod
    def reject_whitespace_only(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Comment content cannot be empty")
        return value


class CommentAuthorSummary(BaseModel):
    """Minimal public identity for a comment author."""

    id: UUID
    full_name: str


class CommentResponse(BaseModel):
    """Safe public comment representation."""

    id: UUID
    task_id: UUID
    author_id: UUID
    content: str
    created_at: datetime
    updated_at: datetime
    author: CommentAuthorSummary


class CommentPage(BaseModel):
    """Paginated comment listing."""

    items: list[CommentResponse]
    total: int
    limit: int
    offset: int


class CommentDeleteResponse(BaseModel):
    """Comment deletion confirmation."""

    status: Literal["deleted"] = "deleted"
