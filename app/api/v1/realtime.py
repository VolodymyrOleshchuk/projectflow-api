"""Project-scoped, receive-only WebSocket endpoint."""

from uuid import UUID

from fastapi import APIRouter, WebSocket

router = APIRouter()


@router.websocket("/workspaces/{workspace_id}/projects/{project_id}/ws")
async def project_events(
    websocket: WebSocket, workspace_id: UUID, project_id: UUID
) -> None:
    """Authenticate before subscribing; REST remains the mutation interface."""
    await websocket.app.state.realtime.handle(websocket, workspace_id, project_id)
