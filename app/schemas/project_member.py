"""Project assignment request and response schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr


class ProjectMemberCreate(BaseModel):
    """Assign an existing workspace member to a project."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID


class ProjectMemberResponse(BaseModel):
    """Safe public representation of a project assignment."""

    model_config = ConfigDict(from_attributes=True)

    project_id: UUID
    workspace_id: UUID
    user_id: UUID
    email: EmailStr
    full_name: str
    assigned_at: datetime


class ProjectMemberRemovalResponse(BaseModel):
    """Project assignment removal confirmation."""

    status: Literal["removed"] = "removed"
