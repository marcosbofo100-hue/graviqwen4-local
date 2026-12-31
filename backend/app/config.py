"""Configuracion central y resolucion de binarios locales del backend."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


REPO_ROOT = Path(__file__).resolve().parents[2]
PROFILE_PATH = REPO_ROOT / "config" / "llama_profile.json"
UI_SETTINGS_PATH = REPO_ROOT / "config" / "ui_settings.json"

DEFAULT_UI_SETTINGS: dict[str, Any] = {
    "theme": "antigravity",
    "mode": "execute",
    "reasoning_effort": "auto",
    "quality_profile": "max_quality",
    "diff_policy": "auto",
    "auto_approve_readonly_cmds": True,
    "auto_yield_gpu": False,
    "auto_learn_memory": True,
    "command_policy": "smart",
    "allowed_command_prefixes": [],
    "keep_original_image": False,
    "sound_enabled": True,
    "dictation_language": "es",
    "auto_refine_voice": True,
    "whisper_model": "small",
    "sidebar_width": 250,
    "chat_width": 440,
    "chat_content_width": "normal",
    "send_shortcut": "enter",
    "terminal_height": 210,
    "sidebar_open": True,
    "terminal_open": True,
    "chat_open": True,
    "editor_shortcuts": {
        "save": "ctrl+s",
        "find": "ctrl+f",
        "replace": "ctrl+h",
        "goto_line": "ctrl+g",
        "quick_open": "ctrl+shift+o",
        "find_in_project": "ctrl+shift+f",
        "toggle_wrap": "alt+z",
    },
}


def load_ui_settings(settings_path: Path = UI_SETTINGS_PATH) -> dict[str, Any]:
    """Lee las preferencias de interfaz desde JSON, creandolo con defaults si no existe."""
    merged = dict(DEFAULT_UI_SETTINGS)
    if settings_path.exists():
        try:
            raw = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if k in DEFAULT_UI_SETTINGS:
                        merged[k] = v
        except (OSError, json.JSONDecodeError):
            pass
    else:
        try:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            settings_path.write_text(
                json.dumps(merged, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass
    return merged


def save_ui_settings(updates: dict[str, Any], settings_path: Path = UI_SETTINGS_PATH) -> dict[str, Any]:
    """Actualiza parcialmente y persiste las preferencias de interfaz en JSON."""
    current = load_ui_settings(settings_path)
    for k, v in updates.items():
        if k in DEFAULT_UI_SETTINGS and v is not None:
            current[k] = v
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps(current, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return current


def load_llama_profile(profile_path: Path = PROFILE_PATH) -> dict[str, Any]:
    """Lee el perfil calibrado de llama-server si existe en disco."""
    if not profile_path.exists():
        return {}
    try:
        return json.loads(profile_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


@lru_cache(maxsize=1)
def resolve_rg_binary() -> str | None:
    """Localiza ripgrep (rg.exe) en PATH o en paquetes WinGet del usuario."""
    found = shutil.which("rg")
    if found:
        return found

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        links_rg = Path(local_app_data) / "Microsoft" / "WinGet" / "Links" / "rg.exe"
        if links_rg.exists():
            return str(links_rg)
        pkg_root = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        if pkg_root.exists():
            for match in pkg_root.glob("BurntSushi.ripgrep*"):
                for exe in match.rglob("rg.exe"):
                    return str(exe)
    return None


@lru_cache(maxsize=1)
def resolve_ffmpeg_binary() -> str | None:
    """Localiza ffmpeg.exe en PATH o en WinGet Links."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        links_ff = Path(local_app_data) / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe"
        if links_ff.exists():
            return str(links_ff)
    return None


@dataclass(frozen=True)
class Settings:
    """Parametros operativos del backend."""

    repo_root: Path
    llama_base_url: str
    db_path: Path
    uploads_dir: Path
    ctx_size: int
    compaction_threshold: float
    max_iterations: int
    default_image_max_px: int
    default_video_max_frames: int
    command_timeout_s: int
    profile: dict[str, Any]
    max_output_tokens: int = 16384
    compaction_max_tokens: int = 81920
    compaction_summary_max_tokens: int = 4096
    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    ui_settings_path: Path = UI_SETTINGS_PATH
    models_dir: Path = Path(r"C:\models")
    llama_api_key: str = ""
    remote_llm_override: bool = False

    @property
    def is_remote_llm(self) -> bool:
        if self.remote_llm_override:
            return True
        try:
            host = (urlparse(self.llama_base_url).hostname or "").strip().lower()
        except ValueError:
            return False
        return bool(host) and host not in ("127.0.0.1", "localhost", "::1", "0.0.0.0")

    @classmethod
    def load(cls) -> Settings:
        profile = load_llama_profile()
        host = profile.get("host", "127.0.0.1")
        port = profile.get("port", 8080)
        default_url = f"http://{host}:{port}"

        db_env = os.environ.get("QWEN4_DB_PATH")
        uploads_env = os.environ.get("QWEN4_UPLOADS_DIR")
        ui_settings_env = os.environ.get("QWEN4_UI_SETTINGS_PATH")
        models_env = os.environ.get("QWEN4_MODELS_DIR")
        return cls(
            repo_root=REPO_ROOT,
            llama_base_url=os.environ.get("QWEN4_LLAMA_URL", default_url).rstrip("/"),
            db_path=Path(db_env) if db_env else (REPO_ROOT / "data" / "qwen4_agent.sqlite"),
            uploads_dir=Path(uploads_env) if uploads_env else (REPO_ROOT / "data" / "uploads"),
            ctx_size=int(os.environ.get("QWEN4_CTX_SIZE", profile.get("ctx_size", 65536))),
            compaction_threshold=float(os.environ.get("QWEN4_COMPACTION_THRESHOLD", "0.75")),
            max_iterations=int(os.environ.get("QWEN4_MAX_ITERATIONS", "250")),
            default_image_max_px=int(os.environ.get("QWEN4_IMAGE_MAX_PX", "1280")),
            default_video_max_frames=int(os.environ.get("QWEN4_VIDEO_MAX_FRAMES", "12")),
            command_timeout_s=int(os.environ.get("QWEN4_COMMAND_TIMEOUT_S", "60")),
            profile=profile,
            max_output_tokens=int(os.environ.get("QWEN4_MAX_OUTPUT_TOKENS", "16384")),
            compaction_max_tokens=int(os.environ.get("QWEN4_COMPACTION_MAX_TOKENS", "81920")),
            compaction_summary_max_tokens=int(os.environ.get("QWEN4_COMPACTION_SUMMARY_MAX_TOKENS", "4096")),
            whisper_model=os.environ.get("QWEN4_WHISPER_MODEL", "small"),
            whisper_device=os.environ.get("QWEN4_WHISPER_DEVICE", "cpu"),
            whisper_compute_type=os.environ.get("QWEN4_WHISPER_COMPUTE_TYPE", "int8"),
            ui_settings_path=Path(ui_settings_env) if ui_settings_env else UI_SETTINGS_PATH,
            models_dir=Path(models_env) if models_env else Path(r"C:\models"),
            llama_api_key=os.environ.get("QWEN4_LLM_API_KEY", "").strip(),
            remote_llm_override=os.environ.get("QWEN4_REMOTE_LLM", "").strip().lower() in ("1", "true", "yes"),
        )
