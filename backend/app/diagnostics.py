"""Exportacion de paquete de diagnostico sanitizado (.zip) sin secretos."""

from __future__ import annotations

import io
import json
import platform
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings, load_ui_settings
from .storage import Storage

_MAX_LOG_BYTES = 64 * 1024
_MAX_LOG_FILES = 8
_SENSITIVE_LOG_NAME_PARTS = ("key", "secret", "token", "credential", "password")

_RE_AUTH_BEARER = re.compile(r"(?i)(authorization\s*:\s*bearer\s+)\S+")
_RE_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{8,}")
_RE_KNOWN_KEYS = re.compile(
    r"\b(?:gq4_[A-Za-z0-9_\-]{6,}|hf_[A-Za-z0-9]{10,}|sk-[A-Za-z0-9_\-]{12,}|"
    r"ghp_[A-Za-z0-9]{12,}|AIza[A-Za-z0-9_\-]{16,})\b"
)
_RE_KV_SECRET = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|token|secret|password)"
    r"(\s*[:=]\s*[\"']?)([^\s\"';,]{6,})([\"']?)"
)
_RE_WIN_USER = re.compile(r"(?i)([A-Z]:\\{1,2}Users\\{1,2})([^\\/\s\"']+)")
_RE_WIN_USER_FWD = re.compile(r"(?i)([A-Z]:/Users/)([^\\/\s\"']+)")
_RE_POSIX_USER = re.compile(r"(/home/)([^/\s\"']+)")

_SENSITIVE_KEY_MARKERS = ("api_key", "apikey", "secret", "password", "auth_token", "access_token", "refresh_token", "token")


def sanitize_text(text: str) -> str:
    """Redacta tokens, API keys y nombres de usuario en rutas locales."""
    if not text:
        return ""
    out = _RE_AUTH_BEARER.sub(r"\1[REDACTED]", text)
    out = _RE_BEARER.sub(r"\1[REDACTED]", out)
    out = _RE_KNOWN_KEYS.sub("[REDACTED_KEY]", out)
    out = _RE_KV_SECRET.sub(r"\1=[REDACTED]", out)
    out = _RE_WIN_USER.sub(r"\1<USER>", out)
    out = _RE_WIN_USER_FWD.sub(r"\1<USER>", out)
    out = _RE_POSIX_USER.sub(r"\1<USER>", out)
    return out


def _is_sensitive_key(key: str) -> bool:
    low = key.strip().lower()
    if low.endswith("_tokens") or low in ("tokens", "n_tokens", "ctx_tokens"):
        return False
    return any(marker in low for marker in _SENSITIVE_KEY_MARKERS)


def sanitize_obj(obj: Any) -> Any:
    """Recorre dicts/lists redactando claves sensibles y aplicando sanitize_text."""
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if _is_sensitive_key(ks) and not isinstance(v, bool):
                cleaned[ks] = "[REDACTED]"
            else:
                cleaned[ks] = sanitize_obj(v)
        return cleaned
    if isinstance(obj, list):
        return [sanitize_obj(item) for item in obj]
    if isinstance(obj, str):
        return sanitize_text(obj)
    return obj


def _count_db_entities(storage: Storage) -> dict[str, int]:
    """Cuenta proyectos y sesiones sin exportar textos privados de conversaciones."""
    try:
        with storage._connect() as conn:  # noqa: SLF001
            p_row = conn.execute("SELECT COUNT(*) AS c FROM projects").fetchone()
            s_row = conn.execute("SELECT COUNT(*) AS c FROM sessions").fetchone()
            m_row = conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()
            return {
                "projects": int(p_row["c"]) if p_row else 0,
                "sessions": int(s_row["c"]) if s_row else 0,
                "messages": int(m_row["c"]) if m_row else 0,
            }
    except Exception:
        return {"projects": 0, "sessions": 0, "messages": 0}


def _read_tail_sanitized(path: Path, max_bytes: int = _MAX_LOG_BYTES) -> str:
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read()
        prefix = f"[... truncado, ultimos {max_bytes} bytes de {size} ...]\n" if size > max_bytes else ""
        return prefix + sanitize_text(raw.decode("utf-8", errors="replace"))
    except OSError as exc:
        return f"[No se pudo leer el log: {type(exc).__name__}]"


def build_diagnostics_zip_bytes(
    *,
    cfg: Settings,
    storage: Storage,
    telemetry_data: dict[str, Any],
    logs_dir: Path | None = None,
) -> bytes:
    """Construye en memoria un .zip sanitizado listo para descargar."""
    now_iso = datetime.now(timezone.utc).isoformat()
    system_info = {
        "generated_at_utc": now_iso,
        "platform": platform.platform(),
        "system": platform.system(),
        "release": platform.release(),
        "python_version": sys.version.split()[0],
        "config": sanitize_obj(
            {
                "ctx_size": cfg.ctx_size,
                "compaction_threshold": cfg.compaction_threshold,
                "max_iterations": cfg.max_iterations,
                "max_output_tokens": cfg.max_output_tokens,
                "command_timeout_s": cfg.command_timeout_s,
                "is_remote_llm": cfg.is_remote_llm,
                "llama_base_url": cfg.llama_base_url,
                "models_dir": str(cfg.models_dir),
                "has_api_key": bool(cfg.llama_api_key),
            }
        ),
        "database_counts": _count_db_entities(storage),
    }

    ui_cfg = sanitize_obj(load_ui_settings(cfg.ui_settings_path))
    profile_cfg = sanitize_obj(cfg.profile or {})
    telem_clean = sanitize_obj(telemetry_data or {})

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("system_info.json", json.dumps(system_info, indent=2, ensure_ascii=False))
        zf.writestr("telemetry.json", json.dumps(telem_clean, indent=2, ensure_ascii=False))
        zf.writestr("ui_settings.json", json.dumps(ui_cfg, indent=2, ensure_ascii=False))
        zf.writestr("llama_profile.json", json.dumps(profile_cfg, indent=2, ensure_ascii=False))

        target_logs_dir = logs_dir if logs_dir is not None else (cfg.repo_root / "logs")
        if target_logs_dir.is_dir():
            candidates: list[tuple[float, Path]] = []
            try:
                for p in target_logs_dir.iterdir():
                    if not p.is_file():
                        continue
                    if p.suffix.lower() not in (".log", ".txt"):
                        continue
                    low_name = p.name.lower()
                    if any(part in low_name for part in _SENSITIVE_LOG_NAME_PARTS):
                        continue
                    try:
                        candidates.append((p.stat().st_mtime, p))
                    except OSError:
                        continue
            except OSError:
                candidates = []
            candidates.sort(key=lambda item: item[0], reverse=True)
            for _mtime, log_path in candidates[:_MAX_LOG_FILES]:
                zf.writestr(f"logs/{log_path.name}", _read_tail_sanitized(log_path))

    return buf.getvalue()
