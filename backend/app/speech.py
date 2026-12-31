"""Transcripcion local de voz con faster-whisper (CPU) y post-correccion literal con Qwen4."""

from __future__ import annotations

import asyncio
import io
import os
import re
import tempfile
import threading
import unicodedata
import wave
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from .llm_client import LlamaClient


ALLOWED_WHISPER_MODELS = {"small", "medium", "large-v3-turbo"}


class SpeechTranscriber:
    """Wrapper lazy y thread-safe sobre faster-whisper en CPU."""

    def __init__(
        self,
        *,
        model_size: str = "small",
        device: str = "cpu",
        compute_type: str = "int8",
        cpu_threads: int = 6,
    ) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.cpu_threads = cpu_threads
        self._model: Any = None
        self._loaded_size: str | None = None
        self._lock = threading.Lock()

    def _get_model(self, requested_size: str | None = None) -> Any:
        target_size = (
            requested_size
            if requested_size in ALLOWED_WHISPER_MODELS
            else self.model_size
        )
        if self._model is not None and self._loaded_size == target_size:
            return self._model
        with self._lock:
            if self._model is None or self._loaded_size != target_size:
                from faster_whisper import WhisperModel

                self._model = WhisperModel(
                    target_size,
                    device=self.device,
                    compute_type=self.compute_type,
                    cpu_threads=self.cpu_threads,
                )
                self._loaded_size = target_size
                self.model_size = target_size
        return self._model

    def preload(self, model_size: str | None = None) -> bool:
        """Precarga WhisperModel en segundo plano para evitar pausa en el primer dictado."""
        try:
            self._get_model(model_size)
            return True
        except Exception:
            return False

    @staticmethod
    def _decode_wav_float32_16k(audio_bytes: bytes) -> np.ndarray | None:
        """Decodifica WAV PCM int16 a float32 mono 16kHz en memoria para evitar archivos temporales."""
        if len(audio_bytes) < 44 or audio_bytes[:4] != b"RIFF" or audio_bytes[8:12] != b"WAVE":
            return None
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                if wf.getsampwidth() != 2 or wf.getframerate() != 16000:
                    return None
                n_channels = wf.getnchannels()
                if n_channels < 1:
                    return None
                frames = wf.readframes(wf.getnframes())
            pcm = np.frombuffer(frames, dtype=np.int16)
            if n_channels > 1:
                pcm = pcm.reshape(-1, n_channels).mean(axis=1)
            return (pcm.astype(np.float32) / 32768.0)
        except Exception:
            return None

    def transcribe_bytes(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "dictation.wav",
        language: str | None = "es",
        model_size: str | None = None,
        interim: bool = False,
    ) -> dict[str, Any]:
        if not audio_bytes:
            return {"raw_text": "", "language": language or "es", "duration_s": 0.0}

        model = self._get_model(model_size)
        lang_arg = None if not language or language == "auto" else language
        transcribe_kwargs: dict[str, Any] = {
            "language": lang_arg,
            "beam_size": 1 if interim else 5,
            "temperature": 0.0,
            "vad_filter": True,
            "vad_parameters": {"min_silence_duration_ms": 350},
            "condition_on_previous_text": False,
            "no_speech_threshold": 0.6,
            "log_prob_threshold": -1.0,
            "compression_ratio_threshold": 2.2,
            "hallucination_silence_threshold": 0.5,
        }

        pcm_audio = self._decode_wav_float32_16k(audio_bytes)
        if pcm_audio is not None:
            segments, info = model.transcribe(pcm_audio, **transcribe_kwargs)
            parts = [seg.text.strip() for seg in segments if getattr(seg, "text", "").strip()]
            raw_text = " ".join(parts).strip()
            detected_lang = getattr(info, "language", None) or (language or "es")
            duration_s = round(float(getattr(info, "duration", 0.0) or (len(pcm_audio) / 16000.0)), 2)
            return {
                "raw_text": raw_text,
                "language": detected_lang,
                "duration_s": duration_s,
            }

        suffix = Path(filename or "dictation.wav").suffix or ".wav"
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp.write(audio_bytes)
                tmp_path = tmp.name

            # temperature=0.0 y hallucination_silence_threshold evitan que Whisper
            # invente palabras o frases durante silencios/pausas; no inyectar
            # initial_prompt evita que el decodificador copie palabras del prompt.
            segments, info = model.transcribe(tmp_path, **transcribe_kwargs)
            parts = [seg.text.strip() for seg in segments if getattr(seg, "text", "").strip()]
            raw_text = " ".join(parts).strip()
            detected_lang = getattr(info, "language", None) or (language or "es")
            duration_s = round(float(getattr(info, "duration", 0.0) or 0.0), 2)
            return {
                "raw_text": raw_text,
                "language": detected_lang,
                "duration_s": duration_s,
            }
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass


def _strip_accents(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c))


def _norm_token(value: str) -> str:
    return _strip_accents(value).lower()


# --- Limpieza determinista (sin LLM): puntuacion hablada y muletillas ---
# Whisper transcribe "punto py" / "nueva linea" como palabras; el LLM solo
# ve texto plano, asi que esta expansion previa le da estructura real y
# tambien sirve de fallback si el LLM esta ocupado o falla.

_FILLERS = {"ehh", "eh", "um", "uh", "mmm", "este", "oops"}


def expand_spoken_punctuation(text: str) -> str:
    """Convierte comandos de puntuacion hablados (ES/EN) en signos reales."""
    if not text:
        return text
    out = text.strip()
    # Multi-palabra primero (orden importa: "punto y coma" antes que "punto").
    replacements: list[tuple[str, str]] = [
        (r"\bguion\s+bajo\b", "_"),
        (r"\bnueva\s+l[ií]nea\b", "\n"),
        (r"\bsalto\s+de\s+l[ií]nea\b", "\n"),
        (r"\bpunto\s+y\s+coma\b", ";"),
        (r"\bdos\s+puntos\b", ":"),
        (r"\btres\s+puntos\b", "..."),
        (r"\babrir\s+comillas\b", '"'),
        (r"\bcerrar\s+comillas\b", '"'),
        (r"\babrir\s+par[eé]ntesis\b", "("),
        (r"\bcerrar\s+par[eé]ntesis\b", ")"),
        (r"\babrir\s+corchetes\b", "["),
        (r"\bcerrar\s+corchetes\b", "]"),
        (r"\bnew\s+line\b", "\n"),
        (r"\bperiod\b", "."),
        (r"\bcomma\b", ","),
        (r"\bcolon\b", ":"),
        (r"\bsemicolon\b", ";"),
        (r"\bopen\s+quote\b", '"'),
        (r"\bclose\s+quote\b", '"'),
        (r"\bopen\s+paren\b", "("),
        (r"\bclose\s+paren\b", ")"),
    ]
    for pattern, repl in replacements:
        out = re.sub(pattern, repl, out, flags=re.IGNORECASE)
    # "guion bajo" -> "_" pegado a los identificadores, sin espacios.
    out = re.sub(r"\s*_\s*", "_", out)

    out = re.sub(r"\bcoma\b", ",", out, flags=re.IGNORECASE)
    out = re.sub(r"\bguion\b", "-", out, flags=re.IGNORECASE)
    # Espacios alrededor de signos pegados a palabras.
    out = re.sub(r"\s+([,.;:])", r"\1", out)
    out = re.sub(r"([,.;:])\s*([^\s])", r"\1 \2", out)
    out = re.sub(r"\s*\n\s*", "\n", out)
    # "punto" ambiguo: extension de archivo ("speech punto py" ->
    # "speech.py") o punto final de frase. Va DESPUES de normalizar
    # espacios para que el punto de extension no se separe ("loop. py").
    _stop = {"y", "el", "la", "los", "las", "de", "del", "en", "a", "al", "o",
             "que", "con", "por", "para", "un", "una", "lo", "es", "se", "no", "si"}
    def _punto(m: re.Match[str]) -> str:
        prev, nxt = m.group(1), m.group(2)
        if (nxt and len(nxt) <= 6 and _norm_token(nxt) not in _stop
                and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", nxt)):
            return f"{prev}.{nxt}"
        return f"{prev}. {nxt}"

    out = re.sub(r"(\S+)\s+punto\s+(\S+)", _punto, out, flags=re.IGNORECASE)
    out = re.sub(r"(\S+)\s+punto\b", r"\1.", out, flags=re.IGNORECASE)
    return out.strip()


def clean_dictation_text(text: str) -> str:
    """Quita muletillas, repeticiones consecutivas y colapsa espacios."""
    if not text:
        return text
    words: list[str] = []
    for word in text.split():
        if _norm_token(word.strip(".,;:!?\"'()[]")) in _FILLERS:
            continue
        if words and _norm_token(words[-1].strip(".,;:!?\"'()[]")) == _norm_token(
            word.strip(".,;:!?\"'()[]")
        ):
            continue
        words.append(word)
    cleaned = " ".join(words).strip()
    if cleaned and cleaned[0].isalpha():
        cleaned = cleaned[0].upper() + cleaned[1:]
    return cleaned


def prepare_dictation_text(raw_text: str) -> str:
    """Pipeline determinista previo al LLM (y fallback si el LLM falla)."""
    return clean_dictation_text(expand_spoken_punctuation(raw_text or ""))


def _is_plausible_refinement(source: str, refined: str) -> bool:
    """Rechaza respuestas que responden, parafrasean en exceso o truncan."""
    candidate = (refined or "").strip()
    if len(candidate) < 3:
        return False
    if candidate.startswith("```"):
        candidate = candidate.strip("`").strip()
    if len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in {'"', "'"}:
        candidate = candidate[1:-1].strip()
    if not candidate:
        return False
    src_words = source.split()
    out_words = candidate.split()
    if not src_words or not out_words:
        return False
    ratio_words = len(out_words) / max(1, len(src_words))
    ratio_chars = len(candidate) / max(1, len(source))
    if not (0.5 <= ratio_words <= 1.5 and 0.6 <= ratio_chars <= 1.45):
        return False
    # El corrector no debe responder a la peticion ni presentarse.
    lowered = candidate.lower()
    if lowered.startswith(("claro", "aquí", "here is", "seguro", "de acuerdo", "perfecto,")):
        return False
    return True


def rank_project_files(
    files: list[str],
    raw_text: str,
    *,
    extra_terms: list[str] | None = None,
    limit: int = 30,
) -> list[str]:
    """Ordena rutas reales por solape con el dictado (y terminos del contexto).

    Sin esto el LLM solo veia los 30 hijos de la raiz: un archivo en
    ``backend/app/speech.py`` era invisible aunque el usuario lo dictara.
    """
    query_tokens: set[str] = set()
    for token in re.split(r"[^A-Za-z0-9_.-]+", raw_text or ""):
        query_tokens.add(_norm_token(token))
        for part in re.split(r"[_\-./]+", token):
            if len(part) >= 3:
                query_tokens.add(_norm_token(part))
    for term in extra_terms or []:
        for part in re.split(r"[_\-./\s]+", term):
            if len(part) >= 3:
                query_tokens.add(_norm_token(part))

    def score(path: str) -> int:
        parts = re.split(r"[_\-./]+", path)
        hits = sum(1 for p in parts if _norm_token(p) in query_tokens)
        if _norm_token(path) in query_tokens:
            hits += 3
        if _norm_token(Path(path).stem) in query_tokens:
            hits += 2
        return hits

    ranked = sorted(files, key=lambda p: (-score(p), len(p), p.lower()))
    relevant = [p for p in ranked if score(p) > 0]
    # Si nada coincide, aun asi da un vocabulario util: los primeros
    # archivos del arbol (orden ya determinista de list_all_files).
    return (relevant + [p for p in ranked if p not in relevant])[:limit]


# --- Indice de simbolos (funciones, clases, tipos) como vocabulario ---
# El refinado ya conoce rutas; esto le da los identificadores reales para
# reparar fonetica ("refine dictation with llm" -> "refine_dictation_with_llm").
# Extraccion por regex (sin AST pesado) + cache por mtime/size por archivo.

_CODE_EXTENSIONS = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
_MAX_SYMBOL_FILE_BYTES = 512 * 1024
_SYMBOL_CACHE: dict[str, dict[str, tuple[int, int, list[dict[str, str]]]]] = {}
_SYMBOL_CACHE_LOCK = threading.Lock()


def _split_identifier(name: str) -> list[str]:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", spaced)
    return [_norm_token(p) for p in re.split(r"[_\-./\s]+", spaced) if len(p) >= 3]


def _collect_query_tokens(raw_text: str, extra_terms: list[str] | None = None) -> set[str]:
    tokens: set[str] = set()
    for token in re.split(r"[^A-Za-z0-9_.-]+", raw_text or ""):
        tokens.add(_norm_token(token))
        for part in re.split(r"[_\-./]+", token):
            if len(part) >= 3:
                tokens.add(_norm_token(part))
    for term in extra_terms or []:
        for part in re.split(r"[_\-./\s]+", term):
            if len(part) >= 3:
                tokens.add(_norm_token(part))
    return tokens


def extract_symbols_from_text(content: str, *, filename: str = "") -> list[dict[str, str]]:
    """Extrae funciones, clases, tipos y constantes de codigo (regex, sin AST)."""
    suffix = Path(filename).suffix.lower()
    found: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(kind: str, name: str) -> None:
        key = (kind, name)
        if name and key not in seen:
            seen.add(key)
            found.append({"name": name, "kind": kind, "file": filename})

    if suffix == ".py":
        for line in content.splitlines():
            m = re.match(r"\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(", line)
            if m:
                add("function", m.group(1))
                continue
            m = re.match(r"\s*class\s+([A-Za-z_]\w*)\s*[:\(]", line)
            if m:
                add("class", m.group(1))
                continue
            m = re.match(r"\s*([A-Z][A-Z0-9_]{2,})\s*=", line)
            if m:
                add("constant", m.group(1))
        return found

    for line in content.splitlines():
        m = re.match(r"\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", line)
        if m:
            add("function", m.group(1))
            continue
        m = re.match(r"\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)\b", line)
        if m:
            add("class", m.group(1))
            continue
        m = re.match(r"\s*(?:export\s+)?(interface|type|enum)\s+([A-Za-z_$][\w$]*)\b", line)
        if m:
            add(m.group(1), m.group(2))
            continue
        m = re.match(r"\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(.+)$", line)
        if m:
            rhs = m.group(2).strip()
            add("function" if rhs.startswith(("async", "function", "(", "class")) else "const", m.group(1))
    return found


def _read_cached_symbols(root_resolved: Path, rel: str) -> list[dict[str, str]]:
    path = root_resolved / rel
    try:
        if not path.is_file() or path.stat().st_size > _MAX_SYMBOL_FILE_BYTES:
            return []
        stat = path.stat()
        key_root = str(root_resolved)
        with _SYMBOL_CACHE_LOCK:
            cached = _SYMBOL_CACHE.get(key_root, {}).get(rel)
            if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
                return list(cached[2])
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return []
        symbols = extract_symbols_from_text(content, filename=rel)
        with _SYMBOL_CACHE_LOCK:
            bucket = _SYMBOL_CACHE.setdefault(key_root, {})
            if len(bucket) > 2000:
                bucket.clear()
            bucket[rel] = (stat.st_mtime_ns, stat.st_size, list(symbols))
            if len(_SYMBOL_CACHE) > 16:
                _SYMBOL_CACHE.pop(next(iter(_SYMBOL_CACHE)), None)
        return symbols
    except OSError:
        return []


def collect_project_symbols(
    root: Path,
    files: list[str],
    raw_text: str,
    *,
    extra_terms: list[str] | None = None,
    limit: int = 25,
    max_files: int = 400,
) -> list[dict[str, str]]:
    """Devuelve simbolos relevantes al dictado, rankeados por solape de tokens.

    Escanea solo archivos de codigo, en orden de relevancia de archivo
    (``rank_project_files``), con cache por mtime. Solo devuelve simbolos
    con solape real: ruido de vocabulario no ayuda al LLM.
    """
    if not root or not files:
        return []
    try:
        root_resolved = Path(root).resolve()
    except OSError:
        return []
    query_tokens = _collect_query_tokens(raw_text, extra_terms)
    if not query_tokens:
        return []
    ordered = rank_project_files(files, raw_text, extra_terms=extra_terms, limit=max_files)
    scored: list[tuple[int, dict[str, str]]] = []
    scanned = 0
    for idx, rel in enumerate(ordered):
        if scanned >= max_files or Path(rel).suffix.lower() not in _CODE_EXTENSIONS:
            if scanned >= max_files:
                break
            continue
        scanned += 1
        for symbol in _read_cached_symbols(root_resolved, rel):
            parts = _split_identifier(symbol["name"])
            hits = sum(1 for p in parts if p in query_tokens)
            if _norm_token(symbol["name"]) in query_tokens:
                hits += 3
            if hits <= 0:
                continue
            if idx < 10:
                hits += 1
            scored.append((hits, symbol))
    scored.sort(key=lambda item: (-item[0], item[1]["file"], item[1]["name"]))
    result: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for _, symbol in scored:
        key = (symbol["name"], symbol["file"])
        if key in seen:
            continue
        seen.add(key)
        result.append(symbol)
        if len(result) >= limit:
            break
    return result


# Dictados largos: una segunda pasada de verificacion (solo si el dictado
# supera este umbral; los cortos se quedan en una pasada para no duplicar
# latencia en el camino feliz).
LONG_DICTATION_MIN_WORDS = 55
LONG_DICTATION_MIN_CHARS = 350


def _is_long_dictation(text: str) -> bool:
    return len(text.split()) >= LONG_DICTATION_MIN_WORDS or len(text) >= LONG_DICTATION_MIN_CHARS


async def refine_dictation_with_llm(
    llama_client: LlamaClient,
    raw_text: str,
    *,
    project_hints: list[str] | None = None,
    project_files: list[str] | None = None,
    project_symbols: list[dict[str, str]] | None = None,
    recent_context: list[dict[str, str]] | None = None,
    draft_context: str | None = None,
    language: str | None = None,
    timeout_s: float = 20.0,
    verify_long: bool = True,
) -> tuple[str, bool]:
    """Corrige el dictado con contexto: historial, borrador y archivos reales.

    A diferencia del corrector literal anterior, puede quitar muletillas,
    interpretar puntuacion hablada y reparar errores foneticos usando el
    vocabulario del proyecto y la conversacion, sin parafrasear ni
    responder a la peticion. Si el LLM falla o su salida no pasa la
    validacion, devuelve la version determinista (mejor que el crudo).
    """
    prepared = prepare_dictation_text(raw_text)
    if not prepared or len(prepared) < 4:
        return prepared, False

    files = list(project_files or project_hints or [])[:30]
    context_block = ""
    if draft_context and draft_context.strip():
        context_block += (
            "\nTexto que el usuario ya habia escrito en el compositor "
            "(continuacion, no lo repitas):\n"
            + draft_context.strip()[:1500]
        )
    if recent_context:
        lines: list[str] = []
        for msg in recent_context[-4:]:
            role = (msg.get("role") or "user").strip()
            content = (msg.get("content") or "").strip()[:400]
            if content:
                lines.append(f"- {role}: {content}")
        if lines:
            context_block += "\nConversacion reciente (solo para resolver referencias):\n" + "\n".join(lines)
    if files:
        context_block += (
            "\nArchivos reales del proyecto (usa estas rutas exactas si el "
            "dictado las nombra con errores foneticos):\n"
            + "\n".join(f"- {f}" for f in files)
        )
    if project_symbols:
        symbol_lines = [
            f"- {s.get('name', '')} ({s.get('kind', 'symbol')}) — {s.get('file', '')}"
            for s in project_symbols
            if s.get("name")
        ]
        if symbol_lines:
            context_block += (
                "\nSimbolos reales del proyecto (funciones, clases, tipos y "
                "constantes): usa la grafia exacta si el dictado los nombra "
                "con errores foneticos; no inventes simbolos.\n"
                + "\n".join(symbol_lines)
            )

    lang_hint = "español" if (language or "es").startswith("es") else "inglés"
    system_prompt = (
        "Eres el corrector de dictado por voz de un IDE de programacion. "
        f"El dictado esta en {lang_hint}. Tu tarea: convertir el texto crudo "
        "de Whisper en el mensaje que el usuario quiso escribir, listo para "
        "enviar a un agente de codigo.\n"
        "Puedes y debes:\n"
        "- Quitar muletillas (ehh, eh, este, um) y repeticiones accidentales.\n"
        "- Anadir puntuacion, tildes, mayusculas y saltos de linea; separar frases.\n"
        "- Interpretar puntuacion hablada residual (punto, coma, dos puntos, "
        "nueva linea, guion bajo, comillas, parentesis).\n"
        "- Reparar errores foneticos usando SOLO el contexto dado: si el "
        "dictado suena a un archivo, simbolo o termino de la lista, usa la "
        "grafia exacta de esa lista (p. ej. 'agent loop punto py' -> "
        "'agent_loop.py' si existe en la lista).\n"
        "- Si el dictado nombra una funcion, clase o tipo, usa la grafia "
        "exacta de la lista de simbolos (p. ej. 'refine dictation with llm' "
        "-> 'refine_dictation_with_llm').\n"
        "- Resolver una referencia vaga ('ese archivo', 'el de antes') SOLO "
        "si la conversacion reciente menciona un unico archivo saliente; "
        "si hay duda, deja la referencia tal cual.\n"
        "- Corregir gramatica ligera sin cambiar el significado ni el tono.\n"
        "Nunca:\n"
        "- Parafrasees, resumas, sustituyas por sinonimos ni completes ideas.\n"
        "- Respondas a la peticion, expliques nada ni pongas comillas ni "
        "bloques de codigo alrededor.\n"
        "- Cambies identificadores de codigo, rutas o nombres propios que "
        "ya esten bien escritos.\n"
        "Ejemplos (entrada -> salida):\n"
        "ehh revisa agent loop punto py y corrige el error -> "
        "Revisa agent_loop.py y corrige el error.\n"
        "revisa el test, y luego corre los tests -> "
        "Revisa el test, y luego corre los tests.\n"
        "corrige el archivo de antes -> Corrige backend/app/speech.py.\n"
        "Devuelve UNICAMENTE el texto corregido."
        f"{context_block}"
    )

    max_tokens = max(256, min(1536, len(prepared) // 3 + 192))

    async def _stream_once(
        system: str,
        user: str,
        *,
        reasoning_effort: str,
        temperature: float,
    ) -> str:
        out = ""
        async for ev in llama_client.stream_chat(
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            tools=None,
            reasoning_effort=reasoning_effort,
            temperature=temperature,
            max_tokens=max_tokens,
        ):
            if ev["type"] == "done":
                out = (ev["result"].content or "").strip()
        return out

    try:
        refined = await asyncio.wait_for(
            _stream_once(system_prompt, prepared, reasoning_effort="low", temperature=0.1),
            timeout=timeout_s,
        )
    except Exception:
        return prepared, False

    if not _is_plausible_refinement(prepared, refined):
        return prepared, False
    first_refined = refined.strip()

    # Segunda pasada solo para dictados largos: verifica el resultado de
    # la primera sin reescribirlo. Si falla o no pasa validacion, se
    # conserva la primera pasada (nunca se degrada el resultado).
    if not verify_long or not _is_long_dictation(prepared):
        return first_refined, True

    verify_prompt = (
        "Eres el verificador de un corrector de dictado por voz. Recibes el "
        "texto YA corregido de una primera pasada. Revisa solo: puntuacion, "
        "tildes, mayusculas, muletillas residuales, saltos de linea y nombres "
        "de archivos/simbolos usando SOLO las listas de contexto. No "
        "parafrasees, no resumas, no respondas a la peticion y no inventes "
        "archivos ni simbolos. Devuelve UNICAMENTE el texto corregido."
        f"{context_block}"
    )
    try:
        verified = await asyncio.wait_for(
            _stream_once(verify_prompt, first_refined, reasoning_effort="low", temperature=0.0),
            timeout=min(timeout_s, 15.0),
        )
    except Exception:
        return first_refined, True
    if not _is_plausible_refinement(first_refined, verified):
        return first_refined, True
    return verified.strip(), True
