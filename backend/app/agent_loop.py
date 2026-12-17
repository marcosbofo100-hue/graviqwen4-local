"""Bucle mono-agente local con Prefix Caching, modo Plan/Ejecutar, compactacion y streaming."""

from __future__ import annotations

import asyncio
import json
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

from .approvals import ApprovalManager
from .config import Settings, load_ui_settings
from .llm_client import ContextSizeExceededError, LlamaClient, StreamResult, repair_json_args
from .models import ChatTurnRequest, EditorContextIn
from .storage import Storage
from .tools import (
    EXECUTE_TOOLS_SCHEMA,
    ORCHESTRATOR_TOOLS_SCHEMA,
    PLAN_TOOLS_SCHEMA,
    SUBAGENT_EDIT_TOOLS_SCHEMA,
    TOOLS_SCHEMA,
    ToolExecutor,
    assistant_message_asked_question,
    detect_consultative_question,
    extract_file_outline_sync,
)
from .workspace import WorkspaceSecurityError, list_all_files, read_project_rules, resolve_safe_path


_DISCOVERY_TOOLS = {"list_dir", "find_files", "grep_search", "read_file", "file_outline", "inspect_image"}
_CONSULTATIVE_READONLY_TOOLS = frozenset(_DISCOVERY_TOOLS)
_BROAD_DISCOVERY_TOOLS = {"list_dir", "find_files", "grep_search"}
_PRODUCTIVE_ACTION_TOOLS = {"write_file", "edit_file", "delete_file", "run_subagent", "ask_question", "save_artifact"}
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
        total += (len(json.dumps(tools, ensure_ascii=False)) + 2) // 3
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


def _append_text_note(content: str | list[dict[str, Any]], note: str) -> str | list[dict[str, Any]]:
    if not note:
        return content
    if isinstance(content, str):
        return content + note
    return [*content, {"type": "text", "text": note}]


def build_system_prefix(project_root: Path) -> str:
    """Construye un system prompt determinista e inmutable para maximizar Prefix Caching."""
    rules_text = read_project_rules(project_root)
    base = (
        "Eres un agente local de ingenieria de software estilo Antigravity ejecutandose en Windows 11.\n"
        f"Proyecto activo (raiz confinada): {project_root}\n\n"
        "Reglas operativas obligatorias:\n"
        "1. Todas las rutas de archivos son relativas a la raiz del proyecto; nunca salgas de ella.\n"
        "2. Inspecciona siempre el codigo real con `list_dir`, `find_files`, `grep_search`, `file_outline` o `read_file` antes de editar; en archivos grandes (>300 lineas) usa `file_outline(path)` o `grep_search` primero en lugar de leer bloques secuenciales a ciegas. Agrupa lecturas o busquedas independientes en paralelo y evita releer lo ya visible. NUNCA uses `run_command` (`python -c`, `Get-Content`, `Select-String`) para leer o buscar archivos.\n"
        "3. Al usar `run_command`, recuerda que se ejecuta en Windows PowerShell 5.1: NO uses `&&` ni `||`; usa `;` y comprueba `$LASTEXITCODE`. Evita bucles repetitivos de `Start-Sleep`. NUNCA mates procesos por nombre (`Stop-Process -Name python`, `taskkill /IM python.exe`) ni cierres un PID obtenido solo con `Get-Process` sin verificar su `CommandLine` mediante `Get-CimInstance Win32_Process`, o podrias matar el propio servidor backend.\n"
        "4. Usa `save_artifact` para guardar planes o informes en Markdown cuando el usuario pida planificar o documentar.\n"
        "5. En tus respuestas finales, cita unicamente archivos, simbolos y resultados que hayas verificado con tus herramientas.\n"
        "6. Al crear codigo nuevo, divide modulos grandes (>250 lineas) en archivos mas pequenos y modulares en lugar de una sola llamada enorme a `write_file`.\n"
        "7. Cuando la especificacion este clara, implementa directamente lo solicitado hasta completarlo y verificarlo; NO sugieras prompts de continuacion ni frases como 'Pideme: ...'.\n"
        "8. Las imagenes o capturas adjuntas son contexto visual para resolver la peticion escrita del usuario: no describas la captura paso a paso salvo que el usuario lo pida. Cuando repliques una UI larga dividida en franjas (`franja 1/N..N/N`), respeta textos, colores, bordes y jerarquia de cada seccion de arriba hacia abajo (trabajando por secciones modulares si es extensa). Si generas capturas de verificacion en disco, mide la altura real del documento antes de capturar y usa `inspect_image(path=...)` para validar; si el usuario menciona un adjunto previo no cargado ahora, usa `inspect_image(attachment_id=...)`.\n"
        "9. En tareas no triviales (3 o mas pasos), llama a `update_steps` al inicio de cada nueva peticion en paralelo con tus primeras herramientas (crea un checklist NUEVO solo para la peticion actual con el paso 1 en `in_progress`, NUNCA arrastres pasos `done` de peticiones previas). Dentro del mismo turno, conserva exactamente esos titulos al ir cambiando su `status` (solo agrega un paso si surge un bloqueo real nuevo) y marca todo `done` antes de tu respuesta final. En preguntas directas o de 1-2 pasos, omite `update_steps`.\n"
        "10. Si al analizar la peticion y el codigo real detectas discrepancias, reglas de negocio ambiguas o multiples arquitecturas/flujos validos (que no deban adivinarse), llama a `ask_question` con 1 a 4 preguntas y opciones concretas (marcando la recomendada con `(Recomendada)`) antes de editar. Si el usuario responde a una pregunta tuya con otra pregunta, pide tu recomendacion o expresa dudas en lugar de confirmar, NO edites ni ejecutes cambios: analiza su duda (usando solo lectura si necesitas comprobar datos), respondelo en el chat con analisis, opciones y recomendacion clara, y espera su confirmacion. Si todo es inequivoco o trivial, actua sin preguntar.\n"
        "11. Si necesitas analisis numerico o multimedia en Python (cv2, ffprobe, JSON), ejecuta UN solo script completo que imprima todas las metricas juntas en lugar de multiples llamadas cortas y no dejes scripts temporales `_tmp_*` sin borrar en el proyecto. Antes de cerrar tu respuesta final, verifica sintaxis/tests y marca todos los pasos de `update_steps` como `done`.\n"
        "12. En modo Ejecutar, `run_subagent(..., mode='readonly')` esta disponible SOLO para aislar investigacion extensa o diagnosticos pesados (multiples modulos o scripts largos) exigiendo rutas, lineas, simbolos y cifras exactas; para tareas directas sobre 1-3 archivos actua directo, y aplica siempre tu mismo todas las ediciones de codigo."
    )
    if rules_text:
        base += f"\n\nReglas del proyecto (AGENTS.md):\n{rules_text}"
    return base


class AgentOrchestrator:
    """Orquesta turnos del agente sobre sesiones persistidas en SQLite."""

    def __init__(
        self,
        *,
        settings: Settings,
        storage: Storage,
        llama_client: LlamaClient,
        approvals: ApprovalManager,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.llama = llama_client
        self.approvals = approvals
        self._inference_lock = asyncio.Lock()
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._running_sessions: set[str] = set()

    def is_running(self, session_id: str) -> bool:
        return session_id in self._running_sessions

    @property
    def is_inference_busy(self) -> bool:
        return self._inference_lock.locked()

    def cancel_session(self, session_id: str) -> bool:
        ev = self._cancel_events.get(session_id)
        if ev:
            ev.set()
            self.approvals.cancel_session(session_id)
            return True
        return False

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
    ) -> str:
        """Construye la nota contextual determinista asociada a un turno de usuario."""
        mode_note = ""
        if mode == "plan":
            mode_note = "\n\n[MODO PLANIFICACION: solo lectura + save_artifact. No intentes editar archivos ni ejecutar comandos.]"
        elif mode == "orchestrator":
            mode_note = "\n\n[MODO ORQUESTADOR: tienes `run_subagent(role, task, mode)`. Delega exploraciones o ediciones concretas a subagentes con contexto limpio antes de sintetizar o verificar la solucion final.]"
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
        return mode_note + _format_editor_context_note(editor_context) + pack_note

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
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [{"role": "system", "content": build_system_prefix(project_root)}]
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
        keep_user_media_indices = set(user_media_indices[-2:])
        tool_media_indices = [
            i
            for i, m in enumerate(recent)
            if m["role"] == "tool" and '"attachment_id"' in (m.get("content") or "")
        ]
        # Mantener hidratada solo la captura de inspect_image mas reciente para evitar
        # acumular multiples capturas de varias franjas y disparar compactacion prematura.
        keep_tool_media_indices = set(tool_media_indices[-1:])

        hydrated_user_att_ids: set[str] = {
            str(aid)
            for idx in keep_user_media_indices
            for aid in (recent[idx].get("attachments") or [])
            if aid
        }
        reinject_include_media = len(user_media_indices) < 2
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
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": tool_content,
                    }
                )

        flush_missing_tools()
        return messages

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
                "[Checklist activo del turno (conserva estos titulos exactos en `update_steps`)]:\n"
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

    async def _execute_subagent(
        self,
        *,
        session_id: str,
        project_id: str,
        project_root: Path,
        diff_policy: str,
        auto_approve_readonly_cmds: bool,
        command_policy: str,
        allowed_prefixes_provider: Callable[[], list[str]],
        reasoning_effort: str,
        allow_edit_subagent: bool = False,
        emit_event: Callable[[dict[str, Any]], Awaitable[None]],
        cancel_ev: asyncio.Event,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        """Ejecuta un subagente secuencial con historial aislado sin saturar la ventana principal."""
        role = str(args.get("role") or "Subagente").strip()[:60]
        task = str(args.get("task") or "").strip()
        if not task:
            return {"ok": False, "error": "El parametro 'task' del subagente no puede estar vacio."}

        requested_mode = str(args.get("mode") or "readonly").lower()
        sub_mode = "edit" if (requested_mode == "edit" and allow_edit_subagent) else "readonly"
        if requested_mode == "edit" and not allow_edit_subagent:
            return {
                "ok": False,
                "error": "En modo Ejecutar los subagentes solo admiten mode='readonly'. Investiga con readonly y aplica las ediciones tu mismo.",
            }
        try:
            max_steps = max(3, min(20, int(args.get("max_steps") or 12)))
        except (TypeError, ValueError):
            max_steps = 12

        sub_tools = SUBAGENT_EDIT_TOOLS_SCHEMA if sub_mode == "edit" else PLAN_TOOLS_SCHEMA
        sub_reasoning_effort = (
            ("high" if sub_mode == "edit" else "low")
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
            allowed_prefixes_provider=allowed_prefixes_provider,
            command_timeout_s=self.settings.command_timeout_s,
            subagent_runner=None,
        )

        # Reutilizar build_system_prefix(project_root) preserva reglas/AGENTS.md y favorece el KV Prefix Cache
        sub_sys = build_system_prefix(project_root)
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

        await emit_event(
            {
                "type": "subagent_finished",
                "role": role,
                "steps_used": steps_used,
                "files_touched": sorted(files_touched),
            }
        )
        return {
            "ok": True,
            "role": role,
            "mode": sub_mode,
            "steps_used": steps_used,
            "files_touched": sorted(files_touched),
            "summary": _truncate_middle(final_summary, 4000),
        }

    async def run_turn(
        self,
        *,
        session_id: str,
        req: ChatTurnRequest,
        emit_event: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> dict[str, Any]:
        if session_id in self._running_sessions:
            raise RuntimeError("Ya hay una ejecucion activa en esta sesion.")

        session = self.storage.get_session(session_id)
        if not session:
            raise KeyError(f"Sesion no encontrada: {session_id}")
        project = self.storage.get_project(session["project_id"])
        if not project:
            raise KeyError(f"Proyecto no encontrado: {session['project_id']}")

        project_root = self.storage.resolve_workspace_root(project, session_id)
        cancel_ev = asyncio.Event()
        self._cancel_events[session_id] = cancel_ev
        self._running_sessions.add(session_id)

        try:
            self.storage.update_session_settings(
                session_id,
                mode=req.mode,
                reasoning_effort=req.reasoning_effort,
            )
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

            user_context_note = await asyncio.to_thread(
                self._build_turn_context_note,
                mode=req.mode,
                is_scratch=bool(project.get("is_scratch")),
                editor_context=req.editor_context,
                project_root=project_root if self.settings.ctx_size >= 4096 else None,
                user_text=req.content,
                is_initial_turn=is_initial_turn,
                prior_outlined_paths=prior_outlined_paths,
            )
            user_msg = self.storage.add_message(
                session_id,
                "user",
                req.content,
                attachments=req.attachments,
                context_note=user_context_note,
            )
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

            effective_cmd_policy = req.command_policy or str(
                load_ui_settings(self.settings.ui_settings_path).get("command_policy") or "smart"
            )

            async def _subagent_cb(sa_args: dict[str, Any]) -> dict[str, Any]:
                return await self._execute_subagent(
                    session_id=session_id,
                    project_id=project["id"],
                    project_root=project_root,
                    diff_policy=req.diff_policy,
                    auto_approve_readonly_cmds=req.auto_approve_readonly_cmds,
                    command_policy=effective_cmd_policy,
                    allowed_prefixes_provider=_allowed_prefixes_cb,
                    reasoning_effort=req.reasoning_effort,
                    allow_edit_subagent=(req.mode == "orchestrator"),
                    emit_event=emit_event,
                    cancel_ev=cancel_ev,
                    args=sa_args,
                )

            executor = ToolExecutor(
                project_id=project["id"],
                project_root=project_root,
                session_id=session_id,
                storage=self.storage,
                approvals=self.approvals,
                emit_event=emit_event,
                mode=req.mode,
                diff_policy=req.diff_policy,
                auto_approve_readonly_cmds=req.auto_approve_readonly_cmds,
                command_policy=effective_cmd_policy,
                allowed_prefixes_provider=_allowed_prefixes_cb,
                command_timeout_s=self.settings.command_timeout_s,
                subagent_runner=_subagent_cb if req.mode in ("execute", "orchestrator") else None,
                prior_done_step_titles=prior_done_step_titles,
            )
            if req.mode == "plan":
                active_tools = PLAN_TOOLS_SCHEMA
            elif req.mode == "orchestrator":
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
            steps_stale_iters = 0
            consecutive_read_iters = 0
            consecutive_read_calls = 0
            consecutive_cmd_failures = 0
            length_continuations = 0
            pending_length_continuation = False
            pure_readonly_tools = {"list_dir", "find_files", "grep_search", "read_file", "file_outline", "inspect_image", "update_steps"}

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
                    if (end - start + 1) > 400:
                        end = start + 399
                    norm_args["start_line"] = start
                    norm_args["end_line"] = end
                return (name, json.dumps(norm_args, sort_keys=True, ensure_ascii=False))
            attachment_cache: dict[str, dict[str, Any] | None] = {}
            turn_base_effort: str | None = None
            escalated_turn_effort = False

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
                    )
                    if int(session.get("compacted_before_rowid") or 0) != prev_rowid:
                        last_prompt_tokens = 0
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
                )

                est_tokens = 0
                req_max_tokens = self.settings.max_output_tokens
                if self.settings.ctx_size >= 2048:
                    est_tokens = self._estimate_session_prompt_tokens(
                        history=history,
                        llm_messages=llm_messages,
                        last_prompt_tokens=last_prompt_tokens,
                        last_usage_history_len=last_usage_history_len,
                        tools=active_tools,
                    )
                    preflight_limit = min(int(0.88 * self.settings.ctx_size), self.settings.ctx_size - 2048)
                    if est_tokens >= preflight_limit:
                        prev_rowid = int(session.get("compacted_before_rowid") or 0)
                        session = await self._maybe_compact(
                            session=session,
                            last_prompt_tokens=est_tokens,
                            emit_event=emit_event,
                            force=True,
                            cancel_ev=cancel_ev,
                        )
                        if int(session.get("compacted_before_rowid") or 0) != prev_rowid:
                            last_prompt_tokens = 0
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
                                aggressive=(est_tokens >= self.settings.ctx_size - 1024),
                            )
                            est_tokens = _estimate_payload_tokens(llm_messages, active_tools)

                    if est_tokens > 0:
                        available_out = max(512, self.settings.ctx_size - est_tokens - 128)
                        req_max_tokens = min(req_max_tokens, available_out)

                if turn_base_effort is None:
                    turn_base_effort = _resolve_auto_reasoning_effort(
                        requested_effort=req.reasoning_effort,
                        mode=req.mode,
                        user_content=req.content,
                        attachments_count=len(req.attachments),
                        history=history,
                    )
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
                if pending_length_continuation:
                    extra_ephemeral_notes.append(
                        "[AVISO DEL SISTEMA: Tu respuesta anterior se corto al alcanzar el limite de tokens de salida. "
                        "Continua exactamente desde la ultima palabra sin repetir lo ya escrito.]"
                    )
                    pending_length_continuation = False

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
                    if consecutive_read_iters >= 14:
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
                        ctx_exceeded_toks = exc.prompt_tokens or self.settings.ctx_size

                    if ctx_exceeded_toks is not None:
                        session = await self._maybe_compact(
                            session=session,
                            last_prompt_tokens=ctx_exceeded_toks,
                            emit_event=emit_event,
                            force=True,
                            keep_recent=4 if attempt == 0 else 2,
                            cancel_ev=cancel_ev,
                        )
                        last_prompt_tokens = 0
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
                        )
                        active_payload = _fit_messages_to_context(rebuilt, aggressive=(attempt >= 1))
                        if self.settings.ctx_size >= 2048:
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
                if prompt_toks >= int(self.settings.compaction_threshold * self.settings.ctx_size):
                    prev_rowid = int(session.get("compacted_before_rowid") or 0)
                    session = await self._maybe_compact(
                        session=session,
                        last_prompt_tokens=prompt_toks,
                        emit_event=emit_event,
                        cancel_ev=cancel_ev,
                    )
                    if int(session.get("compacted_before_rowid") or 0) != prev_rowid:
                        last_prompt_tokens = 0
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
                        pending_length_continuation = True
                        continue
                    await emit_event(
                        {
                            "type": "run_finished",
                            "reason": "completed",
                            "iterations": iteration,
                            "usage": usage,
                        }
                    )
                    return {"status": "completed", "message": final_assistant, "iterations": iteration}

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

                # Contadores semanticos anti-deriva y ensayo-y-error para la siguiente iteracion
                discovery_calls_now = 0
                had_productive_action = False
                for item in prepared_calls:
                    fn_name = item["name"]
                    if fn_name in _DISCOVERY_TOOLS or item.get("redundant_shell_read"):
                        discovery_calls_now += 1
                    elif fn_name in _PRODUCTIVE_ACTION_TOOLS:
                        had_productive_action = True
                        if fn_name in ("write_file", "edit_file", "ask_question"):
                            consecutive_cmd_failures = 0
                        if fn_name == "ask_question":
                            try:
                                ask_out = json.loads(str(item.get("preset_output") or "{}"))
                            except Exception:
                                ask_out = {}
                            if isinstance(ask_out, dict) and ask_out.get("needs_clarification_reply"):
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
                        try:
                            cmd_out = json.loads(str(item.get("preset_output") or "{}"))
                        except Exception:
                            cmd_out = {}
                        if cmd_out.get("ok") is True:
                            consecutive_cmd_failures = 0
                        elif isinstance(cmd_out, dict) and "ok" in cmd_out:
                            consecutive_cmd_failures += 1

                if had_productive_action:
                    consecutive_read_iters = 0
                    consecutive_read_calls = 0
                elif discovery_calls_now > 0:
                    consecutive_read_iters += 1
                    consecutive_read_calls += discovery_calls_now
                if repeat_count >= abort_threshold:
                    return await self._finalize_interrupted_turn(
                        session_id=session_id,
                        project_root=project_root,
                        session=session,
                        mode=req.mode,
                        reason="loop_detected",
                        iterations=iteration,
                        emit_event=emit_event,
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
                )

            return {"status": "cancelled", "message": final_assistant}
        finally:
            self._running_sessions.discard(session_id)
            self._cancel_events.pop(session_id, None)
            if cancel_ev.is_set():
                try:
                    self.storage.cancel_pending_approvals_for_session(session_id)
                except Exception:
                    pass
