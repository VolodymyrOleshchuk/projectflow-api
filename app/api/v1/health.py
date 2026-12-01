"""Health and dependency readiness endpoints."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.dependencies.database import get_db
from app.schemas.common import HealthResponse

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """Report that the API process is running."""
    return HealthResponse(status="ok")


@router.get("/ready", response_model=HealthResponse)
def readiness(db: Annotated[Session, Depends(get_db)]) -> HealthResponse:
    """Report readiness only when PostgreSQL accepts a simple query."""
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.warning("Database readiness check failed")
        raise HTTPException(
            status_code=503,
            detail="Service is not ready",
        ) from None
    return HealthResponse(status="ok")
