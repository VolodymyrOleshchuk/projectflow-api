"""Registration, login, refresh, and logout routes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.api.v1.responses import error_responses
from app.dependencies.database import get_db
from app.dependencies.rate_limit import rate_limit
from app.schemas.auth import (
    LoginRequest,
    LogoutResponse,
    RefreshTokenRequest,
    RegisterRequest,
    TokenResponse,
)
from app.schemas.user import UserResponse
from app.services.auth import AuthService

router = APIRouter(prefix="/auth")


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(409, 422, 429, 500),
    dependencies=[Depends(rate_limit("register"))],
)
def register(
    request: RegisterRequest,
    db: Annotated[Session, Depends(get_db)],
) -> UserResponse:
    """Register a new user account."""
    return UserResponse.model_validate(AuthService(db).register(request))


@router.post(
    "/login",
    response_model=TokenResponse,
    responses=error_responses(401, 422, 429, 500),
    dependencies=[Depends(rate_limit("login"))],
)
def login(
    request: LoginRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    """Exchange valid credentials for access and refresh tokens."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return AuthService(db).login(request)


@router.post(
    "/refresh",
    response_model=TokenResponse,
    responses=error_responses(401, 422, 429, 500),
    dependencies=[Depends(rate_limit("refresh"))],
)
def refresh(
    request: RefreshTokenRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    """Rotate a refresh token; reuse revokes the affected login family."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return AuthService(db).refresh(request.refresh_token)


@router.post(
    "/logout",
    response_model=LogoutResponse,
    responses=error_responses(422, 500),
)
def logout(
    request: RefreshTokenRequest,
    db: Annotated[Session, Depends(get_db)],
) -> LogoutResponse:
    """Revoke the supplied refresh session; access tokens keep their current life."""
    AuthService(db).logout(request.refresh_token)
    return LogoutResponse()
