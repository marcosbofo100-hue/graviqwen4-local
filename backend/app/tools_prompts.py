"""Detección de preguntas consultivas del usuario (extraído de tools.py).

Heurísticas para distinguir una duda/contra-pregunta de una orden de
ejecución, y para saber si el último mensaje del asistente dejó una
pregunta pendiente.
"""

from __future__ import annotations

import re
from typing import Any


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