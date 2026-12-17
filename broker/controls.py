"""Control de ciclo de vida de los servicios: parar / arrancar / reiniciar.

Reglas de seguridad (heredadas de command_guard.py y ServiceRunner.ps1):
- NUNCA se mata por nombre de proceso: siempre se verifica el CommandLine
  completo via psutil antes de senalalar terminacion.
- El arrastre de llama-server replica la logica de model_manager.activate_model
  y scripts/start_llama.ps1 leyendo config/llama_profile.json.
- El backend se relanza con scripts/start_backend.ps1 -NoReload (sin el
  vigilante --reload, que complicaria la deteccion del arbol de procesos).
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import httpx
import psutil

from services import (
    BACKEND_NAME,
    LLAMA_HOST,
    LLAMA_NAME,
    LLAMA_PORT,
    detect_llm_engine,
    find_backend_processes,
    find_basalt_processes,
    find_llama_processes,
    vram_info,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class ServiceControlError(Exception):
    pass


# -- detencion ----------------------------------------------------------------
def _terminate_tree(proc: psutil.Process, timeout: float = 8.0) -> None:
    try:
        children = proc.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        children = []
    try:
        proc.terminate()
    except psutil.NoSuchProcess:
        return
    gone, alive = psutil.wait_procs([proc, *children], timeout=timeout)
    for p in alive:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass


def _basalt_unload(timeout: float = 20.0) -> bool:
    """Descarga el modelo en Basalt via POST /v1/unload liberando VRAM y RAM."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            resp = httpx.post(
                f"http://{LLAMA_HOST}:{LLAMA_PORT}/v1/unload",
                json={},
                headers={"Content-Type": "application/json"},
                timeout=20.0,
            )
            if resp.status_code in (200, 204):
                return True
            if resp.status_code == 409:
                time.sleep(0.5)
                continue
            if resp.status_code in (400, 503) and "not loaded" in resp.text.lower():
                return True
            raise ServiceControlError(f"Basalt /v1/unload rechazo la peticion: HTTP {resp.status_code} {resp.text[:160]}")
        except httpx.HTTPError as exc:
            raise ServiceControlError(f"Error conectando con Basalt /v1/unload: {exc}") from exc
    raise ServiceControlError("Basalt siguio ocupado al intentar /v1/unload")


def _basalt_load(timeout: float = 90.0) -> bool:
    """Recarga el modelo en Basalt via POST /v1/load."""
    try:
        resp = httpx.post(
            f"http://{LLAMA_HOST}:{LLAMA_PORT}/v1/load",
            json={},
            headers={"Content-Type": "application/json"},
            timeout=timeout,
        )
        if resp.status_code in (200, 202, 204):
            return True
        raise ServiceControlError(f"Basalt /v1/load fallo: HTTP {resp.status_code} {resp.text[:180]}")
    except httpx.HTTPError as exc:
        raise ServiceControlError(f"Error conectando con Basalt /v1/load: {exc}") from exc


def wait_vram_clear(max_used_mib: int = 3500, timeout: float = 15.0) -> dict:
    """Espera a que la VRAM usada baje del umbral tras liberar el motor LLM."""
    deadline = time.monotonic() + timeout
    snap = vram_info(bypass_cache=True)
    if not snap.get("gpu_available"):
        return snap
    while time.monotonic() < deadline:
        if int(snap.get("vram_used_mib") or 0) <= max_used_mib:
            return snap
        time.sleep(0.4)
        snap = vram_info(bypass_cache=True)
    return snap


def stop_llama_server() -> list[int]:
    engine, _ = detect_llm_engine()
    if engine == "basalt":
        _basalt_unload()
        wait_vram_clear()
        procs = find_basalt_processes()
        return [p.pid for p in procs]
    procs = find_llama_processes()
    if not procs:
        return []
    pids = [p.pid for p in procs]
    for p in procs:
        _terminate_tree(p)
    wait_vram_clear()
    return pids


def stop_backend() -> list[int]:
    procs = find_backend_processes()
    if not procs:
        return []
    pids = [p.pid for p in procs]
    for p in procs:
        _terminate_tree(p)
    return pids


def stop_service(name: str) -> list[int]:
    if name == LLAMA_NAME:
        return stop_llama_server()
    if name == BACKEND_NAME:
        return stop_backend()
    raise ServiceControlError(f"Servicio desconocido: {name}")


# -- arranque ------------------------------------------------------------------
def _detached_popen_kwargs() -> dict:
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    return kwargs


def _rotate_log(log_path: Path, max_bytes: int = 5 * 1024 * 1024) -> None:
    try:
        if log_path.exists() and log_path.stat().st_size > max_bytes:
            backup = log_path.with_name(log_path.name + ".1")
            log_path.replace(backup)
    except OSError:
        pass


def _read_profile() -> dict:
    profile_path = REPO_ROOT / "config" / "llama_profile.json"
    if profile_path.exists():
        try:
            return json.loads(profile_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {}


def build_llama_cmd(profile: dict) -> list[str]:
    """Construye el argv de llama-server a partir del perfil calibrado."""
    llama_exe = str(profile.get("llama_server_exe") or r"C:\tools\llama.cpp\llama-server.exe")
    model_path = str(profile.get("model_path") or "")
    if not model_path:
        raise ServiceControlError("config/llama_profile.json no define model_path")
    if not Path(llama_exe).exists():
        raise ServiceControlError(f"No existe llama-server en {llama_exe}")
    if not Path(model_path).exists():
        raise ServiceControlError(f"No existe el modelo en {model_path}")

    host = str(profile.get("host") or "127.0.0.1")
    port = int(profile.get("port") or LLAMA_PORT)
    ctx = int(profile.get("ctx_size") or 65536)
    threads = int(profile.get("threads") or 6)
    n_cpu_moe = int(profile.get("n_cpu_moe") or 0)
    load_mode = str(profile.get("load_mode") or ("none" if n_cpu_moe > 0 else "mmap"))
    ctk = str(profile.get("cache_type_k") or "q8_0")
    ctv = str(profile.get("cache_type_v") or "q8_0")
    mmproj = profile.get("mmproj_path") if profile.get("enable_vision", True) else None

    cmd = [
        llama_exe, "-m", model_path,
        "-c", str(ctx), "-np", "1", "-ngl", "99",
        "--threads", str(threads),
        "--load-mode", load_mode,
        "--flash-attn", "on",
        "-ctk", ctk, "-ctv", ctv,
        "--jinja", "--reasoning-format", "deepseek",
        "--no-webui", "--metrics",
        "--host", host, "--port", str(port),
    ]
    if load_mode == "mmap":
        cmd += ["--lazy-mode", "on"]
    if mmproj and Path(str(mmproj)).exists():
        cmd += ["--mmproj", str(mmproj), "--image-min-tokens", "1024"]
    else:
        cmd += ["--cache-reuse", "256"]
    if n_cpu_moe > 0:
        cmd += ["--n-cpu-moe", str(n_cpu_moe), "-ot", "per_layer_token_embd=CPU"]
    if profile.get("mtp_enabled"):
        cmd += ["--spec-type", "draft-mtp", "--spec-draft-n-max", str(int(profile.get("spec_draft_n_max") or 3))]
    return cmd


def start_llama_server() -> int:
    engine, basalt_health = detect_llm_engine()
    if engine == "basalt":
        if isinstance(basalt_health, dict) and basalt_health.get("loaded"):
            raise ServiceControlError("Basalt ya esta cargado en GPU")
        _basalt_load()
        procs = find_basalt_processes()
        return procs[0].pid if procs else 0
    if find_llama_processes():
        raise ServiceControlError("llama-server ya esta en ejecucion")
    cmd = build_llama_cmd(_read_profile())
    log_path = REPO_ROOT / "data" / "llama_server.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    _rotate_log(log_path)
    log_f = log_path.open("ab")
    try:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=log_f, stderr=subprocess.STDOUT,
            **_detached_popen_kwargs(),
        )
    finally:
        log_f.close()
    return proc.pid


def start_backend() -> int:
    if find_backend_processes():
        raise ServiceControlError("backend ya esta en ejecucion")
    script = REPO_ROOT / "scripts" / "start_backend.ps1"
    if not script.exists():
        raise ServiceControlError(f"No existe {script}")
    log_path = REPO_ROOT / "data" / "backend_broker.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_f = log_path.open("ab")
    try:
        proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(script), "-NoReload"],
            stdin=subprocess.DEVNULL, stdout=log_f, stderr=subprocess.STDOUT,
            cwd=str(REPO_ROOT),
            **_detached_popen_kwargs(),
        )
    finally:
        log_f.close()
    return proc.pid


def start_service(name: str) -> int:
    if name == LLAMA_NAME:
        return start_llama_server()
    if name == BACKEND_NAME:
        return start_backend()
    raise ServiceControlError(f"Servicio desconocido: {name}")


def wait_until_ready(name: str, timeout: float = 60.0) -> bool:
    """Espera (bloqueante, usar en hilo) a que el servicio responda health."""
    from services import backend_status, llama_status

    status_fn = llama_status if name == LLAMA_NAME else backend_status
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if status_fn().state in ("ready", "busy"):
            return True
        time.sleep(1.0)
    return False