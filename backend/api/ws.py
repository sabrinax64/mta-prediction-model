"""Broadcasts the latest state object to every connected browser.

Push-based instead of client polling: the poller calls `broadcast(state)`
once per cycle, and every connected socket gets the same JSON text that
`/api/state` serves. A client that connects between cycles gets the latest
state immediately so it can render without waiting.
"""
from __future__ import annotations

import json
import logging
from typing import Optional, Set

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class ConnectionManager:
    def __init__(self) -> None:
        self._connections: Set[WebSocket] = set()
        self._latest: Optional[str] = None

    @property
    def client_count(self) -> int:
        return len(self._connections)

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections.add(websocket)
        if self._latest is not None:
            try:
                await websocket.send_text(self._latest)
            except Exception:
                self.disconnect(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.discard(websocket)

    async def broadcast(self, state: dict) -> None:
        payload = json.dumps(state, separators=(",", ":"))
        self._latest = payload
        if not self._connections:
            return
        dead = []
        for ws in list(self._connections):
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


manager = ConnectionManager()
