"""Bounded, receive-only project subscriptions using asynchronous Redis Pub/Sub."""

import asyncio
import json
import logging
from contextlib import suppress
from uuid import UUID

from anyio import CancelScope
from fastapi import WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from redis.asyncio.client import PubSub
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from app.core.config import Settings
from app.core.events import project_channel
from app.core.redis import create_async_redis_client
from app.schemas.realtime import ProjectEvent
from app.services.realtime import check_project_subscription

logger = logging.getLogger(__name__)
MAX_MESSAGE_BYTES = 8192
SEND_TIMEOUT_SECONDS = 2


class ClientMessageError(Exception):
    """A protocol violation with a safe WebSocket close code."""

    def __init__(self, code: int = 1008) -> None:
        self.code = code


async def receive_text(websocket: WebSocket) -> str:
    message = await websocket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", 1000))
    text = message.get("text")
    if text is None:
        raise ClientMessageError()
    if len(text.encode("utf-8")) > MAX_MESSAGE_BYTES:
        raise ClientMessageError(1009)
    return text


class RealtimeConnections:
    """One subscription and three supervised coroutines per authorized client."""

    def __init__(self, settings: Settings, factory: sessionmaker[Session]) -> None:
        self.settings = settings
        self.factory = factory
        self.client = None
        self.stopping = asyncio.Event()
        self.connections: dict[asyncio.Future, asyncio.Task] = {}

    async def start(self) -> None:
        if self.settings.websocket_enabled:
            try:
                self.client = create_async_redis_client(self.settings.redis_url)
            except (RedisError, ValueError, UnicodeError):
                logger.warning("Real-time subscriptions unavailable")

    async def close(self) -> None:
        self.stopping.set()
        if self.connections:
            _, pending = await asyncio.wait(list(self.connections), timeout=3)
            for finished in pending:
                task = self.connections.get(finished)
                if task is not None:
                    task.cancel()
            if pending:
                await asyncio.wait(pending, timeout=3)
        if self.client is not None:
            try:
                await self.client.aclose()
            except (RedisError, OSError):
                logger.warning("Real-time subscriber cleanup failed")
            finally:
                self.client = None

    async def check(self, token: str, workspace_id: UUID, project_id: UUID):
        return await run_in_threadpool(
            check_project_subscription,
            self.factory,
            self.settings,
            token,
            workspace_id,
            project_id,
        )

    async def handle(
        self, websocket: WebSocket, workspace_id: UUID, project_id: UUID
    ) -> None:
        finished = asyncio.get_running_loop().create_future()
        self.connections[finished] = asyncio.current_task()
        try:
            await self._handle(websocket, workspace_id, project_id)
        finally:
            self.connections.pop(finished, None)
            finished.set_result(None)

    async def _handle(
        self, websocket: WebSocket, workspace_id: UUID, project_id: UUID
    ) -> None:
        pubsub = None
        tasks: list[asyncio.Task] = []
        code = 1000
        try:
            await websocket.accept()
            if not self.settings.websocket_enabled or websocket.query_params:
                raise ClientMessageError()
            if self.stopping.is_set():
                raise ClientMessageError(1001)
            token = await self.authenticate(websocket)
            code = await self.check(token, workspace_id, project_id)
            if code is not None:
                return
            if self.client is None:
                raise ClientMessageError(1013)
            channel = project_channel(workspace_id, project_id)
            pubsub = self.client.pubsub()
            await asyncio.wait_for(pubsub.subscribe(channel), timeout=1)
            # Confirm the subscription before telling the client it can use REST.
            confirmation = await asyncio.wait_for(
                pubsub.get_message(timeout=None), timeout=1
            )
            if confirmation is None or confirmation["type"] != "subscribe":
                raise ClientMessageError(1013)
            code = await self.check(token, workspace_id, project_id)
            if code is not None:
                return
            await self.send(websocket, {"type": "ready"})
            tasks = [
                asyncio.create_task(self.reject_client_messages(websocket)),
                asyncio.create_task(
                    self.deliver(websocket, pubsub, token, workspace_id, project_id)
                ),
                asyncio.create_task(self.watch_access(token, workspace_id, project_id)),
            ]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            code = next(iter(done)).result()
        except ClientMessageError as exc:
            code = exc.code
        except (RedisError, SQLAlchemyError, TimeoutError, UnicodeError):
            logger.warning("Real-time connection unavailable")
            code = 1013
        except (WebSocketDisconnect, OSError):
            code = 1000
        finally:
            # ASGI shutdown/disconnect cancellation must still release Pub/Sub.
            with CancelScope(shield=True):
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                if pubsub is not None:
                    with suppress(RedisError, OSError):
                        await pubsub.aclose()
                with suppress(WebSocketDisconnect, RuntimeError, OSError, TimeoutError):
                    await asyncio.wait_for(
                        websocket.close(code=code or 1000), timeout=2
                    )

    async def authenticate(self, websocket: WebSocket) -> str:
        header = websocket.headers.get("authorization")
        if header is not None:
            parts = header.split()
            if len(parts) != 2 or parts[0].lower() != "bearer" or len(header) > 8192:
                raise ClientMessageError(4401)
            return parts[1]
        try:
            text = await asyncio.wait_for(
                receive_text(websocket),
                timeout=self.settings.websocket_auth_timeout_seconds,
            )
        except TimeoutError:
            raise ClientMessageError(4401) from None
        try:
            message = json.loads(text)
        except (ValueError, RecursionError):
            raise ClientMessageError() from None
        if (
            not isinstance(message, dict)
            or set(message) != {"type", "access_token"}
            or message["type"] != "auth"
            or not isinstance(message["access_token"], str)
        ):
            raise ClientMessageError()
        return message["access_token"]

    @staticmethod
    async def send(websocket: WebSocket, message: dict) -> None:
        await asyncio.wait_for(
            websocket.send_json(message), timeout=SEND_TIMEOUT_SECONDS
        )

    @staticmethod
    async def reject_client_messages(websocket: WebSocket) -> int:
        # No application messages, including mutations or replacement tokens.
        await receive_text(websocket)
        return 1008

    async def deliver(
        self,
        websocket: WebSocket,
        pubsub: PubSub,
        token: str,
        workspace_id: UUID,
        project_id: UUID,
    ) -> int:
        async for message in pubsub.listen():
            if message["type"] != "message":
                continue
            payload = message["data"]
            try:
                if len(payload) > MAX_MESSAGE_BYTES:
                    raise ValueError("Oversized event")
                event = ProjectEvent.model_validate_json(payload)
                if event.workspace_id != workspace_id or event.project_id != project_id:
                    raise ValueError("Mismatched scope")
            except (ValidationError, ValueError, TypeError):
                logger.warning("Invalid real-time event ignored")
                continue
            code = await self.check(token, workspace_id, project_id)
            if code is not None:
                return code
            await self.send(websocket, event.model_dump(mode="json", exclude_none=True))
        return 1013

    async def watch_access(
        self, token: str, workspace_id: UUID, project_id: UUID
    ) -> int:
        while True:
            try:
                await asyncio.wait_for(
                    self.stopping.wait(),
                    timeout=self.settings.websocket_access_check_interval_seconds,
                )
                return 1001
            except TimeoutError:
                code = await self.check(token, workspace_id, project_id)
                if code is not None:
                    return code
                # Detect an idle broken Redis connection without busy polling.
                await self.client.ping()
