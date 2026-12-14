"""Gestor asincrono de aprobaciones interactivas para diffs y comandos de terminal."""

from __future__ import annotations

import asyncio
from typing import Any


class ApprovalManager:
    """Coordina futures pendientes entre el loop del agente y los endpoints de decision."""

    def __init__(self) -> None:
        self._pending: dict[str, tuple[asyncio.Future[bool], str | None]] = {}
        self._pending_questions: dict[
            str,
            tuple[asyncio.Future[dict[str, object] | None], str | None, dict[str, Any] | None],
        ] = {}

    def _create_future(self, key: str, session_id: str | None = None) -> asyncio.Future[bool]:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending[key] = (fut, session_id)
        return fut

    async def wait_for_diff(
        self,
        diff_id: str,
        timeout_s: float = 600.0,
        session_id: str | None = None,
    ) -> bool:
        key = f"diff:{diff_id}"
        fut = self._create_future(key, session_id=session_id)
        try:
            return await asyncio.wait_for(fut, timeout=timeout_s)
        except asyncio.TimeoutError:
            return False
        finally:
            self._pending.pop(key, None)

    async def wait_for_command(
        self,
        approval_id: str,
        timeout_s: float = 600.0,
        session_id: str | None = None,
    ) -> bool:
        key = f"cmd:{approval_id}"
        fut = self._create_future(key, session_id=session_id)
        try:
            return await asyncio.wait_for(fut, timeout=timeout_s)
        except asyncio.TimeoutError:
            return False
        finally:
            self._pending.pop(key, None)

    def resolve_diff(self, diff_id: str, approved: bool) -> bool:
        entry = self._pending.get(f"diff:{diff_id}")
        fut = entry[0] if entry else None
        if fut and not fut.done():
            fut.set_result(approved)
            return True
        return False

    def resolve_command(self, approval_id: str, approved: bool) -> bool:
        entry = self._pending.get(f"cmd:{approval_id}")
        fut = entry[0] if entry else None
        if fut and not fut.done():
            fut.set_result(approved)
            return True
        return False

    async def wait_for_question(
        self,
        question_id: str,
        timeout_s: float = 900.0,
        session_id: str | None = None,
        question_payload: dict[str, Any] | None = None,
    ) -> dict[str, object] | None:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, object] | None] = loop.create_future()
        self._pending_questions[question_id] = (fut, session_id, question_payload)
        try:
            return await asyncio.wait_for(fut, timeout=timeout_s)
        except asyncio.TimeoutError:
            return None
        finally:
            self._pending_questions.pop(question_id, None)

    def get_pending_question(self, session_id: str) -> dict[str, Any] | None:
        """Devuelve el payload de la pregunta interactiva activa para `session_id`, si existe."""
        for fut, sid, payload in list(self._pending_questions.values()):
            if sid == session_id and not fut.done() and payload is not None:
                return payload
        return None

    def has_pending_question(self, session_id: str) -> bool:
        """Indica si `session_id` esta esperando respuesta a una pregunta interactiva."""
        return any(sid == session_id and not fut.done() for fut, sid, _ in list(self._pending_questions.values()))

    def resolve_question(
        self, question_id: str, payload: dict[str, object] | None
    ) -> bool:
        entry = self._pending_questions.get(question_id)
        fut = entry[0] if entry else None
        if fut and not fut.done():
            fut.set_result(payload)
            return True
        return False

    def cancel_session(self, session_id: str) -> None:
        """Cancela unicamente las aprobaciones y preguntas vinculadas a `session_id`."""
        for key, (fut, sid) in list(self._pending.items()):
            if sid == session_id:
                if not fut.done():
                    fut.set_result(False)
                self._pending.pop(key, None)
        for qid, (qfut, sid, _payload) in list(self._pending_questions.items()):
            if sid == session_id:
                if not qfut.done():
                    qfut.set_result(None)
                self._pending_questions.pop(qid, None)

    def cancel_all(self) -> None:
        for fut, _sid in list(self._pending.values()):
            if not fut.done():
                fut.set_result(False)
        self._pending.clear()
        for qfut, _sid, _payload in list(self._pending_questions.values()):
            if not qfut.done():
                qfut.set_result(None)
        self._pending_questions.clear()
