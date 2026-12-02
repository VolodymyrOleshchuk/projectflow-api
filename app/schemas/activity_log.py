"""Safe activity log response schemas."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ActivityLogResponse(BaseModel):
    """Activity metadata; resource contents and credentials are never included."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    actor_id: UUID
    action: str
    resource_type: str
    resource_id: UUID
    created_at: datetime


class ActivityLogPage(BaseModel):
    """Paginated workspace activity listing."""

    items: list[ActivityLogResponse]
    total: int
    limit: int
    offset: int
