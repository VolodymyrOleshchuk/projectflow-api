"""Optional Redis fixed-window counters for authentication abuse protection."""

import hashlib
import logging
from typing import Literal

from redis import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.core.redis import create_redis_client

logger = logging.getLogger(__name__)
AuthEndpoint = Literal["login", "register", "refresh"]

_CHECK_WINDOW = """
local count = redis.call('INCR', KEYS[1])
local ttl = redis.call('PTTL', KEYS[1])
if count == 1 or ttl < 0 then
    redis.call('PEXPIRE', KEYS[1], ARGV[1])
    ttl = tonumber(ARGV[1])
end
return {count, ttl}
"""


class RateLimiter:
    """Separate endpoint/IP windows; Redis errors deliberately fail open."""

    def __init__(
        self, settings: Settings, *, namespace: str = "projectflow:rate-limit:v1"
    ) -> None:
        self.enabled = settings.rate_limit_enabled
        self.url = settings.redis_url
        self.window_seconds = settings.rate_limit_window_seconds
        self.limits = {
            "login": settings.rate_limit_login_requests,
            "register": settings.rate_limit_register_requests,
            "refresh": settings.rate_limit_refresh_requests,
        }
        self.namespace = namespace
        self.client: Redis | None = None

    def start(self) -> None:
        if not self.enabled or self.client is not None:
            return
        try:
            self.client = create_redis_client(self.url)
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

    def key(self, endpoint: AuthEndpoint, address: str) -> str:
        # Store only a digest of the ASGI client address, never request data.
        digest = hashlib.sha256(address.encode()).hexdigest()
        return f"{self.namespace}:{endpoint}:{digest}"

    def check(self, endpoint: AuthEndpoint, address: str) -> None:
        if not self.enabled or self.client is None:
            return
        try:
            count, ttl_ms = self.client.eval(
                _CHECK_WINDOW,
                1,
                self.key(endpoint, address),
                self.window_seconds * 1000,
            )
        except (RedisError, UnicodeError):
            self._unavailable()
            return
        if count > self.limits[endpoint]:
            retry_after = max(1, (ttl_ms + 999) // 1000)
            raise ApplicationError(
                status_code=429,
                code="RATE_LIMIT_EXCEEDED",
                message="Too many requests; try again later",
                headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
            )

    @staticmethod
    def _unavailable() -> None:
        logger.warning("Redis rate limiter unavailable; allowing request")
