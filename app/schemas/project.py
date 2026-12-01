"""Project request and response schemas."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ProjectStatus = Literal["planning", "active", "completed", "archived"]
ProjectSortBy = Literal["created_at", "deadline"]


def has_valid_date_range(start_date: date | None, deadline: date | None) -> bool:
    """Return whether the optional project dates are in chronological order."""
    return start_date is None or deadline is None or deadline >= start_date


class ProjectCreate(BaseModel):
    """Fields accepted when creating a project."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    status: ProjectStatus = "planning"
    start_date: date | None = None
    deadline: date | None = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Project name cannot be empty")
        return normalized

    @field_validator("description")
    @classmethod
    def normalize_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_date_range(self) -> "ProjectCreate":
        if not has_valid_date_range(self.start_date, self.deadline):
            raise ValueError("Deadline cannot precede start date")
        return self


class ProjectUpdate(BaseModel):
    """Partial project update; workspace and creator are immutable."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    start_date: date | None = None
    deadline: date | None = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Project name cannot be empty")
        return normalized

    @field_validator("description")
    @classmethod
    def normalize_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_changes(self) -> "ProjectUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one project field must be provided")
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("Project name cannot be null")
        return self


class ProjectStatusUpdate(BaseModel):
    """Request body for an unrestricted valid project status transition."""

    model_config = ConfigDict(extra="forbid")

    status: ProjectStatus


class ProjectResponse(BaseModel):
    """Public project representation."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    created_by: UUID
    name: str
    description: str | None
    status: ProjectStatus
    start_date: date | None
    deadline: date | None
    created_at: datetime
    updated_at: datetime


class ProjectPage(BaseModel):
    """Paginated project listing."""

    items: list[ProjectResponse]
    total: int
    limit: int
    offset: int


class ProjectDeleteResponse(BaseModel):
    """Project deletion confirmation."""

    status: Literal["deleted"] = "deleted"
