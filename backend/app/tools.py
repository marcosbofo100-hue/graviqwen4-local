"""Catalogo e implementacion de herramientas confinadas al proyecto activo."""

from __future__ import annotations

import ast
import asyncio
import codecs
import difflib
import fnmatch
import json
import os
import re
import shlex
import subprocess
import tempfile
import time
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
from .multimodal import process_image_frames
from .storage import Storage
from .workspace import IGNORED_DIRS, WorkspaceSecurityError, resolve_safe_path


MAX_TOOL_OUTPUT_CHARS = 12_000
MAX_READ_CHARS = 24_000

_CONSULTATIVE_ADVISORY_PHRASES = (
    "que opinas",
    "que recomiendas",
    "que sugieres",
    "cual recomiendas",
    "cual conviene",
    "cual es mejor",
    "cual seria mejor",
    "cual elegirias",
    "que me recomiendas",
    "que conviene",
    "explicame",
    "me puedes explicar",
    "podrias explicar",
    "no entiendo",
    "tengo una duda",
    "tengo dudas",
    "duda sobre",
    "que diferencia hay",
    "que implicaciones",
    "pros y contras",
    "ventajas y desventajas",
    "antes de decidir",
    "que pasaria si",
    "y si mejor",
    "valdria la pena",
    "conviene mas",
    "dame opciones",
    "dame tu opinion",
    "tu que consideras",
    "tu que harias",
    "que alternativas",
    "como funcionaria",
)
_CONSULTATIVE_GO_AHEAD_RE = re.compile(
    r"\b(?:hazlo|aplicalo|aplica(?:las|los|lo|r)?|implementa(?:lo|la|s)?|ejecuta(?:lo|la)?|"
    r"procede|adelante|continua(?:r)?|corrige(?:lo)?|arregla(?:lo)?|edita(?:lo)?|"
    r"modifica(?:lo)?|vamos por|ve por|haz los cambios|empieza a)\b"
)
_CONSULTATIVE_HOLD_RE = re.compile(
    r"\b(?:antes de (?:editar|aplicar|implementar|decidir|hacer|cambiar)|"
    r"no edites|sin editar|no apliques|solo explicame|primero explicame|primero dime|espera)\b"
)


def detect_consultative_question(text: str) -> bool:
    """Detecta si el texto del usuario es una duda o contra-pregunta en lugar de una orden de ejecucion."""
    raw = (text or "").strip()
    if not raw:
        return False
    norm = raw.lower().translate(str.maketrans("áéíóúüñ", "aeiouun"))
    has_question_mark = ("?" in raw) or ("¿" in raw)
    has_advisory = any(phrase in norm for phrase in _CONSULTATIVE_ADVISORY_PHRASES)
    has_hold = bool(_CONSULTATIVE_HOLD_RE.search(norm))
    has_go_ahead = bool(_CONSULTATIVE_GO_AHEAD_RE.search(norm))

    if has_hold and (has_question_mark or has_advisory):
        return True
    if has_go_ahead and not has_hold:
        return False
    return has_advisory or has_question_mark


def assistant_message_asked_question(msg: dict[str, Any] | None) -> bool:
    """Indica si el ultimo mensaje del asistente dejo una pregunta pendiente al usuario."""
    if not isinstance(msg, dict) or msg.get("role") != "assistant":
        return False
    content = str(msg.get("content") or "").strip()
    if "?" in content or "¿" in content:
        return True
    norm = content.lower().translate(str.maketrans("áéíóúüñ", "aeiouun"))
    tail = norm[-260:]
    if any(
        cue in tail
        for cue in (
            "dime cual",
            "dime si",
            "cual prefieres",
            "que prefieres",
            "quieres que",
            "como prefieres",
            "te parece si",
            "espero tu confirmacion",
        )
    ):
        return True
    for tc in msg.get("tool_calls") or []:
        if isinstance(tc, dict) and tc.get("function", {}).get("name") == "ask_question":
            return True
    return False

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
            "description": "Ejecuta un comando en PowerShell dentro del directorio del proyecto (tests, compilacion, herramientas CLI). NO lo uses para leer o buscar archivos del proyecto (usa read_file o grep_search).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Comando de PowerShell a ejecutar."},
                    "summary": {
                        "type": "string",
                        "description": "OBLIGATORIO. Descripcion corta en espanol (5 a 12 palabras) de QUE hace el comando y POR QUE, en lenguaje para un usuario no tecnico, ej. 'Compilar el frontend para detectar errores de tipos', 'Deshabilitar el servicio de actualizacion de Brave'. Se muestra al usuario antes de ejecutar.",
                    },
                    "cwd": {"type": "string", "description": "Subcarpeta relativa donde ejecutar (por defecto '.')."},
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
                "de etapa dentro de ese mismo turno, conservando sus titulos hasta marcar todo 'done'."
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
]

READONLY_TOOL_NAMES = {"list_dir", "find_files", "grep_search", "read_file", "file_outline", "inspect_image", "save_artifact", "update_steps", "ask_question"}
PLAN_TOOLS_SCHEMA = [t for t in TOOLS_SCHEMA if t["function"]["name"] in READONLY_TOOL_NAMES]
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
            "Delega una sub-tarea pesada a un subagente con contexto limpio e independiente. "
            "En modo Ejecutar usalo SOLO con mode='readonly' para aislar exploracion extensa o diagnosticos largos (p. ej. scripts de video/logs); aplica tu mismo las ediciones finales. En modo Orquestador tambien admite mode='edit'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "role": {
                    "type": "string",
                    "description": "Rol corto del subagente, ej. 'Explorador Backend' o 'Diagnostico Multimedia'.",
                },
                "task": {
                    "type": "string",
                    "description": "Objetivo exacto de la sub-tarea y formato de evidencia exacta a devolver (rutas, lineas, simbolos, cifras).",
                },
                "mode": {
                    "type": "string",
                    "enum": ["readonly", "edit"],
                    "description": "Usa 'readonly' para investigar/diagnosticar (unico permitido en Ejecutar) o 'edit' (solo en Orquestador).",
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


def _is_git_internal_path(rel_path: str) -> bool:
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    return ".git" in parts


def _check_syntax_light(rel_path: str, content: str) -> str | None:
    """Validacion ligera (<5 ms) de sintaxis para .py y .json tras editar."""
    lower = rel_path.lower()
    if lower.endswith(".py"):
        try:
            ast.parse(content, filename=rel_path)
        except SyntaxError as exc:
            return f"Error de sintaxis Python en L{exc.lineno or '?'}: {exc.msg}"
    elif lower.endswith(".json"):
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            return f"JSON invalido en L{exc.lineno}:C{exc.colno}: {exc.msg}"
    return None


def _truncate(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[salida truncada a {limit} caracteres]"


def _read_text_raw(target_path: Path) -> str:
    """Lee UTF-8 preservando exactamente los saltos de linea originales (sin traduccion CRLF)."""
    with target_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        return f.read()


def _write_text_raw(target_path: Path, content: str) -> None:
    """Escribe UTF-8 preservando exactamente los saltos de linea de `content`."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    with target_path.open("w", encoding="utf-8", newline="") as f:
        f.write(content)


def _read_head_bytes(target_path: Path, limit: int = 4096) -> bytes:
    with target_path.open("rb") as f:
        return f.read(limit)


def extract_file_outline_sync(
    project_root: Path,
    rel_path: str,
    *,
    max_items: int = 200,
    max_output_chars: int = MAX_TOOL_OUTPUT_CHARS,
) -> dict[str, Any]:
    """Extrae simbolos, funciones o secciones clave con rangos de linea (reusable en tools y Context Pack)."""
    try:
        target = resolve_safe_path(project_root, rel_path)
    except WorkspaceSecurityError as exc:
        return {"ok": False, "error": str(exc)}
    if not target.exists() or not target.is_file():
        return {"ok": False, "error": f"Archivo no encontrado: {rel_path}"}
    try:
        if target.stat().st_size > 2_000_000:
            return {"ok": False, "error": f"Archivo demasiado grande para esquema automatico: {rel_path}"}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}

    head = _read_head_bytes(target, 4096)
    if b"\x00" in head:
        return {"ok": False, "error": f"El archivo '{rel_path}' parece binario."}

    text = _read_text_raw(target)
    lines = text.splitlines()
    total_lines = len(lines)
    rel = target.relative_to(project_root).as_posix()
    ext = target.suffix.lower()

    items: list[str] = []
    if ext == ".py":
        try:
            tree = ast.parse(text)

            def _walk(node: ast.AST, prefix: str = "") -> None:
                for child in ast.iter_child_nodes(node):
                    if isinstance(child, ast.ClassDef):
                        end_ln = getattr(child, "end_lineno", child.lineno)
                        items.append(f"L{child.lineno}-L{end_ln}: class {prefix}{child.name}")
                        _walk(child, f"{prefix}{child.name}.")
                    elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        kind = "async def" if isinstance(child, ast.AsyncFunctionDef) else "def"
                        end_ln = getattr(child, "end_lineno", child.lineno)
                        items.append(f"L{child.lineno}-L{end_ln}: {kind} {prefix}{child.name}()")

            _walk(tree)
        except SyntaxError:
            items = []

    if not items and ext in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".py"}:
        pat = re.compile(
            r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function\*?|class|interface|type|enum|def)\s+([A-Za-z_][\w$]*)"
            r"|^\s*(?:export\s+)?const\s+([A-Za-z_][\w$]*)\s*=\s*(?:memo\(|forwardRef\(|async\s*\(|\(|[A-Za-z_][\w$]*\s*=>)"
        )
        for idx, ln in enumerate(lines, start=1):
            if pat.match(ln):
                items.append(f"L{idx}: {ln.strip()[:100]}")
    elif not items and ext in {".css", ".scss", ".less"}:
        sec_pat = re.compile(
            r"^\s*/\*\s*[=\-]{3,}\s*(.+?)\s*[=\-]*\s*\*/|^\s*(@media|@keyframes|[.#][A-Za-z_][\w\-]*[^{]*)\{"
        )
        for idx, ln in enumerate(lines, start=1):
            if sec_pat.match(ln):
                items.append(f"L{idx}: {ln.strip()[:100]}")
    elif not items and ext in {".md", ".mdx"}:
        for idx, ln in enumerate(lines, start=1):
            if re.match(r"^\s{0,3}#{1,4}\s+\S", ln):
                items.append(f"L{idx}: {ln.strip()[:100]}")
    elif not items and ext in {".html", ".htm", ".vue", ".svelte"}:
        tag_pat = re.compile(
            r"^\s*<(header|nav|main|section|footer|article|aside|script|style)\b[^>]*>|id=[\"']([^\"']+)[\"']",
            re.IGNORECASE,
        )
        for idx, ln in enumerate(lines, start=1):
            if tag_pat.search(ln):
                items.append(f"L{idx}: {ln.strip()[:100]}")
    elif not items and ext == ".json":
        for idx, ln in enumerate(lines, start=1):
            if re.match(r'^\s{2}"[^"]+"\s*:', ln):
                items.append(f"L{idx}: {ln.strip()[:100]}")

    truncated = len(items) > max_items
    shown = items[:max_items]
    return {
        "ok": True,
        "path": rel,
        "total_lines": total_lines,
        "symbol_count": len(items),
        "truncated": truncated,
        "outline": (
            _truncate("\n".join(shown), max_output_chars)
            if shown
            else "(sin simbolos estructurales detectados; usa read_file por tramos de lineas)"
        ),
    }


def _match_eol(text: str, reference: str) -> str:
    """Si `reference` usa CRLF y `text` solo usa LF, adapta `text` a CRLF."""
    if "\r\n" in reference and "\r\n" not in text and "\n" in text:
        return text.replace("\n", "\r\n")
    return text


def _find_closest_line_hint(original: str, target: str) -> str:
    """Devuelve pista con numero de linea aproximado cuando falla un bloque target."""
    probe = next((ln.strip() for ln in target.splitlines() if ln.strip()), "")
    if not probe:
        return ""
    lines = original.splitlines()
    for idx, ln in enumerate(lines, start=1):
        if ln.strip() == probe:
            return f" Hay una linea coincidente cerca de L{idx}; revisa indentacion/saltos."
    probe_lower = probe.lower()
    for idx, ln in enumerate(lines, start=1):
        if probe_lower in ln.lower():
            return f" Posible coincidencia parcial cerca de L{idx}; lee ese rango con read_file."
    best_ratio = 0.0
    best_line = 0
    for idx, ln in enumerate(lines[:2000], start=1):
        stripped = ln.strip().lower()
        if not stripped:
            continue
        ratio = difflib.SequenceMatcher(None, probe_lower, stripped).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_line = idx
    if best_ratio >= 0.55 and best_line > 0:
        return f" Linea similar detectada cerca de L{best_line}; usa read_file para verificar."
    return ""


def _unified_diff(rel_path: str, old: str, new: str, *, is_delete: bool = False) -> str:
    diff_lines = difflib.unified_diff(
        old.splitlines(keepends=True),
        [] if is_delete else new.splitlines(keepends=True),
        fromfile=f"a/{rel_path}",
        tofile="/dev/null" if is_delete else f"b/{rel_path}",
    )
    text = "".join(diff_lines)
    return text if text else "(sin cambios)"


def _is_delete_diff_row(diff: dict[str, Any]) -> bool:
    return (
        bool(diff.get("existed_before"))
        and diff.get("new_content") == ""
        and "\n+++ /dev/null" in str(diff.get("diff_text") or "")
    )


def _diff_line_stats(diff_text: str) -> tuple[int, int]:
    """Cuenta lineas agregadas y eliminadas en un diff unificado."""
    if not diff_text or diff_text == "(sin cambios)":
        return 0, 0
    added = 0
    removed = 0
    for line in diff_text.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return added, removed


def apply_diff_on_disk(storage: Storage, project_root: Path, diff_id: str) -> dict[str, Any]:
    """Aplica en disco un diff pendiente y actualiza su estado en SQLite."""
    diff = storage.get_diff(diff_id)
    if not diff:
        raise KeyError(f"Diff no encontrado: {diff_id}")
    if diff["status"] != "pending":
        raise ValueError(f"Solo se pueden aplicar diffs en estado 'pending' (actual: {diff['status']})")

    target_path = resolve_safe_path(project_root, diff["rel_path"])
    if _is_delete_diff_row(diff):
        if target_path.exists():
            target_path.unlink()
    else:
        _write_text_raw(target_path, diff["new_content"])

    updated = storage.update_diff_status(diff_id, "approved", review_status="accepted")
    assert updated is not None
    return updated


BACKEND_VENV_DIR = (Path(__file__).resolve().parents[1] / ".venv").resolve()


def _clean_child_env() -> dict[str, str]:
    """Elimina el .venv interno de Qwen4 de PATH y VIRTUAL_ENV para no contaminar proyectos del usuario."""
    env = os.environ.copy()
    venv_str = str(BACKEND_VENV_DIR).lower()

    cur_venv = env.get("VIRTUAL_ENV", "")
    if cur_venv and Path(cur_venv).resolve() == BACKEND_VENV_DIR:
        env.pop("VIRTUAL_ENV", None)
    if env.get("UV_PROJECT_ENVIRONMENT"):
        env.pop("UV_PROJECT_ENVIRONMENT", None)

    raw_path = env.get("PATH", "")
    if raw_path:
        cleaned_parts = [
            part
            for part in raw_path.split(os.pathsep)
            if part and venv_str not in part.lower()
        ]
        env["PATH"] = os.pathsep.join(cleaned_parts)
    return env


def execute_powershell_command(
    project_root: Path,
    cwd_rel: str,
    command: str,
    timeout_s: int = 60,
    on_output: Callable[[str, str], None] | None = None,
) -> tuple[int, str, str]:
    """Ejecuta PowerShell de forma sincrona evitando bloqueos de pipes heredados en Windows."""
    cwd_path = resolve_safe_path(project_root, cwd_rel)
    if not cwd_path.exists() or not cwd_path.is_dir():
        return -1, "", f"Directorio de trabajo invalido: {cwd_rel}"

    wrapped_cmd = f"[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; {command}"
    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

    # Usar archivos temporales independientes (no pipes) evita bloqueos de EOF con
    # subprocesos en segundo plano (Start-Process) y permite tail incremental seguro.
    with tempfile.TemporaryDirectory(prefix="qwen4_cmd_", ignore_cleanup_errors=True) as tmp_dir:
        out_path = Path(tmp_dir) / "stdout.log"
        err_path = Path(tmp_dir) / "stderr.log"
        out_f = out_path.open("wb")
        err_f = err_path.open("wb")
        try:
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", wrapped_cmd],
                cwd=str(cwd_path),
                env=_clean_child_env(),
                stdin=subprocess.DEVNULL,
                stdout=out_f,
                stderr=err_f,
                **popen_kwargs,
            )
        finally:
            out_f.close()
            err_f.close()

        timed_out = False
        if on_output is None:
            try:
                proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
        else:
            dec_out = codecs.getincrementaldecoder("utf-8")(errors="replace")
            dec_err = codecs.getincrementaldecoder("utf-8")(errors="replace")
            pos_out = 0
            pos_err = 0

            def _drain(final: bool = False) -> None:
                nonlocal pos_out, pos_err
                for stream_name, p, pos_val, dec in (
                    ("stdout", out_path, pos_out, dec_out),
                    ("stderr", err_path, pos_err, dec_err),
                ):
                    try:
                        with p.open("rb") as rf:
                            rf.seek(pos_val)
                            data = rf.read()
                    except OSError:
                        data = b""
                    if data:
                        if stream_name == "stdout":
                            pos_out += len(data)
                        else:
                            pos_err += len(data)
                        text = dec.decode(data, final=final)
                    elif final:
                        text = dec.decode(b"", final=True)
                    else:
                        text = ""
                    if text:
                        on_output(stream_name, text)

            deadline = time.monotonic() + timeout_s
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                try:
                    proc.wait(timeout=min(0.25, remaining))
                    break
                except subprocess.TimeoutExpired:
                    _drain(final=False)
            _drain(final=True)

        if timed_out:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

        try:
            stdout = out_path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            stdout = ""
        try:
            stderr = err_path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            stderr = ""

    if timed_out:
        timeout_msg = f"Timeout ejecutando comando tras {timeout_s}s."
        combined_err = f"{stderr.rstrip()}\n{timeout_msg}".strip() if stderr.strip() else timeout_msg
        return -1, stdout, combined_err

    return int(proc.returncode or 0), stdout, stderr


def revert_diff_on_disk(storage: Storage, project_root: Path, diff_id: str) -> dict[str, Any]:
    """Revierte en disco un diff previamente aplicado."""
    diff = storage.get_diff(diff_id)
    if not diff:
        raise KeyError(f"Diff no encontrado: {diff_id}")
    if diff["status"] != "approved":
        raise ValueError(f"Solo se pueden revertir diffs en estado 'approved' (actual: {diff['status']})")

    target_path = resolve_safe_path(project_root, diff["rel_path"])
    if diff["existed_before"]:
        _write_text_raw(target_path, diff["original_content"])
    else:
        if target_path.exists():
            target_path.unlink()

    updated = storage.update_diff_status(diff_id, "reverted", review_status="reverted")
    assert updated is not None
    return updated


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
        allowed_prefixes_provider: Callable[[], list[str]] | None = None,
        command_timeout_s: int = 60,
        subagent_runner: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
        prior_done_step_titles: set[str] | None = None,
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
        self.allowed_prefixes_provider = allowed_prefixes_provider
        self.command_timeout_s = command_timeout_s
        self.subagent_runner = subagent_runner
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
        if (end_line - start_line + 1) > 400:
            end_line = start_line + 399

        text = await asyncio.to_thread(_read_text_raw, target)
        raw_lines = text.splitlines()
        total_lines = len(raw_lines)
        slice_lines = raw_lines[start_line - 1 : end_line]
        numbered = "\n".join(f"L{start_line + i}: {ln}" for i, ln in enumerate(slice_lines))
        rel = target.relative_to(self.project_root).as_posix()
        return {
            "ok": True,
            "path": rel,
            "total_lines": total_lines,
            "start_line": start_line,
            "end_line": min(end_line, total_lines),
            "content": _truncate(numbered, MAX_READ_CHARS),
        }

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
        syntax_warning = None if is_delete else _check_syntax_light(rel_path, new_content)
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
        auto_approved = should_auto_approve(
            classification,
            command_policy=self.command_policy,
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

        try:
            exit_code, stdout, stderr = await asyncio.to_thread(
                execute_powershell_command,
                self.project_root,
                cwd_rel,
                command,
                self.command_timeout_s,
                _on_cmd_output,
            )
            if pending_tasks:
                await asyncio.gather(*list(pending_tasks), return_exceptions=True)
        except Exception as exc:
            exit_code, stdout, stderr = -1, "", f"{type(exc).__name__}: {exc}"

        updated = self.storage.update_command_approval(
            approval_row["id"],
            status="executed",
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
        )
        await self.emit_event({"type": "command_finished", "approval": updated})
        summary = str(args.get("summary") or "").strip()
        return {
            "ok": exit_code == 0,
            "exit_code": exit_code,
            "command": command,
            **({"summary": summary} if summary else {}),
            "stdout": _truncate(stdout),
            "stderr": _truncate(stderr, 4000),
        }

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
