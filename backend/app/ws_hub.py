"""Difusion de eventos de sesion a clientes WebSocket suscritos."""

from __future__ import annotations

from typing import Any

from fastapi import WebSocket


class WebSocketHub:
    """Difunde eventos de sesion a todos los clientes WebSocket suscritos."""

    def __init__(self) -> None:
        self._connections: dict[str, set[WebSocket]] = {}

    async def connect(self, session_id: str, ws: WebSocket) -> None:
        await ws.accept()
        self._connections.setdefault(session_id, set()).add(ws)

    def disconnect(self, session_id: str, ws: WebSocket) -> None:
        conns = self._connections.get(session_id)
        if conns:
            conns.discard(ws)
            if not conns:
                self._connections.pop(session_id, None)

    async def broadcast(self, session_id: str, payload: dict[str, Any]) -> None:
        if "session_id" not in payload:
            payload = {**payload, "session_id": session_id}
        conns = list(self._connections.get(session_id, ()))
        for ws in conns:
            try:
                await ws.send_json(payload)
            except Exception:
                self.disconnect(session_id, ws)