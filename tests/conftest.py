"""Shared pytest fixtures."""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Connection, Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.cache import ResponseCache
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.events import EventPublisher
from app.core.rate_limit import RateLimiter
from app.core.realtime import RealtimeConnections
from app.dependencies.database import get_db
from app.main import create_app


@pytest.fixture
def app() -> FastAPI:
    """Create an isolated application instance for a test."""
    application = create_app()
    application.state.response_cache = ResponseCache(
        get_settings().model_copy(update={"cache_enabled": False})
    )
    application.state.rate_limiter = RateLimiter(
        get_settings().model_copy(update={"rate_limit_enabled": False})
    )
    disabled = get_settings().model_copy(update={"websocket_enabled": False})
    application.state.event_publisher = EventPublisher(disabled)
    application.state.realtime = RealtimeConnections(disabled, SessionLocal)
    return application


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    """Create a client without allowing server exceptions to escape."""
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def redis_client() -> Iterator[Redis]:
    """Use real Redis without clearing any shared keys."""
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.fail(
            "Set TEST_REDIS_URL to the isolated Redis test service; see README.md"
        )
    client = Redis.from_url(
        url, decode_responses=True, socket_timeout=1, socket_connect_timeout=1
    )
    assert client.ping()
    try:
        yield client
    finally:
        client.close()


@pytest.fixture(scope="session")
def test_database_url() -> URL:
    """Require a dedicated PostgreSQL database for integration tests."""
    raw_url = os.environ.get("TEST_DATABASE_URL")
    if not raw_url:
        pytest.fail(
            "Set TEST_DATABASE_URL to a dedicated PostgreSQL database ending in "
            "'_test'; see README.md for the Compose test database command."
        )
    test_url = make_url(raw_url)
    if test_url.get_backend_name() != "postgresql":
        pytest.fail("TEST_DATABASE_URL must use PostgreSQL")
    if not test_url.database or not test_url.database.casefold().endswith("_test"):
        pytest.fail("TEST_DATABASE_URL must target a database ending in '_test'")
    app_url = make_url(get_settings().database_url)
    if (
        test_url.host,
        test_url.port,
        test_url.database,
        test_url.username,
    ) == (
        app_url.host,
        app_url.port,
        app_url.database,
        app_url.username,
    ):
        pytest.fail("TEST_DATABASE_URL must be separate from DATABASE_URL")
    return test_url


@pytest.fixture(scope="session")
def test_engine(test_database_url: URL) -> Iterator[Engine]:
    """Apply Alembic migrations and provide the isolated test engine."""
    engine = create_engine(test_database_url, pool_pre_ping=True)
    alembic_config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    alembic_config.attributes["database_url"] = test_database_url.render_as_string(
        hide_password=False
    )
    command.upgrade(alembic_config, "head")
    yield engine
    engine.dispose()


@pytest.fixture
def test_connection(test_engine: Engine) -> Iterator[Connection]:
    """Keep all test requests inside one rollback-only database transaction."""
    connection = test_engine.connect()
    transaction = connection.begin()
    try:
        yield connection
    finally:
        if transaction.is_active:
            transaction.rollback()
        connection.close()


@pytest.fixture
def db_session(test_connection: Connection) -> Iterator[Session]:
    """Provide a session bound to the isolated transaction."""
    test_session_factory = sessionmaker(
        bind=test_connection,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    session = test_session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def auth_client(app: FastAPI, test_connection: Connection) -> Iterator[TestClient]:
    """Use a fresh SQLAlchemy session for each request in the test transaction."""

    def override_get_db() -> Iterator[Session]:
        test_session_factory = sessionmaker(
            bind=test_connection,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        with test_session_factory() as session:
            session.info["response_cache"] = app.state.response_cache
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db, None)
