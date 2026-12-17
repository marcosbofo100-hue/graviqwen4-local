"""Mixin de compactacion de contexto: estimacion de tokens del prompt,
compactacion incremental del historial y cierre de turnos interrumpidos."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Awaitable, Callable

from .agent_context import (
    _estimate_message_tokens,
    _estimate_payload_tokens,
    _fit_messages_to_context,
    _truncate_middle,
)
from .llm_client import ContextSizeExceededError


class CompactionMixin:
    """Compactacion de contexto y finalizacion de turnos interrumpidos."""

    def _estimate_session_prompt_tokens(
        self,
        *,
        history: list[dict[str, Any]],
        llm_messages: list[dict[str, Any]],
        last_prompt_tokens: int,
        last_usage_history_len: int,
        tools: list[dict[str, Any]] | None,
    ) -> int:
        """Estima tokens reales combinando el ultimo prompt_tokens medido y los mensajes nuevos."""
        payload_est = _estimate_payload_tokens(llm_messages, tools)
        if last_prompt_tokens > 0 and last_usage_history_len <= len(history):
            delta = sum(_estimate_message_tokens(m) for m in history[last_usage_history_len:])
            return max(payload_est, last_prompt_tokens + delta)
        return payload_est

    async def _maybe_compact(
        self,
        *,
        session: dict[str, Any],
        last_prompt_tokens: int,
        emit_event: Callable[[dict[str, Any]], Awaitable[None]],
        force: bool = False,
        keep_recent: int | None = None,
        cancel_ev: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        threshold = int(self.settings.compaction_threshold * self.settings.ctx_size)
        if not force and last_prompt_tokens < threshold:
            return session

        history = self.storage.list_messages(session["id"])
        min_history = 4 if force else 8
        if len(history) <= min_history:
            return session

        eff_keep = keep_recent if keep_recent is not None else min(10, max(4, len(history) // 3))
        cutoff_idx = max(0, len(history) - eff_keep)
        while cutoff_idx > 0 and history[cutoff_idx]["role"] == "tool":
            cutoff_idx -= 1

        prev_rowid = int(session.get("compacted_before_rowid") or 0)
        prev_start = (
            next((i for i, m in enumerate(history) if int(m.get("_rowid") or 0) >= prev_rowid), 0)
            if prev_rowid > 0
            else 0
        )
        if cutoff_idx <= prev_start and force and eff_keep > 2:
            cutoff_idx = max(0, len(history) - 2)
            while cutoff_idx > 0 and history[cutoff_idx]["role"] == "tool":
                cutoff_idx -= 1
        if cutoff_idx <= 0 or cutoff_idx <= prev_start:
            return session

        older = history[prev_start:cutoff_idx]
        if not older:
            return session

        cutoff_rowid = int(history[cutoff_idx].get("_rowid") or 0)
        transcript_lines: list[str] = []
        prev_summary = (session.get("compacted_summary") or "").strip()
        if prev_summary:
            transcript_lines.append(f"RESUMEN PREVIO:\n{prev_summary[:2000]}\n\nNUEVOS MENSAJES:")
        older_att_ids = [aid for m in older for aid in (m.get("attachments") or []) if aid]
        older_att_meta = self.storage.get_attachments_metadata(older_att_ids) if older_att_ids else {}
        for m in older:
            txt = _truncate_middle(m.get("content") or "", 3200)
            if m.get("attachments"):
                att_labels = [
                    self._format_attachment_ref(older_att_meta[aid]) if aid in older_att_meta else f"attachment_id='{aid}'"
                    for aid in m["attachments"]
                ]
                txt += f" [adjuntos: {'; '.join(att_labels)}]"
            if m.get("tool_calls"):
                txt += f" [tool_calls: {[t['function']['name'] for t in m['tool_calls']]}]"
            transcript_lines.append(f"{m['role'].upper()}: {txt}")

        active_steps = [
            s
            for s in (session.get("steps") or [])
            if isinstance(s, dict) and str(s.get("title") or "").strip()
        ]
        checklist_block = ""
        if active_steps:
            checklist_block = "\n".join(
                f"{idx}. [{str(s.get('status') or 'pending')}] {str(s.get('title') or '').strip()}"
                for idx, s in enumerate(active_steps, start=1)
            )
            transcript_lines.append(f"CHECKLIST ACTIVO DEL TURNO (update_steps):\n{checklist_block}")

        header = (
            "Resume de forma tecnica y estructurada el progreso previo de esta sesion de ingenieria SIN perder detalles verificados. "
            "Incluye secciones claras para: (1) Archivos leidos/modificados con rutas y rangos de lineas, "
            "(2) Hallazgos tecnicos, errores observados y metricas exactas, (3) Decisiones y restricciones vigentes, "
            "(4) Checklist de pendientes:\n\n"
        )
        max_summary_chars = max(2500, int(self.settings.ctx_size * 1.6))
        joined = "\n".join(transcript_lines)
        if len(header) + len(joined) > max_summary_chars:
            avail = max(400, max_summary_chars - len(header) - 80)
            joined = "...[inicio omitido por tamano]...\n" + joined[-avail:]
        summary_prompt = header + joined

        summary_text = ""
        try:
            async with self._inference_turn(cancel_ev):
                async for ev in self.llama.stream_chat(
                    messages=[{"role": "user", "content": summary_prompt}],
                    tools=None,
                    reasoning_effort="off",
                    temperature=0.1,
                    max_tokens=2048,
                ):
                    if ev["type"] == "done":
                        summary_text = ev["result"].content.strip()
        except Exception:
            summary_text = ""

        if not summary_text:
            fallback_parts = [prev_summary] if prev_summary else []
            for m in older[-6:]:
                snippet = (m.get("content") or "").strip().replace("\n", " ")[:200]
                if snippet:
                    fallback_parts.append(f"- {m['role']}: {snippet}")
            summary_text = "\n".join(fallback_parts).strip() or "Contexto previo compactado automaticamente."
        if checklist_block:
            summary_text = (
                f"{summary_text}\n\n"
                "[Checklist activo del turno (conserva estos titulos exactos en `update_steps`)]:"
                f"{checklist_block}"
            )

        self.storage.update_session_settings(
            session["id"],
            compacted_summary=summary_text,
            compacted_before_rowid=cutoff_rowid,
        )
        session = self.storage.get_session(session["id"]) or session
        await emit_event({"type": "context_compacted", "summary": summary_text, "prompt_tokens_before": last_prompt_tokens})
        return session

    async def _finalize_interrupted_turn(
        self,
        *,
        session_id: str,
        project_root: Path,
        session: dict[str, Any],
        mode: str,
        reason: str,
        iterations: int,
        emit_event: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> dict[str, Any]:
        """Genera y persiste un resumen final cuando el turno alcanza max_iterations o loop_detected."""
        history = self.storage.list_recent_llm_messages(
            session_id,
            int(session.get("compacted_before_rowid") or 0),
        )
        llm_messages = self._build_llm_messages(
            project_root=project_root,
            session=session,
            history=history,
            mode=mode,
        )
        reason_desc = (
            f"el limite de {iterations} iteraciones"
            if reason == "max_iterations"
            else "un bucle repetitivo de herramientas"
        )
        llm_messages.append(
            {
                "role": "user",
                "content": (
                    f"[AVISO DEL SISTEMA: Se alcanzo {reason_desc}. NO llames a ninguna herramienta. "
                    "Redacta un informe tecnico breve y directo en espanol unicamente con lo completado "
                    "y lo que falto por hacer. NO sugieras prompts de continuacion ni frases como 'Pideme: ...'.]"
                ),
            }
        )

        summary_text = ""
        usage: dict[str, Any] = {}
        try:
            async with self._inference_turn():
                async for ev in self.llama.stream_chat(
                    messages=llm_messages,
                    tools=None,
                    reasoning_effort="off",
                    temperature=0.1,
                    max_tokens=1024,
                ):
                    if ev["type"] == "content_delta":
                        await emit_event(ev)
                    elif ev["type"] == "done":
                        summary_text = ev["result"].content.strip()
                        usage = dict(ev["result"].usage or {})
        except ContextSizeExceededError:
            try:
                trimmed_msgs = _fit_messages_to_context(llm_messages, aggressive=True)
                async with self._inference_turn():
                    async for ev in self.llama.stream_chat(
                        messages=trimmed_msgs,
                        tools=None,
                        reasoning_effort="off",
                        temperature=0.1,
                        max_tokens=512,
                    ):
                        if ev["type"] == "content_delta":
                            await emit_event(ev)
                        elif ev["type"] == "done":
                            summary_text = ev["result"].content.strip()
                            usage = dict(ev["result"].usage or {})
            except Exception:
                summary_text = ""
        except Exception:
            summary_text = ""

        if not summary_text:
            summary_text = f"El turno se detuvo automaticamente al alcanzar {reason_desc}."

        wrap_msg = self.storage.add_message(
            session_id,
            "assistant",
            summary_text,
            usage=usage or None,
        )
        await emit_event({"type": "assistant_message", "message": wrap_msg})
        await emit_event(
            {
                "type": "run_finished",
                "reason": reason,
                "iterations": iterations,
                "usage": usage,
            }
        )
        return {"status": reason, "message": wrap_msg, "iterations": iterations}