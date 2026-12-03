"""Minimal, allowlisted project event envelopes."""

from datetime import UTC
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, model_validator

EventType = Literal[
    "task.created",
    "task.updated",
    "task.status_changed",
    "task.priority_changed",
    "task.assignment_changed",
    "task.deleted",
    "comment.created",
    "comment.updated",
    "comment.deleted",
]


class ProjectEvent(BaseModel):
    """Carry identifiers only; clients fetch resource contents through REST."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    type: EventType
    workspace_id: UUID
    project_id: UUID
    resource_type: Literal["task", "comment"]
    resource_id: UUID
    timestamp: AwareDatetime
    task_id: UUID | None = None

    @model_validator(mode="after")
    def validate_resource(self) -> "ProjectEvent":
        if self.type.split(".")[0] != self.resource_type:
            raise ValueError("Event type must match resource type")
        if (self.resource_type == "comment") != (self.task_id is not None):
            raise ValueError("Only comment events must include their task ID")
        if self.timestamp.utcoffset() != UTC.utcoffset(None):
            raise ValueError("Event timestamps must use UTC")
        return self
