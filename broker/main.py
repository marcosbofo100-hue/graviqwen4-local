"""Broker de recursos local para Qwen4 Local Antigravity.

Microservicio FastAPI (127.0.0.1:8095, sin autenticacion, solo loopback)
que permite a otros proyectos locales (p. ej. CanalInfantil):

- Consultar el estado de los servicios (llama-server, backend):
  stopped | starting | ready | busy | error.
- Parar/arrancar/reiniciar servicios para liberar RAM/VRAM.
- Reservar los recursos del workspace con un lock con TTL.

Ejecutar:  python broker/main.py   (o scripts/start_broker.ps1)
Requiere:  fastapi, uvicorn, psutil, httpx (venv de backend/).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

BROKER_DIR = Path(__file__).resolve().parent
if str(BROKER_DIR) not in sys.path:
    sys.path.insert(0, str(BROKER_DIR))

import controls  # noqa: E402
from controls import ServiceControlError  # noqa: E402
from lock import DEFAULT_TTL, LockConflict, LockManager  # noqa: E402
from services import (  # noqa: E402
    BACKEND_NAME,
    LLAMA_NAME,
    SERVICE_NAMES,
    backend_status,
    llama_status,
    ram_info,
    vram_info,
)

REPO_ROOT = BROKER_DIR.parent
BROKER_HOST = "127.0.0.1"
BROKER_PORT = 8095

# telemetry desactivada: el opentelemetry-sdk instalado en el venv del backend
# es incompatible con el _native_telemetry de FastAPI (get_logger con 3 args).
app = FastAPI(
    title="Qwen4 Resource Broker",
    version="1.0.0",
    telemetry={"tracing": False, "metrics": False, "logs": False, "operation_spans": False},
)
locks = LockManager(REPO_ROOT / "data" / "broker_lock.json")


class LockRequest(BaseModel):
    owner: str = Field(min_length=1, max_length=120)
    ttl_seconds: float | None = Field(default=None, ge=1, le=3600)


def _status_for(name: str):
    if name == LLAMA_NAME:
        return llama_status()
    if name == BACKEND_NAME:
        return backend_status()
    raise HTTPException(status_code=404, detail=f"Servicio desconocido: {name}. Validos: {list(SERVICE_NAMES)}")


def _run_control(fn, *args):
    """Ejecuta funciones bloqueantes de control en un hilo (no bloquean el loop)."""
    return asyncio.to_thread(fn, *args)


@app.get("/health")
async def health() -> dict:
    return {"ok": True, "service": "qwen4-resource-broker", "port": BROKER_PORT}


@app.get("/status")
async def full_status() -> dict:
    services = await asyncio.to_thread(lambda: [llama_status().to_dict(), backend_status().to_dict()])
    resources = await asyncio.to_thread(lambda: {**ram_info(), **vram_info()})
    lock = locks.get()
    return {
        "services": services,
        "resources": resources,
        "lock": lock.to_dict() if lock else None,
    }


@app.get("/services")
async def list_services() -> dict:
    services = await asyncio.to_thread(lambda: [llama_status().to_dict(), backend_status().to_dict()])
    return {"services": services}


@app.get("/services/{name}")
async def get_service(name: str) -> dict:
    return _status_for(name).to_dict()


@app.post("/services/{name}/stop")
async def stop_service(name: str) -> dict:
    _status_for(name)  # valida el nombre (404 si desconocido)
    try:
        pids = await _run_control(controls.stop_service, name)
    except ServiceControlError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "service": name, "action": "stop", "stopped_pids": pids}


@app.post("/services/{name}/start")
async def start_service(name: str) -> dict:
    _status_for(name)
    try:
        pid = await _run_control(controls.start_service, name)
    except ServiceControlError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "ok": True, "service": name, "action": "start", "pid": pid,
        "detail": "Arrancando; consulta GET /services/" + name + " hasta state=ready",
    }


@app.post("/services/{name}/restart")
async def restart_service(name: str) -> dict:
    _status_for(name)
    try:
        stopped = await _run_control(controls.stop_service, name)
        pid = await _run_control(controls.start_service, name)
    except ServiceControlError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "service": name, "action": "restart", "stopped_pids": stopped, "pid": pid}


@app.post("/lock")
async def acquire_lock(req: LockRequest) -> dict:
    ttl = req.ttl_seconds if req.ttl_seconds is not None else DEFAULT_TTL
    try:
        info = await asyncio.to_thread(locks.acquire, req.owner, ttl)
    except LockConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "lock": info.to_dict()}


@app.get("/lock")
async def get_lock() -> dict:
    info = locks.get()
    return {"locked": info is not None, "lock": info.to_dict() if info else None}


@app.delete("/lock")
async def release_lock(owner: str) -> dict:
    try:
        await asyncio.to_thread(locks.release, owner)
    except LockConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "released": True}


@app.post("/gpu/yield")
async def gpu_yield(req: LockRequest) -> dict:
    """Operacion atomica: adquiere lock, descarga Basalt (/v1/unload) o para llama-server y verifica VRAM libre."""
    ttl = req.ttl_seconds if req.ttl_seconds is not None else DEFAULT_TTL
    try:
        info = await asyncio.to_thread(locks.acquire, req.owner, ttl)
    except LockConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        pids = await _run_control(controls.stop_service, LLAMA_NAME)
        vram = await asyncio.to_thread(vram_info, bypass_cache=True)
    except ServiceControlError as exc:
        await asyncio.to_thread(locks.release, req.owner)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "action": "gpu_yield", "stopped_pids": pids, "vram": vram, "lock": info.to_dict()}


@app.post("/gpu/restore")
async def gpu_restore(owner: str) -> dict:
    """Operacion atomica: libera lock y recarga Basalt (/v1/load) o arranca llama-server."""
    try:
        await asyncio.to_thread(locks.release, owner)
    except LockConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    try:
        pid = await _run_control(controls.start_service, LLAMA_NAME)
    except ServiceControlError as exc:
        if "ya esta" in str(exc).lower():
            return {"ok": True, "action": "gpu_restore", "already_loaded": True}
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "action": "gpu_restore", "pid": pid}


def main() -> None:
    print(f"Qwen4 Resource Broker escuchando en http://{BROKER_HOST}:{BROKER_PORT} (solo loopback)")
    uvicorn.run(app, host=BROKER_HOST, port=BROKER_PORT, log_level="warning")


if __name__ == "__main__":
    main()