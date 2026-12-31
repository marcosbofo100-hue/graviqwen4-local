"""Bucle mono-agente local con Prefix Caching, modo Plan/Ejecutar, compactacion y streaming."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

from .agent_compaction import CompactionMixin
from .background_review import (
    evaluate_memory_review_trigger,
    evaluate_skill_review_trigger,
    run_background_memory_review,
)
from .agent_context import (
    _AUTO_SIMPLE_CONTINUATIONS,
    _BROAD_DISCOVERY_TOOLS,
    _CONSULTATIVE_READONLY_TOOLS,
    _DISCOVERY_TOOLS,
    _PRODUCTIVE_ACTION_TOOLS,
    _VERIFIABLE_CODE_EXTENSIONS,
    _detect_project_verification_hint,
    _detect_redundant_shell_read_cmd,
    _estimate_payload_tokens,
    _extract_slash_directive,
    _fit_messages_to_context,
    _is_verification_command,
    _resolve_auto_reasoning_effort,
    _sanitize_llama_effort,
    _truncate_middle,
    build_system_prefix,
)
from .agent_messages import MessageBuildingMixin
from .approvals import ApprovalManager
from .config import Settings, load_ui_settings
from .gpu_yield import GpuYieldManager
from .llm_client import ContextSizeExceededError, LlamaClient, StreamResult, repair_json_args
from .models import ChatTurnRequest
from .project_recipes import detect_unattributed_verification_pipeline
from .storage import Storage
from .tools import (
    EXECUTE_TOOLS_SCHEMA,
    ORCHESTRATOR_TOOLS_SCHEMA,
    PLAN_TOOLS_SCHEMA,
    SUBAGENT_EDIT_TOOLS_SCHEMA,
    SUBAGENT_REVIEW_TOOLS_SCHEMA,
    TOOLS_SCHEMA,
    ToolExecutor,
    assistant_message_asked_question,
    detect_consultative_question,
)


class AgentOrchestrator(MessageBuildingMixin, CompactionMixin):
    """Orquesta turnos del agente sobre sesiones persistidas en SQLite."""

    def __init__(
        self,
        *,
        settings: Settings,
        storage: Storage,
        llama_client: LlamaClient,
        approvals: ApprovalManager,
        gpu_yield: GpuYieldManager | None = None,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.llama = llama_client
        self.approvals = approvals
        self.gpu_yield = gpu_yield
        self._inference_lock = asyncio.Lock()
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._thread_cancel_events: dict[str, threading.Event] = {}
        self._running_sessions: set[str] = set()
        self._bg_review_tasks: dict[str, asyncio.Task[Any]] = {}
        self._bg_review_cancels: dict[str, asyncio.Event] = {}
        self._bg_review_scopes: dict[str, tuple[bool, bool]] = {}
        self._enable_bg_review_in_tests: bool = False

    async def _resolve_vision_supported(self) -> bool:
        """Capacidad real de vision del servidor activo (fallback True si desconocida)."""
        fn = getattr(self.llama, "vision_supported", None)
        if not callable(fn):
            return True
        try:
            return bool(await fn())
        except Exception:
            return True

    def is_running(self, session_id: str) -> bool:
        return session_id in self._running_sessions

    def has_active_runs(self) -> bool:
        return bool(self._running_sessions)

    @property
    def is_inference_busy(self) -> bool:
        return self._inference_lock.locked()

    def cancel_session(self, session_id: str) -> bool:
        ev = self._cancel_events.get(session_id)
        t_ev = self._thread_cancel_events.get(session_id)
        hit = False
        if ev is not None:
            ev.set()
            hit = True
        if t_ev is not None:
            t_ev.set()
            hit = True
        bg_ev = self._bg_review_cancels.get(session_id)
        bg_task = self._bg_review_tasks.get(session_id)
        if bg_ev is not None:
            bg_ev.set()
        if bg_task is not None and not bg_task.done():
            bg_task.cancel()
        if hit:
            self.approvals.cancel_session(session_id)
        return hit

    async def cancel_background_reviews(
        self,
        *,
        session_id: str | None = None,
        mark_owed: bool = True,
        timeout_s: float = 1.5,
    ) -> None:
        """Cancela revisiones de memoria en segundo plano para priorizar turnos del usuario."""
        target_ids = (
            [session_id]
            if session_id is not None
            else list(self._bg_review_tasks.keys())
        )
        pending_tasks: list[asyncio.Task[Any]] = []
        for sid in target_ids:
            ev = self._bg_review_cancels.get(sid)
            if ev is not None:
                ev.set()
            task = self._bg_review_tasks.get(sid)
            if task is not None and not task.done():
                if mark_owed:
                    mem_scope, skill_scope = self._bg_review_scopes.get(sid, (True, False))
                    try:
                        self.storage.update_session_memory_review_state(
                            sid,
                            owed=True if mem_scope else None,
                            skill_owed=True if skill_scope else None,
                        )
                    except Exception:
                        pass
                task.cancel()
                pending_tasks.append(task)
        if pending_tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*pending_tasks, return_exceptions=True),
                    timeout=timeout_s,
                )
            except asyncio.TimeoutError:
                pass

    def _schedule_background_memory_review(
        self,
        *,
        session_id: str,
        project_id: str,
        project_root: Path,
        session: dict[str, Any],
        is_scratch: bool,
        mode: str,
        user_text: str,
        iterations: int,
        had_edited_files: bool,
        had_verified_commands: bool,
        tools_schema: list[dict[str, Any]] | None,
        resolved_effort: str,
        prune_tools_before_rowid: int,
        include_media: bool,
        emit_event: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> asyncio.Task[Any] | None:
        """Evalua si corresponde revision automatica de memoria y lanza el fork KV-safe."""
        if os.environ.get("PYTEST_CURRENT_TEST") and not self._enable_bg_review_in_tests:
            return None
        ui_cfg = load_ui_settings(self.settings.ui_settings_path)
        if not bool(ui_cfg.get("auto_learn_memory", True)):
            return None

        prev_turns = int(session.get("turns_since_memory_review") or 0)
        owed = bool(session.get("memory_review_owed") or 0)
        next_turns = prev_turns + 1
        prev_skill_iters = int(session.get("iters_since_skill_review") or 0)
        skill_owed = bool(session.get("skill_review_owed") or 0)
        tool_iters_this_turn = max(0, int(iterations) - 1)
        next_skill_iters = prev_skill_iters + tool_iters_this_turn

        should_mem, mem_reason = evaluate_memory_review_trigger(
            turns_since=next_turns,
            owed=owed,
            user_text=user_text,
            iterations=iterations,
            had_edited_files=had_edited_files,
            had_verified_commands=had_verified_commands,
        )
        should_skill, skill_reason = evaluate_skill_review_trigger(
            iters_since_skill=next_skill_iters,
            skill_owed=skill_owed,
            user_text=user_text,
            iterations=iterations,
            had_edited_files=had_edited_files,
            had_verified_commands=had_verified_commands,
        )
        if not should_mem and not should_skill:
            try:
                self.storage.update_session_memory_review_state(
                    session_id,
                    turns_since=next_turns,
                    iters_since_skill=next_skill_iters,
                )
            except Exception:
                pass
            return None

        # Si la GPU esta cedida (Auto-Yield / ComfyUI activo), NO recargar Basalt solo para revisar
        # memoria/skills: diferir la revision marcando deuda para el proximo turno activo del usuario.
        if self.gpu_yield is not None and self.gpu_yield.state != "active":
            try:
                self.storage.update_session_memory_review_state(
                    session_id,
                    turns_since=next_turns if not should_mem else None,
                    owed=True if should_mem else None,
                    iters_since_skill=next_skill_iters if not should_skill else None,
                    skill_owed=True if should_skill else None,
                )
            except Exception:
                pass
            return None

        # Preservar el contador del ambito que NO se dispara en esta pasada para evitar perdida de cadencia.
        if not should_mem or not should_skill:
            try:
                self.storage.update_session_memory_review_state(
                    session_id,
                    turns_since=next_turns if not should_mem else None,
                    iters_since_skill=next_skill_iters if not should_skill else None,
                )
            except Exception:
                pass
        reason = "+".join(r for r in (mem_reason, skill_reason) if r) or "auto"

        existing_task = self._bg_review_tasks.get(session_id)
        if existing_task is not None and not existing_task.done():
            return existing_task

        latest_session = self.storage.get_session(session_id) or session
        history = self.storage.list_recent_llm_messages(
            session_id,
            int(latest_session.get("compacted_before_rowid") or 0),
        )
        base_messages = self._build_llm_messages(
            project_root=project_root,
            session=latest_session,
            history=history,
            mode=mode,
            is_scratch=is_scratch,
            prune_tools_before_rowid=prune_tools_before_rowid,
            include_media=include_media,
        )
        bg_cancel = asyncio.Event()
        self._bg_review_cancels[session_id] = bg_cancel
        self._bg_review_scopes[session_id] = (should_mem, should_skill)
        global_skills_dir = self.settings.db_path.parent / "skills"

        task = asyncio.create_task(
            run_background_memory_review(
                orchestrator=self,
                session_id=session_id,
                project_id=project_id,
                is_scratch=is_scratch,
                base_messages=base_messages,
                tools_schema=tools_schema,
                resolved_effort=resolved_effort,
                trigger_reason=reason,
                cancel_ev=bg_cancel,
                emit_event=emit_event,
                review_memory=should_mem,
                review_skills=should_skill,
                global_skills_dir=global_skills_dir,
                project_root=project_root,
            )
        )
        self._bg_review_tasks[session_id] = task

        def _cleanup(done_task: asyncio.Task[Any]) -> None:
            if self._bg_review_tasks.get(session_id) is done_task:
                self._bg_review_tasks.pop(session_id, None)
            if self._bg_review_cancels.get(session_id) is bg_cancel:
                self._bg_review_cancels.pop(session_id, None)
                self._bg_review_scopes.pop(session_id, None)

        task.add_done_callback(_cleanup)
        return task

    @asynccontextmanager
    async def _inference_turn(
        self,
        cancel_ev: asyncio.Event | None = None,
    ) -> AsyncIterator[None]:
        """Serializa llamadas a `llama-server` sin retener el lock durante tools ni esperas humanas."""
        if cancel_ev is not None and cancel_ev.is_set():
            raise asyncio.CancelledError()
        acquired = False
        acquire_task = asyncio.create_task(self._inference_lock.acquire())
        cancel_task = asyncio.create_task(cancel_ev.wait()) if cancel_ev is not None else None
        try:
            if cancel_task is not None:
                done, _pending = await asyncio.wait(
                    {acquire_task, cancel_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if cancel_task in done:
                    if not acquire_task.done():
                        acquire_task.cancel()
                    res = await asyncio.gather(acquire_task, return_exceptions=True)
                    if not acquire_task.cancelled() and isinstance(res[0], bool) and res[0]:
                        self._inference_lock.release()
                    raise asyncio.CancelledError()
                cancel_task.cancel()
                await asyncio.gather(cancel_task, return_exceptions=True)
            acquired = await acquire_task
            if cancel_ev is not None and cancel_ev.is_set():
                raise asyncio.CancelledError()
            if self.gpu_yield is not None and self.gpu_yield.state != "active":
                await self.gpu_yield.ensure_ready_for_inference()
            yield
        except BaseException:
            if not acquired and not acquire_task.done():
                acquire_task.cancel()
                res = await asyncio.gather(acquire_task, return_exceptions=True)
                if not acquire_task.cancelled() and isinstance(res[0], bool) and res[0]:
                    acquired = True
            if acquired:
                self._inference_lock.release()
                acquired = False
            raise
        else:
            if acquired:
                self._inference_lock.release()

    def _build_session_diff_bundle(
        self,
        session_id: str,
        *,
        since_iso: str | None = None,
        only_paths: list[str] | None = None,
        max_chars: int = 24000,
    ) -> tuple[str, list[str]]:
        """Empaqueta los diffs aplicados del turno actual (o mas recientes) para la auditoria adversarial."""
        diffs = self.storage.list_diffs(session_id)
        approved = [d for d in diffs if d.get("status") == "approved" and str(d.get("diff_text") or "").strip()]
        if not approved:
            return "", []

        scoped = approved
        if since_iso:
            turn_diffs = [d for d in approved if str(d.get("created_at") or "") >= since_iso]
            if turn_diffs:
                scoped = turn_diffs
            elif only_paths:
                # Si se pidio auditar archivos especificos de este turno y no hay diffs nuevos, no reciclar turnos viejos
                return "", []
        if only_paths:
            allowed_set = {str(p).strip() for p in only_paths if str(p).strip()}
            if allowed_set:
                by_path = [d for d in scoped if str(d.get("rel_path") or "").strip() in allowed_set]
                if by_path:
                    scoped = by_path

        # Seleccionar priorizando los diffs MAS RECIENTES para que cambios antiguos nunca desplacen los actuales
        selected_blocks: list[tuple[str, str]] = []
        used = 0
        for d in scoped:
            rp = str(d.get("rel_path") or "").strip()
            dt = str(d.get("diff_text") or "").strip()
            block = f"### Archivo: {rp}\n```diff\n{dt}\n```"
            if used + len(block) > max_chars:
                rem = max_chars - used
                if rem > 400 and not selected_blocks:
                    selected_blocks.append((rp, _truncate_middle(block, rem)))
                break
            selected_blocks.append((rp, block))
            used += len(block) + 2

        selected_blocks.reverse()
        chunks: list[str] = []
        files: list[str] = []
        for rp, block in selected_blocks:
            if rp and rp not in files:
                files.append(rp)
            chunks.append(block)
        return "\n\n".join(chunks), files

    async def _execute_subagent(
        self,
        *,
        session_id: str,
        project_id: str,
        project_root: Path,
        diff_policy: str,
        auto_approve_readonly_cmds: bool,
        auto_yield_gpu: bool = False,
        command_policy: str,
        command_policy_provider: Callable[[], str] | None = None,
        allowed_prefixes_provider: Callable[[], list[str]],
        reasoning_effort: str,
        allow_edit_subagent: bool = False,
        turn_started_at: str | None = None,
        turn_edited_files: list[str] | None = None,
        emit_event: Callable[[dict[str, Any]], Awaitable[None]],
        cancel_ev: asyncio.Event,
        thread_cancel_ev: threading.Event | None = None,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        """Ejecuta un subagente secuencial con historial aislado sin saturar la ventana principal."""
        role = str(args.get("role") or "Subagente").strip()[:60]
        task = str(args.get("task") or "").strip()
        if not task:
            return {"ok": False, "error": "El parametro 'task' del subagente no puede estar vacio."}

        requested_mode = str(args.get("mode") or "readonly").lower()
        if requested_mode == "review":
            sub_mode = "review"
        elif requested_mode == "edit":
            if not allow_edit_subagent:
                return {
                    "ok": False,
                    "error": (
                        "En modo Ejecutar los subagentes solo admiten mode='readonly' o mode='review'. "
                        "Investiga/audita con ellos y aplica las ediciones tu mismo."
                    ),
                }
            sub_mode = "edit"
        else:
            sub_mode = "readonly"
        try:
            max_steps = max(3, min(20, int(args.get("max_steps") or 12)))
        except (TypeError, ValueError):
            max_steps = 12

        if sub_mode == "edit":
            sub_tools = SUBAGENT_EDIT_TOOLS_SCHEMA
        elif sub_mode == "review":
            sub_tools = SUBAGENT_REVIEW_TOOLS_SCHEMA
        else:
            sub_tools = PLAN_TOOLS_SCHEMA
        sub_reasoning_effort = (
            ("high" if sub_mode in ("edit", "review") else "low")
            if reasoning_effort == "auto"
            else _sanitize_llama_effort(reasoning_effort, fallback="high")
        )
        sub_executor = ToolExecutor(
            project_id=project_id,
            project_root=project_root,
            session_id=session_id,
            storage=self.storage,
            approvals=self.approvals,
            emit_event=emit_event,
            mode="execute" if sub_mode == "edit" else "plan",
            diff_policy=diff_policy,
            auto_approve_readonly_cmds=auto_approve_readonly_cmds,
            command_policy=command_policy,
            command_policy_provider=command_policy_provider,
            allowed_prefixes_provider=allowed_prefixes_provider,
            command_timeout_s=self.settings.command_timeout_s,
            subagent_runner=None,
            gpu_yield=self.gpu_yield,
            auto_yield_gpu=auto_yield_gpu,
            cancel_event=thread_cancel_ev,
        )

        # Reutilizar build_system_prefix(project_root) preserva reglas/AGENTS.md y favorece el KV Prefix Cache
        sub_sys = build_system_prefix(project_root)
        reviewed_files: list[str] = []
        if sub_mode == "review":
            diff_bundle, reviewed_files = self._build_session_diff_bundle(
                session_id,
                since_iso=turn_started_at,
                only_paths=turn_edited_files,
            )
            diff_section = (
                f"\n\nDiffs aplicados en el turno actual ({len(reviewed_files)} archivo(s)):\n{diff_bundle}"
                if diff_bundle
                else "\n\n(No hay diffs registrados en el turno actual; inspecciona los archivos indicados con `read_file`/`grep_search`.)"
            )
            sub_task_msg = (
                f"[SUBAGENTE REVISOR DE DIFF (AUDITORIA ADVERSARIAL): {role} | modo=review]\n"
                "Eres un revisor de codigo independiente con contexto limpio. Tu UNICO objetivo es detectar defectos "
                "reales y verificables EXCLUSIVAMENTE en los cambios del turno actual mostrados abajo respecto al objetivo "
                "del usuario: bugs logicos, firmas/kwargs incompatibles con sus llamadores, imports o simbolos faltantes, "
                "regresiones, condiciones de carrera, manejo de errores roto o incumplimiento del objetivo. "
                "NO reportes hallazgos sobre tareas anteriores ni archivos fuera del alcance de este turno. "
                "Usa `read_file`, `grep_search` o `file_outline` para comprobar llamadores reales en el proyecto. "
                "IGNORA estilo cosmetico o preferencias subjetivas.\n"
                "Cierra siempre con un veredicto claro: `VEREDICTO: APROBADO` (si no hay defectos reales) o "
                "`VEREDICTO: HALLAZGOS` seguido de una lista numerada con `[CRITICO|ALTO|MEDIO] archivo:linea — causa raiz y correccion concreta`.\n\n"
                f"Objetivo a auditar:\n{task}{diff_section}"
            )
        else:
            sub_task_msg = (
                f"[SUBAGENTE ESPECIALIZADO: {role} | modo={sub_mode}]\n"
                "Trabaja de forma autonoma con lecturas paralelas y rigor tecnico. "
                "Devuelve al final evidencia cruda verificada (rutas exactas, rangos de lineas, simbolos y resultados medidos).\n\n"
                f"Objetivo:\n{task}"
            )
        sub_msgs: list[dict[str, Any]] = [
            {"role": "system", "content": sub_sys},
            {"role": "user", "content": sub_task_msg},
        ]

        await emit_event({"type": "subagent_started", "role": role, "mode": sub_mode, "task": task[:180]})
        files_touched: set[str] = set()
        steps_used = 0
        final_summary = ""
        pure_ro = {"list_dir", "find_files", "grep_search", "read_file", "file_outline", "inspect_image"}
        recent_sub_counts: dict[tuple[str, str], int] = {}
        last_sub_sig: tuple[str, str] | None = None
        sub_repeat_count = 0

        for step in range(1, max_steps + 1):
            if cancel_ev.is_set():
                final_summary = "Subagente cancelado por el usuario."
                break
            steps_used = step
            await emit_event({"type": "subagent_step", "role": role, "step": step, "max_steps": max_steps})

            payload = sub_msgs
            stream_res: StreamResult | None = None
            for attempt in range(2):
                try:
                    async with self._inference_turn(cancel_ev):
                        async for ev in self.llama.stream_chat(
                            messages=payload,
                            tools=sub_tools,
                            reasoning_effort=sub_reasoning_effort,
                            # Benchmark A/B: temp=0.4 logra 18/18 vs 14/18 a 0.6 en exactitud de tool calls edit_file
                            temperature=0.4 if sub_reasoning_effort != "off" else 0.1,
                            max_tokens=(
                                self.settings.max_output_tokens
                                if sub_mode == "edit"
                                else min(8192, self.settings.max_output_tokens)
                            ),
                            session_id=f"{session_id}:review" if sub_mode == "review" else f"{session_id}:sub",
                        ):
                            if cancel_ev.is_set():
                                break
                            if ev["type"] == "done":
                                stream_res = ev["result"]
                    break
                except asyncio.CancelledError:
                    break
                except ContextSizeExceededError:
                    if attempt == 0:
                        payload = _fit_messages_to_context(sub_msgs, aggressive=True)
                    else:
                        raise

            if cancel_ev.is_set():
                final_summary = "Subagente cancelado por el usuario."
                break
            if stream_res is None:
                final_summary = "El subagente no recibio respuesta del servidor."
                break

            assistant_entry: dict[str, Any] = {
                "role": "assistant",
                "content": stream_res.content or "",
            }
            if stream_res.tool_calls:
                assistant_entry["tool_calls"] = stream_res.tool_calls
            sub_msgs.append(assistant_entry)

            if not stream_res.tool_calls:
                final_summary = stream_res.content.strip()
                break

            parsed_items: list[tuple[dict[str, Any], str, dict[str, Any], str | None]] = []
            for tc in stream_res.tool_calls:
                fn_name = tc["function"]["name"]
                args_dict = repair_json_args(tc["function"].get("arguments", "{}"))
                if fn_name in ("edit_file", "write_file") and args_dict.get("path"):
                    files_touched.add(str(args_dict["path"]))
                preset: str | None = None
                if fn_name in ("edit_file", "write_file"):
                    recent_sub_counts.clear()
                    sub_repeat_count = 0
                    last_sub_sig = None
                else:
                    sig = (fn_name, json.dumps(args_dict, sort_keys=True, ensure_ascii=False))
                    seen_n = recent_sub_counts.get(sig, 0) + 1
                    recent_sub_counts[sig] = seen_n
                    if sig == last_sub_sig or seen_n >= 2:
                        sub_repeat_count += 1
                    else:
                        last_sub_sig = sig
                        sub_repeat_count = 0
                    if sub_repeat_count >= 1:
                        preset = json.dumps(
                            {
                                "ok": False,
                                "error": "Bucle repetitivo en subagente: no repitas exactamente esta llamada; usa la informacion previa o entrega tu resumen.",
                            },
                            ensure_ascii=False,
                        )
                parsed_items.append((tc, fn_name, args_dict, preset))

            exec_indices = [i for i, item in enumerate(parsed_items) if item[3] is None]
            results_map: dict[int, str] = {
                i: str(item[3]) for i, item in enumerate(parsed_items) if item[3] is not None
            }
            if len(exec_indices) > 1 and all(parsed_items[i][1] in pure_ro for i in exec_indices):
                parallel_outs = await asyncio.gather(
                    *(sub_executor.execute(parsed_items[i][1], parsed_items[i][2]) for i in exec_indices)
                )
                for idx_pos, out in zip(exec_indices, parallel_outs):
                    results_map[idx_pos] = out
            else:
                for i in exec_indices:
                    if cancel_ev.is_set():
                        final_summary = "Subagente cancelado por el usuario."
                        break
                    results_map[i] = await sub_executor.execute(parsed_items[i][1], parsed_items[i][2])
                if cancel_ev.is_set():
                    break

            for i, (tc, _, _, _) in enumerate(parsed_items):
                sub_msgs.append({"role": "tool", "tool_call_id": tc["id"], "content": results_map[i]})

            if sub_repeat_count >= 2:
                final_summary = f"Subagente '{role}' detenido por llamadas repetitivas tras {steps_used} pasos."
                break

        if not final_summary:
            final_summary = f"Subagente '{role}' completo {steps_used} pasos."

        was_cancelled = cancel_ev.is_set()
        await emit_event(
            {
                "type": "subagent_finished",
                "role": role,
                "steps_used": steps_used,
                "files_touched": sorted(files_touched),
                **({"cancelled": True} if was_cancelled else {}),
            }
        )
        result_payload: dict[str, Any] = {
            "ok": not was_cancelled,
            **({"cancelled": True} if was_cancelled else {}),
            "role": role,
            "mode": sub_mode,
            "steps_used": steps_used,
            "files_touched": sorted(files_touched),
            "summary": _truncate_middle(final_summary, 4000),
        }
        if sub_mode == "review":
            result_payload["reviewed_files"] = reviewed_files
        return result_payload

    async def run_turn(
        self,
        *,
        session_id: str,
        req: ChatTurnRequest,
        emit_event: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> dict[str, Any]:
        if session_id in self._running_sessions:
            raise RuntimeError("Ya hay una ejecucion activa en esta sesion.")

        # Prioridad absoluta al primer plano: cancelar cualquier revision silenciosa antes de tomar el GPU/lock.
        await self.cancel_background_reviews(mark_owed=True)

        session = self.storage.get_session(session_id)
        if not session:
            raise KeyError(f"Sesion no encontrada: {session_id}")
        project = self.storage.get_project(session["project_id"])
        if not project:
            raise KeyError(f"Proyecto no encontrado: {session['project_id']}")

        project_root = self.storage.resolve_workspace_root(project, session_id)
        cancel_ev = asyncio.Event()
        thread_cancel_ev = threading.Event()
        self._cancel_events[session_id] = cancel_ev
        self._thread_cancel_events[session_id] = thread_cancel_ev
        self._running_sessions.add(session_id)
        slash_directive, _ = _extract_slash_directive(req.content)
        effective_mode = "plan" if slash_directive == "grill_me" else req.mode
        all_edited_files_in_turn: list[str] = []

        try:
            self.storage.update_session_settings(
                session_id,
                mode=req.mode,
                reasoning_effort=req.reasoning_effort,
            )
            if not session.get("frozen_system_prefix"):
                fresh_prefix = build_system_prefix(
                    project_root,
                    global_skills_dir=self.settings.db_path.parent / "skills",
                )
                self.storage.update_session_settings(
                    session_id,
                    frozen_system_prefix=fresh_prefix,
                )
                session = {**session, "frozen_system_prefix": fresh_prefix}
            prior_msgs = self.storage.list_recent_llm_messages(
                session_id,
                int(session.get("compacted_before_rowid") or 0),
            )
            prior_user_msgs = [m for m in prior_msgs if m.get("role") == "user"]
            is_initial_turn = len(prior_user_msgs) == 0
            prior_outlined_paths: set[str] = set()
            for pm in prior_user_msgs:
                cn = pm.get("context_note") or ""
                for found_p in re.findall(r"\[Outline automatico:\s+([^\s(]+)\s+\(", cn):
                    prior_outlined_paths.add(found_p)

            prev_session_steps = session.get("steps") or []
            req_norm = (req.content or "").strip().lower().translate(str.maketrans("áéíóúüñ", "aeiouun"))
            req_words = re.findall(r"[a-z0-9_]+", req_norm)
            is_short_continue = (
                bool(req_words)
                and len(req_words) <= 3
                and set(req_words).issubset(_AUTO_SIMPLE_CONTINUATIONS)
            )
            had_incomplete_prev_steps = any(
                isinstance(s, dict) and s.get("status") in ("in_progress", "pending")
                for s in prev_session_steps
            )
            is_checklist_continuation = is_short_continue and had_incomplete_prev_steps

            prior_done_step_titles: set[str] = set()
            if not is_checklist_continuation:
                for st in prev_session_steps:
                    if isinstance(st, dict) and str(st.get("status") or "").lower() == "done":
                        t = str(st.get("title") or "").strip().lower()
                        if t:
                            prior_done_step_titles.add(t)
                for pm in prior_msgs:
                    for tc in pm.get("tool_calls") or []:
                        if isinstance(tc, dict) and tc.get("function", {}).get("name") == "update_steps":
                            try:
                                parsed_sa = json.loads(tc["function"].get("arguments") or "{}")
                            except (TypeError, ValueError):
                                parsed_sa = {}
                            for st in parsed_sa.get("steps") or []:
                                if isinstance(st, dict) and str(st.get("status") or "").lower() == "done":
                                    t = str(st.get("title") or "").strip().lower()
                                    if t:
                                        prior_done_step_titles.add(t)
                comp_sum = str(session.get("compacted_summary") or "")
                marker = "[Checklist activo del turno (conserva estos titulos exactos en `update_steps`)]:"
                if marker in comp_sum:
                    before_marker, after_marker = comp_sum.split(marker, 1)
                    for m_title in re.findall(r"^\s*\d+\.\s+\[[^\]]+\]\s+(.+)$", after_marker, re.MULTILINE):
                        t = m_title.strip().lower()
                        if t:
                            prior_done_step_titles.add(t)
                    cleaned_sum = before_marker.rstrip()
                    self.storage.update_session_settings(session_id, compacted_summary=cleaned_sum)
                    session = {**session, "compacted_summary": cleaned_sum}

            initial_user_memories = (
                self.storage.list_user_memories(limit=12)
                if (is_initial_turn and self.settings.ctx_size >= 4096)
                else []
            )
            initial_project_memories = (
                self.storage.list_project_memories(project["id"], limit=12)
                if (is_initial_turn and not project.get("is_scratch") and self.settings.ctx_size >= 4096)
                else []
            )
            user_context_note = await asyncio.to_thread(
                self._build_turn_context_note,
                mode=effective_mode,
                is_scratch=bool(project.get("is_scratch")),
                editor_context=req.editor_context,
                project_root=project_root if self.settings.ctx_size >= 4096 else None,
                user_text=req.content,
                is_initial_turn=is_initial_turn,
                prior_outlined_paths=prior_outlined_paths,
                project_memories=initial_project_memories,
                user_memories=initial_user_memories,
            )
            user_msg = self.storage.add_message(
                session_id,
                "user",
                req.content,
                attachments=req.attachments,
                context_note=user_context_note,
            )
            turn_started_at = str(user_msg.get("created_at") or "")
            turn_user_goal_excerpt = " ".join((req.content or "").split()).strip()[:260]
            # Resolve attachment previews in a single SQLite query
            attachment_ids = user_msg.get("attachments") or []
            if attachment_ids:
                user_msg["attachment_previews"] = self.storage.get_attachment_previews(attachment_ids)
            self.storage.update_session_steps(session_id, [])
            await emit_event({"type": "task_steps_updated", "steps": []})
            await emit_event({"type": "user_message_saved", "message": user_msg})

            def _allowed_prefixes_cb() -> list[str]:
                raw_cfg = load_ui_settings(self.settings.ui_settings_path).get("allowed_command_prefixes")
                return [str(x) for x in raw_cfg if isinstance(x, str)] if isinstance(raw_cfg, list) else []

            ui_cfg_now = load_ui_settings(self.settings.ui_settings_path)
            effective_cmd_policy = req.command_policy or str(
                ui_cfg_now.get("command_policy") or "smart"
            )
            try:
                _initial_ui_mtime_ns = self.settings.ui_settings_path.stat().st_mtime_ns
            except OSError:
                _initial_ui_mtime_ns = -1

            def _command_policy_cb() -> str:
                # Si el usuario cambia los permisos (ej. a Turbo) en la UI durante el turno,
                # aplica de inmediato en el siguiente comando sin romper overrides explicitos.
                try:
                    cur_mtime_ns = self.settings.ui_settings_path.stat().st_mtime_ns
                except OSError:
                    return effective_cmd_policy
                if cur_mtime_ns != _initial_ui_mtime_ns:
                    live_val = str(load_ui_settings(self.settings.ui_settings_path).get("command_policy") or "").strip()
                    if live_val in ("strict", "smart", "workspace_auto"):
                        return live_val
                return effective_cmd_policy
            effective_auto_yield_gpu = (
                bool(req.auto_yield_gpu)
                if req.auto_yield_gpu is not None
                else bool(ui_cfg_now.get("auto_yield_gpu", False))
            )

            async def _subagent_cb(sa_args: dict[str, Any]) -> dict[str, Any]:
                return await self._execute_subagent(
                    session_id=session_id,
                    project_id=project["id"],
                    project_root=project_root,
                    diff_policy=req.diff_policy,
                    auto_approve_readonly_cmds=req.auto_approve_readonly_cmds,
                    auto_yield_gpu=effective_auto_yield_gpu,
                    command_policy=effective_cmd_policy,
                    command_policy_provider=_command_policy_cb,
                    allowed_prefixes_provider=_allowed_prefixes_cb,
                    reasoning_effort=req.reasoning_effort,
                    allow_edit_subagent=(req.mode == "orchestrator"),
                    turn_started_at=turn_started_at,
                    turn_edited_files=list(all_edited_files_in_turn) if all_edited_files_in_turn else None,
                    emit_event=emit_event,
                    cancel_ev=cancel_ev,
                    thread_cancel_ev=thread_cancel_ev,
                    args=sa_args,
                )

            executor = ToolExecutor(
                project_id=project["id"],
                project_root=project_root,
                session_id=session_id,
                storage=self.storage,
                approvals=self.approvals,
                emit_event=emit_event,
                mode=effective_mode,
                diff_policy=req.diff_policy,
                auto_approve_readonly_cmds=req.auto_approve_readonly_cmds,
                command_policy=effective_cmd_policy,
                command_policy_provider=_command_policy_cb,
                allowed_prefixes_provider=_allowed_prefixes_cb,
                command_timeout_s=self.settings.command_timeout_s,
                subagent_runner=_subagent_cb if effective_mode in ("execute", "orchestrator") else None,
                prior_done_step_titles=prior_done_step_titles,
                gpu_yield=self.gpu_yield,
                auto_yield_gpu=effective_auto_yield_gpu,
                cancel_event=thread_cancel_ev,
                global_skills_dir=self.settings.db_path.parent / "skills",
                is_scratch=bool(project.get("is_scratch")),
            )
            if effective_mode == "plan":
                active_tools = PLAN_TOOLS_SCHEMA
            elif effective_mode == "orchestrator":
                active_tools = ORCHESTRATOR_TOOLS_SCHEMA
            else:
                active_tools = EXECUTE_TOOLS_SCHEMA

            last_prior_assistant = next(
                (pm for pm in reversed(prior_msgs) if pm.get("role") == "assistant"),
                None,
            )
            consultative_pause_active = bool(
                last_prior_assistant is not None
                and assistant_message_asked_question(last_prior_assistant)
                and detect_consultative_question(req.content)
            )
            consultative_pause_question = req.content.strip() if consultative_pause_active else ""

            final_assistant: dict[str, Any] | None = None
            last_prompt_tokens = 0
            last_usage_history_len = 0
            last_tool_sig: tuple[str, str] | None = None
            recent_tool_counts: dict[tuple[str, str], int] = {}
            repeat_count = 0
            repeated_error_counts: dict[tuple[str, str, str], int] = {}
            file_hash_history: dict[str, list[str]] = {}
            oscillation_count = 0
            stall_iters = 0
            seen_discovery_sigs: set[tuple[str, str]] = set()
            prev_done_steps_count = sum(
                1
                for s in (session.get("steps") or [])
                if isinstance(s, dict) and s.get("status") == "done"
            )
            pending_loop_warning: str | None = None
            steps_stale_iters = 0
            consecutive_read_iters = 0
            consecutive_read_calls = 0
            consecutive_cmd_failures = 0
            length_continuations = 0
            pending_length_continuation: str | None = None
            edited_code_files_since_verify: list[str] = []
            unresolved_syntax_warnings: dict[str, str] = {}
            verification_commands_passed: list[str] = []
            diff_reviewed_in_turn = False
            verification_gate_count = 0
            max_quality_review_count = 0
            pending_verification_note: str | None = None
            pure_readonly_tools = {"list_dir", "find_files", "grep_search", "read_file", "file_outline", "inspect_image", "render_preview", "update_steps", "search_memory", "search_sessions"}

            def _tool_signature(name: str, args: dict[str, Any]) -> tuple[str, str]:
                """Firma estable de una llamada de herramienta.

                Normaliza los defaults de read_file para que leer un tramo
                explícitamente (start_line/end_line) y leerlo por defecto
                cuenten como la misma lectura.
                """
                norm_args = dict(args)
                if name == "read_file":
                    start = max(1, int(norm_args.get("start_line") or 1))
                    end = max(start, int(norm_args.get("end_line") or (start + 199)))
                    if (end - start + 1) > 800:
                        end = start + 799
                    norm_args["start_line"] = start
                    norm_args["end_line"] = end
                return (name, json.dumps(norm_args, sort_keys=True, ensure_ascii=False))

            def _normalize_error_sig(fn_name: str, args_obj: dict[str, Any], out_obj: dict[str, Any]) -> tuple[str, str, str]:
                if fn_name in ("edit_file", "write_file", "delete_file"):
                    target_key = str(args_obj.get("path") or "").strip().replace("\\", "/").lower()
                elif fn_name == "run_command":
                    target_key = re.sub(r"\s+", " ", str(args_obj.get("command") or "").strip())[:120].lower()
                else:
                    target_key = ""
                raw_err = str(
                    out_obj.get("error") or out_obj.get("stderr") or out_obj.get("stdout") or ""
                ).strip()
                norm_err = re.sub(r"0x[0-9a-fA-F]+", "0xHEX", raw_err)
                norm_err = re.sub(r"\b\d+\b", "N", norm_err)
                norm_err = re.sub(r"\s+", " ", norm_err).strip().lower()[:160]
                return (fn_name, target_key, norm_err)
            attachment_cache: dict[str, dict[str, Any] | None] = {}
            turn_base_effort: str | None = None
            escalated_turn_effort = False
            effective_ctx_size = await self._resolve_effective_ctx_size()
            vision_supported = await self._resolve_vision_supported()
            compaction_trigger = self._resolve_compaction_threshold(effective_ctx_size)
            soft_prune_trigger = int(0.70 * compaction_trigger)
            prune_tools_before_rowid = 0

            for iteration in range(1, self.settings.max_iterations + 1):
                if cancel_ev.is_set():
                    await emit_event({"type": "run_cancelled", "iteration": iteration})
                    break

                session = self.storage.get_session(session_id) or session
                if last_prompt_tokens > 0:
                    prev_rowid = int(session.get("compacted_before_rowid") or 0)
                    session = await self._maybe_compact(
                        session=session,
                        last_prompt_tokens=last_prompt_tokens,
                        emit_event=emit_event,
                        cancel_ev=cancel_ev,
                        effective_ctx_size=effective_ctx_size,
                    )
                    if int(session.get("compacted_before_rowid") or 0) != prev_rowid:
                        if not session.get("frozen_system_prefix"):
                            refreshed_prefix = build_system_prefix(
                                project_root,
                                global_skills_dir=self.settings.db_path.parent / "skills",
                            )
                            self.storage.update_session_settings(
                                session_id,
                                frozen_system_prefix=refreshed_prefix,
                            )
                            session = {**session, "frozen_system_prefix": refreshed_prefix}
                        last_prompt_tokens = 0
                        prune_tools_before_rowid = 0
                        recent_tool_counts.clear()
                        last_tool_sig = None
                        repeat_count = 0

                history = self.storage.list_recent_llm_messages(
                    session_id,
                    int(session.get("compacted_before_rowid") or 0),
                )
                llm_messages = self._build_llm_messages(
                    project_root=project_root,
                    session=session,
                    history=history,
                    mode=req.mode,
                    editor_context=req.editor_context,
                    attachment_cache=attachment_cache,
                    is_scratch=bool(project.get("is_scratch")),
                    prune_tools_before_rowid=prune_tools_before_rowid,
                    include_media=vision_supported,
                )

                est_tokens = 0
                req_max_tokens = self.settings.max_output_tokens
                if effective_ctx_size >= 2048:
                    # En contextos compactos (16K-36K), permitir hasta la mitad del contexto cuando el prompt es pequeno
                    # (p. ej. 8192 en 16K para no truncar write_file grandes); available_out lo recorta dinamicamente abajo.
                    if effective_ctx_size <= 36864:
                        req_max_tokens = min(req_max_tokens, max(4096, effective_ctx_size // 2))
                    est_tokens = self._estimate_session_prompt_tokens(
                        history=history,
                        llm_messages=llm_messages,
                        last_prompt_tokens=last_prompt_tokens,
                        last_usage_history_len=last_usage_history_len,
                        tools=active_tools,
                    )
                    # Nivel 1: poda ligera sin LLM de salidas viejas extensas de tools antes de compactar.
                    # Congela `prune_tools_before_rowid` para conservar el KV Prefix Cache en pasos siguientes.
                    if effective_ctx_size >= 4096 and est_tokens >= soft_prune_trigger:
                        new_prune_rowid, pruned_cnt = self._compute_level1_prune_rowid(
                            history,
                            keep_recent_tools=6,
                            current_prune_rowid=prune_tools_before_rowid,
                        )
                        if pruned_cnt > 0 and new_prune_rowid > prune_tools_before_rowid:
                            prune_tools_before_rowid = new_prune_rowid
                            llm_messages = self._build_llm_messages(
                                project_root=project_root,
                                session=session,
                                history=history,
                                mode=req.mode,
                                editor_context=req.editor_context,
                                attachment_cache=attachment_cache,
                                is_scratch=bool(project.get("is_scratch")),
                                prune_tools_before_rowid=prune_tools_before_rowid,
                                include_media=vision_supported,
                            )
                            last_prompt_tokens = 0
                            est_tokens = _estimate_payload_tokens(llm_messages, active_tools)
                            await emit_event(
                                {
                                    "type": "context_pruned",
                                    "pruned_tools": pruned_cnt,
                                    "est_tokens_after": est_tokens,
                                }
                            )

                    preflight_limit = min(int(0.85 * effective_ctx_size), effective_ctx_size - 2048)
                    if est_tokens >= preflight_limit:
                        prev_rowid = int(session.get("compacted_before_rowid") or 0)
                        session = await self._maybe_compact(
                            session=session,
                            last_prompt_tokens=est_tokens,
                            emit_event=emit_event,
                            force=True,
                            cancel_ev=cancel_ev,
                            effective_ctx_size=effective_ctx_size,
                        )
                        if int(session.get("compacted_before_rowid") or 0) != prev_rowid:
                            if not session.get("frozen_system_prefix"):
                                refreshed_prefix = build_system_prefix(
                                    project_root,
                                    global_skills_dir=self.settings.db_path.parent / "skills",
                                )
                                self.storage.update_session_settings(
                                    session_id,
                                    frozen_system_prefix=refreshed_prefix,
                                )
                                session = {**session, "frozen_system_prefix": refreshed_prefix}
                            last_prompt_tokens = 0
                            prune_tools_before_rowid = 0
                            recent_tool_counts.clear()
                            last_tool_sig = None
                            repeat_count = 0
                        history = self.storage.list_recent_llm_messages(
                            session_id,
                            int(session.get("compacted_before_rowid") or 0),
                        )
                        llm_messages = self._build_llm_messages(
                            project_root=project_root,
                            session=session,
                            history=history,
                            mode=req.mode,
                            attachment_cache=attachment_cache,
                            is_scratch=bool(project.get("is_scratch")),
                            prune_tools_before_rowid=prune_tools_before_rowid,
                            include_media=vision_supported,
                        )
                        est_tokens = self._estimate_session_prompt_tokens(
                            history=history,
                            llm_messages=llm_messages,
                            last_prompt_tokens=last_prompt_tokens,
                            last_usage_history_len=last_usage_history_len,
                            tools=active_tools,
                        )
                        if est_tokens >= preflight_limit:
                            llm_messages = _fit_messages_to_context(
                                llm_messages,
                                aggressive=(est_tokens >= effective_ctx_size - 1024),
                            )
                            est_tokens = _estimate_payload_tokens(llm_messages, active_tools)

                    if est_tokens > 0:
                        safe_prompt_est = int(est_tokens * 1.15) + 512
                        available_out = max(512, effective_ctx_size - safe_prompt_est)
                        req_max_tokens = min(req_max_tokens, available_out)

                if turn_base_effort is None:
                    turn_base_effort = _resolve_auto_reasoning_effort(
                        requested_effort=req.reasoning_effort,
                        mode=req.mode,
                        user_content=req.content,
                        attachments_count=len(req.attachments),
                        history=history,
                    )
                    if req.quality_profile == "max_quality" and req.reasoning_effort == "auto":
                        turn_base_effort = "high"
                    if consultative_pause_active and req.reasoning_effort == "auto":
                        turn_base_effort = "high"
                iter_reasoning_effort = (
                    "high"
                    if (req.reasoning_effort == "auto" and escalated_turn_effort)
                    else turn_base_effort
                )
                if consecutive_cmd_failures >= 3 and iter_reasoning_effort in ("low", "medium"):
                    iter_reasoning_effort = "high"
                    if req.reasoning_effort == "auto":
                        escalated_turn_effort = True
                if pending_length_continuation == "truncated_tool" and iter_reasoning_effort in ("high", "xhigh"):
                    iter_reasoning_effort = "low"

                await emit_event(
                    {
                        "type": "iteration_started",
                        "iteration": iteration,
                        "reasoning_effort": iter_reasoning_effort,
                    }
                )

                stream_res: StreamResult | None = None
                active_payload = llm_messages
                extra_ephemeral_notes: list[str] = []
                current_steps = session.get("steps") or []
                if (
                    not consultative_pause_active
                    and steps_stale_iters >= 3
                    and any(
                        isinstance(s, dict) and s.get("status") in ("in_progress", "pending")
                        for s in current_steps
                    )
                ):
                    active_step = next(
                        (s for s in current_steps if isinstance(s, dict) and s.get("status") == "in_progress"),
                        None,
                    )
                    step_label = str(active_step.get("title")) if active_step else "paso actual"
                    checklist_lines = "\n".join(
                        f"  {idx}. [{str(s.get('status') or 'pending')}] {str(s.get('title') or '').strip()}"
                        for idx, s in enumerate(current_steps, start=1)
                        if isinstance(s, dict) and str(s.get("title") or "").strip()
                    )
                    extra_ephemeral_notes.append(
                        f"[RECORDATORIO DE CHECKLIST: llevas varias iteraciones con '{step_label}' en progreso. "
                        "Si ya pasaste a otra etapa, actualiza `update_steps` en paralelo con tu siguiente herramienta "
                        "conservando exactamente estos titulos y pasos `done` salvo bloqueo real:\n"
                        f"{checklist_lines}]"
                    )
                    steps_stale_iters = 0
                if self.settings.max_iterations >= 12 and iteration == self.settings.max_iterations - 4:
                    extra_ephemeral_notes.append(
                        "[AVISO DE PRESUPUESTO: quedan 5 iteraciones antes del limite de seguridad. "
                        "Evita mas exploracion innecesaria y aplica, verifica o consolida ya los cambios pendientes.]"
                    )
                if pending_length_continuation == "truncated_tool":
                    extra_ephemeral_notes.append(
                        f"[AVISO DEL SISTEMA: Tu turno anterior alcanzo el limite de tokens de salida ({req_max_tokens} tokens) "
                        "mientras razonabas o generabas una llamada de herramienta demasiado grande (`write_file`), por lo que "
                        "la llamada quedo truncada y NO se aplico ningun archivo. Se redujo temporalmente el razonamiento a 'low' "
                        "para darte mas margen: NO intentes escribir todo en un solo `write_file` enorme; divide el codigo en "
                        "archivos pequenos y modulares (<200 lineas por llamada, ej. `index.html`, `styles.css`, `game.js`) "
                        "o crea primero un esqueleto limpio y agrega secciones con `edit_file`.]"
                    )
                    pending_length_continuation = None
                elif pending_length_continuation == "text":
                    extra_ephemeral_notes.append(
                        "[AVISO DEL SISTEMA: Tu respuesta anterior se corto al alcanzar el limite de tokens de salida. "
                        "Continua exactamente desde la ultima palabra sin repetir lo ya escrito.]"
                    )
                    pending_length_continuation = None
                if pending_verification_note:
                    extra_ephemeral_notes.append(pending_verification_note)
                    pending_verification_note = None

                iter_tools = active_tools
                if consultative_pause_active:
                    iter_tools = [
                        t
                        for t in active_tools
                        if t.get("function", {}).get("name") in _CONSULTATIVE_READONLY_TOOLS
                    ]
                    q_excerpt = consultative_pause_question[:240]
                    q_line = f' Duda del usuario: "{q_excerpt}".' if q_excerpt else ""
                    extra_ephemeral_notes.append(
                        "[PAUSA CONSULTIVA ACTIVA: El usuario respondio a tu pregunta con otra pregunta o duda en lugar "
                        f"de confirmar ejecucion.{q_line} Las herramientas de edicion, ejecucion y encuesta estan "
                        "deshabilitadas temporalmente en este turno. Usa solo herramientas de lectura si necesitas "
                        "verificar algo puntual del codigo; responde directamente en el chat analizando su duda, "
                        "explicando pros/contras, dando opciones concretas con tu recomendacion, y cede la palabra "
                        "esperando su confirmacion antes de modificar nada.]"
                    )
                elif req.mode in ("execute", "orchestrator"):
                    if consecutive_read_iters >= 20:
                        filtered = [
                            t
                            for t in active_tools
                            if t.get("function", {}).get("name") not in _DISCOVERY_TOOLS
                        ]
                        if filtered:
                            iter_tools = filtered
                        extra_ephemeral_notes.append(
                            f"[FRENO ESTRICTO DE LECTURA ACTIVO: llevas {consecutive_read_iters} iteraciones ({consecutive_read_calls} llamadas) "
                            "seguidas solo leyendo sin actuar. Las herramientas de lectura quedan pausadas temporalmente en este paso: "
                            "aplica ahora tus ediciones (`edit_file`/`write_file`), ejecuta verificacion (`run_command`), delega, pregunta con `ask_question`, "
                            "o entrega ya tu respuesta final.]"
                        )
                    elif consecutive_read_iters >= 14:
                        filtered = [
                            t
                            for t in active_tools
                            if t.get("function", {}).get("name") not in _BROAD_DISCOVERY_TOOLS
                        ]
                        if filtered:
                            iter_tools = filtered
                        extra_ephemeral_notes.append(
                            f"[FRENO DE EXPLORACION ACTIVO: llevas {consecutive_read_iters} iteraciones ({consecutive_read_calls} llamadas) "
                            "seguidas solo leyendo sin editar, delegar ni preguntar. Las busquedas amplias quedan pausadas en este paso: "
                            "usa `read_file` puntual si falta 1 archivo, delega con `run_subagent(mode='readonly')`, consulta con `ask_question`, "
                            "aplica tus ediciones o entrega ya tu diagnostico final.]"
                        )
                    elif consecutive_read_iters >= 8 or consecutive_read_calls >= 18:
                        extra_ephemeral_notes.append(
                            f"[CONTROL ANTI-DERIVA: llevas {consecutive_read_iters} iteraciones ({consecutive_read_calls} llamadas) "
                            "consecutivas de solo lectura sin avanzar. Consolida hallazgos: delega busqueda extensa a `run_subagent`, "
                            "resuelve dudas con `ask_question`, o pasa a editar/concluir.]"
                        )
                elif consecutive_read_iters >= 14 or consecutive_read_calls >= 24:
                    extra_ephemeral_notes.append(
                        f"[CONTROL ANTI-DERIVA (PLAN): llevas {consecutive_read_iters} iteraciones leyendo. "
                        "Sintetiza ya el plan con `save_artifact`, pregunta con `ask_question` si falta definir algo, o entrega tu respuesta.]"
                    )

                if pending_loop_warning:
                    extra_ephemeral_notes.append(pending_loop_warning)
                    pending_loop_warning = None

                if stall_iters >= 8:
                    extra_ephemeral_notes.append(
                        f"[ALERTA DE ESTANCAMIENTO: llevas {stall_iters} iteraciones consecutivas sin progreso "
                        "verificable (sin ediciones validas nuevas, tests en verde ni avance de pasos). "
                        "Reevalua la causa raiz con otro enfoque o explica al usuario exactamente que bloquea la tarea.]"
                    )

                if consecutive_cmd_failures >= 3:
                    extra_ephemeral_notes.append(
                        f"[ALERTA DE ENSAYO-Y-ERROR: los ultimos {consecutive_cmd_failures} comandos `run_command` fallaron consecutivamente. "
                        "Deten las pruebas a ciegas, analiza la causa raiz exacta a partir del stderr/codigo de salida "
                        "o pregunta con `ask_question` si falta configuracion.]"
                    )

                if extra_ephemeral_notes:
                    active_payload = [
                        *llm_messages,
                        {"role": "user", "content": "\n".join(extra_ephemeral_notes)},
                    ]
                for attempt in range(3):
                    pending_delta_type: str | None = None
                    pending_delta_buf: list[str] = []
                    last_delta_flush = time.monotonic()

                    async def _flush_deltas() -> None:
                        nonlocal pending_delta_type, pending_delta_buf, last_delta_flush
                        if pending_delta_type and pending_delta_buf:
                            await emit_event({"type": pending_delta_type, "delta": "".join(pending_delta_buf)})
                        pending_delta_type = None
                        pending_delta_buf = []
                        last_delta_flush = time.monotonic()

                    ctx_exceeded_toks: int | None = None
                    try:
                        async with self._inference_turn(cancel_ev):
                            async for ev in self.llama.stream_chat(
                                messages=active_payload,
                                tools=iter_tools,
                                reasoning_effort=iter_reasoning_effort,
                                # Benchmark A/B: temp=0.4 logra 18/18 vs 14/18 a 0.6 en exactitud de tool calls edit_file
                                temperature=0.4 if iter_reasoning_effort != "off" else 0.1,
                                max_tokens=req_max_tokens,
                                session_id=session_id,
                            ):
                                if cancel_ev.is_set():
                                    await _flush_deltas()
                                    break
                                ev_type = ev["type"]
                                if ev_type in ("thinking_delta", "content_delta"):
                                    delta_str = str(ev.get("delta") or "")
                                    if not delta_str:
                                        continue
                                    if pending_delta_type and pending_delta_type != ev_type:
                                        await _flush_deltas()
                                    pending_delta_type = ev_type
                                    pending_delta_buf.append(delta_str)
                                    buf_len = sum(len(x) for x in pending_delta_buf)
                                    if buf_len >= 120 or (time.monotonic() - last_delta_flush) >= 0.035:
                                        await _flush_deltas()
                                elif ev_type in ("llm_phase", "tool_call_progress"):
                                    await _flush_deltas()
                                    await emit_event(ev)
                                elif ev_type == "done":
                                    await _flush_deltas()
                                    stream_res = ev["result"]
                        await _flush_deltas()
                        break
                    except asyncio.CancelledError:
                        await _flush_deltas()
                        cancel_ev.set()
                        break
                    except ContextSizeExceededError as exc:
                        await _flush_deltas()
                        if attempt >= 2:
                            raise
                        if exc.ctx_size and exc.ctx_size >= 2048:
                            observer = getattr(self.llama, "observe_runtime_ctx_size", None)
                            if callable(observer):
                                observer(exc.ctx_size)
                            effective_ctx_size = min(effective_ctx_size, int(exc.ctx_size))
                            compaction_trigger = self._resolve_compaction_threshold(effective_ctx_size)
                            soft_prune_trigger = int(0.70 * compaction_trigger)
                        ctx_exceeded_toks = exc.prompt_tokens or effective_ctx_size

                    if ctx_exceeded_toks is not None:
                        session = await self._maybe_compact(
                            session=session,
                            last_prompt_tokens=ctx_exceeded_toks,
                            emit_event=emit_event,
                            force=True,
                            keep_recent=4 if attempt == 0 else 2,
                            cancel_ev=cancel_ev,
                            effective_ctx_size=effective_ctx_size,
                        )
                        last_prompt_tokens = 0
                        prune_tools_before_rowid = 0
                        history = self.storage.list_recent_llm_messages(
                            session_id,
                            int(session.get("compacted_before_rowid") or 0),
                        )
                        rebuilt = self._build_llm_messages(
                            project_root=project_root,
                            session=session,
                            history=history,
                            mode=req.mode,
                            attachment_cache=attachment_cache,
                            is_scratch=bool(project.get("is_scratch")),
                            include_media=vision_supported,
                        )
                        active_payload = _fit_messages_to_context(rebuilt, aggressive=(attempt >= 1))
                        if effective_ctx_size >= 2048:
                            req_max_tokens = min(req_max_tokens, 2048 if attempt == 0 else 1024)

                if cancel_ev.is_set():
                    await emit_event({"type": "run_cancelled", "iteration": iteration})
                    break
                if stream_res is None:
                    raise RuntimeError("No se recibio respuesta final del servidor de inferencia.")

                usage = dict(stream_res.usage or {})
                if stream_res.timings:
                    usage["timings"] = stream_res.timings
                usage["reasoning_effort"] = iter_reasoning_effort
                prompt_toks = int(usage.get("prompt_tokens") or 0)
                comp_toks = int(usage.get("completion_tokens") or 0)
                last_prompt_tokens = prompt_toks
                last_usage_history_len = len(history)
                self.storage.update_session_settings(
                    session_id,
                    add_prompt_tokens=prompt_toks,
                    add_completion_tokens=comp_toks,
                )
                if prompt_toks >= compaction_trigger:
                    handled_by_level1 = False
                    if effective_ctx_size >= 4096:
                        new_prune_rowid, pruned_cnt = self._compute_level1_prune_rowid(
                            history,
                            keep_recent_tools=6,
                            current_prune_rowid=prune_tools_before_rowid,
                        )
                        if pruned_cnt > 0 and new_prune_rowid > prune_tools_before_rowid:
                            prune_tools_before_rowid = new_prune_rowid
                            pruned_msgs = self._build_llm_messages(
                                project_root=project_root,
                                session=session,
                                history=history,
                                mode=req.mode,
                                editor_context=req.editor_context,
                                attachment_cache=attachment_cache,
                                is_scratch=bool(project.get("is_scratch")),
                                prune_tools_before_rowid=prune_tools_before_rowid,
                                include_media=vision_supported,
                            )
                            pruned_est = _estimate_payload_tokens(pruned_msgs, active_tools)
                            await emit_event(
                                {
                                    "type": "context_pruned",
                                    "pruned_tools": pruned_cnt,
                                    "est_tokens_after": pruned_est,
                                }
                            )
                            if pruned_est < compaction_trigger:
                                last_prompt_tokens = 0
                                handled_by_level1 = True
                    if not handled_by_level1:
                        prev_rowid = int(session.get("compacted_before_rowid") or 0)
                        session = await self._maybe_compact(
                            session=session,
                            last_prompt_tokens=prompt_toks,
                            emit_event=emit_event,
                            cancel_ev=cancel_ev,
                            effective_ctx_size=effective_ctx_size,
                        )
                        if int(session.get("compacted_before_rowid") or 0) != prev_rowid:
                            if not session.get("frozen_system_prefix"):
                                refreshed_prefix = build_system_prefix(
                                    project_root,
                                    global_skills_dir=self.settings.db_path.parent / "skills",
                                )
                                self.storage.update_session_settings(
                                    session_id,
                                    frozen_system_prefix=refreshed_prefix,
                                )
                                session = {**session, "frozen_system_prefix": refreshed_prefix}
                            last_prompt_tokens = 0
                            prune_tools_before_rowid = 0
                            recent_tool_counts.clear()
                            last_tool_sig = None
                            repeat_count = 0

                assistant_msg = self.storage.add_message(
                    session_id,
                    "assistant",
                    stream_res.content,
                    reasoning_content=stream_res.reasoning_content or None,
                    tool_calls=stream_res.tool_calls or None,
                    usage=usage or None,
                )
                final_assistant = assistant_msg
                await emit_event({"type": "assistant_message", "message": assistant_msg})

                if not stream_res.tool_calls:
                    if (
                        stream_res.finish_reason == "length"
                        and length_continuations < 2
                        and iteration < self.settings.max_iterations
                        and not cancel_ev.is_set()
                    ):
                        length_continuations += 1
                        trimmed_out = (stream_res.content or "").strip()
                        is_truncated_tool = (not trimmed_out) or (
                            bool(stream_res.reasoning_content)
                            and len(trimmed_out) < 240
                            and comp_toks >= 1024
                        )
                        pending_length_continuation = "truncated_tool" if is_truncated_tool else "text"
                        continue

                    # Compuerta de Auto-Verificacion (max 1 intercepcion por turno, solo Ejecutar/Orquestador)
                    final_answer_anchor = (
                        f" Al cerrar, redacta tu respuesta final COMPLETA orientada a la peticion original del usuario "
                        f"(\"{turn_user_goal_excerpt}\"), resumiendo todo lo implementado para su solicitud junto con las "
                        f"verificaciones/correcciones aplicadas (NO respondas solo sobre esta verificacion interna ni "
                        f"reemplaces el checklist principal de `update_steps`)."
                    )
                    if (
                        req.mode in ("execute", "orchestrator")
                        and not consultative_pause_active
                        and not cancel_ev.is_set()
                        and verification_gate_count < 1
                        and iteration < self.settings.max_iterations - 1
                    ):
                        if unresolved_syntax_warnings:
                            warn_lines = "\n".join(
                                f"- {fp}: {msg}" for fp, msg in list(unresolved_syntax_warnings.items())[:5]
                            )
                            pending_verification_note = (
                                "[COMPUERTA DE VERIFICACION — ERRORES SINTACTICOS SIN RESOLVER: "
                                "Quedaron advertencias `syntax_warning` pendientes en tus ediciones:\n"
                                f"{warn_lines}\n"
                                f"Corrige estos errores con `edit_file` y verifica antes de cerrar tu respuesta final.{final_answer_anchor}]"
                            )
                            verification_gate_count += 1
                            await emit_event(
                                {
                                    "type": "verification_gate",
                                    "reason": "syntax_warning",
                                    "files": list(unresolved_syntax_warnings.keys()),
                                }
                            )
                            continue

                        if edited_code_files_since_verify and not assistant_message_asked_question(assistant_msg):
                            verify_hint = _detect_project_verification_hint(
                                project_root,
                                edited_code_files_since_verify,
                            )
                            if verify_hint:
                                files_str = ", ".join(edited_code_files_since_verify[:6])
                                review_tip = (
                                    " Si lo consideras util, puedes lanzar tambien `run_subagent(role='Revisor de Diff', mode='review', ...)`."
                                    if len(edited_code_files_since_verify) >= 2 and not diff_reviewed_in_turn
                                    else ""
                                )
                                pending_verification_note = (
                                    f"[COMPUERTA DE VERIFICACION: Modificaste codigo ({files_str}) sin ejecutar "
                                    f"verificacion posterior tras tu ultima edicion. Ejecuta ahora {verify_hint} "
                                    f"con `run_command` para comprobar que todo compila y pasa en verde (si falla, "
                                    f"corrigelo antes de cerrar; si no es posible ejecutarlo, explica el motivo exacto)."
                                    f"{review_tip}{final_answer_anchor}]"
                                )
                                verification_gate_count += 1
                                await emit_event(
                                    {
                                        "type": "verification_gate",
                                        "reason": "unverified_edits",
                                        "files": list(edited_code_files_since_verify),
                                        "hint": verify_hint,
                                    }
                                )
                                continue

                    # Perfil "Maxima Calidad": auditoria adversarial automatica del diff del turno actual antes de cerrar
                    if (
                        req.quality_profile == "max_quality"
                        and req.mode in ("execute", "orchestrator")
                        and not consultative_pause_active
                        and not cancel_ev.is_set()
                        and all_edited_files_in_turn
                        and not diff_reviewed_in_turn
                        and max_quality_review_count < 1
                        and iteration < self.settings.max_iterations - 1
                        and not assistant_message_asked_question(assistant_msg)
                    ):
                        max_quality_review_count += 1
                        review_res = await self._execute_subagent(
                            session_id=session_id,
                            project_id=project["id"],
                            project_root=project_root,
                            diff_policy=req.diff_policy,
                            auto_approve_readonly_cmds=req.auto_approve_readonly_cmds,
                            command_policy=effective_cmd_policy,
                            command_policy_provider=_command_policy_cb,
                            allowed_prefixes_provider=_allowed_prefixes_cb,
                            reasoning_effort="high",
                            allow_edit_subagent=False,
                            turn_started_at=turn_started_at,
                            turn_edited_files=list(all_edited_files_in_turn),
                            emit_event=emit_event,
                            cancel_ev=cancel_ev,
                            thread_cancel_ev=thread_cancel_ev,
                            args={
                                "role": "Revisor de Diff (Maxima Calidad)",
                                "mode": "review",
                                "max_steps": 8,
                                "task": (
                                    f"Audita EXCLUSIVAMENTE los cambios del turno actual ({', '.join(all_edited_files_in_turn[:12])}) "
                                    f"para la peticion del usuario: {(req.content or '')[:400]}"
                                ),
                            },
                        )
                        diff_reviewed_in_turn = bool(review_res.get("ok"))
                        review_summary = str(review_res.get("summary") or "").strip()
                        has_findings = (
                            "VEREDICTO: HALLAZGOS" in review_summary.upper()
                            and "VEREDICTO: APROBADO" not in review_summary.upper()
                        )
                        if has_findings:
                            pending_verification_note = (
                                "[AUDITORIA ADVERSARIAL (PERFIL MAXIMA CALIDAD) — HALLAZGOS DETECTADOS EN ESTE TURNO:\n"
                                f"{_truncate_middle(review_summary, 2800)}\n"
                                f"Analiza estos hallazgos reales, corrige los defectos validos y verifica antes de cerrar.{final_answer_anchor}]"
                            )
                            await emit_event(
                                {
                                    "type": "verification_gate",
                                    "reason": "adversarial_review_findings",
                                    "files": list(all_edited_files_in_turn),
                                }
                            )
                            continue

                    verification_summary = {
                        "edited_files": list(all_edited_files_in_turn),
                        "verified": bool(verification_commands_passed) and not edited_code_files_since_verify,
                        "verification_commands": list(verification_commands_passed),
                        "reviewed": diff_reviewed_in_turn,
                        "quality_profile": req.quality_profile,
                        "unresolved_syntax_warnings": dict(unresolved_syntax_warnings),
                    }
                    await emit_event(
                        {
                            "type": "run_finished",
                            "reason": "completed",
                            "iterations": iteration,
                            "usage": usage,
                            "verification": verification_summary,
                        }
                    )
                    if slash_directive != "learn" and not consultative_pause_active and not cancel_ev.is_set():
                        self._schedule_background_memory_review(
                            session_id=session_id,
                            project_id=project["id"],
                            project_root=project_root,
                            session=session,
                            is_scratch=bool(project.get("is_scratch")),
                            mode=req.mode,
                            user_text=req.content,
                            iterations=iteration,
                            had_edited_files=bool(all_edited_files_in_turn),
                            had_verified_commands=bool(verification_commands_passed),
                            tools_schema=iter_tools,
                            resolved_effort=iter_reasoning_effort,
                            prune_tools_before_rowid=prune_tools_before_rowid,
                            include_media=vision_supported,
                            emit_event=emit_event,
                        )
                    return {
                        "status": "completed",
                        "message": final_assistant,
                        "iterations": iteration,
                        "verification": verification_summary,
                    }

                prepared_calls: list[dict[str, Any]] = []
                abort_threshold = 2
                for tc in stream_res.tool_calls:
                    if cancel_ev.is_set():
                        break
                    fn_name = tc["function"]["name"]
                    raw_args = tc["function"].get("arguments", "{}")
                    parsed_args = repair_json_args(raw_args)

                    await emit_event(
                        {
                            "type": "tool_call_started",
                            "tool_call_id": tc["id"],
                            "name": fn_name,
                            "arguments": parsed_args,
                        }
                    )
                    if "_raw_invalid_json" in parsed_args:
                        if stream_res.finish_reason == "length":
                            err_msg = (
                                f"La llamada a '{fn_name}' se trunco al alcanzar el limite de tokens "
                                f"({self.settings.max_output_tokens}). Divide el codigo en modulos mas "
                                "pequenos o escribe secciones mas cortas por archivo."
                            )
                        else:
                            err_msg = "Argumentos JSON invalidos en tool call."
                        prepared_calls.append(
                            {
                                "tc": tc,
                                "name": fn_name,
                                "args": parsed_args,
                                "preset_output": json.dumps({"ok": False, "error": err_msg}, ensure_ascii=False),
                            }
                        )
                    else:
                        sig = _tool_signature(fn_name, parsed_args)
                        if fn_name in ("edit_file", "write_file", "run_command", "update_steps"):
                            if fn_name != "update_steps":
                                recent_tool_counts.clear()
                            repeat_count = 0
                            last_tool_sig = sig
                        else:
                            seen_n = recent_tool_counts.get(sig, 0) + 1
                            recent_tool_counts[sig] = seen_n
                            if sig == last_tool_sig or seen_n >= 2:
                                repeat_count += 1
                            else:
                                last_tool_sig = sig
                                repeat_count = 0

                        # Umbrales por tipo: las llamadas de escritura/comando
                        # duplicadas se cortan enseguida; las de solo lectura
                        # (p.ej. releer un tramo tras editar) toleran más
                        # repeticiones antes de abortar el turno.
                        is_readonly = fn_name in pure_readonly_tools and fn_name != "update_steps"
                        warn_threshold = 1
                        abort_threshold = 2
                        if is_readonly and sig != last_tool_sig:
                            warn_threshold = 3
                            abort_threshold = 4

                        if repeat_count >= warn_threshold:
                            prepared_calls.append(
                                {
                                    "tc": tc,
                                    "name": fn_name,
                                    "args": parsed_args,
                                    "preset_output": json.dumps(
                                        {
                                            "ok": False,
                                            "error": (
                                                "Bucle repetitivo detectado: ya ejecutaste exactamente esta misma llamada "
                                                "y obtuviste su resultado. No la repitas; pasa al siguiente paso o entrega tu respuesta final."
                                            ),
                                        },
                                        ensure_ascii=False,
                                    ),
                                }
                            )
                        elif fn_name == "run_command":
                            redundant_msg = _detect_redundant_shell_read_cmd(
                                str(parsed_args.get("command") or "")
                            )
                            if redundant_msg:
                                prepared_calls.append(
                                    {
                                        "tc": tc,
                                        "name": fn_name,
                                        "args": parsed_args,
                                        "redundant_shell_read": True,
                                        "preset_output": json.dumps(
                                            {"ok": False, "error": redundant_msg},
                                            ensure_ascii=False,
                                        ),
                                    }
                                )
                            else:
                                prepared_calls.append(
                                    {"tc": tc, "name": fn_name, "args": parsed_args, "preset_output": None}
                                )
                        else:
                            prepared_calls.append(
                                {"tc": tc, "name": fn_name, "args": parsed_args, "preset_output": None}
                            )

                exec_indices = [i for i, item in enumerate(prepared_calls) if item["preset_output"] is None]
                can_parallelize = len(exec_indices) > 1 and all(
                    prepared_calls[i]["name"] in pure_readonly_tools for i in exec_indices
                )
                if can_parallelize:
                    parallel_outputs = await asyncio.gather(
                        *(
                            executor.execute(prepared_calls[i]["name"], prepared_calls[i]["args"])
                            for i in exec_indices
                        )
                    )
                    for idx_pos, out_str in zip(exec_indices, parallel_outputs):
                        prepared_calls[idx_pos]["preset_output"] = out_str
                else:
                    for i in exec_indices:
                        if cancel_ev.is_set():
                            break
                        item = prepared_calls[i]
                        item["preset_output"] = await executor.execute(item["name"], item["args"])

                for item in prepared_calls:
                    if item["preset_output"] is None:
                        break
                    tc = item["tc"]
                    fn_name = item["name"]
                    tool_output = str(item["preset_output"])
                    tool_msg = self.storage.add_message(
                        session_id,
                        "tool",
                        tool_output,
                        tool_call_id=tc["id"],
                    )
                    await emit_event(
                        {
                            "type": "tool_call_finished",
                            "tool_call_id": tc["id"],
                            "name": fn_name,
                            "output": tool_output,
                            "message": tool_msg,
                        }
                    )
                if any(item["name"] == "update_steps" for item in prepared_calls):
                    steps_stale_iters = 0
                else:
                    steps_stale_iters += 1

                # Contadores semanticos anti-deriva, anti-bucles de error, oscilacion A->B->A y estancamiento
                discovery_calls_now = 0
                had_productive_action = False
                made_net_progress = False
                hard_loop_reason: str | None = None
                for item in prepared_calls:
                    fn_name = item["name"]
                    item_args = item.get("args") if isinstance(item.get("args"), dict) else {}
                    try:
                        parsed_out = json.loads(str(item.get("preset_output") or "{}"))
                    except Exception:
                        parsed_out = {}
                    out_dict = parsed_out if isinstance(parsed_out, dict) else {}
                    call_ok = out_dict.get("ok") is True

                    if fn_name in _DISCOVERY_TOOLS or item.get("redundant_shell_read"):
                        discovery_calls_now += 1
                        if call_ok and not item.get("redundant_shell_read"):
                            d_sig = _tool_signature(fn_name, item_args)
                            if d_sig not in seen_discovery_sigs:
                                seen_discovery_sigs.add(d_sig)
                                if consecutive_read_iters < 14:
                                    made_net_progress = True
                    elif fn_name == "update_steps" and call_ok:
                        cur_steps_now = (self.storage.get_session(session_id) or session).get("steps") or []
                        done_now = sum(
                            1 for s in cur_steps_now if isinstance(s, dict) and s.get("status") == "done"
                        )
                        if done_now > prev_done_steps_count:
                            prev_done_steps_count = done_now
                            made_net_progress = True
                    elif fn_name in _PRODUCTIVE_ACTION_TOOLS:
                        had_productive_action = True
                        if fn_name in ("write_file", "edit_file", "ask_question"):
                            consecutive_cmd_failures = 0
                        if fn_name in ("write_file", "edit_file", "delete_file"):
                            file_out = out_dict
                            target_norm = str(item_args.get("path") or "").strip().replace("\\", "/").lower()
                            if file_out.get("ok") and file_out.get("applied"):
                                for ek in [k for k in repeated_error_counts if k[0] == fn_name and k[1] == target_norm]:
                                    repeated_error_counts.pop(ek, None)
                                rp = str(file_out.get("rel_path") or item_args.get("path") or "").strip()
                                oscillated_now = False
                                if rp:
                                    if fn_name == "delete_file":
                                        unresolved_syntax_warnings.pop(rp, None)
                                        file_hash_history.pop(rp, None)
                                        if rp in edited_code_files_since_verify:
                                            edited_code_files_since_verify.remove(rp)
                                    else:
                                        try:
                                            f_bytes = (project_root / rp).read_bytes()
                                            f_hash = hashlib.sha1(f_bytes).hexdigest()
                                            hist = file_hash_history.setdefault(rp, [])
                                            if f_hash in hist and hist[-1] != f_hash:
                                                oscillated_now = True
                                                oscillation_count += 1
                                                if req.reasoning_effort == "auto":
                                                    escalated_turn_effort = True
                                                if oscillation_count == 1:
                                                    pending_loop_warning = (
                                                        f"[ALERTA PING-PONG: revertiste '{rp}' a un estado previo "
                                                        "que ya habias abandonado (oscilacion A->B->A). "
                                                        "Detente, analiza la causa raiz y cambia de solucion.]"
                                                    )
                                                else:
                                                    hard_loop_reason = "loop_detected"
                                            if not hist or hist[-1] != f_hash:
                                                hist.append(f_hash)
                                        except OSError:
                                            pass
                                        if rp not in all_edited_files_in_turn:
                                            all_edited_files_in_turn.append(rp)
                                        if Path(rp).suffix.lower() in _VERIFIABLE_CODE_EXTENSIONS:
                                            if rp not in edited_code_files_since_verify:
                                                edited_code_files_since_verify.append(rp)
                                        sw = file_out.get("syntax_warning")
                                        if sw:
                                            unresolved_syntax_warnings[rp] = str(sw)
                                        else:
                                            unresolved_syntax_warnings.pop(rp, None)
                                if not oscillated_now:
                                    made_net_progress = True
                            elif file_out.get("ok") is False:
                                err_sig = _normalize_error_sig(fn_name, item_args, file_out)
                                err_cnt = repeated_error_counts.get(err_sig, 0) + 1
                                repeated_error_counts[err_sig] = err_cnt
                                if err_cnt == 2:
                                    if req.reasoning_effort == "auto":
                                        escalated_turn_effort = True
                                    pending_loop_warning = (
                                        f"[BUCLE DE ERROR REPETIDO: '{fn_name}' sobre '{err_sig[1]}' fallo 2 veces "
                                        "con el mismo error. Relee el fragmento exacto o cambia de estrategia en vez de repetirlo.]"
                                    )
                                elif err_cnt >= 3:
                                    hard_loop_reason = "loop_detected"
                        elif fn_name == "run_subagent":
                            sub_out = out_dict
                            if sub_out.get("ok"):
                                made_net_progress = True
                                if sub_out.get("mode") == "review":
                                    diff_reviewed_in_turn = True
                                elif sub_out.get("mode") == "edit":
                                    for touched in sub_out.get("files_touched") or []:
                                        rp = str(touched).strip()
                                        if not rp:
                                            continue
                                        if rp not in all_edited_files_in_turn:
                                            all_edited_files_in_turn.append(rp)
                                        if Path(rp).suffix.lower() in _VERIFIABLE_CODE_EXTENSIONS:
                                            if rp not in edited_code_files_since_verify:
                                                edited_code_files_since_verify.append(rp)
                        elif fn_name == "save_artifact" and call_ok:
                            made_net_progress = True
                        if fn_name == "ask_question":
                            ask_out = out_dict
                            if ask_out.get("ok"):
                                made_net_progress = True
                            if ask_out.get("needs_clarification_reply"):
                                consultative_pause_active = True
                                q_direct = str(ask_out.get("clarification_question") or "").strip()
                                if q_direct:
                                    consultative_pause_question = q_direct
                                else:
                                    det = ask_out.get("detected_user_questions") or []
                                    if isinstance(det, list) and det and isinstance(det[0], dict):
                                        consultative_pause_question = str(det[0].get("user_question") or "").strip()
                                if req.reasoning_effort == "auto":
                                    escalated_turn_effort = True
                    elif fn_name == "run_command":
                        had_productive_action = True
                        cmd_out = out_dict
                        cmd_str = str(item_args.get("command") or "")
                        cmd_key = re.sub(r"\s+", " ", cmd_str.strip())[:120].lower()
                        if cmd_out.get("ok") is True:
                            consecutive_cmd_failures = 0
                            made_net_progress = True
                            for ek in [k for k in repeated_error_counts if k[0] == "run_command" and k[1] == cmd_key]:
                                repeated_error_counts.pop(ek, None)
                            if _is_verification_command(cmd_str):
                                pipe_warn = detect_unattributed_verification_pipeline(cmd_str)
                                if pipe_warn:
                                    pending_verification_note = f"[VERIFICACION NO ATRIBUIBLE: {pipe_warn}]"
                                else:
                                    edited_code_files_since_verify.clear()
                                    verification_commands_passed.append(cmd_str[:120])
                        elif "ok" in cmd_out:
                            consecutive_cmd_failures += 1
                            err_sig = _normalize_error_sig("run_command", item_args, cmd_out)
                            err_cnt = repeated_error_counts.get(err_sig, 0) + 1
                            repeated_error_counts[err_sig] = err_cnt
                            if err_cnt == 2:
                                if req.reasoning_effort == "auto":
                                    escalated_turn_effort = True
                                pending_loop_warning = (
                                    f"[BUCLE DE ERROR REPETIDO: el comando '{cmd_key[:80]}' fallo 2 veces con el mismo error. "
                                    "NO lo vuelvas a correr igual: corrige la causa raiz en el codigo o cambia de enfoque.]"
                                )
                            elif err_cnt >= 3:
                                hard_loop_reason = "loop_detected"

                if made_net_progress:
                    stall_iters = 0
                else:
                    stall_iters += 1
                    if stall_iters == 8 and req.reasoning_effort == "auto":
                        escalated_turn_effort = True

                if had_productive_action:
                    consecutive_read_iters = 0
                    consecutive_read_calls = 0
                elif discovery_calls_now > 0:
                    consecutive_read_iters += 1
                    consecutive_read_calls += discovery_calls_now

                if repeat_count >= abort_threshold or hard_loop_reason == "loop_detected":
                    return await self._finalize_interrupted_turn(
                        session_id=session_id,
                        project_root=project_root,
                        session=session,
                        mode=req.mode,
                        reason="loop_detected",
                        iterations=iteration,
                        emit_event=emit_event,
                        include_media=vision_supported,
                    )
                if stall_iters >= 12:
                    return await self._finalize_interrupted_turn(
                        session_id=session_id,
                        project_root=project_root,
                        session=session,
                        mode=req.mode,
                        reason="stall_detected",
                        iterations=iteration,
                        emit_event=emit_event,
                        include_media=vision_supported,
                    )
            else:
                return await self._finalize_interrupted_turn(
                    session_id=session_id,
                    project_root=project_root,
                    session=session,
                    mode=req.mode,
                    reason="max_iterations",
                    iterations=self.settings.max_iterations,
                    emit_event=emit_event,
                    include_media=vision_supported,
                )

            return {"status": "cancelled", "message": final_assistant}
        finally:
            self._running_sessions.discard(session_id)
            self._cancel_events.pop(session_id, None)
            self._thread_cancel_events.pop(session_id, None)
            if slash_directive == "learn" and all_edited_files_in_turn:
                _rule_prefixes = (
                    ".agents/rules/",
                    ".qwen4/rules/",
                    ".agents/skills/",
                    ".qwen4/skills/",
                )
                touched_customization = any(
                    (norm_p := re.sub(r"^(?:\./)+", "", str(p).replace("\\", "/"))) == "AGENTS.md"
                    or norm_p.startswith(_rule_prefixes)
                    for p in all_edited_files_in_turn
                )
                if touched_customization:
                    try:
                        self.storage.update_session_settings(
                            session_id,
                            clear_frozen_system_prefix=True,
                        )
                    except Exception:
                        pass
            if cancel_ev.is_set():
                try:
                    self.storage.cancel_pending_approvals_for_session(session_id)
                except Exception:
                    pass
