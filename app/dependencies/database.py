"""FastAPI dependency for request-scoped synchronous database sessions."""

from collections.abc import Generator

from fastapi import Request
from sqlalchemy.orm import Session

from app.core.database import SessionLocal


def get_db(request: Request) -> Generator[Session, None, None]:
    """Yield a session and always close it after the request."""
    db = SessionLocal()
    db.info["response_cache"] = request.app.state.response_cache
    db.info["event_publisher"] = request.app.state.event_publisher
    try:
        yield db
    finally:
        db.close()
