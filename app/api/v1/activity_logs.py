"""Protected workspace activity log endpoint."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.responses import error_responses
from app.dependencies.database import get_db
from app.dependencies.permissions import require_workspace_owner_or_admin
from app.models.workspace_member import WorkspaceMember
from app.schemas.activity_log import ActivityLogPage, ActivityLogResponse
from app.services.activity_log import ActivityLogService

router = APIRouter(prefix="/workspaces/{workspace_id}/activity-logs")
DatabaseSession = Annotated[Session, Depends(get_db)]
WorkspaceManagerAccess = Annotated[
    WorkspaceMember,
    Depends(require_workspace_owner_or_admin),
]


@router.get(
    "",
    response_model=ActivityLogPage,
    responses=error_responses(401, 403, 404, 422, 500),
)
def list_activity_logs(
    workspace_id: UUID,
    actor: WorkspaceManagerAccess,
    db: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ActivityLogPage:
    """List the newest activities in a workspace owned or managed by the caller."""
    activities, total = ActivityLogService(db).list_for_user(
        workspace_id,
        actor.user_id,
        limit=limit,
        offset=offset,
    )
    return ActivityLogPage(
        items=[ActivityLogResponse.model_validate(item) for item in activities],
        total=total,
        limit=limit,
        offset=offset,
    )
