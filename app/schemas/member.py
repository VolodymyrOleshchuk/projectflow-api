"""Workspace member request and response schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, field_validator

from app.schemas.workspace import WorkspaceRoleValue

ManagedWorkspaceRole = Literal["admin", "member"]


class MemberCreate(BaseModel):
    """Directly add an existing registered account to a workspace."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    role: ManagedWorkspaceRole = "member"

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().casefold()
        return value


class MemberRoleUpdate(BaseModel):
    """Permitted role changes; ownership cannot be assigned by clients."""

    model_config = ConfigDict(extra="forbid")

    role: ManagedWorkspaceRole


class MemberResponse(BaseModel):
    """Safe representation of a workspace member."""

    model_config = ConfigDict(from_attributes=True)

    workspace_id: UUID
    user_id: UUID
    email: EmailStr
    full_name: str
    role: WorkspaceRoleValue
    joined_at: datetime


class MemberRemovalResponse(BaseModel):
    """Membership deletion confirmation."""

    status: Literal["removed"] = "removed"
