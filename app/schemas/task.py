"""Task request and response schemas."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TaskStatus = Literal["todo", "in_progress", "review", "done"]
TaskPriority = Literal["low", "medium", "high", "urgent"]
TaskSortBy = Literal["created_at", "due_date"]


class TaskCreate(BaseModel):
    """Fields accepted when creating a task."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    status: TaskStatus = "todo"
    priority: TaskPriority = "medium"
    due_date: date | None = None
    assigned_to: UUID | None = None

    @field_validator("title")
    @classmethod
    def normalize_title(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Task title cannot be empty")
        return normalized

    @field_validator("description")
    @classmethod
    def normalize_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None


class TaskUpdate(BaseModel):
    """Partial task update; status, priority, and assignment are separate."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    due_date: date | None = None

    @field_validator("title")
    @classmethod
    def normalize_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Task title cannot be empty")
        return normalized

    @field_validator("description")
    @classmethod
    def normalize_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_changes(self) -> "TaskUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one task field must be provided")
        if "title" in self.model_fields_set and self.title is None:
            raise ValueError("Task title cannot be null")
        return self


class TaskAssignmentUpdate(BaseModel):
    """Set an assignee UUID or explicitly clear the assignment."""

    model_config = ConfigDict(extra="forbid")

    assigned_to: UUID | None


class TaskStatusUpdate(BaseModel):
    """Set any supported task status without transition restrictions."""

    model_config = ConfigDict(extra="forbid")

    status: TaskStatus


class TaskPriorityUpdate(BaseModel):
    """Set one supported task priority."""

    model_config = ConfigDict(extra="forbid")

    priority: TaskPriority


class TaskResponse(BaseModel):
    """Public task representation."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    project_id: UUID
    title: str
    description: str | None
    status: TaskStatus
    priority: TaskPriority
    due_date: date | None
    assigned_to: UUID | None
    created_by: UUID
    created_at: datetime
    updated_at: datetime


class TaskPage(BaseModel):
    """Paginated task listing."""

    items: list[TaskResponse]
    total: int
    limit: int
    offset: int


class TaskDeleteResponse(BaseModel):
    """Task deletion confirmation."""

    status: Literal["deleted"] = "deleted"


class TaskStatusHistoryResponse(BaseModel):
    """Public representation of a task status change."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    task_id: UUID
    old_status: TaskStatus
    new_status: TaskStatus
    changed_by: UUID
    changed_at: datetime


class TaskStatusHistoryPage(BaseModel):
    """Paginated task status history."""

    items: list[TaskStatusHistoryResponse]
    total: int
    limit: int
    offset: int
