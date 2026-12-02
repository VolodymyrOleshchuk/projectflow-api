"""Database operations for workspace activity logs."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.activity_log import ActivityLog


class ActivityLogRepository:
    """Append activities and paginate within a single workspace."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, activity: ActivityLog) -> ActivityLog:
        """Flush an activity inside the business operation's transaction."""
        self.session.add(activity)
        self.session.flush()
        return activity

    def list_for_workspace(
        self,
        workspace_id: UUID,
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[ActivityLog], int]:
        """Return newest activities first with a deterministic UUID tie breaker."""
        condition = ActivityLog.workspace_id == workspace_id
        total = self.session.scalar(select(func.count(ActivityLog.id)).where(condition))
        statement = (
            select(ActivityLog)
            .where(condition)
            .order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(self.session.scalars(statement)), total or 0
