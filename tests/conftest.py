"""Shared pytest fixtures."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def app() -> FastAPI:
    """Create an isolated application instance for a test."""
    return create_app()


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    """Create a client without allowing server exceptions to escape."""
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
