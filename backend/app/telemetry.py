"""Recoleccion de telemetria local: VRAM (NVML/nvidia-smi), RAM (psutil) y salud del motor LLM."""

from __future__ import annotations

import asyncio
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import psutil

from .config import Settings
from .llm_client import LlamaClient
from .models import TelemetryOut

_GPU_CACHE_TTL_S = 8.0
_NVML_CACHE_TTL_S = 1.5
_gpu_cache_ts: float = 0.0
_gpu_cache_val: tuple[int | None, int | None, int | None] = (None, None, None)

_nvml_lock = threading.Lock()
_nvml_handle: Any = None
_nvml_failed = False

_gpu_util_cache_ts: float = 0.0
_gpu_util_cache_val: int | None = None


def _query_nvml() -> tuple[int, int, int] | None:
    """Consulta VRAM en memoria (<1 ms) mediante nvidia-ml-py sin lanzar subprocesos."""
    global _nvml_handle, _nvml_failed
    if _nvml_failed:
        return None
    try:
        import pynvml

        with _nvml_lock:
            if _nvml_handle is None:
                pynvml.nvmlInit()
                _nvml_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            info = pynvml.nvmlDeviceGetMemoryInfo(_nvml_handle)
        mib = 1024 * 1024
        return (int(info.used // mib), int(info.free // mib), int(info.total // mib))
    except Exception:
        _nvml_failed = True
        return None


def _query_gpu_utilization() -> int | None:
    """% de utilizacion de computo de la GPU (0-100), NVML con fallback nvidia-smi.

    Es una metrica DISTINTA de la memoria asignada: un modelo residente en VRAM
    (p. ej. Basalt) muestra ~100% de VRAM ocupada con GPU ~0% de computo.
    """
    global _gpu_util_cache_ts, _gpu_util_cache_val, _nvml_handle
    now = time.monotonic()
    ttl = _NVML_CACHE_TTL_S if (_nvml_handle is not None and not _nvml_failed) else _GPU_CACHE_TTL_S
    if now - _gpu_util_cache_ts < ttl and _gpu_util_cache_val is not None:
        return _gpu_util_cache_val

    if not _nvml_failed:
        try:
            import pynvml

            with _nvml_lock:
                if _nvml_handle is None:
                    pynvml.nvmlInit()
                    _nvml_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
                util = int(pynvml.nvmlDeviceGetUtilizationRates(_nvml_handle).gpu)
            _gpu_util_cache_val = util
            _gpu_util_cache_ts = now
            return util
        except Exception:
            pass

    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
            text=True,
            timeout=5,
        ).strip()
        util = int(out.splitlines()[0].strip())
        _gpu_util_cache_val = util
        _gpu_util_cache_ts = now
        return util
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return _gpu_util_cache_val if _gpu_util_cache_ts > 0 else None


def _query_gpu_memory() -> tuple[int | None, int | None, int | None]:
    global _gpu_cache_ts, _gpu_cache_val
    now = time.monotonic()

    nvml_cached_ttl = _NVML_CACHE_TTL_S if (_nvml_handle is not None and not _nvml_failed) else _GPU_CACHE_TTL_S
    if now - _gpu_cache_ts < nvml_cached_ttl and _gpu_cache_val != (None, None, None):
        return _gpu_cache_val

    nvml_res = _query_nvml()
    if nvml_res is not None:
        _gpu_cache_val = nvml_res
        _gpu_cache_ts = now
        return _gpu_cache_val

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
        used, free, total = [int(x.strip()) for x in out.splitlines()[0].split(",")]
        _gpu_cache_val = (used, free, total)
        _gpu_cache_ts = now
        return _gpu_cache_val
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return _gpu_cache_val if _gpu_cache_ts > 0 else (None, None, None)


async def collect_telemetry(
    settings: Settings,
    llama_client: LlamaClient,
    gpu_yield: Any | None = None,
) -> TelemetryOut:
    """Devuelve instantanea de hardware y estado de inferencia (autodetecta Basalt vs llama.cpp)."""
    health, slots, gpu_mem, gpu_util = await asyncio.gather(
        llama_client.health(),
        llama_client.slots_status(),
        asyncio.to_thread(_query_gpu_memory),
        asyncio.to_thread(_query_gpu_utilization),
    )
    vm = psutil.virtual_memory()
    gb = 1024**3
    vram_used, vram_free, vram_total = gpu_mem
    details = health.get("details") if isinstance(health.get("details"), dict) else {}
    service_name = str(details.get("service") or "").lower()
    is_basalt = service_name == "basalt"
    load_obj = details.get("load") if isinstance(details.get("load"), dict) else {}
    llm_loading = bool(details.get("loading", False)) or bool(load_obj)
    raw_pct = load_obj.get("percent")
    llm_load_percent = int(raw_pct) if isinstance(raw_pct, (int, float)) else None

    yield_state = "active"
    yield_owner: str | None = None
    yield_manual = False
    if gpu_yield is not None:
        yield_state = str(getattr(gpu_yield, "state", "active") or "active")
        yield_owner = getattr(gpu_yield, "owner", None)
        yield_manual = bool(getattr(gpu_yield, "manual", False))

    if is_basalt:
        basalt_model = str(details.get("model") or "Qwen4-35B-A3B")
        basalt_ctx = int(details.get("max_context") or settings.ctx_size)
        return TelemetryOut(
            llama_server_online=bool(health["online"]),
            llama_is_processing=bool(slots.get("is_processing", False)),
            llama_base_url=settings.llama_base_url,
            llm_engine="basalt",
            llm_engine_label="Basalt",
            active_model_label=basalt_model,
            vision_mode="dynamic" if details.get("images") else "off",
            drafter="DFlash 2",
            vram_used_mib=vram_used,
            vram_free_mib=vram_free,
            vram_total_mib=vram_total,
            gpu_utilization_pct=gpu_util,
            ram_used_gb=round(vm.used / gb, 2),
            ram_available_gb=round(vm.available / gb, 2),
            ram_total_gb=round(vm.total / gb, 2),
            ctx_size=basalt_ctx,
            last_gen_tps=llama_client.last_gen_tps,
            last_prompt_tps=llama_client.last_prompt_tps,
            active_model=basalt_model,
            n_cpu_moe=None,
            mtp_enabled=None,
            gpu_yield_state=yield_state,
            gpu_yield_owner=yield_owner,
            gpu_yield_manual=yield_manual,
            llm_loading=llm_loading,
            llm_load_percent=llm_load_percent,
            llm_is_remote=settings.is_remote_llm,
        )

    model_path = settings.profile.get("model_path")
    model_label = Path(model_path).stem if isinstance(model_path, str) and model_path else None
    prev_engine = getattr(gpu_yield, "previous_engine", None) if gpu_yield is not None else None
    if prev_engine == "basalt":
        engine_id, engine_label = "basalt", "Basalt"
    else:
        engine_id, engine_label = "llama.cpp", "llama-server"
    llama_has_vision = (
        bool(details["images"])
        if "images" in details
        else (bool(settings.profile.get("mmproj_path")) and bool(settings.profile.get("enable_vision", True)))
    )
    return TelemetryOut(
        llama_server_online=bool(health["online"]),
        llama_is_processing=bool(slots.get("is_processing", False)),
        llama_base_url=settings.llama_base_url,
        llm_engine=engine_id,
        llm_engine_label=engine_label,
        active_model_label=model_label,
        vision_mode="on" if llama_has_vision else "off",
        drafter="MTP" if settings.profile.get("mtp_enabled") else None,
        vram_used_mib=vram_used,
        vram_free_mib=vram_free,
        vram_total_mib=vram_total,
        gpu_utilization_pct=gpu_util,
        ram_used_gb=round(vm.used / gb, 2),
        ram_available_gb=round(vm.available / gb, 2),
        ram_total_gb=round(vm.total / gb, 2),
        ctx_size=settings.ctx_size,
        last_gen_tps=llama_client.last_gen_tps,
        last_prompt_tps=llama_client.last_prompt_tps,
        active_model=model_path,
        n_cpu_moe=settings.profile.get("n_cpu_moe"),
        mtp_enabled=settings.profile.get("mtp_enabled"),
        gpu_yield_state=yield_state,
        gpu_yield_owner=yield_owner,
        gpu_yield_manual=yield_manual,
        llm_loading=llm_loading,
        llm_load_percent=llm_load_percent,
        llm_is_remote=settings.is_remote_llm,
    )
