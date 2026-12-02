"""Optional synchronous Redis cache for serialized project and task pages."""

import hashlib
import json
import logging
from typing import Literal, TypeVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ValidationError
from redis import ConnectionPool, Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)
Page = TypeVar("Page", bound=BaseModel)


class ResponseCache:
    """Cache aside with random workspace generations and bounded Redis calls."""

    def __init__(
        self, settings: Settings, *, namespace: str = "projectflow:cache:v1"
    ) -> None:
        self.enabled = settings.cache_enabled
        self.url = settings.redis_url
        self.ttl = settings.cache_ttl_seconds
        self.namespace = namespace
        self.client: Redis | None = None

    def start(self) -> None:
        if not self.enabled or self.client is not None:
            return
        try:
            pool = ConnectionPool.from_url(self.url, protocol=2)
            # URL query options must not override the application's time bounds.
            pool.connection_kwargs.update(
                decode_responses=True,
                socket_connect_timeout=0.2,
                socket_timeout=0.2,
                retry=Retry(NoBackoff(), 0),
                protocol=2,
            )
            pool.max_connections = 20
            self.client = Redis.from_pool(pool)
            self.client.ping()
        except (RedisError, ValueError, UnicodeError):
            self._unavailable()

    def close(self) -> None:
        if self.client is not None:
            try:
                self.client.close()
            except (RedisError, UnicodeError):
                self._unavailable()
            finally:
                self.client = None

    def generation_key(self, workspace_id: UUID) -> str:
        return f"{self.namespace}:workspace:{workspace_id}:generation"

    def key(
        self,
        workspace_id: UUID,
        resource: Literal["projects", "tasks"],
        user_id: UUID,
        parameters: dict[str, object],
        *,
        project_id: UUID | None = None,
    ) -> str | None:
        """Capture generation BEFORE the database list query, including on a miss."""
        if self.client is None or not self.enabled:
            return None
        generation_key = self.generation_key(workspace_id)
        try:
            generation = self.client.get(generation_key)
            if generation is None:
                candidate = uuid4().hex
                if self.client.set(generation_key, candidate, nx=True, ex=self.ttl * 2):
                    generation = candidate
                else:
                    generation = self.client.get(generation_key)
            if not generation:
                return None
            serialized = json.dumps(
                parameters, sort_keys=True, separators=(",", ":"), default=str
            )
            digest = hashlib.sha256(serialized.encode()).hexdigest()
            return (
                f"{self.namespace}:workspace:{workspace_id}:{generation}:"
                f"{resource}:{project_id or 'all'}:{user_id}:{digest}"
            )
        except (RedisError, UnicodeError):
            self._unavailable()
            return None

    def get(self, key: str | None, schema: type[Page]) -> Page | None:
        if key is None or self.client is None or not self.enabled:
            return None
        try:
            payload = self.client.get(key)
            if payload is None:
                logger.debug("List cache MISS")
                return None
            page = schema.model_validate_json(payload)
            logger.debug("List cache HIT")
            return page
        except (ValidationError, UnicodeError, ValueError):
            logger.warning("Invalid list cache entry; using PostgreSQL")
            self.discard(key)
            return None
        except RedisError:
            self._unavailable()
            return None

    def put(self, key: str | None, page: BaseModel) -> None:
        """A late fill only writes its captured generation, never the current one."""
        if key is None or self.client is None or not self.enabled:
            return
        try:
            self.client.set(key, page.model_dump_json(), ex=self.ttl)
        except (RedisError, UnicodeError):
            self._unavailable()

    def discard(self, key: str | None) -> None:
        if key is not None and self.client is not None and self.enabled:
            try:
                self.client.delete(key)
            except (RedisError, UnicodeError):
                self._unavailable()

    def invalidate_workspace(self, workspace_id: UUID) -> None:
        """Call only after the service's database transaction commits successfully."""
        if self.client is not None and self.enabled:
            try:
                self.client.set(
                    self.generation_key(workspace_id), uuid4().hex, ex=self.ttl * 2
                )
            except (RedisError, UnicodeError):
                self._unavailable()

    @staticmethod
    def _unavailable() -> None:
        # Never include connection URLs, exception messages, keys, or payloads.
        logger.warning("Redis cache unavailable; using PostgreSQL")


def cache_for_session(session: Session) -> ResponseCache:
    """Direct service callers can omit caching; request sessions use app state."""
    return session.info.get("response_cache", _disabled_cache)


_disabled_cache = ResponseCache(
    get_settings().model_copy(update={"cache_enabled": False})
)
