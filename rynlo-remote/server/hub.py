"""Async WebSocket broadcast hub for streaming LLM events to connected dashboards."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import WebSocket

from .models import LLMEvent, RunRecord
from .store import RunStore

logger = logging.getLogger("rynlo_remote.hub")


class EventHub:
    """Persists incoming LLM events and fans them out to WebSocket subscribers."""

    def __init__(self, store: RunStore) -> None:
        self._store = store
        self._clients: dict[WebSocket, int | None] = {}
        self._lock = asyncio.Lock()

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def connect(self, websocket: WebSocket, expires_at: int | None = None) -> None:
        await websocket.accept()
        async with self._lock:
            self._clients[websocket] = expires_at

    async def disconnect(self, websocket: WebSocket) -> None:
        async with self._lock:
            self._clients.pop(websocket, None)

    async def publish(self, event: LLMEvent) -> RunRecord:
        run = self._store.record_event(event)
        payload = {
            "type": "event",
            "event": event.model_dump(),
            "run": run.model_dump(),
        }
        await self.broadcast(payload)
        return run

    async def broadcast(self, message: dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._clients.items())

        if not targets:
            return

        now = time.time()

        async def _send(ws: WebSocket, expires_at: int | None) -> WebSocket | None:
            if expires_at is not None and now >= expires_at:
                try:
                    await ws.close(code=4401, reason="Session expired")
                except Exception:
                    pass
                return ws
            try:
                await ws.send_json(message)
                return None
            except Exception:
                return ws

        results = await asyncio.gather(
            *(_send(ws, exp) for ws, exp in targets), return_exceptions=False
        )
        stale = [ws for ws in results if ws is not None]
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.pop(ws, None)
            logger.debug("Pruned %d disconnected or expired WebSocket client(s)", len(stale))
