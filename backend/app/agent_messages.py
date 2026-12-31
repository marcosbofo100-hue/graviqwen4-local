"""Mixin de construccion de mensajes LLM: hidratacion de adjuntos visuales,
notas de contexto del turno y ensamblado del historial con soporte de
compactacion y Prefix Caching."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .agent_context import (
    _append_text_note,
    _build_project_context_pack,
    _compute_obsolete_read_tool_ids,
    _extract_slash_directive,
    _format_editor_context_note,
    _format_project_memory_note,
    _format_user_memory_note,
    _prune_tool_output_content,
    _stub_obsolete_tool_output,
    build_system_prefix,
)
from .models import EditorContextIn


class MessageBuildingMixin:
    """Construccion del payload de mensajes enviado a llama-server."""

    @staticmethod
    def _format_attachment_ref(ref: dict[str, Any]) -> str:
        aid = str(ref.get("id") or "")
        fname = str(ref.get("original_filename") or aid)
        kind = str(ref.get("kind") or "image")
        meta = ref.get("metadata") or {}
        if kind == "video":
            detail = "video"
        elif kind == "pdf":
            pages = meta.get("page_count")
            detail = f"PDF {pages} pags" if pages else "PDF"
        elif meta.get("original_width") and meta.get("original_height"):
            detail = f"{kind} {meta['original_width']}x{meta['original_height']}px"
        else:
            detail = kind
        turn_num = ref.get("user_turn")
        turn_tag = f", turno {turn_num}" if turn_num else ""
        return f"attachment_id='{aid}' ('{fname}', {detail}{turn_tag})"

    def _hydrate_user_content(
        self,
        text: str,
        attachment_ids: list[str],
        *,
        include_media: bool = True,
        attachment_cache: dict[str, dict[str, Any] | None] | None = None,
    ) -> str | list[dict[str, Any]]:
        if not attachment_ids:
            return text
        if not include_media:
            meta_map = self.storage.get_attachments_metadata(attachment_ids)
            desc_parts = [
                self._format_attachment_ref(meta_map[aid]) if aid in meta_map else f"attachment_id='{aid}'"
                for aid in attachment_ids
            ]
            return (
                f"{text}\n[{len(attachment_ids)} captura(s) o video(s) previos ya analizados en turnos anteriores: "
                + "; ".join(desc_parts)
                + " — usa inspect_image(attachment_id=...) si necesitas volver a verlos]"
            )
        blocks: list[dict[str, Any]] = [{"type": "text", "text": text}]
        has_images = False
        for aid in attachment_ids:
            if attachment_cache is not None and aid in attachment_cache:
                att = attachment_cache[aid]
            else:
                att = self.storage.get_attachment(aid)
                if attachment_cache is not None:
                    attachment_cache[aid] = att
            if not att:
                continue
            frames = att.get("frames", [])
            att_meta = att.get("metadata") or {}
            if att["kind"] == "video":
                blocks.append(
                    {
                        "type": "text",
                        "text": f"[Video adjunto '{att['original_filename']}' - {len(frames)} fotogramas extraidos]",
                    }
                )
            elif att["kind"] == "pdf":
                page_count = att_meta.get("page_count") or len(frames) or "?"
                extracted = str(att_meta.get("extracted_text") or "").strip()
                pdf_header = (
                    f"[PDF adjunto '{att['original_filename']}' - {page_count} pagina(s), "
                    f"{len(frames)} pagina(s) renderizada(s)]"
                )
                if extracted:
                    pdf_header += f"\n\nTexto extraido del PDF:\n{extracted}"
                if att_meta.get("text_truncated"):
                    pdf_header += "\n...[texto del PDF truncado al limite de caracteres]"
                blocks.append({"type": "text", "text": pdf_header})
            for frame in frames:
                if (att["kind"] in ("video", "pdf") or len(frames) > 1) and frame.get("label"):
                    blocks.append({"type": "text", "text": f"[{frame['label']}]"})
                blocks.append({"type": "image_url", "image_url": {"url": frame["data_url"]}})
                has_images = True
        if has_images:
            blocks.append(
                {
                    "type": "text",
                    "text": "[Contexto visual adjunto para diagnosticar o guiar la peticion del usuario; responde resolviendo su solicitud sin describir la imagen salvo que lo pida.]",
                }
            )
        return blocks

    def _hydrate_tool_image_content(
        self,
        raw_content: str,
        *,
        include_media: bool = True,
        attachment_cache: dict[str, dict[str, Any] | None] | None = None,
    ) -> str | list[dict[str, Any]]:
        if not include_media or '"attachment_id"' not in raw_content:
            return raw_content
        try:
            parsed = json.loads(raw_content)
        except (TypeError, json.JSONDecodeError):
            return raw_content
        if not isinstance(parsed, dict) or not parsed.get("ok"):
            return raw_content
        aid = parsed.get("attachment_id")
        if not isinstance(aid, str) or not aid:
            return raw_content
        if attachment_cache is not None and aid in attachment_cache:
            att = attachment_cache[aid]
        else:
            att = self.storage.get_attachment(aid)
            if attachment_cache is not None:
                attachment_cache[aid] = att
        if not att:
            return raw_content
        frames = att.get("frames") or []
        if not frames:
            return raw_content
        blocks: list[dict[str, Any]] = [{"type": "text", "text": raw_content}]
        for frame in frames:
            if len(frames) > 1 and frame.get("label"):
                blocks.append({"type": "text", "text": f"[{frame['label']}]"})
            blocks.append({"type": "image_url", "image_url": {"url": frame["data_url"]}})
        return blocks

    @staticmethod
    def _build_turn_context_note(
        *,
        mode: str,
        is_scratch: bool,
        editor_context: EditorContextIn | None = None,
        project_root: Path | None = None,
        user_text: str = "",
        is_initial_turn: bool = False,
        prior_outlined_paths: set[str] | None = None,
        project_memories: list[dict[str, Any]] | None = None,
        user_memories: list[dict[str, Any]] | None = None,
    ) -> str:
        """Construye la nota contextual determinista asociada a un turno de usuario."""
        mode_note = ""
        if mode == "plan":
            mode_note = "\n\n[MODO PLANIFICACION: solo lectura + save_artifact. No intentes editar archivos ni ejecutar comandos.]"
        elif mode == "orchestrator":
            mode_note = "\n\n[MODO ORQUESTADOR: tienes `run_subagent(role, task, mode)`. Delega exploraciones o ediciones concretas a subagentes con contexto limpio antes de sintetizar o verificar la solucion final.]"
        directive, _ = _extract_slash_directive(user_text)
        if directive == "grill_me":
            mode_note += (
                "\n\n[MODO ENTREVISTA /GRILL-ME ACTIVO: NO edites archivos ni ejecutes comandos todavia. "
                "Si necesitas entender el codigo real para hacer mejores preguntas, inspeccionalo en solo lectura "
                "primero (`list_dir`, `grep_search`, `read_file`, `file_outline`). Luego entrevista al usuario haciendo "
                "UNA SOLA pregunta concreta y de alto impacto por turno mediante `ask_question` (2 a 4 opciones claras, "
                "marcando la recomendada con `(Recomendada)`). Cubre decisiones de diseno, alcances y casos borde una "
                "pregunta a la vez hasta alinear completamente el plan; cuando no queden dudas, entrega un resumen claro "
                "del acuerdo y espera confirmacion para implementar.]"
            )
        elif directive == "learn":
            mode_note += (
                "\n\n[MODO APRENDIZAJE /LEARN ACTIVO: Analiza esta conversacion y destila UNICAMENTE reglas, trampas "
                "semanticas o comandos ya verificados (nada especulativo ni redundante). Elige el destino adecuado: "
                "(1) Regla modular condicional en `.agents/rules/<slug>.md` con frontmatter YAML "
                "(`---\\ntrigger: model_decision\\ndescription: <cuando aplicar>\\n---`) para reglas tecnicas del proyecto "
                "sin engordar `AGENTS.md`, o (2) `remember_fact` para hechos cortos verificados (comandos de test/build, "
                "restricciones). Antes de crear archivos, revisa `.agents/rules/` con `list_dir` para evitar duplicados "
                "o fusionar si ya existe una regla del mismo tema.]"
            )
        if is_scratch:
            mode_note += "\n\n[MODO SIN CARPETA DE PROYECTO: el usuario esta en una conversacion libre sin carpeta local abierta. No asumas codigo de ningun repositorio salvo archivos adjuntos o artefactos guardados con save_artifact.]"
        pack_note = ""
        if project_root is not None:
            pack_note = _build_project_context_pack(
                project_root,
                user_text=user_text,
                is_scratch=is_scratch,
                is_initial_turn=is_initial_turn,
                editor_context=editor_context,
                prior_outlined_paths=prior_outlined_paths,
            )
        user_memory_note = _format_user_memory_note(user_memories) if is_initial_turn else ""
        memory_note = _format_project_memory_note(project_memories) if (is_initial_turn and not is_scratch) else ""
        return mode_note + _format_editor_context_note(editor_context) + user_memory_note + memory_note + pack_note

    def _build_llm_messages(
        self,
        *,
        project_root: Path,
        session: dict[str, Any],
        history: list[dict[str, Any]],
        mode: str,
        editor_context: EditorContextIn | None = None,
        attachment_cache: dict[str, dict[str, Any] | None] | None = None,
        is_scratch: bool = False,
        prune_tools_before_rowid: int = 0,
        include_media: bool = True,
        frozen_system_prefix: str | None = None,
    ) -> list[dict[str, Any]]:
        settings_obj = getattr(self, "settings", None)
        db_path = getattr(settings_obj, "db_path", None)
        global_skills_dir = (db_path.parent / "skills") if db_path is not None else None
        sys_prefix = (
            frozen_system_prefix
            or session.get("frozen_system_prefix")
            or build_system_prefix(
                project_root,
                global_skills_dir=global_skills_dir,
            )
        )
        messages: list[dict[str, Any]] = [{"role": "system", "content": sys_prefix}]
        obsolete_tool_reasons = (
            _compute_obsolete_read_tool_ids(history, before_rowid=prune_tools_before_rowid)
            if prune_tools_before_rowid > 0
            else {}
        )
        turn_note = self._build_turn_context_note(
            mode=mode,
            is_scratch=is_scratch,
            editor_context=editor_context,
        )

        if session.get("compacted_summary"):
            messages.append(
                {
                    "role": "assistant",
                    "content": f"[Resumen de contexto previo compactado]\n{session['compacted_summary']}",
                }
            )
            cutoff_rowid = int(session.get("compacted_before_rowid") or 0)
            last_user_idx = max((i for i, m in enumerate(history) if m["role"] == "user"), default=-1)
            if cutoff_rowid > 0:
                start_idx = next(
                    (i for i, m in enumerate(history) if int(m.get("_rowid") or 0) >= cutoff_rowid),
                    max(0, len(history) - 6),
                )
            else:
                start_idx = last_user_idx if last_user_idx >= 0 else max(0, len(history) - 12)

            while start_idx > 0 and history[start_idx]["role"] == "tool":
                start_idx -= 1

            reinjected_user = (
                history[last_user_idx]
                if (last_user_idx >= 0 and last_user_idx < start_idx)
                else None
            )
            recent = history[start_idx:]
        else:
            reinjected_user = None
            recent = history

        last_recent_user_idx = max((i for i, m in enumerate(recent) if m["role"] == "user"), default=-1)
        # Conservar adjuntos visuales de los ultimos 2 mensajes de usuario con media dentro de `recent`
        # para evitar pedir al usuario reenviar imagenes previas y preservar Prefix Cache entre turnos.
        user_media_indices = [
            i for i, m in enumerate(recent) if m["role"] == "user" and (m.get("attachments") or [])
        ]
        # Gate de vision: sin soporte real de imagenes, ninguna media se hidrata
        # (todo pasa a referencia textual recuperable) para evitar 400 de llama-server.
        keep_user_media_indices = set(user_media_indices[-2:]) if include_media else set()
        tool_media_indices = [
            i
            for i, m in enumerate(recent)
            if m["role"] == "tool" and '"attachment_id"' in (m.get("content") or "")
        ]
        # Mantener hidratada solo la captura de inspect_image mas reciente para evitar
        # acumular multiples capturas de varias franjas y disparar compactacion prematura.
        keep_tool_media_indices = set(tool_media_indices[-1:]) if include_media else set()

        hydrated_user_att_ids: set[str] = {
            str(aid)
            for idx in keep_user_media_indices
            for aid in (recent[idx].get("attachments") or [])
            if aid
        }
        reinject_include_media = include_media and len(user_media_indices) < 2
        if reinjected_user is not None and reinject_include_media:
            hydrated_user_att_ids.update(str(aid) for aid in (reinjected_user.get("attachments") or []) if aid)

        archived_refs = [
            ref
            for ref in self.storage.list_session_attachment_refs(session["id"])
            if ref["id"] not in hydrated_user_att_ids
        ]
        archived_note = ""
        if archived_refs:
            archived_note = (
                "\n\n[Adjuntos previos de esta sesion disponibles bajo demanda (si el usuario menciona alguno, "
                "recuperalo con `inspect_image(attachment_id=...)`): "
                + "; ".join(self._format_attachment_ref(r) for r in archived_refs[-12:])
                + "]"
            )

        if reinjected_user is not None:
            active_content = self._hydrate_user_content(
                reinjected_user.get("content") or "",
                reinjected_user.get("attachments") or [],
                include_media=reinject_include_media,
                attachment_cache=attachment_cache,
            )
            stored_note = reinjected_user.get("context_note")
            eff_note = stored_note if stored_note is not None else turn_note
            active_content = _append_text_note(active_content, eff_note + archived_note)
            messages.append({"role": "user", "content": active_content})

        pending_tc_ids: list[str] = []

        def flush_missing_tools() -> None:
            while pending_tc_ids:
                tid = pending_tc_ids.pop(0)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tid,
                        "content": json.dumps(
                            {"ok": False, "error": "Ejecucion interrumpida antes de recibir resultado."},
                            ensure_ascii=False,
                        ),
                    }
                )

        for idx, msg in enumerate(recent):
            role = msg["role"]
            if role == "user":
                flush_missing_tools()
                content = self._hydrate_user_content(
                    msg.get("content") or "",
                    msg.get("attachments") or [],
                    include_media=(idx in keep_user_media_indices),
                    attachment_cache=attachment_cache,
                )
                # Conservar el context_note congelado de cada mensaje de usuario para no mutar el prefijo entre turnos.
                stored_note = msg.get("context_note")
                if stored_note is not None:
                    content = _append_text_note(content, stored_note)
                elif idx == last_recent_user_idx:
                    content = _append_text_note(content, turn_note)
                if idx == last_recent_user_idx and archived_note:
                    content = _append_text_note(content, archived_note)
                messages.append({"role": "user", "content": content})
            elif role == "assistant":
                flush_missing_tools()
                entry: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
                # Preservar el CoT (reasoning_content) dentro del turno activo mejora coherencia multi-paso y KV Cache
                if idx > last_recent_user_idx and msg.get("reasoning_content"):
                    entry["reasoning_content"] = msg["reasoning_content"]
                if msg.get("tool_calls"):
                    sanitized_tcs = []
                    for tc in msg["tool_calls"]:
                        tc_id = tc.get("id")
                        if tc_id:
                            pending_tc_ids.append(str(tc_id))
                        tc_copy = {
                            "id": tc_id,
                            "type": tc.get("type", "function"),
                            "function": dict(tc.get("function") or {}),
                        }
                        raw_args = tc_copy["function"].get("arguments", "{}")
                        if isinstance(raw_args, str):
                            try:
                                json.loads(raw_args)
                            except json.JSONDecodeError:
                                tc_copy["function"]["arguments"] = json.dumps(
                                    {"_truncated_invalid_json": True}
                                )
                        sanitized_tcs.append(tc_copy)
                    entry["tool_calls"] = sanitized_tcs
                messages.append(entry)
            elif role == "tool":
                tc_id = str(msg.get("tool_call_id") or "")
                if tc_id in pending_tc_ids:
                    pending_tc_ids.remove(tc_id)
                tool_content = self._hydrate_tool_image_content(
                    msg.get("content") or "",
                    include_media=(idx in keep_tool_media_indices),
                    attachment_cache=attachment_cache,
                )
                msg_rowid = int(msg.get("_rowid") or 0)
                if (
                    prune_tools_before_rowid > 0
                    and msg_rowid > 0
                    and msg_rowid < prune_tools_before_rowid
                    and idx not in keep_tool_media_indices
                    and isinstance(tool_content, str)
                ):
                    if tc_id in obsolete_tool_reasons:
                        tool_content = _stub_obsolete_tool_output(
                            tool_content, obsolete_tool_reasons[tc_id]
                        )
                    tool_content = _prune_tool_output_content(tool_content)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": tool_content,
                    }
                )

        flush_missing_tools()
        return messages