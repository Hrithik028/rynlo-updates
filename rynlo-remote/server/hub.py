"""Async WebSocket broadcast hub for streaming LLM events to connected dashboards."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import WebSocket

from .models import LLMEvent, RunRecord
from .store import RunStore

logger = logging.getLogger("rynlo_remote.hub")


class EventHub:
    """Persists incoming LLM events and fans them out to WebSocket subscribers."""

    def __init__(self, store: RunStore) -> None:
        self._store = store
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        async with self._lock:
            self._clients.add(websocket)

    async def disconnect(self, websocket: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(websocket)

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
            targets = list(self._clients)

        if not targets:
            return

        async def _send(ws: WebSocket) -> WebSocket | None:
            try:
                await ws.send_json(message)
                return None
            except Exception:
                return ws

        results = await asyncio.gather(*(_send(ws) for ws in targets), return_exceptions=False)
        stale = [ws for ws in results if ws is not None]
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.discard(ws)
            logger.debug("Pruned %d disconnected WebSocket client(s)", len(stale))
