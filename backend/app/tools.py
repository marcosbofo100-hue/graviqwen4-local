"""Catalogo e implementacion de herramientas confinadas al proyecto activo."""

from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import re
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from .approvals import ApprovalManager
from .command_guard import (
    check_protected_process_kill,
    classify_command,
    classify_destructive_file_command,
    is_readonly_command,
    should_auto_approve,
)
from .config import resolve_rg_binary
from .memory_guard import (
    detect_memory_threat,
    normalize_memory_category,
    normalize_memory_scope,
    sanitize_memory_text,
)
from .multimodal import process_image_frames
from .skill_manager import (
    list_skills,
    normalize_skill_scope,
    patch_skill,
    upsert_skill,
    view_skill,
)
from .storage import Storage
from .tools_diff import (
    MAX_TOOL_OUTPUT_CHARS,
    _check_syntax_light,
    _diff_line_stats,
    _find_closest_line_hint,
    _find_flexible_line_span,
    _is_delete_diff_row,
    _is_git_internal_path,
    _match_eol,
    _read_head_bytes,
    _read_text_raw,
    _truncate,
    _unified_diff,
    _write_text_raw,
    apply_diff_on_disk,
    extract_file_outline_sync,
    revert_diff_on_disk,
)
from .gpu_yield import (
    GpuYieldManager,
    detect_cuda_oom_in_output,
    monitor_vram_contention_and_yield,
)
from .tools_exec import BACKEND_VENV_DIR, _clean_child_env, execute_powershell_command, spill_large_output
from .tools_preview import render_preview_sync
from .tools_prompts import assistant_message_asked_question, detect_consultative_question
from .workspace import IGNORED_DIRS, WorkspaceSecurityError, resolve_safe_path


MAX_READ_CHARS = 36_000
VRAM_CONTENTION_POLL_INTERVAL_S = 1.5


TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "Lista archivos y subcarpetas dentro de una ruta relativa del proyecto.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Ruta relativa (por defecto '.')."}
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_files",
            "description": "Busca archivos que coincidan con un patron glob dentro del proyecto.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Patron glob, ej. '**/*.py'."},
                    "path": {"type": "string", "description": "Subdirectorio base (por defecto '.')."},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep_search",
            "description": "Busca texto o expresion regular en el codigo del proyecto usando ripgrep.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Texto o regex a buscar."},
                    "path": {"type": "string", "description": "Ruta relativa o archivo donde buscar (por defecto '.')."},
                    "glob": {"type": "string", "description": "Filtro glob opcional de archivos, ej. '*.py' o '!*.lock'."},
                    "case_sensitive": {"type": "boolean", "description": "True para distinguir mayusculas/minusculas (por defecto true)."},
                    "fixed_strings": {"type": "boolean", "description": "True para buscar texto literal sin interpretar regex (por defecto false)."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Lee un rango acotado de lineas de un archivo del proyecto.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Ruta relativa del archivo."},
                    "start_line": {"type": "integer", "description": "Linea inicial 1-based (por defecto 1)."},
                    "end_line": {"type": "integer", "description": "Linea final inclusiva (por defecto 200)."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "file_outline",
            "description": (
                "Devuelve el mapa de simbolos y secciones de un archivo (clases, funciones, componentes, "
                "hooks, selectores CSS o encabezados Markdown) con sus numeros de linea. Ideal antes de read_file en archivos grandes (>300 lineas)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Ruta relativa del archivo."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_image",
            "description": (
                "Carga e inspecciona visualmente una imagen local del workspace (.png, .jpg, .webp) pasando `path`, "
                "o recupera en contexto visual cualquier imagen o video adjuntado previamente en la sesion pasando `attachment_id`."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Ruta relativa de la imagen en el proyecto."},
                    "attachment_id": {"type": "string", "description": "ID de un adjunto previo de la sesion para volver a verlo."},
                    "max_px": {"type": "integer", "description": "Ancho o alto maximo legible (480 a 1600, por defecto 1280)."},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": (
                "Reemplaza uno o varios bloques exactos de texto en un archivo existente generando un diff. "
                "Usa target+replacement para un cambio, o edits=[{target, replacement}] para varios en la misma llamada."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Ruta relativa del archivo."},
                    "target": {"type": "string", "description": "Texto exacto actual (debe aparecer una unica vez)."},
                    "replacement": {"type": "string", "description": "Texto nuevo que lo sustituye."},
                    "edits": {
                        "type": "array",
                        "description": "Lista opcional de varios reemplazos {target, replacement} en una sola llamada.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "target": {"type": "string"},
                                "replacement": {"type": "string"},
                            },
                            "required": ["target", "replacement"],
                        },
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Crea o sobrescribe un archivo dentro del proyecto generando un diff revisable.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Ruta relativa del archivo."},
                    "content": {"type": "string", "description": "Contenido completo del archivo."},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_file",
            "description": "Elimina un archivo existente del proyecto dejando respaldo reversible en el historial de diffs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Ruta relativa del archivo a eliminar."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": (
                "Ejecuta un comando en PowerShell dentro del directorio del proyecto (tests, compilacion, herramientas CLI). "
                "NO lo uses para leer o buscar archivos del proyecto (usa read_file o grep_search). "
                "Si el comando lanzara IA local o carga pesada de GPU (ComfyUI, PyTorch, Diffusers, Whisper, TTS, upscaling, render CUDA), "
                "indica needs_gpu=true para liberar VRAM/RAM del LLM automaticamente antes de ejecutarlo y recargarlo al terminar."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Comando de PowerShell a ejecutar."},
                    "summary": {
                        "type": "string",
                        "description": "OBLIGATORIO. Descripcion corta en espanol (5 a 12 palabras) de QUE hace el comando y POR QUE, en lenguaje para un usuario no tecnico, ej. 'Compilar el frontend para detectar errores de tipos', 'Deshabilitar el servicio de actualizacion de Brave'. Se muestra al usuario antes de ejecutar.",
                    },
                    "cwd": {"type": "string", "description": "Subcarpeta relativa donde ejecutar (por defecto '.')."},
                    "needs_gpu": {
                        "type": "boolean",
                        "description": "Opcional. Pon true si el comando usa la GPU/VRAM para IA local (ComfyUI, PyTorch, video, audio, TTS, upscale). Si se omite, el sistema lo autodetecta.",
                    },
                    "timeout_s": {
                        "type": "integer",
                        "description": "Opcional. Timeout en segundos (10 a 3600). Cuando needs_gpu=true el minimo automatico es 1800s.",
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_artifact",
            "description": "Guarda un plan, analisis o documento Markdown en los artefactos de la sesion. Si save_to_project es true, el archivo tambien se escribe en la raiz del proyecto y queda visible en el explorador de archivos.",
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "Nombre del archivo .md, ej. 'plan.md'."},
                    "title": {"type": "string", "description": "Titulo legible del artefacto."},
                    "content": {"type": "string", "description": "Contenido en formato Markdown."},
                    "save_to_project": {"type": "boolean", "description": "Si es true, guarda tambien el archivo en la raiz del proyecto (visible en el explorador). Por defecto false (solo artefacto interno en .qwen4/artifacts)."},
                },
                "required": ["filename", "title", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_steps",
            "description": (
                "Muestra y actualiza la lista de etapas de la peticion ACTUAL para que el usuario vea el avance "
                "(3 a 8 pasos cortos). Cada nueva peticion del usuario empieza un checklist NUEVO desde cero "
                "(NUNCA incluyas ni arrastres pasos 'done' de peticiones o turnos anteriores). "
                "Llamalo al inicio del turno en paralelo con tus primeras herramientas y CADA VEZ que cambies "
                "de etapa dentro de ese mismo turno, conservando sus titulos hasta marcar todo 'done'. "
                "Cuando marques un paso como 'done', incluye 1-2 frases breves de avance para el usuario; "
                "en el resto de llamadas intermedias (sin completar paso), llama a las herramientas en silencio sin narrar cada paso."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string", "description": "Titulo corto (2-7 palabras)."},
                                "status": {
                                    "type": "string",
                                    "enum": ["pending", "in_progress", "done", "failed", "skipped"],
                                },
                            },
                            "required": ["title", "status"],
                        },
                    }
                },
                "required": ["steps"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ask_question",
            "description": (
                "Hace una o varias preguntas de opcion multiple al usuario y pausa el turno hasta recibir su respuesta. "
                "Usala tras inspeccionar el codigo cuando detectes discrepancias en reglas de negocio, flujos ambiguos "
                "o multiples soluciones arquitectonicas validas antes de implementar."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "questions": {
                        "type": "array",
                        "description": "Lista de 1 a 4 preguntas claras con sus opciones.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "question": {
                                    "type": "string",
                                    "description": "Pregunta especifica para aclarar un flujo, regla o preferencia.",
                                },
                                "options": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "De 2 a 5 opciones concretas. Prefija la mejor opcion con '(Recomendada)'. La UI anade 'Otra respuesta'.",
                                },
                                "is_multi_select": {
                                    "type": "boolean",
                                    "description": "True si el usuario puede marcar varias opciones; false para seleccion unica.",
                                },
                            },
                            "required": ["question", "options"],
                        },
                    }
                },
                "required": ["questions"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remember_fact",
            "description": "Guarda hecho verificado en memoria persistente (scope='project' o 'user' global).",
            "parameters": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": ["project", "user"]},
                    "category": {"type": "string", "enum": ["command", "convention", "pitfall", "architecture", "preference"]},
                    "title": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["title", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_memory",
            "description": "Busca hechos verificados en memoria persistente (proyecto y perfil global).",
            "parameters": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": ["all", "project", "user"]},
                    "query": {"type": "string"},
                    "category": {"type": "string", "enum": ["command", "convention", "pitfall", "architecture", "preference"]},
                    "limit": {"type": "integer"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "skill_manage",
            "description": "Lista, lee, crea o parchea skills SKILL.md (scope='global'|'project').",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "view", "create", "patch", "edit"]},
                    "scope": {"type": "string", "enum": ["global", "project"]},
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "body": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_sessions",
            "description": "Busca chats pasados por FTS5 (query) o lee ventana alrededor de un mensaje (session_id).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "scope": {"type": "string", "enum": ["project", "all"]},
                    "session_id": {"type": "string"},
                    "around_message_id": {"type": "string"},
                    "window": {"type": "integer"},
                    "limit": {"type": "integer"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "render_preview",
            "description": "Renderiza un HTML local o URL localhost en navegador headless y devuelve su captura visual + errores de consola/red.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Ruta relativa de archivo HTML o URL http://localhost/127.0.0.1."},
                    "viewport": {"type": "string", "description": "Resolucion WxH (defecto '1440x900', ej. '390x844' movil)."},
                    "full_page": {"type": "boolean", "description": "Capturar pagina completa (defecto true)."},
                    "wait_ms": {"type": "integer", "description": "Espera tras carga en ms (300-5000, defecto 1200)."},
                },
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "present_preview",
            "description": (
                "Abre automaticamente una pestana interactiva en el IDE para mostrar uno o varios disenos "
                "HTML/SVG renderizados (ej. alternativas de paginas web, landing pages, dashboards o prototipos). "
                "Guarda primero cada alternativa como archivo .html/.htm/.svg autocontenido con `write_file` "
                "(usando CSS/JS nativo inline para funcionar tambien offline) y luego llama a `present_preview`."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Titulo de la pestana interactiva (ej. '5 alternativas de diseno web').",
                    },
                    "items": {
                        "type": "array",
                        "description": "Lista ordenada de 1 a 12 archivos HTML/SVG del workspace para previsualizar interactivamente.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string", "description": "Ruta relativa del archivo .html, .htm o .svg."},
                                "title": {"type": "string", "description": "Nombre corto de la alternativa (ej. 'Minimalista Editorial')."},
                                "description": {"type": "string", "description": "Resumen breve (1 frase) del estilo o propuesta."},
                            },
                            "required": ["path"],
                        },
                    },
                    "active_index": {
                        "type": "integer",
                        "description": "Indice inicial seleccionado (0 por defecto).",
                    },
                },
                "required": ["items"],
            },
        },
    },
]

READONLY_TOOL_NAMES = {"list_dir", "find_files", "grep_search", "read_file", "file_outline", "inspect_image", "render_preview", "present_preview", "save_artifact", "update_steps", "ask_question", "search_memory", "remember_fact", "skill_manage", "search_sessions"}
PLAN_TOOLS_SCHEMA = [t for t in TOOLS_SCHEMA if t["function"]["name"] in READONLY_TOOL_NAMES]
SUBAGENT_REVIEW_TOOLS_SCHEMA = [
    t
    for t in TOOLS_SCHEMA
    if t["function"]["name"] in ("list_dir", "find_files", "grep_search", "read_file", "file_outline", "inspect_image", "render_preview", "search_memory")
]
SUBAGENT_EDIT_TOOLS_SCHEMA = [
    t
    for t in TOOLS_SCHEMA
    if t["function"]["name"] in ("list_dir", "find_files", "grep_search", "read_file", "file_outline", "inspect_image", "edit_file", "write_file")
]

RUN_SUBAGENT_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "run_subagent",
        "description": (
            "Delega una sub-tarea pesada o auditoria a un subagente con contexto limpio e independiente. "
            "Admite mode='readonly' (aislar exploracion extensa), mode='review' (auditoria adversarial independiente "
            "de los diffs aplicados en la sesion para detectar bugs, firmas rotas o regresiones; disponible en Ejecutar "
            "y Orquestador) y mode='edit' (solo en modo Orquestador)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "role": {
                    "type": "string",
                    "description": "Rol corto del subagente, ej. 'Explorador Backend' o 'Revisor de Diff'.",
                },
                "task": {
                    "type": "string",
                    "description": "Objetivo exacto de la sub-tarea y formato de evidencia exacta a devolver (rutas, lineas, simbolos, cifras).",
                },
                "mode": {
                    "type": "string",
                    "enum": ["readonly", "edit", "review"],
                    "description": "Usa 'readonly' para investigar, 'review' para auditar adversarialmente los diffs aplicados, o 'edit' (solo en Orquestador).",
                },
                "max_steps": {
                    "type": "integer",
                    "description": "Limite de pasos del subagente (3 a 20, por defecto 12).",
                },
            },
            "required": ["role", "task"],
        },
    },
}

ORCHESTRATOR_TOOLS_SCHEMA = [*TOOLS_SCHEMA, RUN_SUBAGENT_TOOL]
EXECUTE_TOOLS_SCHEMA = [*TOOLS_SCHEMA, RUN_SUBAGENT_TOOL]


class ToolExecutor:
    """Ejecuta herramientas del agente garantizando confinamiento, diffs y aprobaciones."""

    def __init__(
        self,
        *,
        project_id: str,
        project_root: Path,
        session_id: str,
        storage: Storage,
        approvals: ApprovalManager,
        emit_event: Callable[[dict[str, Any]], Awaitable[None]],
        mode: str = "execute",
        diff_policy: str = "ask",
        auto_approve_readonly_cmds: bool = True,
        command_policy: str = "strict",
        command_policy_provider: Callable[[], str] | None = None,
        allowed_prefixes_provider: Callable[[], list[str]] | None = None,
        command_timeout_s: int = 60,
        subagent_runner: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
        prior_done_step_titles: set[str] | None = None,
        gpu_yield: GpuYieldManager | None = None,
        auto_yield_gpu: bool = False,
        cancel_event: threading.Event | None = None,
        global_skills_dir: Path | None = None,
        is_scratch: bool = False,
    ) -> None:
        self.project_id = project_id
        self.project_root = project_root.resolve()
        self.session_id = session_id
        self.storage = storage
        self.approvals = approvals
        self.emit_event = emit_event
        self.mode = mode
        self.diff_policy = diff_policy
        self.auto_approve_readonly_cmds = auto_approve_readonly_cmds
        self.command_policy = command_policy
        self.command_policy_provider = command_policy_provider
        self.allowed_prefixes_provider = allowed_prefixes_provider
        self.command_timeout_s = command_timeout_s
        self.subagent_runner = subagent_runner
        self.gpu_yield = gpu_yield
        self.auto_yield_gpu = bool(auto_yield_gpu)
        self.cancel_event = cancel_event
        self.global_skills_dir = global_skills_dir or (storage.db_path.parent / "skills")
        self.is_scratch = bool(is_scratch)
        self._prior_done_step_titles = {
            str(t).strip().lower() for t in (prior_done_step_titles or set()) if str(t).strip()
        }
        self._turn_steps_updated = False

    async def execute(self, name: str, args: dict[str, Any]) -> str:
        if self.mode == "plan" and name not in READONLY_TOOL_NAMES:
            return json.dumps(
                {
                    "ok": False,
                    "error": f"La herramienta '{name}' esta bloqueada en modo 'plan'. Solo se permiten herramientas de lectura y save_artifact.",
                },
                ensure_ascii=False,
            )

        handlers = {
            "list_dir": self._list_dir,
            "find_files": self._find_files,
            "grep_search": self._grep_search,
            "read_file": self._read_file,
            "file_outline": self._file_outline,
            "inspect_image": self._inspect_image,
            "edit_file": self._edit_file,
            "write_file": self._write_file,
            "delete_file": self._delete_file,
            "run_command": self._run_command,
            "save_artifact": self._save_artifact,
            "update_steps": self._update_steps,
            "ask_question": self._ask_question,
            "run_subagent": self._run_subagent,
            "remember_fact": self._remember_fact,
            "search_memory": self._search_memory,
            "search_sessions": self._search_sessions,
            "skill_manage": self._skill_manage,
            "render_preview": self._render_preview,
            "present_preview": self._present_preview,
        }
        handler = handlers.get(name)
        if not handler:
            return json.dumps({"ok": False, "error": f"Herramienta desconocida: {name}"}, ensure_ascii=False)

        try:
            result = await handler(args)
            return json.dumps(result, ensure_ascii=False)
        except WorkspaceSecurityError as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)

    async def _run_subagent(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.mode not in ("execute", "orchestrator") or self.subagent_runner is None:
            return {
                "ok": False,
                "error": "'run_subagent' solo esta disponible en modos 'execute' y 'orchestrator'.",
            }
        return await self.subagent_runner(args)

    async def _list_dir(self, args: dict[str, Any]) -> dict[str, Any]:
        target = resolve_safe_path(self.project_root, str(args.get("path", ".")))
        if not target.exists() or not target.is_dir():
            return {"ok": False, "error": f"No es un directorio valido: {args.get('path', '.')}"}

        def _scan() -> tuple[list[dict[str, Any]], bool]:
            items: list[dict[str, Any]] = []
            truncated = False
            with os.scandir(target) as it:
                entries = sorted(
                    it,
                    key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
                )
            for entry in entries:
                if entry.name in IGNORED_DIRS:
                    continue
                if len(items) >= 200:
                    truncated = True
                    break
                is_dir = entry.is_dir(follow_symlinks=False)
                items.append(
                    {
                        "name": entry.name,
                        "type": "dir" if is_dir else "file",
                        "size": None if is_dir else entry.stat(follow_symlinks=False).st_size,
                    }
                )
            return items, truncated

        items, truncated = await asyncio.to_thread(_scan)
        rel = target.relative_to(self.project_root).as_posix() if target != self.project_root else "."
        return {"ok": True, "path": rel, "entries": items, "truncated": truncated}

    async def _find_files(self, args: dict[str, Any]) -> dict[str, Any]:
        pattern = str(args.get("pattern", "*")).strip().replace("\\", "/") or "*"
        base = resolve_safe_path(self.project_root, str(args.get("path", ".")))
        if not base.exists() or not base.is_dir():
            return {"ok": False, "error": f"Directorio base invalido: {args.get('path', '.')}"}

        match_full_path = "/" in pattern
        match_pat = pattern[3:] if pattern.startswith("**/") and "/" not in pattern[3:] else pattern

        def _find() -> tuple[list[str], bool]:
            matches: list[str] = []
            resolved_root = self.project_root.resolve()
            for dirpath, dirs, filenames in os.walk(base):
                dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS)
                dir_p = Path(dirpath)
                for fname in sorted(filenames):
                    fpath = dir_p / fname
                    rel = fpath.relative_to(resolved_root).as_posix()
                    candidate_str = rel if (match_full_path and "/" in match_pat) else fname
                    if fnmatch.fnmatch(candidate_str, match_pat) or (
                        match_full_path and fnmatch.fnmatch(rel, pattern)
                    ):
                        if len(matches) >= 200:
                            return sorted(matches), True
                        matches.append(rel)
            return sorted(matches), False

        matches, truncated = await asyncio.to_thread(_find)
        return {
            "ok": True,
            "pattern": pattern,
            "count": len(matches),
            "truncated": truncated,
            "files": matches,
        }

    async def _grep_search(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query", ""))
        if not query:
            return {"ok": False, "error": "El parametro 'query' no puede estar vacio."}
        target = resolve_safe_path(self.project_root, str(args.get("path", ".")))
        if not target.exists():
            return {"ok": False, "error": f"Ruta no encontrada: {args.get('path', '.')}"}

        glob_pat = str(args.get("glob") or "").strip()
        case_sensitive = bool(args.get("case_sensitive", True))
        fixed_strings = bool(args.get("fixed_strings", False))

        rg_bin = resolve_rg_binary()
        if rg_bin:
            cmd = [
                rg_bin,
                "--line-number",
                "--no-heading",
                "--color",
                "never",
                "--max-count",
                "100",
            ]
            if not case_sensitive:
                cmd.append("--ignore-case")
            if fixed_strings:
                cmd.append("--fixed-strings")
            if target.is_dir():
                for ig in sorted(IGNORED_DIRS):
                    cmd.extend(["--glob", f"!{ig}"])
                if glob_pat:
                    cmd.extend(["--glob", glob_pat])
            cmd.extend(["--", query, str(target)])
            proc = await asyncio.to_thread(
                subprocess.run,
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            if proc.returncode not in (0, 1):
                err_txt = proc.stderr.strip() or "Error ejecutando ripgrep"
                if not fixed_strings and "regex parse error" in err_txt.lower():
                    err_txt += " (Usa fixed_strings=true si buscas texto literal con simbolos)."
                return {"ok": False, "error": err_txt}
            lines = proc.stdout.splitlines()[:100]
            root_re = re.compile(
                rf"^(?:{re.escape(str(self.project_root))}|{re.escape(self.project_root.as_posix())})[\\/]+",
                re.IGNORECASE,
            )
            rel_lines: list[str] = []
            for ln in lines:
                cleaned = root_re.sub("", ln).replace("\\", "/")
                if target.is_file() and ":" in cleaned and "/" not in cleaned.split(":", 1)[0]:
                    rel_target = target.relative_to(self.project_root).as_posix()
                    _, rest = cleaned.split(":", 1)
                    cleaned = f"{rel_target}:{rest}"
                rel_lines.append(cleaned)
            return {
                "ok": True,
                "engine": "ripgrep",
                "matches": len(rel_lines),
                "output": _truncate("\n".join(rel_lines)),
            }

        # Fallback puro Python si rg no estuviera disponible
        flags = 0 if case_sensitive else re.IGNORECASE
        pattern_text = re.escape(query) if fixed_strings else query
        try:
            regex = re.compile(pattern_text, flags)
        except re.error as exc:
            return {
                "ok": False,
                "error": f"Regex invalido: {exc}. Usa fixed_strings=true para busqueda literal.",
            }

        def _py_grep() -> list[str]:
            hits: list[str] = []
            files = [target] if target.is_file() else [p for p in target.rglob("*") if p.is_file()]
            for fpath in files:
                rel = fpath.relative_to(self.project_root).as_posix()
                if any(part in IGNORED_DIRS for part in fpath.relative_to(self.project_root).parts):
                    continue
                if glob_pat and not (fnmatch.fnmatch(fpath.name, glob_pat) or fnmatch.fnmatch(rel, glob_pat)):
                    continue
                try:
                    raw = fpath.read_bytes()
                    if b"\x00" in raw[:2048] or len(raw) > 1_048_576:
                        continue
                    content = raw.decode("utf-8", errors="replace")
                except OSError:
                    continue
                for idx, line in enumerate(content.splitlines(), start=1):
                    if regex.search(line):
                        hits.append(f"{rel}:{idx}:{line}")
                        if len(hits) >= 100:
                            break
                if len(hits) >= 100:
                    break
            return hits

        hits = await asyncio.to_thread(_py_grep)
        return {"ok": True, "engine": "python", "matches": len(hits), "output": _truncate("\n".join(hits))}

    async def _read_file(self, args: dict[str, Any]) -> dict[str, Any]:
        target = resolve_safe_path(self.project_root, str(args.get("path", "")))
        if not target.exists() or not target.is_file():
            return {"ok": False, "error": f"Archivo no encontrado: {args.get('path', '')}"}
        head = await asyncio.to_thread(_read_head_bytes, target, 4096)
        if b"\x00" in head:
            return {
                "ok": False,
                "error": f"El archivo '{args.get('path', '')}' parece binario y no puede leerse como texto.",
            }
        start_line = max(1, int(args.get("start_line") or 1))
        end_line = max(start_line, int(args.get("end_line") or (start_line + 199)))
        if (end_line - start_line + 1) > 800:
            end_line = start_line + 799

        text = await asyncio.to_thread(_read_text_raw, target)
        raw_lines = text.splitlines()
        total_lines = len(raw_lines)
        actual_end = min(end_line, total_lines)
        slice_lines = raw_lines[start_line - 1 : end_line]
        numbered = "\n".join(f"L{start_line + i}: {ln}" for i, ln in enumerate(slice_lines))
        rel = target.relative_to(self.project_root).as_posix()
        out: dict[str, Any] = {
            "ok": True,
            "path": rel,
            "total_lines": total_lines,
            "start_line": start_line,
            "end_line": actual_end,
            "has_more": actual_end < total_lines,
            "content": _truncate(numbered, MAX_READ_CHARS),
        }
        if total_lines > 1200 and actual_end < total_lines:
            out["hint"] = (
                f"Archivo grande ({total_lines} lineas): usa file_outline o grep_search para saltar "
                "directo a la funcion/seccion que necesitas en vez de leerlo completo."
            )
        return out

    async def _inspect_image(self, args: dict[str, Any]) -> dict[str, Any]:
        attachment_id = str(args.get("attachment_id") or "").strip()
        if attachment_id:
            att = self.storage.get_attachment(attachment_id)
            if not att or att.get("project_id") != self.project_id:
                return {"ok": False, "error": f"Adjunto no encontrado en el proyecto: {attachment_id}"}
            frames = att.get("frames") or []
            meta = att.get("metadata") or {}
            return {
                "ok": True,
                "attachment_id": att["id"],
                "filename": att["original_filename"],
                "kind": att["kind"],
                "original_width": meta.get("original_width"),
                "original_height": meta.get("original_height"),
                "tiles": len(frames),
                **({"extracted_text": meta.get("extracted_text")} if att["kind"] == "pdf" and meta.get("extracted_text") else {}),
                "note": (
                    f"Adjunto previo '{att['original_filename']}' ({att['kind']}, "
                    f"{len(frames)} franja(s)) recuperado en contexto visual."
                ),
            }

        raw_path = str(args.get("path") or "").strip()
        if not raw_path:
            return {"ok": False, "error": "Debes indicar 'path' o 'attachment_id'."}
        target = resolve_safe_path(self.project_root, raw_path)
        if not target.exists() or not target.is_file():
            return {"ok": False, "error": f"Imagen no encontrada: {raw_path}"}
        rel_path = target.relative_to(self.project_root).as_posix()
        size_bytes = target.stat().st_size
        if size_bytes > 30 * 1024 * 1024:
            return {"ok": False, "error": f"La imagen '{rel_path}' supera el limite de 30 MB."}

        max_px = max(480, min(1600, int(args.get("max_px") or 1280)))
        raw_bytes = await asyncio.to_thread(target.read_bytes)
        try:
            frames = await asyncio.to_thread(
                process_image_frames,
                raw_bytes,
                max_px=max_px,
                keep_original=False,
                max_tiles=4,
            )
        except Exception as exc:
            return {"ok": False, "error": f"No se pudo leer '{rel_path}' como imagen: {exc}"}

        first = frames[0]
        att = self.storage.add_attachment(
            project_id=self.project_id,
            kind="image",
            original_filename=rel_path,
            stored_path=str(target),
            processed_frames=frames,
            metadata={
                "original_width": first["original_width"],
                "original_height": first["original_height"],
                "width": first["width"],
                "height": first["height"],
                "resized": any(bool(f.get("resized")) for f in frames),
                "tiles": len(frames),
                "source": "inspect_image",
            },
        )
        return {
            "ok": True,
            "path": rel_path,
            "original_width": first["original_width"],
            "original_height": first["original_height"],
            "tiles": len(frames),
            "attachment_id": att["id"],
            "note": (
                f"Imagen '{rel_path}' ({first['original_width']}x{first['original_height']} px, "
                f"{len(frames)} franja(s)) cargada en contexto visual."
            ),
        }

    async def _file_outline(self, args: dict[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(
            extract_file_outline_sync,
            self.project_root,
            str(args.get("path", "")),
        )

    @staticmethod
    def _build_diff_tool_result(
        *,
        diff_id: str,
        rel_path: str,
        existed_before: bool,
        is_delete: bool,
        additions: int,
        deletions: int,
        diff_text: str,
        syntax_warning: str | None,
    ) -> dict[str, Any]:
        """Construye respuesta compacta para el LLM ahorrando tokens en diffs extensos."""
        out: dict[str, Any] = {
            "ok": True,
            "applied": True,
            "deleted": is_delete,
            "diff_id": diff_id,
            "rel_path": rel_path,
            "existed_before": existed_before,
            "additions": additions,
            "deletions": deletions,
        }
        if len(diff_text) <= 1200:
            out["diff"] = diff_text
        else:
            out["diff_summary"] = (
                f"Cambio aplicado (+{additions}/-{deletions} lineas; {len(diff_text)} chars omitidos del historial LLM)"
            )
        if syntax_warning:
            out["syntax_warning"] = syntax_warning
        return out

    async def _apply_or_ask_diff(
        self,
        *,
        target_path: Path,
        rel_path: str,
        original_content: str,
        new_content: str,
        existed_before: bool,
        is_delete: bool = False,
    ) -> dict[str, Any]:
        diff_text = await asyncio.to_thread(
            _unified_diff, rel_path, original_content, new_content, is_delete=is_delete
        )
        additions, deletions = _diff_line_stats(diff_text)
        syntax_warning = (
            None
            if is_delete
            else _check_syntax_light(rel_path, new_content, project_root=self.project_root)
        )
        if self.diff_policy == "auto":
            if is_delete:
                await asyncio.to_thread(target_path.unlink, missing_ok=True)
            else:
                await asyncio.to_thread(_write_text_raw, target_path, new_content)
            diff_row = self.storage.create_diff(
                session_id=self.session_id,
                project_id=self.project_id,
                rel_path=rel_path,
                diff_text=diff_text,
                original_content=original_content,
                new_content="" if is_delete else new_content,
                existed_before=existed_before,
                status="approved",
                review_status="unreviewed",
            )
            await self.emit_event({"type": "diff_applied", "diff": diff_row})
            return self._build_diff_tool_result(
                diff_id=diff_row["id"],
                rel_path=rel_path,
                existed_before=existed_before,
                is_delete=is_delete,
                additions=additions,
                deletions=deletions,
                diff_text=diff_text,
                syntax_warning=syntax_warning,
            )

        diff_row = self.storage.create_diff(
            session_id=self.session_id,
            project_id=self.project_id,
            rel_path=rel_path,
            diff_text=diff_text,
            original_content=original_content,
            new_content="" if is_delete else new_content,
            existed_before=existed_before,
            status="pending",
            review_status="unreviewed",
        )
        await self.emit_event({"type": "diff_proposed", "diff": diff_row})
        approved = await self.approvals.wait_for_diff(diff_row["id"], session_id=self.session_id)
        if not approved:
            self.storage.update_diff_status(diff_row["id"], "rejected", review_status="rejected")
            await self.emit_event({"type": "diff_rejected", "diff_id": diff_row["id"], "rel_path": rel_path})
            return {
                "ok": False,
                "applied": False,
                "diff_id": diff_row["id"],
                "existed_before": existed_before,
                "error": "Cambio rechazado por el usuario.",
            }

        await self.emit_event({"type": "llm_phase", "phase": "tool_exec"})
        if is_delete:
            await asyncio.to_thread(target_path.unlink, missing_ok=True)
        else:
            await asyncio.to_thread(_write_text_raw, target_path, new_content)
        updated = self.storage.update_diff_status(diff_row["id"], "approved", review_status="accepted")
        await self.emit_event({"type": "diff_applied", "diff": updated})
        return self._build_diff_tool_result(
            diff_id=diff_row["id"],
            rel_path=rel_path,
            existed_before=existed_before,
            is_delete=is_delete,
            additions=additions,
            deletions=deletions,
            diff_text=diff_text,
            syntax_warning=syntax_warning,
        )

    @staticmethod
    def _write_text_sync(target_path: Path, content: str) -> None:
        _write_text_raw(target_path, content)

    async def _edit_file(self, args: dict[str, Any]) -> dict[str, Any]:
        target_path = resolve_safe_path(self.project_root, str(args.get("path", "")))
        if not target_path.exists() or not target_path.is_file():
            return {"ok": False, "error": f"Archivo no encontrado: {args.get('path', '')}"}

        raw_edits = args.get("edits")
        edit_pairs: list[tuple[str, str]] = []
        if isinstance(raw_edits, list) and raw_edits:
            for item in raw_edits:
                if not isinstance(item, dict):
                    return {"ok": False, "error": "Cada elemento de 'edits' debe ser un objeto {target, replacement}."}
                t = str(item.get("target", ""))
                r = str(item.get("replacement", ""))
                if not t:
                    return {"ok": False, "error": "Ningun 'target' en 'edits' puede estar vacio."}
                edit_pairs.append((t, r))
        else:
            target_str = str(args.get("target", ""))
            replacement = str(args.get("replacement", ""))
            if not target_str:
                return {"ok": False, "error": "'target' no puede estar vacio."}
            edit_pairs.append((target_str, replacement))

        original = await asyncio.to_thread(_read_text_raw, target_path)
        spans: list[tuple[int, int, str]] = []
        for idx, (t, r) in enumerate(edit_pairs):
            occ = original.count(t)
            effective_t = t
            effective_r = r
            if occ == 0:
                alt_t = _match_eol(t, original)
                if alt_t != t and original.count(alt_t) > 0:
                    effective_t = alt_t
                    effective_r = _match_eol(r, original)
                    occ = original.count(effective_t)
            if occ == 0:
                flex_span = _find_flexible_line_span(original, t, r)
                if flex_span is not None:
                    spans.append(flex_span)
                    continue
                hint = _find_closest_line_hint(original, t)
                return {
                    "ok": False,
                    "error": f"No se encontro el bloque 'target' #{idx + 1} exacto en el archivo. Usa read_file primero.{hint}",
                }
            if occ > 1:
                return {
                    "ok": False,
                    "error": f"El bloque 'target' #{idx + 1} aparece {occ} veces; incluye mas contexto para que sea unico.",
                }
            start = original.index(effective_t)
            spans.append((start, start + len(effective_t), effective_r))

        spans.sort(key=lambda s: s[0])
        for i in range(1, len(spans)):
            if spans[i][0] < spans[i - 1][1]:
                return {"ok": False, "error": "Los bloques en 'edits' se solapan entre si."}

        parts: list[str] = []
        cursor = 0
        for start, end, repl in spans:
            parts.append(original[cursor:start])
            parts.append(repl)
            cursor = end
        parts.append(original[cursor:])
        updated = "".join(parts)

        rel_path = target_path.relative_to(self.project_root).as_posix()
        if _is_git_internal_path(rel_path):
            return {"ok": False, "error": "No se permite modificar archivos internos dentro de .git."}
        return await self._apply_or_ask_diff(
            target_path=target_path,
            rel_path=rel_path,
            original_content=original,
            new_content=updated,
            existed_before=True,
        )

    async def _write_file(self, args: dict[str, Any]) -> dict[str, Any]:
        target_path = resolve_safe_path(self.project_root, str(args.get("path", "")))
        rel_path = target_path.relative_to(self.project_root).as_posix()
        if _is_git_internal_path(rel_path):
            return {"ok": False, "error": "No se permite modificar archivos internos dentro de .git."}
        content = str(args.get("content", ""))
        existed = target_path.exists()
        original = (
            await asyncio.to_thread(_read_text_raw, target_path)
            if existed
            else ""
        )
        if existed:
            orig_lines = len(original.splitlines())
            if orig_lines > 200:
                return {
                    "ok": False,
                    "error": (
                        f"'{rel_path}' ya existe y tiene {orig_lines} lineas. No uses write_file para "
                        "sobrescribir archivos existentes grandes por riesgo de truncado o perdida de codigo; "
                        "usa `edit_file` con cambios puntuales."
                    ),
                }
            content = _match_eol(content, original)
        return await self._apply_or_ask_diff(
            target_path=target_path,
            rel_path=rel_path,
            original_content=original,
            new_content=content,
            existed_before=existed,
        )

    async def _delete_file(self, args: dict[str, Any]) -> dict[str, Any]:
        target_path = resolve_safe_path(self.project_root, str(args.get("path", "")))
        if not target_path.exists():
            return {"ok": False, "error": f"Archivo no encontrado: {args.get('path', '')}"}
        if target_path.is_dir():
            return {"ok": False, "error": "delete_file solo elimina archivos individuales, no carpetas."}
        rel_path = target_path.relative_to(self.project_root).as_posix()
        if _is_git_internal_path(rel_path):
            return {"ok": False, "error": "No se permite eliminar archivos internos dentro de .git."}
        original = await asyncio.to_thread(_read_text_raw, target_path)
        return await self._apply_or_ask_diff(
            target_path=target_path,
            rel_path=rel_path,
            original_content=original,
            new_content="",
            existed_before=True,
            is_delete=True,
        )

    async def _run_command(self, args: dict[str, Any]) -> dict[str, Any]:
        command = str(args.get("command", "")).strip()
        if not command:
            return {"ok": False, "error": "El comando no puede estar vacio."}
        if self.cancel_event is not None and self.cancel_event.is_set():
            return {
                "ok": False,
                "cancelled": True,
                "exit_code": -2,
                "command": command,
                "error": "Comando cancelado por el usuario.",
            }
        cwd_path = resolve_safe_path(self.project_root, str(args.get("cwd", ".")))
        if not cwd_path.exists() or not cwd_path.is_dir():
            return {"ok": False, "error": f"Directorio de trabajo invalido: {args.get('cwd', '.')}"}
        cwd_rel = cwd_path.relative_to(self.project_root).as_posix() if cwd_path != self.project_root else "."

        kill_block = check_protected_process_kill(command)
        if kill_block:
            return {"ok": False, "error": kill_block}

        allowed_prefixes = self.allowed_prefixes_provider() if self.allowed_prefixes_provider else []
        classification = classify_command(command, self.project_root, cwd_path, allowed_prefixes)
        # Regla git: destructivos de archivos dentro del proyecto se auto-ejecutan
        # solo si los objetivos estan versionados (recuperables).
        destructive_cls = classify_destructive_file_command(
            command, self.project_root, cwd_path, allowed_prefixes
        )
        if destructive_cls is not None:
            classification = destructive_cls
        effective_policy = (
            self.command_policy_provider()
            if self.command_policy_provider is not None
            else self.command_policy
        )
        auto_approved = should_auto_approve(
            classification,
            command_policy=effective_policy,
            auto_approve_readonly_cmds=self.auto_approve_readonly_cmds,
        )
        summary = str(args.get("summary") or "").strip() or None
        if auto_approved:
            approval_row = self.storage.create_command_approval(
                session_id=self.session_id,
                project_id=self.project_id,
                command=command,
                cwd_rel=cwd_rel,
                status="approved",
                risk_level=classification.risk_level,
                risk_reason=classification.reason,
                suggested_prefix=classification.suggested_prefix,
                summary=summary,
            )
            await self.emit_event({"type": "command_auto_approved", "approval": approval_row})
        else:
            approval_row = self.storage.create_command_approval(
                session_id=self.session_id,
                project_id=self.project_id,
                command=command,
                cwd_rel=cwd_rel,
                status="pending",
                risk_level=classification.risk_level,
                risk_reason=classification.reason,
                suggested_prefix=classification.suggested_prefix,
                summary=summary,
            )
            await self.emit_event({"type": "command_approval_required", "approval": approval_row})
            approved = await self.approvals.wait_for_command(approval_row["id"], session_id=self.session_id)
            if not approved:
                self.storage.update_command_approval(approval_row["id"], status="rejected")
                await self.emit_event({"type": "command_rejected", "approval_id": approval_row["id"]})
                return {"ok": False, "error": "Ejecucion de comando rechazada por el usuario."}
            approved_row = self.storage.update_command_approval(approval_row["id"], status="approved")
            await self.emit_event({"type": "command_executing", "approval": approved_row or approval_row})
            await self.emit_event({"type": "llm_phase", "phase": "tool_exec"})

        loop = asyncio.get_running_loop()
        pending_tasks: set[asyncio.Task[Any]] = set()
        streamed_chars = 0

        def _on_cmd_output(stream_name: str, chunk: str) -> None:
            nonlocal streamed_chars
            if not chunk or streamed_chars > MAX_TOOL_OUTPUT_CHARS * 2:
                return
            clipped = chunk[:2000]
            streamed_chars += len(clipped)

            def _schedule() -> None:
                task = loop.create_task(
                    self.emit_event(
                        {
                            "type": "command_output",
                            "approval_id": approval_row["id"],
                            "stream": stream_name,
                            "chunk": clipped,
                        }
                    )
                )
                pending_tasks.add(task)
                task.add_done_callback(pending_tasks.discard)

            loop.call_soon_threadsafe(_schedule)

        raw_timeout = args.get("timeout_s")
        eff_timeout_s = self.command_timeout_s
        if raw_timeout is not None:
            try:
                eff_timeout_s = max(10, min(3600, int(raw_timeout)))
            except (TypeError, ValueError):
                eff_timeout_s = self.command_timeout_s

        async def _exec_once(timeout_limit: int) -> tuple[int, str, str]:
            try:
                if self.cancel_event is None:
                    ec, out_s, err_s = await asyncio.to_thread(
                        execute_powershell_command,
                        self.project_root,
                        cwd_rel,
                        command,
                        timeout_limit,
                        _on_cmd_output,
                    )
                else:
                    ec, out_s, err_s = await asyncio.to_thread(
                        execute_powershell_command,
                        self.project_root,
                        cwd_rel,
                        command,
                        timeout_limit,
                        _on_cmd_output,
                        cancel_event=self.cancel_event,
                    )
                if pending_tasks:
                    await asyncio.gather(*list(pending_tasks), return_exceptions=True)
                return ec, out_s, err_s
            except Exception as exc:
                return -1, "", f"{type(exc).__name__}: {exc}"

        # Ejecucion directa sin pre-descarga heuristica (0% falsos positivos, preserva KV cache).
        # Mientras corre el comando, un vigilante NVML ligero detecta contencion real de VRAM
        # (Windows WDDM Sysmem Fallback donde PyTorch/TTS satura la GPU sin lanzar CUDA OOM)
        # y cede el LLM en caliente solo tras contencion sostenida.
        was_already_yielded = bool(self.gpu_yield is not None and self.gpu_yield.state != "active")
        gpu_yielded = False
        gpu_yield_note: str | None = None
        owner_label = summary or command[:60]

        def _on_live_yield(info: dict[str, Any]) -> None:
            nonlocal gpu_yielded, gpu_yield_note
            if info.get("yielded"):
                gpu_yielded = True
                app_names = info.get("app_names") or "cuda"
                free_mib = info.get("vram_free_mib", 0)
                gpu_yield_note = f"auto_yield_vram_contention_live ({app_names}, {free_mib} MiB libres)"
                _on_cmd_output(
                    "stderr",
                    f"\n[Auto-Yield] Contencion de VRAM en vivo ({app_names}, {free_mib} MiB libres): "
                    "liberando GPU del LLM para evitar thrashing...\n",
                )
            elif info.get("error"):
                gpu_yield_note = f"auto_yield_warning: {info['error']}"

        vram_watch_task: asyncio.Task[Any] | None = None
        if self.auto_yield_gpu and self.gpu_yield is not None and not was_already_yielded:
            vram_watch_task = asyncio.create_task(
                monitor_vram_contention_and_yield(
                    gpu_yield=self.gpu_yield,
                    owner=owner_label,
                    emit_event=self.emit_event,
                    on_yielded=_on_live_yield,
                    poll_interval_s=VRAM_CONTENTION_POLL_INTERVAL_S,
                )
            )
        try:
            exit_code, stdout, stderr = await _exec_once(eff_timeout_s)
        finally:
            if vram_watch_task is not None:
                if not vram_watch_task.done():
                    vram_watch_task.cancel()
                await asyncio.gather(vram_watch_task, return_exceptions=True)

        cmd_cancelled = exit_code == -2 or bool(self.cancel_event and self.cancel_event.is_set())

        # Reintento reactivo ante CUDA OOM real + Restauracion Perezosa (Lazy Restore):
        # solo si el comando fallo por falta de VRAM mientras el LLM ocupaba la GPU,
        # se descarga el LLM y se reintenta una vez. El LLM permanece cedido hasta que
        # _inference_turn necesite inferencia (evita recargar entre multiples comandos seguidos).
        if (
            self.auto_yield_gpu
            and self.gpu_yield is not None
            and not was_already_yielded
            and not gpu_yielded
            and not cmd_cancelled
            and exit_code != 0
            and detect_cuda_oom_in_output(stdout, stderr)
        ):
            _on_cmd_output("stderr", "\n[Auto-Yield] CUDA OOM detectado: liberando GPU y reintentando comando...\n")
            yield_res = await self.gpu_yield.yield_gpu(
                owner=owner_label,
                reason="cuda_oom_retry",
                manual=False,
                emit_event=self.emit_event,
            )
            if yield_res.get("ok"):
                gpu_yielded = True
                retry_timeout_s = eff_timeout_s if raw_timeout is not None else max(eff_timeout_s, 1800)
                exit_code, stdout, stderr = await _exec_once(retry_timeout_s)
                cmd_cancelled = exit_code == -2 or bool(self.cancel_event and self.cancel_event.is_set())
                gpu_yield_note = "auto_yield_oom_retry (cuda_oom_detected)"
            else:
                gpu_yield_note = f"auto_yield_warning: {yield_res.get('error', 'no se pudo ceder GPU')}"

        updated = self.storage.update_command_approval(
            approval_row["id"],
            status="rejected" if cmd_cancelled else "executed",
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
        )
        await self.emit_event({"type": "command_finished", "approval": updated})
        summary = str(args.get("summary") or "").strip()
        stdout_text, stdout_log = await asyncio.to_thread(
            spill_large_output,
            self.project_root,
            stdout,
            stream="stdout",
            max_inline_chars=8000,
        )
        stderr_text, stderr_log = await asyncio.to_thread(
            spill_large_output,
            self.project_root,
            stderr,
            stream="stderr",
            max_inline_chars=4000,
        )
        result: dict[str, Any] = {
            "ok": exit_code == 0,
            "exit_code": exit_code,
            "command": command,
            **({"cancelled": True} if cmd_cancelled else {}),
            **({"summary": summary} if summary else {}),
            "stdout": stdout_text,
            "stderr": stderr_text,
        }
        if stdout_log:
            result["stdout_log_file"] = stdout_log
        if stderr_log:
            result["stderr_log_file"] = stderr_log
        if gpu_yield_note:
            result["gpu_yield"] = gpu_yield_note
        if not gpu_yielded and exit_code != 0 and detect_cuda_oom_in_output(stdout, stderr):
            if self.auto_yield_gpu:
                result["gpu_oom_hint"] = (
                    "El comando fallo por CUDA OOM incluso con Auto-Yield reactivo disponible "
                    "(o la GPU ya estaba liberada). Verifica que no haya otro proceso externo reteniendo VRAM."
                )
            else:
                result["gpu_oom_hint"] = (
                    "Se detecto un error CUDA OOM / falta de VRAM mientras el LLM ocupaba la GPU. "
                    "Auto-Yield automatico esta desactivado en Ajustes: el usuario puede pulsar 'Liberar GPU' "
                    "manualmente o activar 'Auto-Yield automatico de GPU' en Ajustes."
                )
        return result

    async def _save_artifact(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_name = Path(str(args.get("filename", "artifact.md"))).name
        if not raw_name.endswith(".md"):
            raw_name += ".md"
        safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", raw_name)
        title = str(args.get("title", safe_name))
        content = str(args.get("content", ""))
        save_to_project = bool(args.get("save_to_project", False))

        artifacts_dir = self.project_root / ".qwen4" / "artifacts"
        await asyncio.to_thread(self._write_text_sync, artifacts_dir / safe_name, content)

        project_rel_path: str | None = None
        if save_to_project:
            try:
                project_target = resolve_safe_path(self.project_root, safe_name)
                await asyncio.to_thread(self._write_text_sync, project_target, content)
                project_rel_path = project_target.relative_to(self.project_root).as_posix()
            except (WorkspaceSecurityError, OSError):
                project_rel_path = None

        row = self.storage.save_artifact(
            session_id=self.session_id,
            project_id=self.project_id,
            filename=safe_name,
            title=title,
            content=content,
        )
        event_payload: dict[str, Any] = {"type": "artifact_saved", "artifact": row}
        if project_rel_path:
            event_payload["project_path"] = project_rel_path
        await self.emit_event(event_payload)
        result: dict[str, Any] = {"ok": True, "artifact_id": row["id"], "filename": safe_name}
        if project_rel_path:
            result["project_path"] = project_rel_path
        return result

    async def _update_steps(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_steps = args.get("steps")
        if not isinstance(raw_steps, list):
            return {"ok": False, "error": "'steps' debe ser una lista."}
        valid_statuses = {"pending", "in_progress", "done", "failed", "skipped"}
        cleaned: list[dict[str, str]] = []
        for item in raw_steps:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()[:120]
            if not title:
                continue
            status = str(item.get("status") or "pending").strip().lower()
            if status not in valid_statuses:
                status = "pending"
            cleaned.append({"title": title, "status": status})

        # Evita que el primer update_steps de una nueva peticion herede pasos 'done' de turnos previos
        if not self._turn_steps_updated and self._prior_done_step_titles:
            non_inherited = [
                it
                for it in cleaned
                if not (
                    it["status"] == "done"
                    and it["title"].strip().lower() in self._prior_done_step_titles
                )
            ]
            if non_inherited:
                cleaned = non_inherited

        cleaned = cleaned[:10]
        self._turn_steps_updated = True

        self.storage.update_session_steps(self.session_id, cleaned)
        await self.emit_event({"type": "task_steps_updated", "steps": cleaned})
        return {"ok": True, "steps_count": len(cleaned), "steps": cleaned}

    async def _ask_question(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_questions = args.get("questions")
        if not isinstance(raw_questions, list) or not raw_questions:
            return {"ok": False, "error": "'questions' debe ser una lista no vacia."}

        normalized: list[dict[str, Any]] = []
        for item in raw_questions[:4]:
            if not isinstance(item, dict):
                continue
            q_text = str(item.get("question") or "").strip()
            if not q_text:
                continue
            raw_opts = item.get("options") or []
            opts: list[str] = []
            if isinstance(raw_opts, list):
                for opt in raw_opts[:6]:
                    clean_opt = str(opt or "").strip()
                    if clean_opt and clean_opt not in opts:
                        opts.append(clean_opt)
            if len(opts) < 2:
                opts = opts or ["Continuar con la opcion recomendada", "Especificar otro enfoque"]
                if len(opts) == 1:
                    opts.append("Especificar otro enfoque")
            normalized.append(
                {
                    "question": q_text,
                    "options": opts,
                    "is_multi_select": bool(item.get("is_multi_select", False)),
                }
            )

        if not normalized:
            return {"ok": False, "error": "No se encontro ninguna pregunta valida en 'questions'."}

        import uuid

        question_id = f"q-{uuid.uuid4().hex[:12]}"
        question_payload = {
            "id": question_id,
            "session_id": self.session_id,
            "questions": normalized,
        }
        await self.emit_event(
            {
                "type": "user_question_required",
                "question": question_payload,
            }
        )
        response = await self.approvals.wait_for_question(
            question_id,
            session_id=self.session_id,
            question_payload=question_payload,
        )
        await self.emit_event(
            {
                "type": "user_question_resolved",
                "question_id": question_id,
                "session_id": self.session_id,
            }
        )

        if not response or bool(response.get("cancelled")):
            return {
                "ok": False,
                "cancelled": True,
                "error": "El usuario cancelo la consulta o detuvo la ejecucion.",
            }

        resp_mode = str(response.get("mode") or "answer").strip().lower()
        clarification_q = str(response.get("clarification_question") or "").strip()
        raw_answers = response.get("answers", [])
        answers_list = raw_answers if isinstance(raw_answers, list) else []

        if resp_mode == "clarify" or clarification_q:
            return {
                "ok": True,
                "mode": "clarify",
                "needs_clarification_reply": True,
                "clarification_question": clarification_q,
                "answers": answers_list,
                "instruction": (
                    "El usuario respondio con una duda/contra-pregunta en lugar de confirmar una opcion. "
                    "NO edites archivos ni ejecutes cambios todavia: analiza su duda (usa solo lectura si "
                    "necesitas comprobar datos reales), respondelo en el chat con tu analisis, opciones y "
                    "recomendacion clara, y espera su confirmacion."
                ),
            }

        detected_questions: list[dict[str, str]] = []
        for ans in answers_list:
            if not isinstance(ans, dict):
                continue
            custom_txt = str(ans.get("custom_text") or "").strip()
            selected_opts = ans.get("selected") or []
            if custom_txt and detect_consultative_question(custom_txt):
                # Si el usuario escribio una contra-pregunta en texto libre (con o sin seleccion),
                # priorizamos responderle antes de implementar.
                if not selected_opts or "?" in custom_txt or "¿" in custom_txt:
                    detected_questions.append(
                        {
                            "original_question": str(ans.get("question") or ""),
                            "user_question": custom_txt,
                        }
                    )

        if detected_questions:
            return {
                "ok": True,
                "mode": "clarify",
                "needs_clarification_reply": True,
                "detected_user_questions": detected_questions,
                "answers": answers_list,
                "instruction": (
                    "El usuario escribio una contra-pregunta o duda en 'Otra respuesta' en lugar de confirmar. "
                    "NO edites archivos ni ejecutes cambios todavia: analiza su pregunta (solo lectura si "
                    "necesitas verificar algo), respondelo en el chat con pros/contras, opciones y tu "
                    "recomendacion, y espera su confirmacion."
                ),
            }

        return {
            "ok": True,
            "mode": "answer",
            "answers": answers_list,
        }

    async def _remember_fact(self, args: dict[str, Any]) -> dict[str, Any]:
        scope = normalize_memory_scope(args.get("scope"), default="project")
        raw_title = str(args.get("title") or "").strip()
        raw_content = str(args.get("content") or "").strip()
        category = normalize_memory_category(args.get("category"), scope=scope)
        if not raw_title or not raw_content:
            return {"ok": False, "error": "'title' y 'content' son obligatorios para guardar un hecho verificado."}

        threat = detect_memory_threat(raw_title) or detect_memory_threat(raw_content)
        if threat:
            return {"ok": False, "error": f"Memoria rechazada por seguridad: {threat}."}

        title, title_redacted = sanitize_memory_text(raw_title)
        content, content_redacted = sanitize_memory_text(raw_content)
        if not title or not content:
            return {"ok": False, "error": "El contenido quedo vacio tras sanitizar."}

        if scope == "user":
            saved = self.storage.upsert_user_memory(
                title=title,
                content=content,
                category=category,
                source_session_id=self.session_id,
                auto_learned=False,
            )
        else:
            saved = self.storage.upsert_project_memory(
                self.project_id,
                title=title,
                content=content,
                category=category,
                source_session_id=self.session_id,
                verified=True,
                auto_learned=False,
            )
        res: dict[str, Any] = {
            "ok": True,
            "scope": scope,
            "memory_id": saved["id"],
            "category": saved["category"],
            "title": saved["title"],
        }
        redacted = sorted(set(title_redacted + content_redacted))
        if redacted:
            res["secrets_redacted"] = redacted
        return res

    async def _search_memory(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_scope = str(args.get("scope") or "all").strip().lower()
        scope = raw_scope if raw_scope in ("all", "project", "user") else "all"
        query = str(args.get("query") or "").strip() or None
        category = str(args.get("category") or "").strip() or None
        try:
            limit = max(1, min(25, int(args.get("limit") or 10)))
        except (TypeError, ValueError):
            limit = 10

        combined: list[dict[str, Any]] = []
        if scope in ("all", "user"):
            for m in self.storage.list_user_memories(query=query, category=category, limit=limit):
                combined.append(
                    {
                        "id": m["id"],
                        "scope": "user",
                        "category": m["category"],
                        "title": m["title"],
                        "content": m["content"],
                        "updated_at": m["updated_at"],
                    }
                )
        if scope in ("all", "project"):
            for m in self.storage.list_project_memories(
                self.project_id,
                query=query,
                category=category,
                limit=limit,
            ):
                combined.append(
                    {
                        "id": m["id"],
                        "scope": "project",
                        "category": m["category"],
                        "title": m["title"],
                        "content": m["content"],
                        "updated_at": m["updated_at"],
                    }
                )
        combined.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
        combined = combined[:limit]
        return {
            "ok": True,
            "scope": scope,
            "count": len(combined),
            "memories": combined,
        }

    async def _skill_manage(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action") or "").strip().lower()
        proj_root = None if self.is_scratch else self.project_root
        if action == "list":
            raw_scope = str(args.get("scope") or "all").strip().lower()
            sc = raw_scope if raw_scope in ("all", "global", "project") else "all"
            items = list_skills(
                global_skills_dir=self.global_skills_dir,
                project_root=proj_root,
                scope=sc,
                include_archived=False,
                include_body=False,
            )
            return {
                "ok": True,
                "count": len(items),
                "skills": [
                    {
                        "name": it["slug"],
                        "scope": it["scope"],
                        "description": it["description"],
                        "uses": it["uses"],
                        "locked": it["locked"],
                        "state": it["state"],
                    }
                    for it in items
                ],
            }

        if action == "view":
            name = str(args.get("name") or "").strip()
            raw_scope = str(args.get("scope") or "").strip() or None
            return view_skill(
                name=name,
                global_skills_dir=self.global_skills_dir,
                project_root=proj_root,
                scope=raw_scope,
                record_use=True,
            )

        if self.mode == "plan":
            return {"ok": False, "error": "En modo Plan solo se permite skill_manage con action='list' o 'view'."}

        scope = normalize_skill_scope(args.get("scope"), default="global" if self.is_scratch else "project")
        if scope == "project" and self.is_scratch:
            scope = "global"

        if action in ("create", "edit"):
            res, _undo = upsert_skill(
                scope=scope,
                name=str(args.get("name") or ""),
                description=str(args.get("description") or ""),
                body=str(args.get("body") or ""),
                global_skills_dir=self.global_skills_dir,
                project_root=proj_root,
                project_id=self.project_id,
                auto_learned=False,
                respect_lock=True,
            )
            return res

        if action == "patch":
            res, _undo = patch_skill(
                scope=scope,
                name=str(args.get("name") or ""),
                old_string=str(args.get("old_string") or ""),
                new_string=str(args.get("new_string") or ""),
                global_skills_dir=self.global_skills_dir,
                project_root=proj_root,
                project_id=self.project_id,
                auto_learned=False,
                respect_lock=True,
            )
            return res

        return {"ok": False, "error": f"Accion de skill_manage no soportada: '{action}'."}

    async def _search_sessions(self, args: dict[str, Any]) -> dict[str, Any]:
        target_sid = str(args.get("session_id") or "").strip()
        query = str(args.get("query") or "").strip()
        if target_sid:
            around_mid = str(args.get("around_message_id") or "").strip() or None
            try:
                window = max(1, min(10, int(args.get("window") or 4)))
            except (TypeError, ValueError):
                window = 4
            data = self.storage.read_session_window(
                target_sid,
                around_message_id=around_mid,
                window=window,
            )
            if data is None:
                return {"ok": False, "error": f"Sesion no encontrada: {target_sid}"}
            return {"ok": True, "mode": "read_window", **data}

        if not query:
            return {"ok": False, "error": "Indica 'query' para buscar conversaciones pasadas o 'session_id' para leer una ventana."}

        raw_scope = str(args.get("scope") or "project").strip().lower()
        scope = "all" if raw_scope == "all" or self.is_scratch else "project"
        try:
            limit = max(1, min(20, int(args.get("limit") or 8)))
        except (TypeError, ValueError):
            limit = 8
        hits = self.storage.search_sessions_fts(
            query,
            project_id=None if scope == "all" else self.project_id,
            exclude_session_id=self.session_id,
            limit=limit,
        )
        return {
            "ok": True,
            "mode": "search",
            "scope": scope,
            "count": len(hits),
            "results": hits,
        }

    async def _render_preview(self, args: dict[str, Any]) -> dict[str, Any]:
        target = str(args.get("target") or "").strip()
        viewport = str(args.get("viewport") or "1440x900").strip()
        full_page = bool(args.get("full_page", True))
        try:
            wait_ms = max(300, min(5000, int(args.get("wait_ms") or 1200)))
        except (TypeError, ValueError):
            wait_ms = 1200
        return await asyncio.to_thread(
            render_preview_sync,
            project_root=self.project_root,
            storage=self.storage,
            project_id=self.project_id,
            target=target,
            viewport=viewport,
            full_page=full_page,
            wait_ms=wait_ms,
        )

    async def _present_preview(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_items = args.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            return {"ok": False, "error": "'items' debe ser una lista no vacia de archivos .html/.htm/.svg."}

        allowed_exts = {".html", ".htm", ".svg"}
        validated: list[dict[str, str]] = []
        errors: list[str] = []

        for idx, entry in enumerate(raw_items[:12]):
            if isinstance(entry, str):
                raw_path = entry.strip()
                item_title = ""
                item_desc = ""
            elif isinstance(entry, dict):
                raw_path = str(entry.get("path") or "").strip()
                item_title = str(entry.get("title") or "").strip()[:100]
                item_desc = str(entry.get("description") or "").strip()[:260]
            else:
                errors.append(f"Item #{idx + 1} tiene formato invalido.")
                continue

            if not raw_path:
                errors.append(f"Item #{idx + 1} no especifica 'path'.")
                continue

            target = resolve_safe_path(self.project_root, raw_path)
            if not target.exists() or not target.is_file():
                errors.append(f"Archivo no encontrado: {raw_path}")
                continue

            ext = target.suffix.lower()
            if ext not in allowed_exts:
                errors.append(f"Extension no soportada para vista interactiva ({ext}): {raw_path}. Usa .html, .htm o .svg.")
                continue

            rel = target.relative_to(self.project_root).as_posix()
            validated.append(
                {
                    "path": rel,
                    "title": item_title or target.stem.replace("_", " ").replace("-", " ").strip() or target.name,
                    "description": item_desc,
                    "kind": "svg" if ext == ".svg" else "html",
                }
            )

        if not validated:
            return {
                "ok": False,
                "error": "No se pudo validar ningun archivo para la vista interactiva: " + "; ".join(errors),
            }

        raw_title = str(args.get("title") or "").strip()[:120]
        gallery_title = raw_title or (
            validated[0]["title"] if len(validated) == 1 else f"Vista interactiva ({len(validated)} diseños)"
        )
        try:
            active_idx = int(args.get("active_index") or 0)
        except (TypeError, ValueError):
            active_idx = 0
        active_idx = max(0, min(len(validated) - 1, active_idx))

        preview_payload: dict[str, Any] = {
            "id": uuid.uuid4().hex[:12],
            "title": gallery_title,
            "items": validated,
            "active_index": active_idx,
        }
        await self.emit_event({"type": "preview_ready", "preview_gallery": preview_payload})

        out: dict[str, Any] = {
            "ok": True,
            "preview_gallery": preview_payload,
            "count": len(validated),
        }
        if errors:
            out["warnings"] = errors
        return out
