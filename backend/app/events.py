from __future__ import annotations

import asyncio
import uuid
from typing import Any

from .storage.repository import utc_now

SUBSCRIBER_QUEUE = 1000


class EventHub:
    """Fan-out of server events. Slow subscribers are disconnected (they reconnect and resnapshot)."""

    def __init__(self) -> None:
        self.instance_id = str(uuid.uuid4())
        self.seq = 0
        self._subscribers: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=SUBSCRIBER_QUEUE)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def envelope(self, type_: str, session_id: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        self.seq += 1
        return {"v": 1, "backend_instance_id": self.instance_id, "seq": self.seq, "type": type_,
                "session_id": session_id, "at": utc_now(), "payload": payload}

    def emit(self, type_: str, session_id: str | None, payload: dict[str, Any]) -> None:
        event = self.envelope(type_, session_id, payload)
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                self._subscribers.discard(q)
                try:
                    q.put_nowait(None)  # signal disconnect
                except asyncio.QueueFull:
                    q.get_nowait()
                    q.put_nowait(None)
