"""WebSocket hub: broadcast new readings to live map clients."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import WebSocket


class SurveyHub:
    def __init__(self) -> None:
        self._rooms: dict[int, set[WebSocket]] = {}
        self._lock = asyncio.Lock()

    async def connect(self, survey_id: int, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._rooms.setdefault(survey_id, set()).add(ws)

    async def disconnect(self, survey_id: int, ws: WebSocket) -> None:
        async with self._lock:
            room = self._rooms.get(survey_id)
            if not room:
                return
            room.discard(ws)
            if not room:
                self._rooms.pop(survey_id, None)

    async def broadcast(self, survey_id: int, payload: dict[str, Any]) -> None:
        async with self._lock:
            room = list(self._rooms.get(survey_id, set()))
        dead: list[WebSocket] = []
        text = json.dumps(payload)
        for ws in room:
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            await self.disconnect(survey_id, ws)


hub = SurveyHub()
_loop: asyncio.AbstractEventLoop | None = None


def set_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _loop
    _loop = loop


def broadcast_threadsafe(survey_id: int, payload: dict[str, Any]) -> None:
    if _loop is None:
        return
    fut = asyncio.run_coroutine_threadsafe(hub.broadcast(survey_id, payload), _loop)
    try:
        fut.result(timeout=3)
    except Exception:
        pass
