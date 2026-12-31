"""Motor de revision automatica de memoria y skills en segundo plano (inspirado en Hermes Agent).

Al finalizar un turno relevante, ejecuta una llamada ligera reutilizando exactamente el
mismo prefijo congelado (system prompt + historial + tools[] + reasoning_effort) para
lograr ~99% de hit en el KV Cache de Basalt, con whitelist estricta de herramientas
(`remember_fact`, `search_memory`, `skill_manage`), read-before-write obligatorio para
parchear skills, cancelacion instantanea ante un nuevo turno del usuario (prioridad absoluta
al primer plano) y snapshots reversibles para Deshacer.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Awaitable, Callable

from .llm_client import repair_json_args
from .memory_guard import (
    detect_memory_threat,
    has_explicit_user_learning_signal,
    normalize_memory_category,
    normalize_memory_scope,
    sanitize_memory_text,
)
from .skill_manager import (
    list_skills,
    normalize_skill_scope,
    patch_skill,
    upsert_skill,
    view_skill,
)
from .storage import Storage

logger = logging.getLogger(__name__)

DEFAULT_MEMORY_REVIEW_CADENCE = 5
DEFAULT_SKILL_REVIEW_CADENCE = 10
MAX_AUTO_SAVES_PER_REVIEW = 3
MAX_AUTO_SKILLS_PER_REVIEW = 2

_MEMORY_RULES_BLOCK = (
    "MEMORIA (`remember_fact`) — DOS almacenes distintos (NUNCA dupliques en ambos):\n"
    "  1. `scope=\"user\"`: UNICAMENTE preferencias transversales validas en TODOS los proyectos sin importar el "
    "lenguaje (idioma, estilo de comunicacion/trabajo, SO/entorno local o correcciones generales de trato). "
    "NO guardes aqui el lenguaje o framework de un proyecto puntual (eso va a `scope=\"project\"` o a un skill).\n"
    "  2. `scope=\"project\"`: hechos tecnicos verificados de ESTE proyecto — stack/frameworks del repo, "
    "comandos de build/test confirmados en verde, convenciones, rutas clave, arquitectura o causas raiz resueltas.\n"
)

_SKILL_RULES_BLOCK = (
    "SKILLS (`skill_manage`) — memoria procedimental ('COMO hacer una clase de tarea recurrente'):\n"
    "  • Solo crea o actualiza skills a NIVEL DE CATEGORIA REUTILIZABLE (ej. `comfyui-shorts`, `landing-pages-tailwind`, "
    "`csharp-backend-patterns`, `powershell-windows-scripts`), NUNCA un skill desechable por un bug puntual de hoy.\n"
    "  • Prioridad: (1) actualiza/parchea un skill existente (`action='list'` -> `action='view'` -> `action='patch'`), "
    "(2) crea un skill nuevo (`action='create'`) solo si surgio un flujo no trivial o el usuario corrigio tu forma "
    "de ejecutar esa categoria de tareas.\n"
    "  • READ-BEFORE-WRITE (obligatorio): antes de `patch` o `edit` en un skill existente, DEBES llamar a "
    "`skill_manage(action='view', name=...)` en esta revision.\n"
    "  • Usa `scope='global'` para habilidades utiles en todos los proyectos del usuario y `scope='project'` para "
    "flujos exclusivos de este repositorio.\n"
)

_ANTI_POISONING_BLOCK = (
    "Reglas anti-envenenamiento (OBLIGATORIAS):\n"
    "- Guarda UNICAMENTE hechos o procedimientos fundamentados en un mensaje real del usuario o una salida verificada.\n"
    "- NUNCA adivines rasgos del usuario ni conviertas una peticion puntual de una sola vez en regla permanente, "
    "salvo que el usuario lo haya indicado como preferencia/correccion general.\n"
    "- NUNCA guardes fallos transitorios ('tal herramienta no funciona', binario faltante, intentos fallidos sin "
    "resolver) ni credenciales/tokens/claves.\n"
    "- NO dupliques memorias o skills que ya existen con la misma informacion.\n"
    "- Si no hay nada duradero que guardar, responde UNICAMENTE 'Nada que guardar.' sin llamar herramientas."
)

BACKGROUND_MEMORY_REVIEW_PROMPT = (
    "[REVISION SILENCIOSA DE MEMORIA EN SEGUNDO PLANO]\n"
    "Revisa la conversacion anterior y decide si surgio algun conocimiento DURADERO y VERIFICADO.\n\n"
    + _MEMORY_RULES_BLOCK
    + "\nMaximo 3 llamadas a `remember_fact`.\n\n"
    + _ANTI_POISONING_BLOCK
)

BACKGROUND_SKILL_REVIEW_PROMPT = (
    "[REVISION SILENCIOSA DE SKILLS EN SEGUNDO PLANO]\n"
    "Revisa la conversacion anterior y decide si conviene crear o mejorar un skill reutilizable.\n\n"
    + _SKILL_RULES_BLOCK
    + "\nMaximo 2 actualizaciones de skills.\n\n"
    + _ANTI_POISONING_BLOCK
)

BACKGROUND_COMBINED_REVIEW_PROMPT = (
    "[REVISION SILENCIOSA DE MEMORIA Y SKILLS EN SEGUNDO PLANO]\n"
    "Revisa la conversacion anterior y actualiza solo lo que tenga valor duradero (sin duplicar entre memoria y skills):\n\n"
    + _MEMORY_RULES_BLOCK
    + "\n"
    + _SKILL_RULES_BLOCK
    + "\n- Preferencias generales van a `remember_fact(scope='user')`; procedimientos/trampas de como hacer una clase "
    "de tarea van a `skill_manage`.\n"
    "- Maximo 3 `remember_fact` y 2 `skill_manage`.\n\n"
    + _ANTI_POISONING_BLOCK
)


def evaluate_memory_review_trigger(
    *,
    turns_since: int,
    owed: bool,
    user_text: str,
    iterations: int,
    had_edited_files: bool,
    had_verified_commands: bool,
    cadence: int = DEFAULT_MEMORY_REVIEW_CADENCE,
) -> tuple[bool, str]:
    """Determina si corresponde lanzar revision automatica de memoria al cierre del turno."""
    if owed:
        return True, "owed"
    if has_explicit_user_learning_signal(user_text):
        return True, "explicit_signal"
    if iterations >= 3 and (had_edited_files or had_verified_commands):
        return True, "substantive_work"
    if cadence > 0 and turns_since >= cadence:
        return True, "periodic_cadence"
    return False, ""


def evaluate_skill_review_trigger(
    *,
    iters_since_skill: int,
    skill_owed: bool,
    user_text: str,
    iterations: int,
    had_edited_files: bool,
    had_verified_commands: bool,
    cadence: int = DEFAULT_SKILL_REVIEW_CADENCE,
) -> tuple[bool, str]:
    """Determina si corresponde lanzar revision automatica de skills al cierre del turno."""
    if skill_owed:
        return True, "skill_owed"
    if iterations >= 5 and (had_edited_files or had_verified_commands):
        return True, "complex_task"
    if has_explicit_user_learning_signal(user_text) and (iterations >= 2 or had_edited_files):
        return True, "workflow_correction"
    if cadence > 0 and iters_since_skill >= cadence:
        return True, "skill_cadence"
    return False, ""


def _norm_ws(text: str) -> str:
    return " ".join(str(text or "").split()).strip()


def _apply_review_remember_fact(
    storage: Storage,
    *,
    project_id: str,
    session_id: str,
    is_scratch: bool,
    args: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Ejecuta remember_fact con validacion anti-inyeccion, redaccion de secretos y snapshot Undo."""
    scope = normalize_memory_scope(args.get("scope"), default="project")
    raw_title = str(args.get("title") or "").strip()
    raw_content = str(args.get("content") or "").strip()
    category = normalize_memory_category(args.get("category"), scope=scope)

    if not raw_title or not raw_content:
        return {"ok": False, "error": "'title' y 'content' son obligatorios."}, None

    if is_scratch and scope == "project":
        if category == "preference":
            scope = "user"
        else:
            return {
                "ok": False,
                "error": "Esta sesion no tiene proyecto abierto; usa scope='user' solo para preferencias globales del usuario.",
            }, None

    threat = detect_memory_threat(raw_title) or detect_memory_threat(raw_content)
    if threat:
        return {"ok": False, "error": f"Memoria rechazada por seguridad: {threat}."}, None

    title, title_redacted = sanitize_memory_text(raw_title)
    content, content_redacted = sanitize_memory_text(raw_content)
    if not title or not content:
        return {"ok": False, "error": "El contenido quedo vacio tras sanitizar."}, None

    if scope == "user":
        existing = storage.get_user_memory_by_title(title)
    else:
        existing = storage.get_project_memory_by_title(project_id, title)

    if existing is not None:
        if _norm_ws(existing.get("content", "")) == _norm_ws(content) and existing.get("category") == category:
            return {
                "ok": True,
                "scope": scope,
                "memory_id": existing["id"],
                "unchanged": True,
                "message": "La memoria ya existia con el mismo contenido.",
            }, None
        previous_snapshot: dict[str, Any] | None = {
            "category": existing["category"],
            "title": existing["title"],
            "content": existing["content"],
            "auto_learned": bool(existing.get("auto_learned", False)),
        }
        action = "updated"
    else:
        previous_snapshot = None
        action = "created"

    if scope == "user":
        saved = storage.upsert_user_memory(
            title=title,
            content=content,
            category=category,
            source_session_id=session_id,
            auto_learned=True,
        )
    else:
        saved = storage.upsert_project_memory(
            project_id,
            title=title,
            content=content,
            category=category,
            source_session_id=session_id,
            verified=True,
            auto_learned=True,
        )

    tool_out: dict[str, Any] = {
        "ok": True,
        "scope": scope,
        "memory_id": saved["id"],
        "category": saved["category"],
        "title": saved["title"],
        "action": action,
    }
    redacted = sorted(set(title_redacted + content_redacted))
    if redacted:
        tool_out["secrets_redacted"] = redacted

    learned_record: dict[str, Any] = {
        "kind": "memory",
        "id": saved["id"],
        "scope": scope,
        "project_id": None if scope == "user" else project_id,
        "category": saved["category"],
        "title": saved["title"],
        "content": saved["content"],
        "action": action,
        "previous": previous_snapshot,
    }
    return tool_out, learned_record


def _run_review_search_memory(
    storage: Storage,
    *,
    project_id: str,
    is_scratch: bool,
    args: dict[str, Any],
) -> dict[str, Any]:
    raw_scope = str(args.get("scope") or "all").strip().lower()
    scope = raw_scope if raw_scope in ("all", "project", "user") else "all"
    query = str(args.get("query") or "").strip() or None
    category = str(args.get("category") or "").strip() or None
    try:
        limit = max(1, min(20, int(args.get("limit") or 10)))
    except (TypeError, ValueError):
        limit = 10

    items: list[dict[str, Any]] = []
    if scope in ("all", "user"):
        items.extend(storage.list_user_memories(query=query, category=category, limit=limit))
    if scope in ("all", "project") and not is_scratch:
        items.extend(storage.list_project_memories(project_id, query=query, category=category, limit=limit))
    items.sort(key=lambda m: str(m.get("updated_at") or ""), reverse=True)
    items = items[:limit]
    return {
        "ok": True,
        "count": len(items),
        "memories": [
            {
                "id": m["id"],
                "scope": m["scope"],
                "category": m["category"],
                "title": m["title"],
                "content": m["content"],
            }
            for m in items
        ],
    }


def _apply_review_skill_manage(
    *,
    global_skills_dir: Path,
    project_root: Path | None,
    project_id: str,
    is_scratch: bool,
    args: dict[str, Any],
    viewed_skills: set[str],
    skill_mutations_so_far: int,
) -> tuple[dict[str, Any], dict[str, Any] | None, bool]:
    """Ejecuta skill_manage dentro del fork de revision con read-before-write obligatorio.

    Devuelve `(tool_output, undo_record_or_None, is_read_op)`.
    """
    action = str(args.get("action") or "").strip().lower()
    eff_proj_root = None if is_scratch else project_root

    if action == "list":
        raw_scope = str(args.get("scope") or "all").strip().lower()
        sc = raw_scope if raw_scope in ("all", "global", "project") else "all"
        items = list_skills(
            global_skills_dir=global_skills_dir,
            project_root=eff_proj_root,
            scope=sc,
            include_archived=False,
            include_body=False,
        )
        return (
            {
                "ok": True,
                "count": len(items),
                "skills": [
                    {
                        "name": it["slug"],
                        "scope": it["scope"],
                        "description": it["description"],
                        "locked": it["locked"],
                    }
                    for it in items
                ],
            },
            None,
            True,
        )

    if action == "view":
        name = str(args.get("name") or "").strip().lower()
        raw_scope = str(args.get("scope") or "").strip() or None
        res = view_skill(
            name=name,
            global_skills_dir=global_skills_dir,
            project_root=eff_proj_root,
            scope=raw_scope,
            record_use=False,  # la revision de fondo no infla el contador de uso real
        )
        if res.get("ok") and name:
            viewed_skills.add(name)
        return res, None, True

    if skill_mutations_so_far >= MAX_AUTO_SKILLS_PER_REVIEW:
        return (
            {"ok": False, "error": f"Maximo de {MAX_AUTO_SKILLS_PER_REVIEW} skills modificados por revision alcanzado."},
            None,
            False,
        )

    scope = normalize_skill_scope(args.get("scope"), default="global")
    if is_scratch and scope == "project":
        scope = "global"
    name = str(args.get("name") or "").strip().lower()

    if action in ("patch", "edit"):
        if name not in viewed_skills:
            return (
                {
                    "ok": False,
                    "error": (
                        f"Read-before-write requerido: antes de '{action}' sobre '{name}', "
                        f"llama primero a skill_manage(action='view', name='{name}') en esta revision."
                    ),
                },
                None,
                True,  # permite una ronda adicional para leer y parchear
            )
        if action == "patch":
            out, rec = patch_skill(
                scope=scope,
                name=name,
                old_string=str(args.get("old_string") or ""),
                new_string=str(args.get("new_string") or ""),
                global_skills_dir=global_skills_dir,
                project_root=eff_proj_root,
                project_id=project_id,
                auto_learned=True,
                respect_lock=True,
            )
            return out, rec, False

        out, rec = upsert_skill(
            scope=scope,
            name=name,
            description=str(args.get("description") or ""),
            body=str(args.get("body") or ""),
            global_skills_dir=global_skills_dir,
            project_root=eff_proj_root,
            project_id=project_id,
            auto_learned=True,
            respect_lock=True,
        )
        return out, rec, False

    if action == "create":
        # Si el skill ya existe, exigir read-before-write para no pisar trabajo previo a ciegas.
        existing_check = view_skill(
            name=name,
            global_skills_dir=global_skills_dir,
            project_root=eff_proj_root,
            scope=scope,
            record_use=False,
        )
        if existing_check.get("ok") and name not in viewed_skills:
            return (
                {
                    "ok": False,
                    "error": (
                        f"El skill '{name}' ya existe en '{scope}'. Llama primero a "
                        f"skill_manage(action='view', name='{name}') y usa 'patch' o 'edit'."
                    ),
                },
                None,
                True,
            )
        out, rec = upsert_skill(
            scope=scope,
            name=name,
            description=str(args.get("description") or ""),
            body=str(args.get("body") or ""),
            global_skills_dir=global_skills_dir,
            project_root=eff_proj_root,
            project_id=project_id,
            auto_learned=True,
            respect_lock=True,
        )
        return out, rec, False

    return {"ok": False, "error": f"Accion de skill_manage no permitida en revision: '{action}'."}, None, False


async def run_background_memory_review(
    *,
    orchestrator: Any,
    session_id: str,
    project_id: str,
    is_scratch: bool,
    base_messages: list[dict[str, Any]],
    tools_schema: list[dict[str, Any]] | None,
    resolved_effort: str,
    trigger_reason: str,
    cancel_ev: asyncio.Event,
    emit_event: Callable[[dict[str, Any]], Awaitable[None]],
    review_memory: bool = True,
    review_skills: bool = False,
    global_skills_dir: Path | None = None,
    project_root: Path | None = None,
) -> dict[str, Any]:
    """Ejecuta el fork silencioso de revision (memoria y/o skills) con paridad exacta de prefijo KV."""
    learned_items: list[dict[str, Any]] = []
    viewed_skills: set[str] = set()
    memory_saves = 0
    skill_saves = 0

    if review_memory and review_skills:
        prompt_text = BACKGROUND_COMBINED_REVIEW_PROMPT
    elif review_skills:
        prompt_text = BACKGROUND_SKILL_REVIEW_PROMPT
    else:
        prompt_text = BACKGROUND_MEMORY_REVIEW_PROMPT

    review_messages: list[dict[str, Any]] = [
        *base_messages,
        {"role": "user", "content": prompt_text},
    ]
    storage: Storage = orchestrator.storage
    eff_global_skills_dir = global_skills_dir or (storage.db_path.parent / "skills")
    max_rounds = 3 if review_skills else 2

    try:
        for _step in range(max_rounds):
            if cancel_ev.is_set():
                return {"status": "cancelled", "items": learned_items}
            if orchestrator.gpu_yield is not None and orchestrator.gpu_yield.state != "active":
                if not learned_items:
                    storage.update_session_memory_review_state(
                        session_id,
                        owed=True if review_memory else None,
                        skill_owed=True if review_skills else None,
                    )
                return {"status": "deferred_gpu_yielded", "items": learned_items}

            stream_res = None
            async with orchestrator._inference_turn(cancel_ev):
                async for ev in orchestrator.llama.stream_chat(
                    messages=review_messages,
                    tools=tools_schema,
                    reasoning_effort=resolved_effort,
                    temperature=0.1,
                    max_tokens=1024 if review_skills else 768,
                    session_id=session_id,
                ):
                    if cancel_ev.is_set():
                        return {"status": "cancelled", "items": learned_items}
                    if ev["type"] == "done":
                        stream_res = ev["result"]

            if stream_res is None or cancel_ev.is_set():
                return {"status": "cancelled", "items": learned_items}

            if not stream_res.tool_calls:
                break

            assistant_entry: dict[str, Any] = {
                "role": "assistant",
                "content": stream_res.content or "",
                "tool_calls": stream_res.tool_calls,
            }
            review_messages.append(assistant_entry)

            needs_followup_round = False
            for tc in stream_res.tool_calls:
                tc_id = str(tc.get("id") or "")
                fn = tc.get("function") or {}
                fn_name = str(fn.get("name") or "")
                parsed_args = repair_json_args(str(fn.get("arguments") or "{}"))

                if fn_name == "remember_fact" and review_memory:
                    if memory_saves >= MAX_AUTO_SAVES_PER_REVIEW:
                        out: dict[str, Any] = {
                            "ok": False,
                            "error": f"Maximo de {MAX_AUTO_SAVES_PER_REVIEW} memorias por revision alcanzado.",
                        }
                    elif "_raw_invalid_json" in parsed_args:
                        out = {"ok": False, "error": "Argumentos JSON invalidos."}
                    else:
                        out, record = _apply_review_remember_fact(
                            storage,
                            project_id=project_id,
                            session_id=session_id,
                            is_scratch=is_scratch,
                            args=parsed_args,
                        )
                        if record is not None:
                            memory_saves += 1
                            learned_items.append(record)
                elif fn_name == "search_memory" and review_memory:
                    needs_followup_round = True
                    out = _run_review_search_memory(
                        storage,
                        project_id=project_id,
                        is_scratch=is_scratch,
                        args=parsed_args if "_raw_invalid_json" not in parsed_args else {},
                    )
                elif fn_name == "skill_manage" and review_skills:
                    if "_raw_invalid_json" in parsed_args:
                        out = {"ok": False, "error": "Argumentos JSON invalidos."}
                    else:
                        out, record, is_read = _apply_review_skill_manage(
                            global_skills_dir=eff_global_skills_dir,
                            project_root=project_root,
                            project_id=project_id,
                            is_scratch=is_scratch,
                            args=parsed_args,
                            viewed_skills=viewed_skills,
                            skill_mutations_so_far=skill_saves,
                        )
                        if is_read:
                            needs_followup_round = True
                        if record is not None:
                            skill_saves += 1
                            learned_items.append(record)
                else:
                    allowed = []
                    if review_memory:
                        allowed.extend(["remember_fact", "search_memory"])
                    if review_skills:
                        allowed.append("skill_manage")
                    out = {
                        "ok": False,
                        "error": (
                            f"Herramienta '{fn_name}' no permitida en esta revision en segundo plano. "
                            f"Usa unicamente: {', '.join(allowed)}."
                        ),
                    }

                review_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": json.dumps(out, ensure_ascii=False),
                    }
                )

            if learned_items and not needs_followup_round:
                break

        storage.update_session_memory_review_state(
            session_id,
            turns_since=0 if review_memory else None,
            owed=False if review_memory else None,
            iters_since_skill=0 if review_skills else None,
            skill_owed=False if review_skills else None,
        )
        if learned_items:
            await emit_event(
                {
                    "type": "memory_auto_learned",
                    "session_id": session_id,
                    "reason": trigger_reason,
                    "items": learned_items,
                }
            )
        return {"status": "completed", "items": learned_items}
    except asyncio.CancelledError:
        if not learned_items:
            try:
                storage.update_session_memory_review_state(
                    session_id,
                    owed=True if review_memory else None,
                    skill_owed=True if review_skills else None,
                )
            except Exception:
                pass
        return {"status": "cancelled", "items": learned_items}
    except Exception as exc:
        logger.debug("Background review failed (non-fatal): %s", exc)
        return {"status": "error", "items": learned_items, "error": str(exc)}
