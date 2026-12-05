"""In-process pub/sub for Server-Sent Events streams."""
from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Callable


class Broadcaster:
    def __init__(self) -> None:
        self._subs: set[asyncio.Queue] = set()

    def publish(self, event: dict[str, Any]) -> None:
        for q in list(self._subs):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    async def subscribe(self, match: Callable[[dict], bool] | None = None, heartbeat: float = 15.0) -> AsyncIterator[dict[str, Any]]:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._subs.add(q)
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), heartbeat)
                except asyncio.TimeoutError:
                    yield {"type": "ping"}
                    continue
                if match is None or match(ev):
                    yield ev
        finally:
            self._subs.discard(q)


def sse_format(ev: dict[str, Any]) -> dict[str, str]:
    return {"event": ev.get("type", "message"), "data": json.dumps(ev, ensure_ascii=False, default=str)}
