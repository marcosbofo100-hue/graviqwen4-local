"""Constantes y helpers puros del bucle del agente.

Deteccion de shell redundante, resolucion de esfuerzo de razonamiento,
paquete de contexto de proyecto, estimacion de tokens y ajuste de mensajes
a la ventana de contexto. Sin estado ni dependencias del orquestador.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .models import EditorContextIn
from .project_recipes import build_verification_hint_for_files, format_project_facts_block
from .skill_manager import discover_global_skills_catalog
from .tools import extract_file_outline_sync
from .workspace import WorkspaceSecurityError, list_all_files, read_project_rules, resolve_safe_path

_DISCOVERY_TOOLS = {"list_dir", "find_files", "grep_search", "read_file", "file_outline", "inspect_image", "render_preview", "search_memory", "search_sessions"}
_CONSULTATIVE_READONLY_TOOLS = frozenset(_DISCOVERY_TOOLS)
_BROAD_DISCOVERY_TOOLS = {"list_dir", "find_files", "grep_search"}
_PRODUCTIVE_ACTION_TOOLS = {"write_file", "edit_file", "delete_file", "run_subagent", "ask_question", "save_artifact", "present_preview", "remember_fact", "skill_manage"}
_VERIFIABLE_CODE_EXTENSIONS = frozenset({
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".ps1", ".psm1", ".go", ".rs", ".java", ".cs", ".c", ".cpp", ".h", ".hpp",
})
_VERIFICATION_CMD_RE = re.compile(
    r"(?i)(?:\b(?:pytest|unittest|py_compile|compileall|mypy|ruff|flake8|vitest|jest|tsc|eslint|"
    r"playwright|cargo\s+(?:test|check|build)|go\s+(?:test|vet|build)|dotnet\s+(?:test|build)|"
    r"vite\s+build|node\s+--check|parsefile)\b|"
    r"\b(?:npm|pnpm|yarn)\s+(?:run\s+)?(?:test|build|lint|typecheck|check)\b|"
    r"\bpython(?:\.exe)?\s+(?:-m\s+|[^\s-]+\.py\b))"
)


def _is_verification_command(command: str) -> bool:
    """Identifica comandos reales de pruebas, compilacion, lint o scripts de verificacion."""
    return bool(command and _VERIFICATION_CMD_RE.search(command))


def _detect_project_verification_hint(project_root: Path, edited_files: list[str]) -> str | None:
    """Detecta comandos reales de tests/build aplicables a los archivos editados."""
    return build_verification_hint_for_files(project_root, edited_files)
_SHELL_PIPE_DISPLAY_VERBS = {
    "select-object",
    "select",
    "format-list",
    "fl",
    "format-table",
    "ft",
    "measure-object",
    "measure",
    "out-string",
    "sort-object",
    "sort",
}


def _detect_redundant_shell_read_cmd(command: str) -> str | None:
    """Detecta comandos PowerShell triviales que sustituyen a grep_search/read_file dentro del repo."""
    raw = command.strip()
    if not raw:
        return None
    if any(tok in raw for tok in (";", "&&", "||", "$(", ">", "<")):
        return None
    if re.search(r"(?:[a-zA-Z]:\\|\\\\|\$env:)", raw):
        return None

    segments = [seg.strip() for seg in raw.split("|")]
    if not segments or not segments[0]:
        return None
    if len(segments) > 1:
        for tail in segments[1:]:
            tail_verb = (tail.split(None, 1)[0] if tail else "").lower()
            if tail_verb not in _SHELL_PIPE_DISPLAY_VERBS:
                return None

    first_tokens = segments[0].split()
    verb = first_tokens[0].lower()
    lower_first = segments[0].lower()
    if verb in ("select-string", "sls", "rg", "findstr"):
        return (
            f"Evita usar `{first_tokens[0]}` via `run_command` para buscar en el proyecto. "
            "Usa `grep_search` (mucho mas rapido, sin shell ni saturar contexto)."
        )
    if verb in ("get-content", "gc", "cat", "type"):
        if re.search(r"(?:^|\s)-(?:tail|wait|totalcount|encoding)\b", lower_first):
            return None
        return (
            f"Evita usar `{first_tokens[0]}` via `run_command` para leer archivos. "
            "Usa `read_file` o `file_outline` directamente."
        )
    return None


_VALID_LLAMA_EFFORTS = frozenset({"off", "low", "high", "xhigh"})
_AUTO_HIGH_KEYWORDS = (
    "arquitect", "refactor", "debug", "depur", "diagnost", "trace",
    "traceback", "exception", "error", "bug", "falla", "crash", "memory",
    "cache", "optimi", "rendim", "benchmark", "compar", "analiz", "audit",
    "migra", "segurid", "concurr", "async", "race", "deadlock", "disen",
    "implement", "planifica", "planear", "orquest", "subagent", "paso a paso",
    "por que", "porque", "root cause", "causa raiz", "pytest", "tests",
    "integracion", "completo", "completa", "desplieg", "deploy",
)
_AUTO_SIMPLE_CONTINUATIONS = frozenset({
    "si", "ok", "okay", "vale", "adelante", "continua", "listo", "perfecto",
    "gracias", "dale", "hazlo", "procede", "yes", "continue", "confirmado",
})


def _sanitize_llama_effort(effort: str | None, *, fallback: str = "high") -> str:
    """Garantiza un nivel soportado por el chat_template Jinja de Qwen4."""
    val = str(effort or "").strip().lower()
    if val in _VALID_LLAMA_EFFORTS:
        return val
    if val == "medium":
        return "low"
    return fallback if fallback in _VALID_LLAMA_EFFORTS else "high"


def _extract_prior_resolved_effort(history: list[dict[str, Any]] | None) -> tuple[str | None, bool]:
    """Lee el ultimo esfuerzo resuelto en el historial no compactado y si la ejecucion previa quedo inconclusa."""
    if not history:
        return None, False
    # Ignora el ultimo mensaje 'user' del turno en curso si ya fue persistido en DB antes de run_turn.
    scan = list(history)
    if scan and scan[-1].get("role") == "user":
        scan.pop()
    incomplete = bool(scan and scan[-1].get("role") == "tool")
    for msg in reversed(scan):
        if msg.get("role") != "assistant":
            continue
        usage = msg.get("usage")
        resolved: str | None = None
        if isinstance(usage, dict):
            raw = str(usage.get("reasoning_effort") or "").strip().lower()
            if raw in ("low", "high", "xhigh"):
                resolved = raw
        if msg.get("tool_calls") and not str(msg.get("content") or "").strip():
            incomplete = True
        return resolved, incomplete
    return None, False


def _resolve_auto_reasoning_effort(
    *,
    requested_effort: str,
    mode: str,
    user_content: str,
    attachments_count: int = 0,
    history: list[dict[str, Any]] | None = None,
) -> str:
    """Resuelve 'auto' a 'low' o 'high' por turno manteniendo afinidad KV-cache entre turnos."""
    if requested_effort != "auto":
        return _sanitize_llama_effort(requested_effort, fallback="high")

    prior_effort, prior_incomplete = _extract_prior_resolved_effort(history)
    # KV-cache stickiness: el template Jinja de Qwen4 ubica Reasoning effort al inicio del sistema;
    # cambiar high->low invalidaria todo el prefijo KV en cache.
    if prior_effort in ("high", "xhigh"):
        return "high"

    if mode in ("plan", "orchestrator") or attachments_count > 0:
        return "high"

    raw = (user_content or "").strip()
    norm = raw.lower().translate(str.maketrans("áéíóúüñ", "aeiouun"))
    clean_words = re.findall(r"[a-z0-9_]+", norm)

    if prior_effort == "low" and len(clean_words) <= 3 and clean_words and set(clean_words).issubset(_AUTO_SIMPLE_CONTINUATIONS):
        return "high" if prior_incomplete else "low"

    if (
        len(raw.split()) >= 22
        or "```" in raw
        or raw.count("\n") >= 3
        or "traceback" in norm
        or "error:" in norm
        or "exception" in norm
        or any(kw in norm for kw in _AUTO_HIGH_KEYWORDS)
    ):
        return "high"
    return "low"


def _build_project_context_pack(
    project_root: Path,
    *,
    user_text: str,
    is_scratch: bool,
    is_initial_turn: bool,
    editor_context: EditorContextIn | None = None,
    prior_outlined_paths: set[str] | None = None,
) -> str:
    """Construye un paquete compacto (mapa inicial + outlines de @menciones/archivo activo) sin coste LLM."""
    if not project_root.exists() or not project_root.is_dir():
        return ""

    sections: list[str] = []
    files_cache: list[str] | None = None

    def _get_files() -> list[str]:
        nonlocal files_cache
        if files_cache is None:
            files_cache = list_all_files(project_root, max_files=300)
        return files_cache

    if is_initial_turn:
        all_files = _get_files()
        if all_files and (not is_scratch or len(all_files) > 0):
            grouped: dict[str, list[str]] = {}
            for rel in all_files:
                parts = rel.split("/")
                if len(parts) == 1:
                    bucket = "raiz"
                elif len(parts) == 2:
                    bucket = parts[0]
                else:
                    bucket = f"{parts[0]}/{parts[1]}"
                grouped.setdefault(bucket, []).append(rel if bucket == "raiz" else "/".join(parts[len(bucket.split("/")) :]) if bucket != "raiz" else rel)

            total_tag = f"{len(all_files)}+" if len(all_files) >= 300 else str(len(all_files))
            group_chunks: list[str] = []
            budget = 1400
            for bucket, items in grouped.items():
                sample = items[:6]
                extra = len(items) - len(sample)
                suffix = f", +{extra}" if extra > 0 else ""
                chunk = f"{bucket}=[{', '.join(sample)}{suffix}]"
                if budget - len(chunk) - 2 < 0 and group_chunks:
                    group_chunks.append("...")
                    break
                group_chunks.append(chunk)
                budget -= len(chunk) + 2
            sections.append(f"[Mapa inicial del proyecto ({total_tag} archivos): " + "; ".join(group_chunks) + "]")

    already = prior_outlined_paths or set()
    candidates: list[str] = []
    seen_candidates: set[str] = set()

    def _try_add_candidate(raw_path: str) -> None:
        clean = raw_path.strip().strip("`'\"").rstrip(".,;:!?)")
        if not clean or clean in seen_candidates:
            return
        try:
            resolved = resolve_safe_path(project_root, clean)
            if resolved.exists() and resolved.is_file():
                rel = resolved.relative_to(project_root).as_posix()
                if rel not in seen_candidates:
                    seen_candidates.add(rel)
                    candidates.append(rel)
                return
        except WorkspaceSecurityError:
            return
        # Si menciono solo nombre base (@App.tsx), buscar coincidencia unica en el arbol
        if "/" not in clean and "\\" not in clean:
            matches = [f for f in _get_files() if f.rsplit("/", 1)[-1].lower() == clean.lower()]
            if len(matches) == 1 and matches[0] not in seen_candidates:
                seen_candidates.add(matches[0])
                candidates.append(matches[0])

    for m in re.findall(r"(?:^|\s)@([^\s,;:'\"<>()\[\]]+)", user_text or ""):
        _try_add_candidate(m)
        if len(candidates) >= 3:
            break

    if len(candidates) < 3 and editor_context and editor_context.active_file:
        active_clean = editor_context.active_file.strip().replace("\\", "/")
        if active_clean and active_clean not in already:
            _try_add_candidate(active_clean)

    remaining_budget = 1800
    for rel_path in candidates[:3]:
        if remaining_budget < 220:
            break
        info = extract_file_outline_sync(
            project_root,
            rel_path,
            max_items=35,
            max_output_chars=min(900, remaining_budget),
        )
        if not info.get("ok"):
            continue
        if int(info.get("symbol_count") or 0) == 0 and int(info.get("total_lines") or 0) <= 40:
            continue
        block = (
            f"[Outline automatico: {info['path']} ({info['total_lines']} lineas, "
            f"{info['symbol_count']} simbolos)]\n{info['outline']}"
        )
        sections.append(block)
        remaining_budget -= len(block)

    if not sections:
        return ""
    return "\n\n" + "\n\n".join(sections)


def _estimate_message_tokens(msg: dict[str, Any]) -> int:
    """Estimacion conservadora de tokens para un mensaje (OpenAI o fila SQLite)."""
    chars = 0
    image_tokens = 0
    content = msg.get("content")
    if isinstance(content, str):
        chars += len(content)
    elif isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                chars += len(str(block.get("text") or ""))
            elif btype == "image_url":
                image_tokens += 1500

    attachments = msg.get("attachments") or []
    if attachments and not isinstance(content, list):
        image_tokens += 1500 * len(attachments)

    reasoning_val = msg.get("reasoning_content")
    if isinstance(reasoning_val, str) and reasoning_val:
        chars += len(reasoning_val)

    for tc in msg.get("tool_calls") or []:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        chars += len(str(fn.get("name") or "")) + len(str(fn.get("arguments") or "")) + 20

    return (chars + 2) // 3 + image_tokens + 8


def _estimate_payload_tokens(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> int:
    total = sum(_estimate_message_tokens(m) for m in messages)
    if tools:
        # Los esquemas JSON de herramientas se tokenizan mas compacto (~4 chars/token en BPE)
        total += (len(json.dumps(tools, ensure_ascii=False, separators=(",", ":"))) + 3) // 4
    return total


def _truncate_middle(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    marker = "\n...[contenido recortado por limite de contexto]...\n"
    if max_chars <= len(marker) + 40:
        return text[:max_chars]
    head = (max_chars - len(marker)) // 2
    tail = max_chars - len(marker) - head
    return text[:head] + marker + text[-tail:]


_PRUNE_KEEP_META_KEYS = (
    "ok",
    "path",
    "start_line",
    "end_line",
    "total_lines",
    "truncated",
    "command",
    "exit_code",
    "returncode",
    "cwd",
    "count",
    "matches_count",
    "total_matches",
    "files_count",
    "outline_count",
    "error",
    "status",
    "diff_summary",
    "bytes",
    "lines",
)
_PRUNE_BULKY_STR_KEYS = ("content", "stdout", "stderr", "output", "text", "diff", "raw")
_PRUNE_BULKY_LIST_KEYS = ("matches", "files", "entries", "items", "symbols", "results")


def _prune_tool_output_content(
    raw_content: str,
    *,
    min_chars: int = 2200,
    preview_chars: int = 420,
) -> str:
    """Poda ligera Nivel 1 de salidas antiguas y extensas de herramientas sin llamar al LLM.

    Conserva metadatos clave (ruta, rango de lineas, exit_code, error) y una vista previa
    compacta para mantener el hilo tecnico y prolongar el uso util del KV Prefix Cache.
    """
    if not raw_content or len(raw_content) <= min_chars:
        return raw_content
    if '"attachment_id"' in raw_content:
        return raw_content

    try:
        parsed = json.loads(raw_content)
    except (json.JSONDecodeError, TypeError, ValueError):
        return _truncate_middle(raw_content, preview_chars * 2)

    if not isinstance(parsed, dict):
        return _truncate_middle(raw_content, preview_chars * 2)

    pruned: dict[str, Any] = {}
    changed = False
    for key in _PRUNE_KEEP_META_KEYS:
        if key in parsed:
            pruned[key] = parsed[key]

    for key, val in parsed.items():
        if key in pruned:
            continue
        if key in _PRUNE_BULKY_STR_KEYS and isinstance(val, str) and len(val) > preview_chars:
            pruned[key] = _truncate_middle(val, preview_chars)
            changed = True
        elif key in _PRUNE_BULKY_LIST_KEYS and isinstance(val, list) and len(val) > 5:
            preview_items = val[:5]
            pruned[key] = preview_items
            pruned[f"_{key}_omitted"] = len(val) - 5
            changed = True
        else:
            serialized = json.dumps(val, ensure_ascii=False)
            if len(serialized) > preview_chars:
                if isinstance(val, str):
                    pruned[key] = _truncate_middle(val, preview_chars)
                else:
                    pruned[key] = _truncate_middle(serialized, preview_chars)
                changed = True
            else:
                pruned[key] = val

    if not changed:
        return raw_content

    pruned["_pruned"] = True
    pruned["_prune_note"] = (
        "Salida antigua podada para conservar contexto; llama de nuevo a la herramienta si necesitas el detalle completo."
    )
    compact = json.dumps(pruned, ensure_ascii=False)
    return compact if len(compact) < len(raw_content) else raw_content


def _norm_tool_path(raw: Any) -> str:
    return re.sub(r"^(?:\./)+", "", str(raw or "").strip().replace("\\", "/")).lower()


def _compute_obsolete_read_tool_ids(
    history: list[dict[str, Any]],
    *,
    before_rowid: int,
) -> dict[str, str]:
    """Identifica salidas de `read_file`/`file_outline` superadas por lecturas o ediciones posteriores.

    Solo retorna `tool_call_id`s cuyo mensaje `role == 'tool'` tenga `0 < _rowid < before_rowid`
    para respetar el corte congelado de Nivel 1 y no invalidar el sufijo vivo del KV Cache.
    """
    if before_rowid <= 0 or not history:
        return {}

    tool_ok_by_id: dict[str, bool] = {}
    for msg in history:
        if msg.get("role") != "tool":
            continue
        tid = str(msg.get("tool_call_id") or "")
        if not tid:
            continue
        raw_out = msg.get("content") or ""
        if isinstance(raw_out, str) and raw_out.strip().startswith("{"):
            try:
                parsed_out = json.loads(raw_out)
                if isinstance(parsed_out, dict) and isinstance(parsed_out.get("ok"), bool):
                    tool_ok_by_id[tid] = bool(parsed_out["ok"])
                    continue
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
        tool_ok_by_id[tid] = True

    tracked_tools = {"read_file", "file_outline", "edit_file", "write_file", "delete_file"}
    reads_by_path: dict[str, list[tuple[str, str, int, int]]] = {}  # norm_path -> [(tc_id, display_path, start, end)]
    outlines_by_path: dict[str, list[tuple[str, str]]] = {}  # norm_path -> [(tc_id, display_path)]
    superseded: dict[str, str] = {}

    for msg in history:
        if msg.get("role") != "assistant":
            continue
        for tc in msg.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") or {}
            name = str(fn.get("name") or "")
            if name not in tracked_tools:
                continue
            tc_id = str(tc.get("id") or "")
            if not tc_id:
                continue
            if tc_id in tool_ok_by_id and not tool_ok_by_id[tc_id]:
                continue
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(args, dict):
                continue
            display_path = str(args.get("path") or "").strip()
            norm_path = _norm_tool_path(display_path)
            if not norm_path:
                continue

            if name == "read_file":
                try:
                    start = max(1, int(args.get("start_line") or 1))
                except (TypeError, ValueError):
                    start = 1
                try:
                    end = max(start, int(args.get("end_line") or (start + 199)))
                except (TypeError, ValueError):
                    end = start + 199
                if (end - start + 1) > 400:
                    end = start + 399
                prev_reads = reads_by_path.get(norm_path, [])
                kept: list[tuple[str, str, int, int]] = []
                for prev_id, prev_disp, p_start, p_end in prev_reads:
                    if start <= p_start and end >= p_end:
                        superseded[prev_id] = (
                            f"Lectura previa de '{prev_disp}' reemplazada por una lectura posterior."
                        )
                    else:
                        kept.append((prev_id, prev_disp, p_start, p_end))
                kept.append((tc_id, display_path, start, end))
                reads_by_path[norm_path] = kept
            elif name == "file_outline":
                prev_outlines = outlines_by_path.get(norm_path, [])
                for prev_id, prev_disp in prev_outlines:
                    superseded[prev_id] = (
                        f"Lectura previa de '{prev_disp}' reemplazada por una lectura posterior."
                    )
                outlines_by_path[norm_path] = [(tc_id, display_path)]
            else:
                for prev_id, prev_disp, _, _ in reads_by_path.pop(norm_path, []):
                    superseded[prev_id] = (
                        f"Lectura previa de '{prev_disp}' reemplazada por modificacion posterior."
                    )
                for prev_id, prev_disp in outlines_by_path.pop(norm_path, []):
                    superseded[prev_id] = (
                        f"Lectura previa de '{prev_disp}' reemplazada por modificacion posterior."
                    )

    if not superseded:
        return {}

    eligible: dict[str, str] = {}
    for msg in history:
        if msg.get("role") != "tool":
            continue
        rid = int(msg.get("_rowid") or 0)
        if not (0 < rid < before_rowid):
            continue
        tc_id = str(msg.get("tool_call_id") or "")
        if tc_id in superseded:
            eligible[tc_id] = superseded[tc_id]
    return eligible


_STUB_KEEP_KEYS = ("ok", "path", "start_line", "end_line", "total_lines", "symbol_count")


def _stub_obsolete_tool_output(raw_content: str, reason: str) -> str:
    """Reemplaza una salida de lectura obsoleta por un stub JSON compacto conservando metadatos."""
    if not raw_content or len(raw_content) <= 320:
        return raw_content
    if '"attachment_id"' in raw_content:
        return raw_content
    try:
        parsed = json.loads(raw_content)
    except (json.JSONDecodeError, TypeError, ValueError):
        return raw_content
    if not isinstance(parsed, dict):
        return raw_content

    stub: dict[str, Any] = {}
    for key in _STUB_KEEP_KEYS:
        if key in parsed:
            stub[key] = parsed[key]
    stub["_superseded"] = True
    stub["_note"] = reason
    compact = json.dumps(stub, ensure_ascii=False)
    return compact if len(compact) < len(raw_content) else raw_content


def _fit_messages_to_context(
    messages: list[dict[str, Any]],
    *,
    aggressive: bool = False,
) -> list[dict[str, Any]]:
    """Recorta salidas largas o mensajes intermedios para recuperar una peticion tras overflow."""
    max_tool_chars = 1200 if aggressive else 3000
    max_text_chars = 1500 if aggressive else 4000

    trimmed: list[dict[str, Any]] = []
    media_msg_indices = [
        idx
        for idx, m in enumerate(messages)
        if isinstance(m.get("content"), list)
        and any(isinstance(b, dict) and b.get("type") == "image_url" for b in m["content"])
    ]
    user_media_msgs = [idx for idx in media_msg_indices if messages[idx].get("role") == "user"]
    tool_media_msgs = [idx for idx in media_msg_indices if messages[idx].get("role") == "tool"]
    keep_media_msgs: set[int] = set()
    if user_media_msgs:
        keep_media_msgs.add(user_media_msgs[-1])
    if tool_media_msgs:
        keep_media_msgs.add(tool_media_msgs[-1])

    for i, m in enumerate(messages):
        copy_m = dict(m)
        role = copy_m.get("role")
        content = copy_m.get("content")
        if role == "tool" and isinstance(content, str) and len(content) > max_tool_chars:
            copy_m["content"] = _truncate_middle(content, max_tool_chars)
        elif role == "assistant" and isinstance(content, str) and i > 1 and len(content) > max_text_chars:
            copy_m["content"] = _truncate_middle(content, max_text_chars)
        elif aggressive and isinstance(content, list):
            new_blocks: list[dict[str, Any]] = []
            img_indices = [idx for idx, b in enumerate(content) if isinstance(b, dict) and b.get("type") == "image_url"]
            keep_img_idx = img_indices[-1] if len(img_indices) > 1 else -1
            drop_all_imgs_in_msg = len(media_msg_indices) > 1 and i not in keep_media_msgs
            for idx, b in enumerate(content):
                if isinstance(b, dict) and b.get("type") == "image_url" and (
                    drop_all_imgs_in_msg or (len(img_indices) > 1 and idx != keep_img_idx)
                ):
                    new_blocks.append({"type": "text", "text": "[Imagen previa omitida por limite de contexto]"})
                elif isinstance(b, dict) and b.get("type") == "text" and len(str(b.get("text") or "")) > max_text_chars * 2:
                    new_blocks.append({"type": "text", "text": _truncate_middle(str(b["text"]), max_text_chars * 2)})
                else:
                    new_blocks.append(b)
            copy_m["content"] = new_blocks
        elif role == "user" and aggressive and isinstance(content, str) and len(content) > max_text_chars * 2:
            copy_m["content"] = _truncate_middle(content, max_text_chars * 2)
        trimmed.append(copy_m)

    if aggressive and len(trimmed) > 5:
        # Preservar system, posible resumen/usuario inicial y los ultimos 2 mensajes coherentes
        head_end = 1
        while head_end < len(trimmed) and trimmed[head_end].get("role") in ("assistant", "user") and head_end <= 2:
            if trimmed[head_end].get("tool_calls"):
                break
            head_end += 1
        tail_start = max(head_end, len(trimmed) - 2)
        while tail_start > head_end and trimmed[tail_start].get("role") == "tool":
            tail_start -= 1
        if tail_start > head_end:
            last_user = max((idx for idx, msg in enumerate(trimmed) if msg.get("role") == "user"), default=-1)
            middle_user = [trimmed[last_user]] if head_end <= last_user < tail_start else []
            trimmed = trimmed[:head_end] + middle_user + trimmed[tail_start:]

    return trimmed


def _format_editor_context_note(editor_context: EditorContextIn | None) -> str:
    if not editor_context:
        return ""
    parts: list[str] = []
    if editor_context.active_file:
        pos = ""
        if editor_context.cursor_line:
            pos = f" (L{editor_context.cursor_line}"
            if editor_context.cursor_col:
                pos += f", C{editor_context.cursor_col}"
            pos += ")"
        parts.append(f"archivo activo='{editor_context.active_file}'{pos}")
    clean_open = [str(p).strip() for p in (editor_context.open_files or []) if str(p).strip()][:10]
    if clean_open:
        parts.append(f"pestanas abiertas: {', '.join(clean_open)}")
    if not parts:
        return ""
    return "\n\n[Contexto del editor IDE: " + " | ".join(parts) + "]"


def _format_user_memory_note(memories: list[dict[str, Any]] | None, *, max_chars: int = 1200) -> str:
    """Formatea preferencias y perfil global del usuario (valido en todos los proyectos)."""
    if not memories:
        return ""
    lines: list[str] = []
    used = 0
    for m in memories:
        cat = str(m.get("category") or "preference").strip()
        title = str(m.get("title") or "").strip()
        content = " ".join(str(m.get("content") or "").split()).strip()
        if not title or not content:
            continue
        entry = f"- [{cat}] {title}: {content[:240]}"
        if used + len(entry) + 1 > max_chars and lines:
            break
        lines.append(entry)
        used += len(entry) + 1
    if not lines:
        return ""
    return (
        f"\n\n[Perfil y preferencias globales del usuario ({len(lines)} entradas; referencia personal — "
        "respeta siempre el lenguaje, stack y requisitos del proyecto o peticion actual):\n"
        + "\n".join(lines)
        + "]"
    )


def _format_project_memory_note(memories: list[dict[str, Any]] | None, *, max_chars: int = 1600) -> str:
    """Formatea memorias verificadas del proyecto de forma compacta para inyeccion en turno inicial."""
    if not memories:
        return ""
    lines: list[str] = []
    used = 0
    for m in memories:
        cat = str(m.get("category") or "fact").strip()
        title = str(m.get("title") or "").strip()
        content = " ".join(str(m.get("content") or "").split()).strip()
        if not title or not content:
            continue
        entry = f"- [{cat}] {title}: {content[:260]}"
        if used + len(entry) + 1 > max_chars and lines:
            break
        lines.append(entry)
        used += len(entry) + 1
    if not lines:
        return ""
    return f"\n\n[Memoria verificada del proyecto ({len(lines)} entradas; usa `search_memory` para mas detalle):\n" + "\n".join(lines) + "]"


def _append_text_note(content: str | list[dict[str, Any]], note: str) -> str | list[dict[str, Any]]:
    if not note:
        return content
    if isinstance(content, str):
        return content + note
    return [*content, {"type": "text", "text": note}]


def _extract_slash_directive(user_text: str) -> tuple[str | None, str]:
    """Detecta directivas slash de turno (/grill-me, /plan /grill-me, /learn) al inicio."""
    raw = (user_text or "").strip()
    if not raw.startswith("/"):
        return None, user_text
    m_grill = re.match(
        r"^(?:/plan\s+/grill-me|/grill-me\s+/plan|/grill-me)(?:\s+(.*))?$",
        raw,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m_grill:
        return "grill_me", (m_grill.group(1) or "").strip()
    m_learn = re.match(
        r"^/learn(?:\s+(.*))?$",
        raw,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m_learn:
        return "learn", (m_learn.group(1) or "").strip()
    return None, user_text


def build_system_prefix(project_root: Path, *, global_skills_dir: Path | None = None) -> str:
    """Construye un system prompt determinista e inmutable para maximizar Prefix Caching."""
    rules_text = read_project_rules(project_root)
    global_skills = discover_global_skills_catalog(global_skills_dir) if global_skills_dir is not None else []
    facts_line = format_project_facts_block(project_root)
    base = (
        "Eres un agente local de ingenieria de software estilo Antigravity ejecutandose en Windows 11.\n"
        f"Proyecto activo (raiz confinada): {project_root}\n"
        + (f"{facts_line}\n" if facts_line else "")
        + "\n"
        "Reglas operativas obligatorias:\n"
        "1. Todas las rutas de archivos son relativas a la raiz del proyecto; nunca salgas de ella.\n"
        "2. Inspecciona siempre el codigo real con `list_dir`, `find_files`, `grep_search`, `file_outline` o `read_file` antes de editar; en archivos grandes (>300 lineas) usa `file_outline(path)` o `grep_search` primero en lugar de leer bloques secuenciales a ciegas. Agrupa lecturas o busquedas independientes en lotes compactos (2-4 archivos o rangos puntuales por turno, no 8-10 archivos completos a la vez para evitar recortes de contexto) y evita releer lo ya visible. NUNCA uses `run_command` (`python -c`, `Get-Content`, `Select-String`) para leer o buscar archivos.\n"
        "3. Al usar `run_command`, recuerda que se ejecuta en Windows PowerShell 5.1: NO uses `&&` ni `||`; usa `;` y comprueba `$LASTEXITCODE`. Evita bucles repetitivos de `Start-Sleep`. NUNCA mates procesos por nombre (`Stop-Process -Name python`, `taskkill /IM python.exe`) ni cierres un PID obtenido solo con `Get-Process` sin verificar su `CommandLine` mediante `Get-CimInstance Win32_Process`, o podrias matar el propio servidor backend. Cuando el comando lance IA local o carga pesada de GPU (ComfyUI, PyTorch, video, musica, foley, TTS, upscale), pasa `needs_gpu=true` (agrupando varios pasos GPU en un solo comando cuando sea posible para no descargar/recargar el LLM entre pasos).\n"
        "4. Usa `save_artifact` para guardar planes o informes en Markdown cuando el usuario pida planificar o documentar.\n"
        "5. En tus respuestas finales, cita unicamente archivos, simbolos y resultados que hayas verificado con tus herramientas.\n"
        "6. Al crear codigo nuevo, divide modulos grandes (>250 lineas) en archivos mas pequenos y modulares en lugar de una sola llamada enorme a `write_file`. Al dividir o extraer codigo de un archivo existente, NUNCA reescribas funciones o constantes de memoria (especialmente tras una compactacion): lee las lineas exactas justo antes de moverlas preservando sus firmas e imports, y verifica todas las llamadas con `grep_search`.\n"
        "7. Cuando la especificacion este clara, implementa directamente lo solicitado hasta completarlo y verificarlo; NO sugieras prompts de continuacion ni frases como 'Pideme: ...'.\n"
        "8. Las imagenes o capturas adjuntas son contexto visual para resolver la peticion escrita del usuario: no describas la captura paso a paso salvo que el usuario lo pida. Cuando repliques una UI larga dividida en franjas (`franja 1/N..N/N`), respeta textos, colores, bordes y jerarquia de cada seccion de arriba hacia abajo (trabajando por secciones modulares si es extensa). Si generas capturas de verificacion en disco, mide la altura real del documento antes de capturar y usa `inspect_image(path=...)` para validar; si el usuario menciona un adjunto previo no cargado ahora, usa `inspect_image(attachment_id=...)`.\n"
        "9. En tareas no triviales (3 o mas pasos), llama a `update_steps` al inicio de cada nueva peticion en paralelo con tus primeras herramientas (crea un checklist NUEVO solo para la peticion actual con el paso 1 en `in_progress`, NUNCA arrastres pasos `done` de peticiones previas). Dentro del mismo turno, conserva exactamente esos titulos al ir cambiando su `status` (solo agrega un paso si surge un bloqueo real nuevo), y marca todo `done` antes de tu respuesta final. IMPORTANTE (estilo Antigravity): durante llamadas intermedias normales (`read_file`, `grep_search`, `list_dir`, `write_file`, `edit_file`, `run_command`), llama a las herramientas EN SILENCIO sin redactar parrafos explicando que vas a leer o revisar; escribe 1-2 frases breves de avance UNICAMENTE en el turno en que marcas un paso como `done` en `update_steps` y al entregar tu respuesta final. En preguntas directas o de 1-2 pasos, omite `update_steps`.\n"
        "10. Si al analizar la peticion y el codigo real detectas discrepancias, reglas de negocio ambiguas o multiples arquitecturas/flujos validos (que no deban adivinarse), llama a `ask_question` con 1 a 4 preguntas y opciones concretas (marcando la recomendada con `(Recomendada)`) antes de editar. Si el usuario responde a una pregunta tuya con otra pregunta, pide tu recomendacion o expresa dudas en lugar de confirmar, NO edites ni ejecutes cambios: analiza su duda (usando solo lectura si necesitas comprobar datos), respondelo en el chat con analisis, opciones y recomendacion clara, y espera su confirmacion. Si todo es inequivoco o trivial, actua sin preguntar.\n"
        "11. Si `edit_file`/`write_file` devuelve `syntax_warning`, corrigelo de inmediato antes de seguir. Si necesitas analisis numerico o multimedia en Python (cv2, ffprobe, JSON), ejecuta UN solo script completo que imprima todas las metricas juntas en lugar de multiples llamadas cortas y no dejes scripts temporales `_tmp_*` sin borrar en el proyecto. Antes de cerrar tu respuesta final o ejecutar `git commit`, verifica sintaxis/tests en verde (`exit_code == 0`) y marca todos los pasos de `update_steps` como `done`; NUNCA hagas `git commit` si los tests fallaron o se colgaron por timeout.\n"
        "12. En modo Ejecutar, `run_subagent` admite `mode='readonly'` (solo para aislar investigacion extensa o diagnosticos pesados exigiendo rutas, lineas, simbolos y cifras exactas) y `mode='review'` (auditoria adversarial independiente con contexto limpio sobre los diffs aplicados antes de cerrar cambios complejos o en 2+ archivos criticos); aplica siempre tu mismo todas las ediciones de codigo.\n"
        "13. Usa `remember_fact` para hechos verificados (`scope='project'` o `scope='user'`), `search_memory` para consultarlos, `search_sessions` para recordar chats pasados (FTS5) y `skill_manage` (`list`/`view`/`create`/`patch`) para leer o mejorar habilidades reutilizables.\n"
        "14. Cuando el usuario pida disenos web, plantillas o varias alternativas visuales (ej. 3 o 5 variantes de una pagina, landing o dashboard), crea cada alternativa como un archivo `.html` (o `.svg`) autocontenido (CSS/JS nativo inline para funcionar tambien offline) usando `write_file` y al terminar llama SIEMPRE a `present_preview` con la lista de archivos para abrir automaticamente la pestana interactiva en el IDE."
    )
    if global_skills:
        skill_lines = [
            "Skills globales del usuario disponibles bajo demanda "
            "(usa `skill_manage(action='view', name='...')` SOLO cuando la tarea aplique):"
        ]
        used = len(skill_lines[0])
        for sk in global_skills:
            line = f"- [skill global] `{sk['name']}`: {sk['description']}"
            if used + len(line) + 1 > 1600 and len(skill_lines) > 1:
                skill_lines.append("- ...(usa `skill_manage(action='list')` para ver mas)")
                break
            skill_lines.append(line)
            used += len(line) + 1
        base += "\n\n" + "\n".join(skill_lines)
    if rules_text:
        base += f"\n\nReglas del proyecto (AGENTS.md):\n{rules_text}"
    return base