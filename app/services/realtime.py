"""Short-lived database authorization for receive-only WebSocket connections."""

from uuid import UUID

import jwt
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.security import decode_access_token
from app.repositories.project import ProjectRepository
from app.repositories.user import UserRepository
from app.repositories.workspace_member import WorkspaceMemberRepository


def check_project_subscription(
    factory: sessionmaker[Session],
    settings: Settings,
    token: str,
    workspace_id: UUID,
    project_id: UUID,
) -> int | None:
    """Return a safe close code or None, without retaining a session or ORM user."""
    try:
        user_id, version = decode_access_token(token, settings)
    except (jwt.PyJWTError, ValueError, TypeError):
        return 4401
    with factory() as session, session.begin():
        user = UserRepository(session).get_by_id(user_id)
        if user is None or not user.is_active or user.token_version != version:
            return 4401
        if WorkspaceMemberRepository(session).get(workspace_id, user_id) is None:
            return 4403
        if (
            ProjectRepository(session).get_accessible(workspace_id, project_id, user_id)
            is None
        ):
            return 4403
    return None
