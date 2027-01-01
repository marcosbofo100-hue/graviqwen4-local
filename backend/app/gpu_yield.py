"""Gestor de cesion automatica de GPU (Auto-Yield) y deteccion de cargas IA locales.

Permite liberar VRAM/RAM del motor LLM activo (Basalt via POST /v1/unload + /v1/load,
o llama-server via stop/start limpio) antes de ejecutar comandos pesados de IA/GPU
(ComfyUI, PyTorch, Diffusers, Whisper, TTS, upscaling, etc.) y restaurar el LLM al
terminar, verificando el estado real del hardware con NVML / nvidia-smi.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

import httpx
import psutil

from .llm_client import LlamaClient
from .workspace import WorkspaceSecurityError, resolve_safe_path

EmitCallback = Callable[[dict[str, Any]], Awaitable[None]]

# Comandos que nunca requieren descargar el LLM (salvo declaracion explicita needs_gpu=True).
_NON_GPU_CMD_RE = re.compile(
    r"(?:^|\s)(?:--help|-h|--version|-V|--dry-run|--validate|--check|--status|--list|py_compile)\b"
    r"|(?:^|\s)(?:-m\s+(?:pytest|unittest|mypy|ruff|flake8|black|pip|compileall)|uv\s+run\s+(?:--[^\s]+\s+)*(?:pytest|ruff|mypy))\b"
    r"|^\s*(?:git|npm|pnpm|yarn|npx|tsc|vite|vitest|jest|pytest|ruff|mypy|flake8|black|"
    r"ls|dir|pwd|cd|echo|type|cat|where|which|Get-ChildItem|Get-Content|"
    r"Select-String|Test-Path|Resolve-Path|pip\s+list|pip\s+show)\b",
    re.IGNORECASE,
)


def _is_test_script_path(path: Path) -> bool:
    """Identifica scripts de pruebas unitarias (mocks/fixtures) que no deben disparar Auto-Yield."""
    parts = {p.lower() for p in path.parts}
    if parts & {"tests", "__tests__", "test"}:
        return True
    name = path.name.lower()
    return name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"

# Patrones fuertes en la linea de comando que indican uso de GPU / IA local.
_GPU_CMD_PATTERNS = re.compile(
    r"(?:"
    r"comfy(?:ui|_autopilot|_client|_runner)|"
    r"generate_(?:video|music|foley|voice|image|audio|scene|keyframes?)|"
    r"upscale_video|realesrgan|real-esrgan|esrgan|"
    r"diffusers|stable[_-]?diffusion|flux|wan2|ltx[-_]?2|acestep|mmaudio|"
    r"ollama\s+run|vllm|faster[_-]?whisper|"
    r"ffmpeg[^\n]*(?:-hwaccel\s+cuda|h264_nvenc|hevc_nvenc|av1_nvenc)"
    r")",
    re.IGNORECASE,
)

# Marcadores fuertes dentro de archivos .py que indican carga de modelos IA/GPU.
_PY_STRONG_GPU_MARKERS = re.compile(
    r"(?:"
    r"\bimport\s+torch\b|\bfrom\s+torch\b|\btorch\.cuda\b|"
    r"\bimport\s+diffusers\b|\bfrom\s+diffusers\b|"
    r"\bComfyClient\b|\bcomfy_client\b|127\.0\.0\.1:8188|:8188/|"
    r"\bfaster_whisper\b|\bctranslate2\b|\bimport\s+whisper\b|"
    r"\bultralytics\b|\brealesrgan\b|\bbasicsr\b|\btriton\b|"
    r"\bbitsandbytes\b|\baccelerate\b|\bonnxruntime_gpu\b|\bCUDAExecutionProvider\b|"
    r"\bimport\s+cupy\b|\bimport\s+jax\b"
    r")",
    re.IGNORECASE,
)

# Marcadores secundarios (p. ej. transformers + cuda/AutoModel).
_PY_SECONDARY_AI_RE = re.compile(r"\bfrom\s+transformers\b|\bimport\s+transformers\b", re.IGNORECASE)
_PY_SECONDARY_CUDA_RE = re.compile(r"\bcuda\b|AutoModel|StableDiffusion|device_map", re.IGNORECASE)

# Imports locales de 1 salto para wrappers CLI ligeros (ej. scripts/comfy_autopilot.py -> src.autopilot.comfy_client).
_PY_LOCAL_IMPORT_RE = re.compile(
    r"^\s*(?:from\s+([a-zA-Z_][a-zA-Z0-9_.]*)\s+import|import\s+([a-zA-Z_][a-zA-Z0-9_.]*))",
    re.MULTILINE,
)

# Patrones en stderr/stdout que delatan un CUDA OOM real por falta de VRAM.
_CUDA_OOM_RE = re.compile(
    r"(?:"
    r"CUDA\s+out\s+of\s+memory|"
    r"HIP\s+out\s+of\s+memory|"
    r"torch(?:\.cuda)?\.OutOfMemoryError|"
    r"OutOfMemoryError:\s*(?:CUDA|HIP)|"
    r"CUBLAS_STATUS_ALLOC_FAILED|"
    r"cudaErrorMemoryAllocation|"
    r"cuMemAlloc\s+failed|"
    r"CUDA\s+error:\s*out\s+of\s+memory|"
    r"Allocation\s+on\s+device\s+\d+\s+would\s+exceed\s+allowed\s+memory|"
    r"not\s+enough\s+VRAM|"
    r"out\s+of\s+video\s+memory"
    r")",
    re.IGNORECASE,
)

# Procesos de sistema/escritorio Windows que no son cargas de computo IA.
_IGNORED_GPU_PROCESS_NAMES = frozenset(
    {
        "dwm.exe",
        "csrss.exe",
        "explorer.exe",
        "shellexperiencehost.exe",
        "searchhost.exe",
        "startmenuexperiencehost.exe",
        "textinputhost.exe",
        "widgets.exe",
        "msedge.exe",
        "msedgewebview2.exe",
        "chrome.exe",
        "brave.exe",
        "firefox.exe",
        "code.exe",
        "antigravity ide.exe",
        "ms-teams.exe",
        "windowsterminal.exe",
        "conhost.exe",
        "nvidia overlay.exe",
        "nvcontainer.exe",
        "comfy desktop.exe",
        "snippingtool.exe",
        "mstsc.exe",
        "applicationframehost.exe",
        "shellhost.exe",
        "systemsettings.exe",
        "crossdeviceresume.exe",
        "microsoft.notes.exe",
        "phoneexperiencehost.exe",
        "yourphoneappproxyhost.exe",
        "vgtray.exe",
    }
)


def _check_comfyui_queue_and_free(comfy_url: str = "http://127.0.0.1:8188", *, free_if_idle: bool = False) -> dict[str, Any]:
    """Consulta ComfyUI local (si existe): detecta trabajos en cola y opcionalmente libera modelos cacheados en VRAM."""
    base = comfy_url.rstrip("/")
    try:
        r = httpx.get(f"{base}/queue", timeout=2.0)
        if r.status_code != 200:
            return {"online": False, "busy": False, "freed": False}
        data = r.json()
        running = data.get("queue_running") or []
        pending = data.get("queue_pending") or []
        busy = bool(running or pending)
        freed = False
        if not busy and free_if_idle:
            try:
                fr = httpx.post(
                    f"{base}/free",
                    json={"unload_models": True, "free_memory": True},
                    timeout=5.0,
                )
                freed = fr.status_code == 200
            except httpx.HTTPError:
                freed = False
        return {"online": True, "busy": busy, "running": len(running), "pending": len(pending), "freed": freed}
    except (httpx.HTTPError, ValueError):
        return {"online": False, "busy": False, "freed": False}


@dataclass
class GpuDetectionResult:
    needs_gpu: bool
    reason: str
    matched_script: str | None = None


def detect_cuda_oom_in_output(stdout: str, stderr: str) -> bool:
    """Detecta si la salida de un comando fallo por falta de VRAM/CUDA OOM."""
    combined = f"{stderr or ''}\n{stdout or ''}"
    return bool(_CUDA_OOM_RE.search(combined))


def _extract_python_scripts(command: str) -> list[str]:
    """Extrae rutas .py mencionadas en un comando PowerShell/shell."""
    candidates: list[str] = []
    # Regex directa que tolera comillas simples, dobles y rutas Windows con backslash.
    for m in re.finditer(r"""['"]?([^\s'"`;&|]+\.py)['"]?""", command, re.IGNORECASE):
        raw = m.group(1).strip().strip("'\"")
        if raw and raw not in candidates:
            candidates.append(raw)
    try:
        for tok in shlex.split(command, posix=False):
            clean = tok.strip().strip("'\"")
            if clean.lower().endswith(".py") and clean not in candidates:
                candidates.append(clean)
    except ValueError:
        pass
    return candidates[:4]


def _resolve_local_module_path(project_root: Path, mod_name: str) -> Path | None:
    parts = [p for p in mod_name.split(".") if p]
    if not parts:
        return None
    rel_file = Path(*parts).with_suffix(".py")
    rel_pkg = Path(*parts) / "__init__.py"
    for rel in (rel_file, rel_pkg):
        try:
            candidate = resolve_safe_path(project_root, rel.as_posix())
            if candidate.exists() and candidate.is_file():
                return candidate
        except WorkspaceSecurityError:
            continue
    return None


def _file_has_gpu_markers(path: Path, max_bytes: int = 65536) -> bool:
    try:
        raw = path.read_bytes()[:max_bytes]
        text = raw.decode("utf-8", errors="ignore")
    except OSError:
        return False
    if _PY_STRONG_GPU_MARKERS.search(text):
        return True
    if _PY_SECONDARY_AI_RE.search(text) and _PY_SECONDARY_CUDA_RE.search(text):
        return True
    return False


def _inspect_python_script_for_gpu(script_path: Path, project_root: Path) -> bool:
    """Inspecciona estaticamente un .py (y 1 salto de imports locales) en < 5 ms."""
    if _file_has_gpu_markers(script_path):
        return True
    try:
        head = script_path.read_bytes()[:32768].decode("utf-8", errors="ignore")
    except OSError:
        return False
    checked = 0
    for m in _PY_LOCAL_IMPORT_RE.finditer(head):
        mod = (m.group(1) or m.group(2) or "").strip()
        if not mod:
            continue
        mod_path = _resolve_local_module_path(project_root, mod)
        if mod_path is None or mod_path == script_path:
            continue
        checked += 1
        if _file_has_gpu_markers(mod_path, max_bytes=32768):
            return True
        if checked >= 8:
            break
    return False


def detect_command_needs_gpu(
    command: str,
    project_root: Path,
    cwd_rel: str = ".",
    *,
    explicit_needs_gpu: bool | None = None,
) -> GpuDetectionResult:
    """Politica 0% falsos positivos: nunca pre-descarga el LLM por heuristicas de texto o imports.

    La cesion de GPU se dispara unicamente de forma determinista:
    1) Reactiva en tools.py si un comando falla con CUDA OOM real (reintento automatico), o
    2) Monitor de cola nativa de ComfyUI (GET /queue con trabajos activos), o
    3) Manualmente por el usuario / Broker (POST /gpu/yield).
    """
    _ = (command, project_root, cwd_rel)
    if explicit_needs_gpu is False:
        return GpuDetectionResult(False, "explicitly_disabled")
    return GpuDetectionResult(False, "reactive_oom_only")


def query_gpu_vram_realtime() -> dict[str, Any]:
    """Consulta VRAM en tiempo real (sin cache) via NVML con fallback nvidia-smi."""
    try:
        import pynvml

        pynvml.nvmlInit()
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        info = pynvml.nvmlDeviceGetMemoryInfo(handle)
        mib = 1024 * 1024
        return {
            "gpu_available": True,
            "vram_used_mib": int(info.used // mib),
            "vram_free_mib": int(info.free // mib),
            "vram_total_mib": int(info.total // mib),
        }
    except Exception:
        pass

    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=memory.used,memory.free,memory.total",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=5,
        ).strip()
        if out:
            used, free, total = [int(x.strip()) for x in out.splitlines()[0].split(",")]
            return {
                "gpu_available": True,
                "vram_used_mib": used,
                "vram_free_mib": free,
                "vram_total_mib": total,
            }
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        pass

    return {
        "gpu_available": False,
        "vram_used_mib": 0,
        "vram_free_mib": 0,
        "vram_total_mib": 0,
    }


def query_gpu_compute_apps() -> list[dict[str, Any]]:
    """Lista procesos CUDA activos en la GPU con su PID, nombre y VRAM en MiB."""
    apps: list[dict[str, Any]] = []
    try:
        import pynvml

        pynvml.nvmlInit()
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        procs = pynvml.nvmlDeviceGetComputeRunningProcesses(handle)
        mib = 1024 * 1024
        for p in procs:
            pid = int(p.pid)
            used_mib = int((p.usedGpuMemory or 0) // mib) if p.usedGpuMemory and p.usedGpuMemory < (1 << 60) else 0
            name = ""
            try:
                name = psutil.Process(pid).name()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                name = f"pid:{pid}"
            apps.append({"pid": pid, "name": name, "used_mib": used_mib})
        return apps
    except Exception:
        pass

    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,process_name,used_memory",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=5,
        ).strip()
        for line in out.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 3:
                continue
            try:
                pid = int(parts[0])
            except ValueError:
                continue
            pname = Path(parts[1]).name if parts[1] else f"pid:{pid}"
            try:
                used_mib = int(float(parts[2]))
            except ValueError:
                used_mib = 0
            apps.append({"pid": pid, "name": pname, "used_mib": used_mib})
    except (OSError, subprocess.SubprocessError):
        pass

    return apps


def find_active_external_cuda_apps(
    *,
    ignore_pids: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Devuelve procesos CUDA externos vivos en la GPU, soportando Windows WDDM ([N/A] -> used_mib=0).

    Excluye apps de sistema/escritorio (_IGNORED_GPU_PROCESS_NAMES) y al propio motor LLM
    (basalt / llama-server). Pensado para usarse junto con un umbral de VRAM libre bajo
    (detect_live_vram_contention) para garantizar 0% falsos positivos.
    """
    ignored = ignore_pids or set()
    active: list[dict[str, Any]] = []
    for app in query_gpu_compute_apps():
        pid = int(app.get("pid") or 0)
        if pid <= 0 or pid in ignored:
            continue
        lname = str(app.get("name") or "").lower()
        if lname in _IGNORED_GPU_PROCESS_NAMES:
            continue
        if any(tok in lname for tok in ("basalt", "llama-server")):
            continue
        if psutil.pid_exists(pid):
            active.append(app)
    return active


def detect_live_vram_contention(
    *,
    free_threshold_mib: int = 512,
    ignore_pids: set[int] | None = None,
) -> dict[str, Any]:
    """Detecta contencion real de VRAM (ej. PyTorch/TTS en Windows WDDM Sysmem Fallback).

    Exige DOBLE evidencia de hardware simultanea para evitar falsos positivos:
      1) VRAM libre real <= free_threshold_mib (default 512 MiB), Y
      2) Al menos un proceso CUDA externo vivo distinto del motor LLM y apps de escritorio.
    """
    vram = query_gpu_vram_realtime()
    if not vram.get("gpu_available"):
        return {"contended": False, "vram": vram, "apps": []}
    free_mib = int(vram.get("vram_free_mib") or 0)
    if free_mib > free_threshold_mib:
        return {"contended": False, "vram": vram, "apps": []}
    apps = find_active_external_cuda_apps(ignore_pids=ignore_pids)
    return {
        "contended": bool(apps),
        "vram": vram,
        "apps": apps,
    }


async def monitor_vram_contention_and_yield(
    *,
    gpu_yield: Any,
    owner: str,
    emit_event: EmitCallback | None = None,
    on_yielded: Callable[[dict[str, Any]], None] | None = None,
    poll_interval_s: float = 1.5,
    consecutive_hits: int = 2,
    free_threshold_mib: int = 512,
) -> dict[str, Any] | None:
    """Vigila en vivo la VRAM durante un comando y cede el LLM si hay contencion CUDA sostenida.

    Espera primero `poll_interval_s` para que comandos cortos (<1.5s) tengan overhead cero.
    Solo actua tras `consecutive_hits` muestras seguidas con VRAM saturada y un proceso CUDA externo.
    """
    hits = 0
    while True:
        await asyncio.sleep(poll_interval_s)
        if getattr(gpu_yield, "state", None) != "active":
            return None
        probe = await asyncio.to_thread(
            detect_live_vram_contention,
            free_threshold_mib=free_threshold_mib,
        )
        if probe.get("contended"):
            hits += 1
        else:
            hits = 0
            continue
        if hits < consecutive_hits:
            continue

        apps = probe.get("apps") or []
        vram = probe.get("vram") or {}
        app_names = ", ".join(sorted({str(a.get("name") or f"pid:{a.get('pid')}") for a in apps[:3]})) or "cuda"
        free_mib = int(vram.get("vram_free_mib") or 0)
        yield_res = await gpu_yield.yield_gpu(
            owner=owner,
            reason="vram_contention_live",
            manual=False,
            emit_event=emit_event,
        )
        info = {
            "yielded": bool(yield_res.get("ok")),
            "apps": apps,
            "app_names": app_names,
            "vram_free_mib": free_mib,
            "error": yield_res.get("error"),
        }
        if on_yielded is not None:
            try:
                on_yielded(info)
            except Exception:
                pass
        return info


def find_external_gpu_compute_apps(
    *,
    ignore_pids: set[int] | None = None,
    min_vram_mib: int = 256,
) -> list[dict[str, Any]]:
    """Devuelve procesos CUDA externos que siguen reteniendo VRAM significativa."""
    ignored = ignore_pids or set()
    active: list[dict[str, Any]] = []
    for app in query_gpu_compute_apps():
        pid = int(app.get("pid") or 0)
        if pid in ignored:
            continue
        lname = str(app.get("name") or "").lower()
        if lname in _IGNORED_GPU_PROCESS_NAMES:
            continue
        # Ignorar el propio servidor LLM si aun aparece con poca memoria residual
        if any(tok in lname for tok in ("basalt", "llama-server")):
            continue
        used = int(app.get("used_mib") or 0)
        # En Windows WDDM nvidia-smi devuelve [N/A] (used=0) para todas las apps de escritorio;
        # solo contamos procesos con VRAM real reportada >= min_vram_mib.
        if used >= min_vram_mib and pid > 0 and psutil.pid_exists(pid):
            active.append(app)
    return active


def _find_llama_processes_for_port(port: int) -> list[psutil.Process]:
    found: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            cmd = " ".join(proc.info.get("cmdline") or [])
            if "llama-server" not in pname and "llama-server" not in cmd.lower():
                continue
            if f"--port {port}" in cmd or f"--port={port}" in cmd:
                found.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return found


def _stop_llama_server_for_port(port: int) -> list[int]:
    procs = _find_llama_processes_for_port(port)
    pids = [p.pid for p in procs]
    for proc in procs:
        try:
            children = proc.children(recursive=True)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            children = []
        try:
            proc.terminate()
        except psutil.NoSuchProcess:
            continue
        _gone, alive = psutil.wait_procs([proc, *children], timeout=8.0)
        for p in alive:
            try:
                p.kill()
            except psutil.NoSuchProcess:
                pass
    return pids


def _start_llama_server_from_profile(profile_path: Path, repo_root: Path, port: int) -> int:
    profile: dict[str, Any] = {}
    if profile_path.exists():
        try:
            profile = json.loads(profile_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            profile = {}

    llama_exe = Path(str(profile.get("llama_server_exe") or r"C:\tools\llama.cpp\llama-server.exe"))
    model_path = str(profile.get("model_path") or "")
    if not llama_exe.exists():
        raise RuntimeError(f"No existe llama-server en {llama_exe}")
    if not model_path or not Path(model_path).exists():
        raise RuntimeError(f"No existe el modelo GGUF en {model_path or '<sin definir>'}")

    host = str(profile.get("host") or "127.0.0.1")
    eff_port = int(profile.get("port") or port)
    ctx = int(profile.get("ctx_size") or 65536)
    threads = int(profile.get("threads") or 6)
    n_cpu_moe = int(profile.get("n_cpu_moe") or 0)
    load_mode = str(profile.get("load_mode") or ("none" if n_cpu_moe > 0 else "mmap"))
    ctk = str(profile.get("cache_type_k") or "q8_0")
    ctv = str(profile.get("cache_type_v") or "q8_0")
    mmproj = profile.get("mmproj_path") if profile.get("enable_vision", True) else None

    cmd = [
        str(llama_exe),
        "-m",
        model_path,
        "-c",
        str(ctx),
        "-np",
        "1",
        "-ngl",
        "99",
        "--threads",
        str(threads),
        "--load-mode",
        load_mode,
        "--flash-attn",
        "on",
        "-ctk",
        ctk,
        "-ctv",
        ctv,
        "--jinja",
        "--reasoning-format",
        "deepseek",
        "--no-webui",
        "--metrics",
        "--host",
        host,
        "--port",
        str(eff_port),
    ]
    if load_mode == "mmap":
        cmd.extend(["--lazy-mode", "on"])
    if mmproj and Path(str(mmproj)).exists():
        cmd.extend(["--mmproj", str(mmproj), "--image-min-tokens", "1024"])
    else:
        cmd.extend(["--cache-reuse", "256"])
    if n_cpu_moe > 0:
        cmd.extend(["--n-cpu-moe", str(n_cpu_moe), "-ot", "per_layer_token_embd=CPU"])
    if profile.get("mtp_enabled"):
        cmd.extend(["--spec-type", "draft-mtp", "--spec-draft-n-max", str(int(profile.get("spec_draft_n_max") or 3))])

    log_path = repo_root / "data" / "llama_server.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    log_f = log_path.open("ab")
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=subprocess.STDOUT,
            **popen_kwargs,
        )
    finally:
        log_f.close()
    return proc.pid


class GpuYieldManager:
    """Coordina la cesion temporal y restauracion del motor LLM (Basalt o llama-server)."""

    def __init__(
        self,
        *,
        llama_client: LlamaClient,
        profile_path: Path,
        repo_root: Path,
        vram_clear_max_used_mib: int = 4500,
        auto_restore_cooldown_s: float = 12.0,
        is_remote: bool = False,
    ) -> None:
        self.llama = llama_client
        self.profile_path = profile_path
        self.repo_root = repo_root
        self.vram_clear_max_used_mib = vram_clear_max_used_mib
        self.auto_restore_cooldown_s = max(0.0, float(auto_restore_cooldown_s))
        self.is_remote = is_remote

        self._lock = asyncio.Lock()
        self.state: str = "active"  # active | unloading | yielded | waiting_gpu | reloading
        self.owner: str | None = None
        self.reason: str | None = None
        self.manual: bool = False
        self.previous_engine: str | None = None  # basalt | llama.cpp
        self.yielded_at: float | None = None
        self.last_error: str | None = None
        self.external_apps: list[dict[str, Any]] = []
        self._active_leases: int = 0
        self._idle_since: float | None = None
        self._comfy_monitor_task: asyncio.Task[Any] | None = None
        self.comfy_url: str = os.environ.get("QWEN4_COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")

    @property
    def _llm_port(self) -> int:
        parsed = urlparse(self.llama.base_url)
        return int(parsed.port or 8080)

    def _llm_headers(self, *, json_body: bool = False) -> dict[str, str]:
        h: dict[str, str] = {}
        if json_body:
            h["Content-Type"] = "application/json"
        key = str(getattr(self.llama, "api_key", "") or "").strip()
        if key:
            h["Authorization"] = f"Bearer {key}"
        return h

    def status(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "owner": self.owner,
            "reason": self.reason,
            "manual": self.manual,
            "previous_engine": self.previous_engine,
            "yielded_at": self.yielded_at,
            "active_leases": self._active_leases,
            "external_apps": list(self.external_apps),
            "last_error": self.last_error,
            "is_remote": self.is_remote,
        }

    async def _probe_engine(self) -> tuple[str | None, bool, dict[str, Any]]:
        """Detecta motor activo ('basalt' | 'llama.cpp' | None), si esta cargado y detalles /health."""
        health = await self.llama.health()
        details = health.get("details") if isinstance(health.get("details"), dict) else {}
        svc = str(details.get("service") or "").lower()
        if svc == "basalt":
            return "basalt", bool(health.get("online")), details

        # Probar directamente /v1/status de Basalt por si /health devolvio 503 al estar descargado/cargando.
        try:
            async with httpx.AsyncClient(timeout=2.5) as client:
                r = await client.get(f"{self.llama.base_url}/v1/status", headers=self._llm_headers())
                if r.status_code == 200:
                    data = r.json()
                    if isinstance(data, dict) and ("loaded" in data or "model" in data or "vram" in data):
                        return "basalt", bool(data.get("loaded", False)), data
        except (httpx.HTTPError, ValueError):
            pass

        if bool(health.get("online")):
            return "llama.cpp", True, details

        procs = await asyncio.to_thread(_find_llama_processes_for_port, self._llm_port)
        if procs:
            return "llama.cpp", True, details

        return None, False, details

    async def _emit(self, emit_event: EmitCallback | None, payload: dict[str, Any]) -> None:
        if emit_event is None:
            return
        try:
            await emit_event(payload)
        except Exception:
            pass

    async def _wait_vram_released(self, timeout_s: float = 15.0) -> dict[str, Any]:
        """Espera a que la VRAM baje tras descargar Basalt o parar llama-server."""
        deadline = time.monotonic() + timeout_s
        snap = await asyncio.to_thread(query_gpu_vram_realtime)
        if not snap.get("gpu_available"):
            return snap
        while time.monotonic() < deadline:
            if int(snap.get("vram_used_mib") or 0) <= self.vram_clear_max_used_mib:
                return snap
            await asyncio.sleep(0.4)
            snap = await asyncio.to_thread(query_gpu_vram_realtime)
        return snap

    async def yield_gpu(
        self,
        *,
        owner: str,
        reason: str = "",
        manual: bool = False,
        emit_event: EmitCallback | None = None,
    ) -> dict[str, Any]:
        """Libera VRAM y RAM del motor LLM activo antes de ejecutar carga GPU externa."""
        if self.is_remote:
            return {"ok": False, "error": "Motor LLM remoto: gestiona la GPU desde el equipo servidor.", **self.status()}
        async with self._lock:
            self.last_error = None
            if self.state == "yielded":
                if manual:
                    self.manual = True
                else:
                    self._active_leases += 1
                self.owner = owner or self.owner
                if reason:
                    self.reason = reason
                return {"ok": True, "already_yielded": True, **self.status()}

            engine, is_loaded, _details = await self._probe_engine()
            if engine is None:
                # Ningun motor activo: permitir ejecutar igual y recordar que no habia nada que restaurar.
                self.state = "yielded"
                self.owner = owner
                self.reason = reason or "Motor LLM no detectado"
                self.manual = manual
                self.previous_engine = None
                self.yielded_at = time.time()
                if not manual:
                    self._active_leases += 1
                return {"ok": True, "action": "noop_no_engine", **self.status()}

            self.previous_engine = engine
            self.state = "unloading"
            self.owner = owner
            self.reason = reason
            await self._emit(
                emit_event,
                {
                    "type": "gpu_yield_status",
                    "gpu_yield": self.status(),
                    "message": f"Liberando GPU ({engine}) para {owner}...",
                },
            )

            # Esperar brevemente si hay una inferencia terminando en el motor.
            wait_idle_until = time.monotonic() + 15.0
            while time.monotonic() < wait_idle_until:
                slots = await self.llama.slots_status()
                if not slots.get("is_processing"):
                    break
                await asyncio.sleep(0.35)

            action = "unloaded"
            if engine == "basalt":
                if is_loaded:
                    unloaded = False
                    last_detail = ""
                    deadline = time.monotonic() + 20.0
                    async with httpx.AsyncClient(timeout=30.0) as client:
                        while time.monotonic() < deadline:
                            try:
                                r = await client.post(
                                    f"{self.llama.base_url}/v1/unload",
                                    json={},
                                    headers=self._llm_headers(json_body=True),
                                )
                                if r.status_code in (200, 204):
                                    unloaded = True
                                    break
                                if r.status_code == 409:
                                    # Motor momentaneamente ocupado
                                    last_detail = r.text[:200]
                                    await asyncio.sleep(0.5)
                                    continue
                                if r.status_code in (503, 400) and "not loaded" in r.text.lower():
                                    unloaded = True
                                    break
                                last_detail = f"HTTP {r.status_code}: {r.text[:200]}"
                                break
                            except httpx.HTTPError as exc:
                                last_detail = str(exc)
                                break
                    if not unloaded:
                        self.state = "active"
                        self.last_error = f"No se pudo descargar Basalt (/v1/unload): {last_detail}"
                        return {"ok": False, "error": self.last_error, **self.status()}
                else:
                    action = "already_unloaded"
            else:
                # Motor llama.cpp: parar el proceso limpiamente por puerto.
                stopped_pids = await asyncio.to_thread(_stop_llama_server_for_port, self._llm_port)
                action = f"stopped_llama:{stopped_pids}"

            vram_snap = await self._wait_vram_released(timeout_s=15.0)
            self.state = "yielded"
            self.manual = manual
            self.yielded_at = time.time()
            self._idle_since = None
            if not manual:
                self._active_leases += 1

            await self._emit(
                emit_event,
                {
                    "type": "gpu_yield_status",
                    "gpu_yield": self.status(),
                    "vram": vram_snap,
                    "message": (
                        f"GPU libre ({vram_snap.get('vram_free_mib', 0)} MiB libres). "
                        f"Ejecutando carga externa ({owner})..."
                    ),
                },
            )
            return {"ok": True, "action": action, "vram": vram_snap, **self.status()}

    async def _wait_external_gpu_clear(
        self,
        *,
        max_wait_s: float = 300.0,
        emit_event: EmitCallback | None = None,
    ) -> dict[str, Any]:
        """Espera a que procesos CUDA externos (ej. ComfyUI) liberen la GPU antes de recargar el LLM."""
        deadline = time.monotonic() + max_wait_s
        last_notify = 0.0
        comfy_free_attempted = False
        while True:
            ext_apps = await asyncio.to_thread(find_external_gpu_compute_apps)
            vram_snap = await asyncio.to_thread(query_gpu_vram_realtime)
            self.external_apps = ext_apps
            vram_used = int(vram_snap.get("vram_used_mib") or 0)
            vram_high = bool(vram_snap.get("gpu_available")) and vram_used > self.vram_clear_max_used_mib

            # Si ComfyUI Desktop sigue abierto en :8188, verificar su cola real y pedir /free si ya quedo ocioso
            # para que libere modelos cacheados y devuelva los ~15 GiB completos antes de recargar el LLM.
            comfy_info = await asyncio.to_thread(
                _check_comfyui_queue_and_free,
                self.comfy_url,
                free_if_idle=(not comfy_free_attempted),
            )
            if comfy_info.get("freed"):
                comfy_free_attempted = True
                await asyncio.sleep(1.0)
                vram_snap = await asyncio.to_thread(query_gpu_vram_realtime)
                vram_used = int(vram_snap.get("vram_used_mib") or 0)
                vram_high = bool(vram_snap.get("gpu_available")) and vram_used > self.vram_clear_max_used_mib

            comfy_busy = bool(comfy_info.get("busy"))
            gpu_ok = (not comfy_busy) and (
                (not vram_snap.get("gpu_available")) or (not ext_apps and not vram_high)
            )
            if gpu_ok:
                return vram_snap
            if time.monotonic() >= deadline:
                return vram_snap

            now = time.monotonic()
            if now - last_notify >= 4.0:
                last_notify = now
                if comfy_busy:
                    label = f"ComfyUI ejecutando ({comfy_info.get('running', 0)} en curso, {comfy_info.get('pending', 0)} en cola)"
                else:
                    label = ", ".join(f"{a['name']}({a['used_mib']}MiB)" for a in ext_apps[:3]) or f"{vram_used} MiB en uso"
                await self._emit(
                    emit_event,
                    {
                        "type": "gpu_yield_status",
                        "gpu_yield": self.status(),
                        "vram": vram_snap,
                        "message": f"Esperando a que la GPU quede libre ({label})...",
                    },
                )
            await asyncio.sleep(1.0)

    async def restore_gpu(
        self,
        *,
        wait_for_external_gpu: bool = True,
        max_wait_gpu_s: float = 300.0,
        force: bool = False,
        emit_event: EmitCallback | None = None,
    ) -> dict[str, Any]:
        """Restaura el motor LLM (Basalt /v1/load o llama-server) tras confirmar GPU libre."""
        if self.is_remote:
            return {"ok": False, "error": "Motor LLM remoto: gestiona la GPU desde el equipo servidor.", **self.status()}
        async with self._lock:
            self.last_error = None
            if not force:
                if self._active_leases > 0:
                    self._active_leases -= 1
                if self._active_leases > 0:
                    return {"ok": True, "still_yielded": True, **self.status()}
                if self.manual:
                    # El usuario pidio pausa manual: no recargar automaticamente tras un comando.
                    return {"ok": True, "still_yielded_manual": True, **self.status()}
            else:
                self._active_leases = 0
                self.manual = False

            target_engine = self.previous_engine
            if target_engine is None:
                detected, is_loaded, _details = await self._probe_engine()
                if detected == "basalt" and not is_loaded:
                    target_engine = "basalt"
                elif detected is None and force:
                    # Restauracion manual solicitada cuando no recordabamos el motor.
                    target_engine = "llama.cpp" if self.profile_path.exists() else None
                else:
                    self.state = "active"
                    self.owner = None
                    self.reason = None
                    self.yielded_at = None
                    self.external_apps = []
                    return {"ok": True, "action": "noop", **self.status()}

            if wait_for_external_gpu:
                self.state = "waiting_gpu"
                await self._wait_external_gpu_clear(max_wait_s=max_wait_gpu_s, emit_event=emit_event)

            self.state = "reloading"
            self.external_apps = []
            await self._emit(
                emit_event,
                {
                    "type": "gpu_yield_status",
                    "gpu_yield": self.status(),
                    "message": f"Recargando modelo LLM ({target_engine})...",
                },
            )

            ok = False
            err_msg = ""
            if target_engine == "basalt":
                try:
                    async with httpx.AsyncClient(timeout=120.0) as client:
                        r = await client.post(
                            f"{self.llama.base_url}/v1/load",
                            json={},
                            headers=self._llm_headers(json_body=True),
                        )
                        if r.status_code in (200, 202, 204):
                            ok = True
                        else:
                            err_msg = f"HTTP {r.status_code}: {r.text[:250]}"
                except httpx.HTTPError as exc:
                    err_msg = str(exc)

                if ok:
                    deadline = time.monotonic() + 90.0
                    ready = False
                    while time.monotonic() < deadline:
                        h = await self.llama.health()
                        if h.get("online"):
                            ready = True
                            break
                        await asyncio.sleep(0.8)
                    if not ready:
                        ok = False
                        err_msg = "Basalt no respondio listo tras /v1/load en 90s."
            elif target_engine == "llama.cpp":
                try:
                    existing = await asyncio.to_thread(_find_llama_processes_for_port, self._llm_port)
                    if not existing:
                        await asyncio.to_thread(
                            _start_llama_server_from_profile,
                            self.profile_path,
                            self.repo_root,
                            self._llm_port,
                        )
                    deadline = time.monotonic() + 90.0
                    ready = False
                    while time.monotonic() < deadline:
                        h = await self.llama.health()
                        if h.get("online"):
                            ready = True
                            break
                        await asyncio.sleep(1.0)
                    if ready:
                        ok = True
                    else:
                        err_msg = "llama-server no respondio /health tras reiniciar en 90s."
                except Exception as exc:
                    err_msg = str(exc)

            if not ok:
                self.state = "yielded"
                self.last_error = err_msg or "Error restaurando el motor LLM"
                await self._emit(
                    emit_event,
                    {
                        "type": "gpu_yield_status",
                        "gpu_yield": self.status(),
                        "message": f"No se pudo recargar {target_engine}: {self.last_error}",
                    },
                )
                return {"ok": False, "error": self.last_error, **self.status()}

            self.state = "active"
            self.owner = None
            self.reason = None
            self.manual = False
            self.yielded_at = None
            self.last_error = None
            self._idle_since = None
            await self._emit(
                emit_event,
                {
                    "type": "gpu_yield_status",
                    "gpu_yield": self.status(),
                    "message": f"Motor LLM ({target_engine}) listo nuevamente.",
                },
            )
            return {"ok": True, "engine": target_engine, **self.status()}

    async def ensure_ready_for_inference(
        self,
        *,
        emit_event: EmitCallback | None = None,
    ) -> dict[str, Any]:
        """Garantiza que el LLM este cargado antes de iniciar inferencia (auto-restaura si estaba cedido)."""
        if self.state == "active":
            return {"ok": True, "state": "active"}
        # Si fue pausado manualmente o quedo en yielded/waiting_gpu, restaurar de forma transparente.
        return await self.restore_gpu(
            wait_for_external_gpu=True,
            max_wait_gpu_s=120.0,
            force=True,
            emit_event=emit_event,
        )

    async def poll_comfyui_once(
        self,
        *,
        is_enabled: Callable[[], bool],
        is_llm_busy: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Monitor bidireccional:
        - Si state=='active': consulta GET /queue de ComfyUI y cede la GPU si hay cola activa y el LLM esta libre.
        - Si state=='yielded' (cesion automatica, manual=False): vigila si ComfyUI termino/cerro y la GPU
          quedo libre de forma sostenida durante `auto_restore_cooldown_s` (default 12s) para recargar el LLM
          automaticamente sin thrashing entre renders consecutivos.
        """
        if self.is_remote or not is_enabled():
            self._idle_since = None
            return {"online": False, "yielded": False, "restored": False, "skipped": "disabled"}

        if self.state == "yielded":
            if self.manual:
                self._idle_since = None
                return {"online": False, "yielded": False, "restored": False, "skipped": "manual_yield"}
            if is_llm_busy is not None and is_llm_busy():
                # Hay un turno/comando del agente en curso: no interferir con comandos GPU encadenados.
                self._idle_since = None
                return {"online": False, "yielded": False, "restored": False, "deferred": "agent_active"}

            comfy_online = False
            comfy_busy = False
            try:
                async with httpx.AsyncClient(timeout=0.8) as client:
                    r = await client.get(f"{self.comfy_url}/queue")
                    if r.status_code == 200:
                        data = r.json()
                        comfy_online = True
                        running = data.get("queue_running") or []
                        pending = data.get("queue_pending") or []
                        comfy_busy = bool(running or pending)
            except (httpx.HTTPError, ValueError):
                comfy_online = False

            if comfy_busy:
                self._idle_since = None
                return {"online": True, "busy": True, "yielded": False, "restored": False}

            # Si ComfyUI ya cerro (offline), verificar que ningun otro proceso CUDA (p. ej. PyTorch/TTS)
            # siga usando la GPU y que la VRAM real este libre antes de empezar el cooldown.
            if not comfy_online:
                ext_apps = await asyncio.to_thread(find_active_external_cuda_apps)
                vram_snap = await asyncio.to_thread(query_gpu_vram_realtime)
                vram_used = int(vram_snap.get("vram_used_mib") or 0)
                vram_high = bool(vram_snap.get("gpu_available")) and vram_used > self.vram_clear_max_used_mib
                if ext_apps or vram_high:
                    self._idle_since = None
                    return {
                        "online": False,
                        "busy": True,
                        "yielded": False,
                        "restored": False,
                        "external_apps": ext_apps,
                    }

            now = time.monotonic()
            if self._idle_since is None:
                self._idle_since = now
            elapsed = now - self._idle_since
            if elapsed < self.auto_restore_cooldown_s:
                return {
                    "online": comfy_online,
                    "busy": False,
                    "yielded": False,
                    "restored": False,
                    "cooldown_remaining_s": round(self.auto_restore_cooldown_s - elapsed, 1),
                }

            # Cooldown de calma cumplido: restaurar el LLM (si ComfyUI sigue online ocioso,
            # _wait_external_gpu_clear le pide POST /free para vaciar modelos cacheados antes de cargar).
            self._idle_since = None
            res = await self.restore_gpu(
                wait_for_external_gpu=True,
                max_wait_gpu_s=30.0,
                force=True,
            )
            return {
                "online": comfy_online,
                "busy": False,
                "yielded": False,
                "restored": bool(res.get("ok")),
                "result": res,
            }

        if self.state != "active":
            self._idle_since = None
            return {"online": True, "yielded": False, "restored": False, "skipped": f"state:{self.state}"}

        self._idle_since = None
        try:
            async with httpx.AsyncClient(timeout=0.8) as client:
                r = await client.get(f"{self.comfy_url}/queue")
                if r.status_code != 200:
                    return {"online": False, "yielded": False, "restored": False}
                data = r.json()
        except (httpx.HTTPError, ValueError):
            return {"online": False, "yielded": False, "restored": False}

        running = data.get("queue_running") or []
        pending = data.get("queue_pending") or []
        if not running and not pending:
            return {"online": True, "busy": False, "yielded": False, "restored": False}

        # Nunca interrumpir una generacion activa del agente/LLM en mitad de un turno.
        if is_llm_busy is not None and is_llm_busy():
            return {"online": True, "busy": True, "yielded": False, "restored": False, "deferred": "llm_busy"}
        try:
            slots = await self.llama.slots_status()
            if slots.get("is_processing"):
                return {
                    "online": True,
                    "busy": True,
                    "yielded": False,
                    "restored": False,
                    "deferred": "llm_slot_processing",
                }
        except Exception:
            pass

        owner = f"ComfyUI ({len(running)} en curso, {len(pending)} en cola)"
        res = await self.yield_gpu(
            owner=owner,
            reason="comfyui_queue_active",
            manual=False,
        )
        return {"online": True, "busy": True, "yielded": bool(res.get("ok")), "restored": False, "result": res}

    def start_comfyui_monitor(
        self,
        *,
        is_enabled: Callable[[], bool],
        is_llm_busy: Callable[[], bool] | None = None,
        online_interval_s: float = 0.8,
        idle_interval_s: float = 3.0,
    ) -> asyncio.Task[Any] | None:
        """Inicia monitor ligero en segundo plano sobre la cola real de ComfyUI (:8188/queue)."""
        if self.is_remote:
            return None
        if self._comfy_monitor_task is not None and not self._comfy_monitor_task.done():
            return self._comfy_monitor_task

        async def _loop() -> None:
            while True:
                delay = idle_interval_s
                try:
                    info = await self.poll_comfyui_once(
                        is_enabled=is_enabled,
                        is_llm_busy=is_llm_busy,
                    )
                    if self.state == "yielded" and not self.manual:
                        delay = min(idle_interval_s, 2.0)
                    elif info.get("online") and not info.get("skipped"):
                        delay = online_interval_s
                except asyncio.CancelledError:
                    raise
                except Exception:
                    delay = idle_interval_s
                await asyncio.sleep(delay)

        self._comfy_monitor_task = asyncio.create_task(_loop())
        return self._comfy_monitor_task

    async def stop_comfyui_monitor(self) -> None:
        task = self._comfy_monitor_task
        self._comfy_monitor_task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
