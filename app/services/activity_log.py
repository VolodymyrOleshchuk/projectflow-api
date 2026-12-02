"""Authorization for workspace activity reads."""

from uuid import UUID

from sqlalchemy.orm import Session

from app.models.activity_log import ActivityLog
from app.repositories.activity_log import ActivityLogRepository
from app.repositories.workspace_member import WorkspaceMemberRepository
from app.services.workspace_access import require_roles, workspace_not_found


class ActivityLogService:
    """Expose workspace activity only to current owners and admins."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.activities = ActivityLogRepository(session)
        self.members = WorkspaceMemberRepository(session)

    def list_for_user(
        self,
        workspace_id: UUID,
        actor_id: UUID,
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[ActivityLog], int]:
        """Recheck membership before querying workspace-scoped rows and totals."""
        with self.session.begin():
            membership = self.members.get(workspace_id, actor_id)
            if membership is None:
                raise workspace_not_found()
            require_roles(membership, ("owner", "admin"))
            return self.activities.list_for_workspace(
                workspace_id,
                limit=limit,
                offset=offset,
            )
