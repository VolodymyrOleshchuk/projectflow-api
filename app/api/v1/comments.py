"""Workspace-, project-, and task-scoped comment routes."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.v1.responses import error_responses
from app.dependencies.database import get_db
from app.dependencies.permissions import require_workspace_member
from app.models.comment import Comment
from app.models.user import User
from app.models.workspace_member import WorkspaceMember
from app.schemas.comment import (
    CommentAuthorSummary,
    CommentCreate,
    CommentDeleteResponse,
    CommentPage,
    CommentResponse,
    CommentUpdate,
)
from app.services.comment import CommentService

router = APIRouter(
    prefix=(
        "/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}/comments"
    ),
)
DatabaseSession = Annotated[Session, Depends(get_db)]
WorkspaceMemberAccess = Annotated[
    WorkspaceMember,
    Depends(require_workspace_member),
]


def _comment_response(comment: Comment, author: User) -> CommentResponse:
    """Serialize a comment with only its author's public ID and name."""
    return CommentResponse(
        id=comment.id,
        task_id=comment.task_id,
        author_id=comment.author_id,
        content=comment.content,
        created_at=comment.created_at,
        updated_at=comment.updated_at,
        author=CommentAuthorSummary(
            id=author.id,
            full_name=author.full_name,
        ),
    )


@router.post(
    "",
    response_model=CommentResponse,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(401, 404, 422, 500),
)
def create_comment(
    workspace_id: UUID,
    project_id: UUID,
    task_id: UUID,
    request: CommentCreate,
    actor: WorkspaceMemberAccess,
    db: DatabaseSession,
) -> CommentResponse:
    """Create a comment with the authenticated user as its immutable author."""
    comment, author = CommentService(db).create(
        workspace_id,
        project_id,
        task_id,
        actor.user_id,
        request.content,
    )
    return _comment_response(comment, author)


@router.get(
    "",
    response_model=CommentPage,
    responses=error_responses(401, 404, 422, 500),
)
def list_comments(
    workspace_id: UUID,
    project_id: UUID,
    task_id: UUID,
    actor: WorkspaceMemberAccess,
    db: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CommentPage:
    """List comments only for a currently accessible parent task."""
    items, total = CommentService(db).list_for_user(
        workspace_id,
        project_id,
        task_id,
        actor.user_id,
        limit=limit,
        offset=offset,
    )
    return CommentPage(
        items=[_comment_response(comment, author) for comment, author in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.patch(
    "/{comment_id}",
    response_model=CommentResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def update_comment(
    workspace_id: UUID,
    project_id: UUID,
    task_id: UUID,
    comment_id: UUID,
    request: CommentUpdate,
    actor: WorkspaceMemberAccess,
    db: DatabaseSession,
) -> CommentResponse:
    """Edit a comment only when the caller is its original author."""
    comment, author = CommentService(db).update(
        workspace_id,
        project_id,
        task_id,
        comment_id,
        actor.user_id,
        request.content,
    )
    return _comment_response(comment, author)


@router.delete(
    "/{comment_id}",
    response_model=CommentDeleteResponse,
    responses=error_responses(401, 403, 404, 422, 500),
)
def delete_comment(
    workspace_id: UUID,
    project_id: UUID,
    task_id: UUID,
    comment_id: UUID,
    actor: WorkspaceMemberAccess,
    db: DatabaseSession,
) -> CommentDeleteResponse:
    """Delete an author's comment without deleting its parent or author."""
    CommentService(db).delete(
        workspace_id,
        project_id,
        task_id,
        comment_id,
        actor.user_id,
    )
    return CommentDeleteResponse()
