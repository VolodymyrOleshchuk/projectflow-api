"""Best-effort synchronous publishing after business transactions commit."""

import logging
from datetime import UTC, datetime
from uuid import UUID, uuid4

from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.redis import create_redis_client
from app.schemas.realtime import EventType, ProjectEvent

logger = logging.getLogger(__name__)
EVENT_NAMESPACE = "projectflow:events:v1"


def project_channel(workspace_id: UUID, project_id: UUID) -> str:
    return f"{EVENT_NAMESPACE}:workspace:{workspace_id}:project:{project_id}"


class EventPublisher:
    """A bounded Redis pool independent of caching and rate limiting."""

    def __init__(self, settings: Settings) -> None:
        self.enabled = settings.websocket_enabled
        self.url = settings.redis_url
        self.client: Redis | None = None

    def start(self) -> None:
        if self.enabled and self.client is None:
            try:
                self.client = create_redis_client(self.url)
            except (RedisError, ValueError, UnicodeError):
                logger.warning("Real-time publishing unavailable")

    def close(self) -> None:
        if self.client is not None:
            try:
                self.client.close()
            except (RedisError, UnicodeError):
                logger.warning("Real-time publisher cleanup failed")
            finally:
                self.client = None

    def publish(self, event: ProjectEvent) -> None:
        if self.client is None or not self.enabled:
            return
        try:
            self.client.publish(
                project_channel(event.workspace_id, event.project_id),
                event.model_dump_json(exclude_none=True),
            )
        except (RedisError, ValueError, UnicodeError):
            logger.warning("Real-time event publication failed")


def publish_project_event(
    session: Session,
    event_type: EventType,
    workspace_id: UUID,
    project_id: UUID,
    resource_id: UUID,
    *,
    task_id: UUID | None = None,
) -> None:
    """Call after commit; direct service callers may omit optional publishing."""
    publisher = session.info.get("event_publisher")
    if publisher is not None:
        publisher.publish(
            ProjectEvent(
                id=uuid4(),
                timestamp=datetime.now(UTC),
                type=event_type,
                workspace_id=workspace_id,
                project_id=project_id,
                resource_type="comment" if task_id is not None else "task",
                resource_id=resource_id,
                task_id=task_id,
            )
        )
