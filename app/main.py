"""FastAPI application factory and application entry point."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from app.api.v1.router import api_router
from app.core.cache import ResponseCache
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.events import EventPublisher
from app.core.exceptions import (
    ApplicationError,
    application_error_handler,
    http_exception_handler,
    request_validation_exception_handler,
    unexpected_exception_handler,
)
from app.core.logging import configure_logging
from app.core.rate_limit import RateLimiter
from app.core.realtime import RealtimeConnections

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    """Create and configure the ProjectFlow API application."""
    settings = get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        logger.info("Starting %s", settings.app_name)
        await run_in_threadpool(application.state.response_cache.start)
        await run_in_threadpool(application.state.rate_limiter.start)
        await run_in_threadpool(application.state.event_publisher.start)
        await application.state.realtime.start()
        try:
            yield
        finally:
            await application.state.realtime.close()
            await run_in_threadpool(application.state.event_publisher.close)
            await run_in_threadpool(application.state.rate_limiter.close)
            await run_in_threadpool(application.state.response_cache.close)
            logger.info("Shutting down %s", settings.app_name)

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        debug=settings.debug,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    app.include_router(api_router, prefix="/api/v1")
    app.state.response_cache = ResponseCache(settings)
    app.state.rate_limiter = RateLimiter(settings)
    app.state.event_publisher = EventPublisher(settings)
    app.state.realtime = RealtimeConnections(settings, SessionLocal)

    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(
        RequestValidationError, request_validation_exception_handler
    )
    app.add_exception_handler(ApplicationError, application_error_handler)
    app.add_exception_handler(Exception, unexpected_exception_handler)

    @app.middleware("http")
    async def safely_handle_unexpected_errors(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        try:
            return await call_next(request)
        except Exception as exc:
            return await unexpected_exception_handler(request, exc)

    return app


app = create_app()
