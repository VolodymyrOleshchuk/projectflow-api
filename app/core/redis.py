"""Shared bounded connection configuration for optional Redis components."""

from redis import ConnectionPool, Redis
from redis.asyncio import ConnectionPool as AsyncConnectionPool
from redis.asyncio import Redis as AsyncRedis
from redis.asyncio.retry import Retry as AsyncRetry
from redis.backoff import NoBackoff
from redis.retry import Retry


def create_redis_client(url: str) -> Redis:
    """Return a client owning its pool; callers close it during shutdown."""
    pool = ConnectionPool.from_url(url, protocol=2)
    # URL query options must not override the application's time bounds.
    pool.connection_kwargs.update(
        decode_responses=True,
        socket_connect_timeout=0.2,
        socket_timeout=0.2,
        retry=Retry(NoBackoff(), 0),
        protocol=2,
    )
    pool.max_connections = 20
    return Redis.from_pool(pool)


def create_async_redis_client(url: str) -> AsyncRedis:
    """Bound connection/command timeouts; Pub/Sub reads wait asynchronously."""
    pool = AsyncConnectionPool.from_url(url, protocol=2)
    pool.connection_kwargs.update(
        decode_responses=False,
        socket_connect_timeout=0.2,
        socket_timeout=0.2,
        retry=AsyncRetry(NoBackoff(), 0),
        protocol=2,
    )
    pool.max_connections = 100
    return AsyncRedis.from_pool(pool)
