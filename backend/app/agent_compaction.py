"""Mixin de compactacion de contexto: estimacion de tokens del prompt,
compactacion incremental del historial y cierre de turnos interrumpidos."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from .agent_context import (
    _compute_obsolete_read_tool_ids,
    _estimate_message_tokens,
    _estimate_payload_tokens,
    _fit_messages_to_context,
    _norm_tool_path,
    _stub_obsolete_tool_output,
    _truncate_middle,
    build_system_prefix,
)
from .llm_client import ContextSizeExceededError
from .tools import EXECUTE_TOOLS_SCHEMA, ORCHESTRATOR_TOOLS_SCHEMA, PLAN_TOOLS_SCHEMA


class CompactionMixin:
    """Compactacion de contexto y finalizacion de turnos interrumpidos."""

    async def _resolve_effective_ctx_size(self) -> int:
        """Resuelve la ventana de contexto real del motor activo (Basalt/llama.cpp) con fallback a settings."""
        fallback = int(self.settings.ctx_size)
        getter = getattr(self.llama, "get_runtime_ctx_size", None)
        if callable(getter):
            try:
                val = int(await getter(fallback))
                if val >= 2048:
                    return val
            except Exception:
                pass
        health_fn = getattr(self.llama, "health", None)
        if callable(health_fn):
            try:
                h = await health_fn()
                details = h.get("details") if isinstance(h, dict) and isinstance(h.get("details"), dict) else {}
                raw_ctx = details.get("max_context") or details.get("n_ctx")
                if raw_ctx is not None and int(raw_ctx) >= 2048:
                    return int(raw_ctx)
            except Exception:
                pass
        return fallback

    def _resolve_compaction_threshold(self, effective_ctx_size: int) -> int:
        """Calcula el disparador optimo de compactacion Nivel 2 (ratio acotado por compaction_max_tokens)."""
        ratio_limit = int(self.settings.compaction_threshold * effective_ctx_size)
        cap = int(getattr(self.settings, "compaction_max_tokens", 0) or 0)
        if cap > 0:
            return min(ratio_limit, cap)
        return ratio_limit

    @staticmethod
    def _compute_level1_prune_rowid(
        history: list[dict[str, Any]],
        *,
        keep_recent_tools: int = 6,
        current_prune_rowid: int = 0,
        min_chars: int = 2200,
    ) -> tuple[int, int]:
        """Determina un corte estable (_rowid) para podar salidas antiguas de tools sin romper KV Cache."""
        tool_msgs = [m for m in history if m.get("role") == "tool" and int(m.get("_rowid") or 0) > 0]
        if len(tool_msgs) <= keep_recent_tools:
            return current_prune_rowid, 0
        cutoff_rowid = int(tool_msgs[-keep_recent_tools].get("_rowid") or 0)
        if cutoff_rowid <= current_prune_rowid:
            return current_prune_rowid, 0

        bulky_count = 0
        for m in tool_msgs[:-keep_recent_tools]:
            rid = int(m.get("_rowid") or 0)
            if rid < current_prune_rowid:
                continue
            raw = m.get("content") or ""
            if isinstance(raw, str) and len(raw) > min_chars and '"attachment_id"' not in raw:
                bulky_count += 1
        if bulky_count <= 0:
            return current_prune_rowid, 0
        return cutoff_rowid, bulky_count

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
        effective_ctx_size: int | None = None,
        focus: str = "",
    ) -> dict[str, Any]:
        eff_ctx = int(effective_ctx_size or self.settings.ctx_size)
        threshold = self._resolve_compaction_threshold(eff_ctx)
        if not force and last_prompt_tokens < threshold:
            return session

        history = self.storage.list_messages(session["id"])
        min_history = 2 if force else 8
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
            transcript_lines.append(f"RESUMEN PREVIO:\n{prev_summary[:4000]}\n\nNUEVOS MENSAJES:")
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

        focus_clean = focus.strip()
        focus_block = (
            f"FOCO PRIORITARIO DEL USUARIO (conserva esto con maximo detalle):\n{focus_clean}\n\n"
            if focus_clean
            else ""
        )
        header = (
            focus_block
            + "Resume de forma tecnica, concisa y estructurada (vinetas compactas, sin pegar bloques largos de codigo) "
            "el progreso previo de esta sesion de ingenieria SIN perder detalles verificados. "
            "Incluye 4 secciones claras: (1) Archivos leidos/modificados con rutas y rangos de lineas, "
            "(2) Hallazgos tecnicos, errores observados y metricas exactas, (3) Decisiones y restricciones vigentes, "
            "(4) Checklist de pendientes:\n\n"
        )
        max_summary_chars = max(2500, int(min(eff_ctx, 98304) * 1.6))
        joined = "\n".join(transcript_lines)
        if len(header) + len(joined) > max_summary_chars:
            avail = max(400, max_summary_chars - len(header) - 80)
            joined = "...[inicio omitido por tamano]...\n" + joined[-avail:]
        summary_prompt = header + joined

        summary_max_tokens = int(getattr(self.settings, "compaction_summary_max_tokens", 4096) or 4096)
        if eff_ctx >= 4096:
            summary_max_tokens = min(summary_max_tokens, max(1024, eff_ctx // 4))

        summary_text = ""
        try:
            async with self._inference_turn(cancel_ev):
                async for ev in self.llama.stream_chat(
                    messages=[{"role": "user", "content": summary_prompt}],
                    tools=None,
                    reasoning_effort="off",
                    temperature=0.1,
                    max_tokens=summary_max_tokens,
                    session_id=f"{session['id']}:compact",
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
            clear_frozen_system_prefix=True,
        )
        session = self.storage.get_session(session["id"]) or session
        await emit_event({"type": "context_compacted", "summary": summary_text, "prompt_tokens_before": last_prompt_tokens})
        return session

    def _tools_schema_for_mode(self, mode: str) -> list[dict[str, Any]]:
        if mode == "plan":
            return PLAN_TOOLS_SCHEMA
        if mode == "orchestrator":
            return ORCHESTRATOR_TOOLS_SCHEMA
        return EXECUTE_TOOLS_SCHEMA

    async def compact_session_manual(
        self,
        session_id: str,
        *,
        focus: str = "",
        keep_recent: int | None = None,
        emit_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """Ejecuta compactacion manual dirigida (/compact [foco]) y refresca el frozen_system_prefix."""
        await self.cancel_background_reviews(mark_owed=True)
        session = self.storage.get_session(session_id)
        if not session:
            raise KeyError(f"Sesion no encontrada: {session_id}")
        project = self.storage.get_project(session["project_id"])
        if not project:
            raise KeyError(f"Proyecto no encontrado: {session['project_id']}")

        project_root = self.storage.resolve_workspace_root(project, session_id)
        effective_ctx_size = await self._resolve_effective_ctx_size()
        vision_supported = await self._resolve_vision_supported()
        mode = str(session.get("mode") or "execute")
        active_tools = self._tools_schema_for_mode(mode)
        is_scratch = bool(project.get("is_scratch"))

        prev_rowid = int(session.get("compacted_before_rowid") or 0)
        history_before = self.storage.list_recent_llm_messages(session_id, prev_rowid)
        msgs_before = self._build_llm_messages(
            project_root=project_root,
            session=session,
            history=history_before,
            mode=mode,
            is_scratch=is_scratch,
            include_media=vision_supported,
        )
        tokens_before = _estimate_payload_tokens(msgs_before, active_tools)

        async def _noop(_ev: dict[str, Any]) -> None:
            return None

        updated = await self._maybe_compact(
            session=session,
            last_prompt_tokens=tokens_before,
            emit_event=emit_event or _noop,
            force=True,
            keep_recent=keep_recent,
            effective_ctx_size=effective_ctx_size,
            focus=focus,
        )
        new_rowid = int(updated.get("compacted_before_rowid") or 0)
        compacted = new_rowid != prev_rowid or (
            bool(updated.get("compacted_summary"))
            and updated.get("compacted_summary") != session.get("compacted_summary")
        )
        if compacted:
            fresh_prefix = build_system_prefix(
                project_root,
                global_skills_dir=self.settings.db_path.parent / "skills",
            )
            self.storage.update_session_settings(session_id, frozen_system_prefix=fresh_prefix)
            updated = self.storage.get_session(session_id) or updated

        history_after = self.storage.list_recent_llm_messages(session_id, new_rowid)
        msgs_after = self._build_llm_messages(
            project_root=project_root,
            session=updated,
            history=history_after,
            mode=mode,
            is_scratch=is_scratch,
            include_media=vision_supported,
        )
        tokens_after = _estimate_payload_tokens(msgs_after, active_tools)
        return {
            "ok": True,
            "compacted": compacted,
            "summary": str(updated.get("compacted_summary") or ""),
            "tokens_before": tokens_before,
            "tokens_after": tokens_after,
            "effective_ctx_size": effective_ctx_size,
            "session": updated,
        }

    async def inspect_session_context(self, session_id: str) -> dict[str, Any]:
        """Calcula el desglose real de tokens en la ventana de contexto actual (/context)."""
        session = self.storage.get_session(session_id)
        if not session:
            raise KeyError(f"Sesion no encontrada: {session_id}")
        project = self.storage.get_project(session["project_id"])
        if not project:
            raise KeyError(f"Proyecto no encontrado: {session['project_id']}")

        project_root = self.storage.resolve_workspace_root(project, session_id)
        effective_ctx_size = await self._resolve_effective_ctx_size()
        vision_supported = await self._resolve_vision_supported()
        compaction_threshold = self._resolve_compaction_threshold(effective_ctx_size)
        mode = str(session.get("mode") or "execute")
        active_tools = self._tools_schema_for_mode(mode)
        cutoff_rowid = int(session.get("compacted_before_rowid") or 0)
        history = self.storage.list_recent_llm_messages(session_id, cutoff_rowid)

        llm_messages = self._build_llm_messages(
            project_root=project_root,
            session=session,
            history=history,
            mode=mode,
            is_scratch=bool(project.get("is_scratch")),
            include_media=vision_supported,
        )

        system_tokens = 0
        compacted_summary_tokens = 0
        conversation_tokens = 0
        tool_outputs_tokens = 0
        media_tokens = 0

        for idx, msg in enumerate(llm_messages):
            role = msg.get("role")
            content = msg.get("content")
            msg_img_tokens = 0
            if isinstance(content, list):
                img_count = sum(
                    1 for b in content if isinstance(b, dict) and b.get("type") == "image_url"
                )
                msg_img_tokens = img_count * 1500
            total_m = _estimate_message_tokens(msg)
            text_m = max(0, total_m - msg_img_tokens)
            media_tokens += msg_img_tokens
            if idx == 0 and role == "system":
                system_tokens += text_m
            elif (
                idx == 1
                and role == "assistant"
                and isinstance(content, str)
                and content.startswith("[Resumen de contexto previo compactado]")
            ):
                compacted_summary_tokens += text_m
            elif role == "tool":
                tool_outputs_tokens += text_m
            else:
                conversation_tokens += text_m

        tool_schemas_tokens = (
            (len(json.dumps(active_tools, ensure_ascii=False, separators=(",", ":"))) + 3) // 4
            if active_tools
            else 0
        )

        prune_cutoff, _ = self._compute_level1_prune_rowid(history, keep_recent_tools=6)
        obsolete_map = (
            _compute_obsolete_read_tool_ids(history, before_rowid=prune_cutoff)
            if prune_cutoff > 0
            else {}
        )
        prunable_tool_count = 0
        prunable_tool_tokens = 0
        if prune_cutoff > 0:
            for m in history:
                if m.get("role") != "tool":
                    continue
                rid = int(m.get("_rowid") or 0)
                if not (0 < rid < prune_cutoff):
                    continue
                raw = m.get("content") or ""
                if not isinstance(raw, str) or '"attachment_id"' in raw:
                    continue
                tc_id = str(m.get("tool_call_id") or "")
                is_obsolete = tc_id in obsolete_map and len(raw) > 320
                is_bulky = len(raw) > 2200
                if is_obsolete or is_bulky:
                    prunable_tool_count += 1
                    candidate = (
                        _stub_obsolete_tool_output(raw, obsolete_map[tc_id])
                        if is_obsolete
                        else raw
                    )
                    prunable_tool_tokens += max(0, (len(raw) - min(len(candidate), 900)) // 3)

        active_files: list[str] = []
        seen_norm: set[str] = set()
        for m in reversed(history):
            if m.get("role") != "assistant":
                continue
            for tc in reversed(m.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                if fn.get("name") not in ("read_file", "edit_file", "write_file", "file_outline"):
                    continue
                raw_args = fn.get("arguments") or "{}"
                try:
                    parsed = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                fpath = str(parsed.get("path") or "").strip().replace("\\", "/")
                norm = _norm_tool_path(fpath)
                if fpath and norm not in seen_norm:
                    seen_norm.add(norm)
                    active_files.append(fpath)
                    if len(active_files) >= 15:
                        break
            if len(active_files) >= 15:
                break

        total_tokens = (
            system_tokens
            + compacted_summary_tokens
            + conversation_tokens
            + tool_outputs_tokens
            + media_tokens
            + tool_schemas_tokens
        )
        usage_pct = round(min(100.0, (total_tokens / max(1, effective_ctx_size)) * 100.0), 1)
        return {
            "session_id": session_id,
            "mode": mode,
            "system_tokens": system_tokens,
            "compacted_summary_tokens": compacted_summary_tokens,
            "conversation_tokens": conversation_tokens,
            "tool_outputs_tokens": tool_outputs_tokens,
            "media_tokens": media_tokens,
            "tool_schemas_tokens": tool_schemas_tokens,
            "total_tokens": total_tokens,
            "effective_ctx_size": effective_ctx_size,
            "compaction_threshold": compaction_threshold,
            "usage_pct": usage_pct,
            "prunable_tool_count": prunable_tool_count,
            "prunable_tool_tokens": prunable_tool_tokens,
            "kv_prefix_frozen": bool(session.get("frozen_system_prefix")),
            "has_compacted_summary": bool((session.get("compacted_summary") or "").strip()),
            "message_count": len(history),
            "active_files": active_files,
        }

    async def ask_side_question(self, session_id: str, question: str) -> dict[str, Any]:
        """Responde una pregunta rapida al margen (/btw) sin escribir en el historial ni romper KV Cache."""
        clean_q = (question or "").strip()
        if not clean_q:
            raise ValueError("La pregunta no puede estar vacia.")
        await self.cancel_background_reviews(mark_owed=True)
        session = self.storage.get_session(session_id)
        if not session:
            raise KeyError(f"Sesion no encontrada: {session_id}")
        project = self.storage.get_project(session["project_id"])
        if not project:
            raise KeyError(f"Proyecto no encontrado: {session['project_id']}")

        project_root = self.storage.resolve_workspace_root(project, session_id)
        vision_supported = await self._resolve_vision_supported()
        history = self.storage.list_recent_llm_messages(
            session_id,
            int(session.get("compacted_before_rowid") or 0),
        )
        btw_messages = self._build_llm_messages(
            project_root=project_root,
            session=session,
            history=history,
            mode=str(session.get("mode") or "execute"),
            is_scratch=bool(project.get("is_scratch")),
            include_media=vision_supported,
        )
        btw_messages.append(
            {
                "role": "user",
                "content": (
                    "[PREGUNTA RAPIDA AL MARGEN (/btw) — Responde en espanol de forma directa, "
                    "breve y precisa usando el contexto actual. NO edites archivos ni invoques herramientas.]\n\n"
                    f"{clean_q}"
                ),
            }
        )

        t0 = time.monotonic()
        answer_text = ""
        prompt_tokens = 0
        completion_tokens = 0
        payload_msgs = btw_messages
        for attempt in range(2):
            try:
                async with self._inference_turn():
                    async for ev in self.llama.stream_chat(
                        messages=payload_msgs,
                        tools=None,
                        reasoning_effort="low",
                        temperature=0.2,
                        max_tokens=1024,
                        session_id=f"{session_id}:btw",
                    ):
                        if ev["type"] == "done":
                            res = ev["result"]
                            answer_text = (res.content or "").strip()
                            usage = res.usage or {}
                            prompt_tokens = int(usage.get("prompt_tokens") or 0)
                            completion_tokens = int(usage.get("completion_tokens") or 0)
                break
            except ContextSizeExceededError:
                if attempt == 0:
                    payload_msgs = _fit_messages_to_context(btw_messages, aggressive=True)
                else:
                    raise
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return {
            "ok": True,
            "question": clean_q,
            "answer": answer_text or "(Sin respuesta del modelo)",
            "elapsed_ms": elapsed_ms,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        }

    async def generate_session_handoff(self, session_id: str) -> str:
        """Genera un resumen limpio de relevo (handoff) para abrir una sesion fresca sin arrastrar ruido."""
        session = self.storage.get_session(session_id)
        if not session:
            raise KeyError(f"Sesion no encontrada: {session_id}")
        history = self.storage.list_messages(session_id)
        prev_summary = (session.get("compacted_summary") or "").strip()
        prev_rowid = int(session.get("compacted_before_rowid") or 0)
        recent = (
            [m for m in history if int(m.get("_rowid") or 0) >= prev_rowid]
            if prev_rowid > 0
            else history
        )
        lines: list[str] = []
        if prev_summary:
            lines.append(f"RESUMEN PREVIO:\n{prev_summary[:4000]}\n")
        for m in recent[-30:]:
            role = str(m.get("role") or "")
            if role not in ("user", "assistant"):
                continue
            txt = _truncate_middle((m.get("content") or "").strip(), 1800)
            if txt:
                lines.append(f"{role.upper()}: {txt}")

        diffs = self.storage.list_diffs(session_id)
        touched = list(dict.fromkeys(str(d.get("rel_path") or "") for d in diffs if d.get("status") == "approved" and d.get("rel_path")))
        if touched:
            lines.append(f"\nARCHIVOS MODIFICADOS EN LA SESION: {', '.join(touched[:25])}")

        active_steps = [
            f"{idx}. [{s.get('status', 'pending')}] {s.get('title', '')}"
            for idx, s in enumerate(session.get("steps") or [], start=1)
            if isinstance(s, dict) and str(s.get("title") or "").strip()
        ]
        if active_steps:
            lines.append("\nCHECKLIST ACTUAL:\n" + "\n".join(active_steps))

        if not lines:
            return "Sesion iniciada como continuacion limpia."

        prompt = (
            "Redacta un relevo tecnico (handoff) limpio, conciso y estructurado en espanol para continuar "
            "este trabajo en una SESION NUEVA con contexto fresco. Incluye 4 secciones breves:\n"
            "1. Objetivo y estado actual\n"
            "2. Archivos tocados y hallazgos verificados (rutas exactas)\n"
            "3. Decisiones y restricciones vigentes del usuario\n"
            "4. Proximos pasos pendientes\n\n"
            + "\n".join(lines)[:48000]
        )

        handoff_text = ""
        try:
            async with self._inference_turn():
                async for ev in self.llama.stream_chat(
                    messages=[{"role": "user", "content": prompt}],
                    tools=None,
                    reasoning_effort="off",
                    temperature=0.1,
                    max_tokens=2048,
                    session_id=f"{session_id}:handoff",
                ):
                    if ev["type"] == "done":
                        handoff_text = ev["result"].content.strip()
        except Exception:
            handoff_text = ""

        if handoff_text:
            return handoff_text

        # Fallback determinista si el motor LLM esta desconectado o ocupado
        fallback = []
        if prev_summary:
            fallback.append(prev_summary[:2500])
        if touched:
            fallback.append(f"Archivos modificados: {', '.join(touched[:20])}")
        if active_steps:
            fallback.append("Checklist:\n" + "\n".join(active_steps))
        for m in recent[-4:]:
            if m.get("role") in ("user", "assistant") and (m.get("content") or "").strip():
                fallback.append(f"- {m['role'].upper()}: {(m['content'] or '').strip()[:300]}")
        return "\n\n".join(fallback).strip() or "Continuacion en sesion fresca."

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
        include_media: bool = True,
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
            include_media=include_media,
        )
        if reason == "max_iterations":
            reason_desc = f"el limite de {iterations} iteraciones"
        elif reason == "stall_detected":
            reason_desc = "estancamiento prolongado sin avance verificable"
        else:
            reason_desc = "un bucle repetitivo de herramientas"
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
                    session_id=session_id,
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