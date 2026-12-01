"""Authenticated user profile and password routes."""

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.v1.responses import error_responses
from app.dependencies.auth import get_current_active_user
from app.dependencies.database import get_db
from app.models.user import User
from app.schemas.user import (
    ChangePasswordRequest,
    PasswordChangeResponse,
    UserProfileUpdate,
    UserResponse,
)
from app.services.user import UserService

router = APIRouter(prefix="/users")
CurrentUser = Annotated[User, Depends(get_current_active_user)]
DatabaseSession = Annotated[Session, Depends(get_db)]


@router.get(
    "/me",
    response_model=UserResponse,
    responses=error_responses(401, 404, 422, 500),
)
def get_me(current_user: CurrentUser, db: DatabaseSession) -> UserResponse:
    """Return the authenticated user's safe profile."""
    return UserResponse.model_validate(UserService(db).get_profile(current_user.id))


@router.patch(
    "/me",
    response_model=UserResponse,
    responses=error_responses(400, 401, 404, 409, 422, 500),
)
def update_me(
    update: UserProfileUpdate,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> UserResponse:
    """Update the authenticated user's email or display name."""
    user = UserService(db).update_profile(current_user.id, update)
    return UserResponse.model_validate(user)


@router.post(
    "/me/change-password",
    response_model=PasswordChangeResponse,
    status_code=status.HTTP_200_OK,
    responses=error_responses(400, 401, 404, 422, 500),
)
def change_password(
    request: ChangePasswordRequest,
    current_user: CurrentUser,
    db: DatabaseSession,
) -> PasswordChangeResponse:
    """Change the account password and revoke existing access tokens."""
    UserService(db).change_password(current_user.id, request)
    return PasswordChangeResponse()
