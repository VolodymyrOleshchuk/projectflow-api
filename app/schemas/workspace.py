"""Workspace request and response schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

WorkspaceRoleValue = Literal["owner", "admin", "member"]


def workspace_role_value(role: str) -> WorkspaceRoleValue:
    """Validate a role loaded from the database for a public response."""
    match role:
        case "owner":
            return "owner"
        case "admin":
            return "admin"
        case "member":
            return "member"
        case _:
            raise ValueError("Invalid persisted workspace role")


class WorkspaceCreate(BaseModel):
    """Fields accepted when creating a workspace."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Workspace name cannot be empty")
        return normalized

    @field_validator("description")
    @classmethod
    def normalize_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None


class WorkspaceUpdate(BaseModel):
    """Partial workspace update; only name and description are mutable."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Workspace name cannot be empty")
        return normalized

    @field_validator("description")
    @classmethod
    def normalize_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_changes(self) -> "WorkspaceUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one workspace field must be provided")
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("Workspace name cannot be null")
        return self


class WorkspaceResponse(BaseModel):
    """Workspace details visible to one of its members."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    created_by: UUID
    current_user_role: WorkspaceRoleValue
    created_at: datetime
    updated_at: datetime


class WorkspaceDeleteResponse(BaseModel):
    """Workspace deletion confirmation."""

    status: Literal["deleted"] = "deleted"
