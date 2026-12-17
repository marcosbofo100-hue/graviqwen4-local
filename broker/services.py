"""Registro y sondeo de estado de los servicios del workspace.

Servicios gestionados:
- llama-server (puerto 8080): inferencia local; se puede parar/arrancar.
- backend (puerto 8000): orquestador FastAPI; se puede parar/arrancar.

Estados posibles: stopped | starting | ready | busy | error.
La deteccion de procesos SIEMPRE verifica CommandLine (nunca mata por nombre).
"""
from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass, field

import httpx
import psutil

LLAMA_NAME = "llama-server"
BACKEND_NAME = "backend"
SERVICE_NAMES = (LLAMA_NAME, BACKEND_NAME)

LLAMA_HOST = "127.0.0.1"
LLAMA_PORT = 8080
BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 8000

# Segundos desde el arranque del proceso dentro de los cuales un health
# fallido se interpreta como "starting" (carga de modelo) y no "error".
START_GRACE_SECONDS = 120.0

_vram_cache: tuple[float, tuple[int, int, int] | None] = (0.0, None)
_VRAM_CACHE_TTL = 3.0


@dataclass
class ServiceStatus:
    name: str
    state: str  # stopped | starting | ready | busy | error
    pid: int | None = None
    port: int | None = None
    detail: str = ""
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "state": self.state,
            "pid": self.pid,
            "port": self.port,
            "detail": self.detail,
            **self.extra,
        }


# -- deteccion de procesos -------------------------------------------------
def _processes_matching(substrings: list[str], port: int | None = None) -> list[psutil.Process]:
    found: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name", "cmdline", "create_time"]):
        try:
            cmd = " ".join(proc.info.get("cmdline") or [])
            if not cmd:
                continue
            if not any(s in cmd for s in substrings):
                continue
            if port is not None and f"--port {port}" not in cmd and f"--port={port}" not in cmd:
                continue
            found.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return found


def find_basalt_processes(port: int = LLAMA_PORT) -> list[psutil.Process]:
    found: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name", "cmdline", "create_time"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            cmd = " ".join(proc.info.get("cmdline") or [])
            if "basalt" not in pname and "basalt" not in cmd.lower():
                continue
            if "serve" not in cmd.lower() and "basalt.exe" not in pname:
                continue
            if port is not None and f"--port {port}" not in cmd and f"--port={port}" not in cmd:
                continue
            found.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return found


def find_llama_processes(port: int = LLAMA_PORT) -> list[psutil.Process]:
    return _processes_matching(["llama-server"], port=port)


def detect_llm_engine(port: int = LLAMA_PORT) -> tuple[str | None, dict | None]:
    """Detecta si en el puerto LLM corre Basalt o llama-server ('basalt' | 'llama-server' | None)."""
    try:
        resp = httpx.get(f"http://{LLAMA_HOST}:{port}/health", timeout=1.5)
        try:
            data = resp.json() if resp.content else {}
        except ValueError:
            data = {}
        if isinstance(data, dict) and str(data.get("service") or "").lower() == "basalt":
            return "basalt", data
    except httpx.HTTPError:
        pass
    if find_basalt_processes(port=port):
        return "basalt", None
    if find_llama_processes(port=port):
        return "llama-server", None
    return None, None


def find_backend_processes() -> list[psutil.Process]:
    return _processes_matching(["app.main:app", "uvicorn app.main"], port=None)


# -- sondeo HTTP -------------------------------------------------------------
def probe_json(url: str, timeout: float = 1.5) -> dict | list | None:
    try:
        resp = httpx.get(url, timeout=timeout)
        if resp.status_code == 200:
            try:
                return resp.json()
            except ValueError:
                return {}
    except (httpx.HTTPError, ValueError):
        pass
    return None


def _llama_busy() -> bool:
    slots = probe_json(f"http://{LLAMA_HOST}:{LLAMA_PORT}/slots", timeout=1.0)
    if isinstance(slots, list):
        return any("processing" in str(s.get("state", "")) for s in slots if isinstance(s, dict))
    return False


def _process_uptime_seconds(proc: psutil.Process) -> float:
    try:
        return time.time() - proc.create_time()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return START_GRACE_SECONDS + 1.0


# -- estado por servicio ------------------------------------------------------
def llama_status() -> ServiceStatus:
    engine, basalt_health = detect_llm_engine()
    if engine == "basalt":
        procs = find_basalt_processes()
        pid = procs[0].pid if procs else None
        if isinstance(basalt_health, dict):
            loaded = bool(basalt_health.get("loaded", False))
            loading = bool(basalt_health.get("loading", False))
            if loaded:
                busy = _llama_busy()
                state = "busy" if busy else "ready"
                detail = "Basalt generando respuesta" if busy else "Basalt saludable"
            elif loading:
                load_info = basalt_health.get("load") if isinstance(basalt_health.get("load"), dict) else {}
                pct = load_info.get("percent")
                state = "starting"
                detail = f"Basalt cargando modelo ({pct}%)" if pct is not None else "Basalt cargando modelo"
            else:
                state = "stopped"
                detail = "Basalt activo (modelo descargado / VRAM libre)"
            return ServiceStatus(
                LLAMA_NAME,
                state,
                pid=pid,
                port=LLAMA_PORT,
                detail=detail,
                extra={"engine": "basalt", "loaded": loaded, "loading": loading},
            )
        if procs:
            uptime = _process_uptime_seconds(procs[0])
            if uptime < START_GRACE_SECONDS:
                return ServiceStatus(
                    LLAMA_NAME, "starting", pid=pid, port=LLAMA_PORT,
                    detail=f"Basalt iniciando ({int(uptime)}s)",
                    extra={"engine": "basalt", "loaded": False},
                )
        return ServiceStatus(
            LLAMA_NAME, "error", pid=pid, port=LLAMA_PORT,
            detail="Proceso Basalt vivo pero /health sin respuesta",
            extra={"engine": "basalt", "loaded": False},
        )

    procs = find_llama_processes()
    if not procs:
        return ServiceStatus(LLAMA_NAME, "stopped", port=LLAMA_PORT, detail="Proceso no encontrado", extra={"engine": "none"})
    proc = procs[0]
    health = probe_json(f"http://{LLAMA_HOST}:{LLAMA_PORT}/health", timeout=1.5)
    if health is not None:
        busy = _llama_busy()
        state = "busy" if busy else "ready"
        detail = "Generando respuesta" if busy else "Saludable"
        return ServiceStatus(LLAMA_NAME, state, pid=proc.pid, port=LLAMA_PORT, detail=detail, extra={"engine": "llama-server"})
    uptime = _process_uptime_seconds(proc)
    if uptime < START_GRACE_SECONDS:
        return ServiceStatus(
            LLAMA_NAME, "starting", pid=proc.pid, port=LLAMA_PORT,
            detail=f"Cargando modelo ({int(uptime)}s desde el arranque)",
            extra={"engine": "llama-server"},
        )
    return ServiceStatus(
        LLAMA_NAME, "error", pid=proc.pid, port=LLAMA_PORT,
        detail="Proceso vivo pero /health sin respuesta hace mas de "
        f"{int(START_GRACE_SECONDS)}s. Revisa data/llama_server.log",
        extra={"engine": "llama-server"},
    )


def backend_status() -> ServiceStatus:
    procs = find_backend_processes()
    if not procs:
        return ServiceStatus(BACKEND_NAME, "stopped", port=BACKEND_PORT, detail="Proceso no encontrado")
    proc = procs[0]
    health = probe_json(f"http://{BACKEND_HOST}:{BACKEND_PORT}/api/health", timeout=1.5)
    if health is not None:
        return ServiceStatus(BACKEND_NAME, "ready", pid=proc.pid, port=BACKEND_PORT, detail="Saludable")
    uptime = _process_uptime_seconds(proc)
    if uptime < START_GRACE_SECONDS:
        return ServiceStatus(
            BACKEND_NAME, "starting", pid=proc.pid, port=BACKEND_PORT,
            detail=f"Iniciando ({int(uptime)}s desde el arranque)",
        )
    return ServiceStatus(
        BACKEND_NAME, "error", pid=proc.pid, port=BACKEND_PORT,
        detail="Proceso vivo pero /api/health sin respuesta",
    )


STATUS_FUNCS = {LLAMA_NAME: llama_status, BACKEND_NAME: backend_status}


# -- recursos del sistema ------------------------------------------------------
def ram_info() -> dict:
    mem = psutil.virtual_memory()
    gib = 1024 ** 3
    return {
        "ram_used_gb": round(mem.used / gib, 2),
        "ram_available_gb": round(mem.available / gib, 2),
        "ram_total_gb": round(mem.total / gib, 2),
        "ram_percent": mem.percent,
    }


def vram_info(*, bypass_cache: bool = False) -> dict:
    """VRAM via nvidia-smi con cache opcional de 3s. Devuelve ceros si no hay GPU."""
    global _vram_cache
    now = time.time()
    cached_at, cached = _vram_cache
    if not bypass_cache and now - cached_at < _VRAM_CACHE_TTL:
        data = cached
    else:
        data = None
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.used,memory.free,memory.total",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=4,
            )
            if out.returncode == 0 and out.stdout.strip():
                used, free, total = (int(x) for x in out.stdout.strip().splitlines()[0].split(","))
                data = (used, free, total)
        except (OSError, subprocess.SubprocessError, ValueError):
            data = None
        _vram_cache = (now, data)
    if data is None:
        return {"vram_used_mib": 0, "vram_free_mib": 0, "vram_total_mib": 0, "gpu_available": False}
    used, free, total = data
    return {"vram_used_mib": used, "vram_free_mib": free, "vram_total_mib": total, "gpu_available": True}