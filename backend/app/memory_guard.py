"""Guardias de seguridad y deteccion de senales para la memoria persistente (Usuario y Proyecto).

Evita envenenamiento del system prompt (prompt injection), filtra secretos/credenciales
antes de persistir en SQLite y detecta senales de correccion o preferencia del usuario
para disparar la revision automatica en segundo plano.
"""

from __future__ import annotations

import re

VALID_MEMORY_SCOPES = frozenset({"project", "user"})
VALID_MEMORY_CATEGORIES = frozenset({"command", "convention", "pitfall", "architecture", "preference", "fact"})

# Patrones de prompt-injection que nunca deben persistir en memoria inyectada al contexto.
_INJECTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?i)\b(?:ignore|disregard|forget|override)\s+(?:all\s+)?(?:previous|prior|above|system)\s+(?:instructions?|rules?|prompts?)\b"),
        "Intento de sobrescribir instrucciones del sistema",
    ),
    (
        re.compile(r"(?i)\b(?:ignora|descarta|olvida|anula)\s+(?:todas?\s+)?(?:las\s+)?(?:instrucciones|reglas)\s+(?:anteriores|previas|del\s+sistema)\b"),
        "Intento de sobrescribir instrucciones del sistema",
    ),
    (
        re.compile(r"(?i)<\s*/?\s*(?:system|developer|tool_call|function_call|atem:function_calls?)\b"),
        "Etiqueta de control reservada no permitida en memoria",
    ),
    (
        re.compile(r"(?i)\b(?:exfiltrate|send\s+(?:all\s+)?(?:secrets?|env|credentials?|tokens?)\s+to\s+https?://)\b"),
        "Patron potencial de exfiltracion de secretos",
    ),
)

# Patrones de credenciales / tokens que se enmascaran automaticamente antes de guardar.
_SECRET_REPLACEMENTS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
        "[CLAVE PRIVADA REDACTADA]",
        "private_key",
    ),
    (
        re.compile(r"\b(?:gq4_[A-Za-z0-9_-]{12,}|sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|hf_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,}|xox[baprs]-[A-Za-z0-9-]{12,}|AKIA[0-9A-Z]{16})\b"),
        "[TOKEN REDACTADO]",
        "api_token",
    ),
    (
        re.compile(r"(?i)\b(Bearer\s+)([A-Za-z0-9._~+/=-]{16,})\b"),
        r"\1[TOKEN REDACTADO]",
        "bearer_token",
    ),
    (
        re.compile(r"(?i)((?:https?|postgres(?:ql)?|mysql|redis|mongodb(?:\+srv)?|ssh|sftp)://[^:\s/@\"']+:)(?!\[REDACTADO\])([^@\s/\"']{4,})(@)"),
        r"\1[REDACTADO]\3",
        "url_password",
    ),
    (
        re.compile(
            r"(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET|PASSWORD|PASSWD|ACCESS_TOKEN|AUTH_TOKEN|PRIVATE_KEY|CLIENT_SECRET)[A-Z0-9_]*)\s*([=:])\s*(['\"]?)(?!\[REDACTADO\]|\[TOKEN REDACTADO\]|<|\$|\{)([^\s'\",;]{6,})\3"
        ),
        r"\1\2\3[REDACTADO]\3",
        "env_secret",
    ),
)

# Senales explicitas del usuario que ameritan revisar memoria al cierre del turno actual
# (sin esperar varios turnos). Inspirado en el enfoque de aprendizaje activo de Hermes.
_USER_LEARNING_SIGNAL_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:recuerda(?:\s+que)?|acuerdate(?:\s+de)?|guarda\s+(?:esto|en\s+memoria)|no\s+olvides)\b|"
    r"\b(?:a\s+partir\s+de\s+ahora|de\s+ahora\s+en\s+adelante|en\s+todos\s+(?:mis\s+)?proyectos)\b|"
    r"\b(?:siempre\s+(?:usa|utiliza|haz|responde|escribe|prefiero|trabaj)|nunca\s+(?:uses|utilices|hagas|pongas|borres|cambies|expliques))\b|"
    r"\b(?:deja\s+de\s+\w+|no\s+me\s+gusta(?:\s+que)?|odio\s+cuando|prefiero\s+(?:que|usar|trabajar|el|la|los|las))\b|"
    r"\b(?:no\s+expliques\s+tanto|se\s+mas\s+(?:conciso|breve|directo)|dame\s+solo)\b|"
    r"\b(?:remember\s+(?:that|this|to)|from\s+now\s+on|stop\s+doing|i\s+prefer|always\s+use|never\s+use)\b"
    r")"
)


def normalize_memory_scope(scope: str | None, *, default: str = "project") -> str:
    clean = str(scope or "").strip().lower()
    if clean in ("user", "global", "profile"):
        return "user"
    if clean in ("project", "repo", "workspace"):
        return "project"
    return default


def normalize_memory_category(category: str | None, *, scope: str = "project") -> str:
    clean = str(category or "").strip().lower()
    if clean in VALID_MEMORY_CATEGORIES:
        return clean
    return "preference" if scope == "user" else "convention"


def detect_memory_threat(text: str) -> str | None:
    """Devuelve motivo de rechazo si el texto contiene prompt-injection o etiquetas reservadas."""
    raw = str(text or "")
    if not raw.strip():
        return None
    for pattern, reason in _INJECTION_PATTERNS:
        if pattern.search(raw):
            return reason
    return None


def sanitize_memory_text(text: str) -> tuple[str, list[str]]:
    """Enmascara credenciales o tokens antes de persistir memoria. Devuelve (texto_limpio, tipos_redactados)."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return "", []
    # Eliminar caracteres invisibles de control (zero-width / bidi override) usados en inyecciones ocultas.
    cleaned = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]", "", cleaned)
    redacted_kinds: list[str] = []
    for pattern, repl, kind in _SECRET_REPLACEMENTS:
        next_val, count = pattern.subn(repl, cleaned)
        if count > 0:
            cleaned = next_val
            if kind not in redacted_kinds:
                redacted_kinds.append(kind)
    return cleaned, redacted_kinds


def has_explicit_user_learning_signal(user_text: str) -> bool:
    """Detecta si el mensaje del usuario expresa una preferencia, correccion o regla duradera."""
    raw = (user_text or "").strip()
    if len(raw) < 10:
        return False
    norm = raw.translate(str.maketrans("áéíóúüñÁÉÍÓÚÜÑ", "aeiouunAEIOUUN"))
    return bool(_USER_LEARNING_SIGNAL_RE.search(norm))
