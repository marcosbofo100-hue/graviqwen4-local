"""Pruebas unitarias para Auto-Yield de GPU, deteccion estatica de IA local y flujo Basalt/llama."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.approvals import ApprovalManager
from app.gpu_yield import (
    GpuYieldManager,
    detect_command_needs_gpu,
    detect_cuda_oom_in_output,
    detect_live_vram_contention,
    monitor_vram_contention_and_yield,
)
from app.storage import Storage
from app.tools import ToolExecutor


# --- Detector automatico de cargas GPU/IA ---


def test_detect_zero_false_positives_reactive_policy(tmp_path: Path) -> None:
    """Politica 0% falsos positivos: nunca pre-descarga el LLM por regex de texto, imports .py o needs_gpu."""
    assert detect_command_needs_gpu("git status", tmp_path).needs_gpu is False
    assert detect_command_needs_gpu("pytest -q", tmp_path).needs_gpu is False
    assert detect_command_needs_gpu("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'comfyui' }", tmp_path).needs_gpu is False
    assert detect_command_needs_gpu("cd app; Select-String 'flux' config.py", tmp_path).needs_gpu is False
    assert detect_command_needs_gpu("python scripts/generate_music.py --ep EP015", tmp_path).needs_gpu is False
    assert detect_command_needs_gpu("echo hola", tmp_path, explicit_needs_gpu=True).needs_gpu is False

    # Incluso un script .py con import torch o :8188/ no dispara pre-yield (se maneja por OOM reactivo o monitor ComfyUI)
    s1 = tmp_path / "run_job.py"
    s1.write_text("import torch\nURL = 'http://127.0.0.1:8188/prompt'\n", encoding="utf-8")
    res_s1 = detect_command_needs_gpu("python run_job.py", tmp_path)
    assert res_s1.needs_gpu is False
    assert res_s1.reason == "reactive_oom_only"


def test_detect_cuda_oom_patterns() -> None:
    assert detect_cuda_oom_in_output("", "torch.cuda.OutOfMemoryError: CUDA out of memory") is True
    assert detect_cuda_oom_in_output("", "torch.OutOfMemoryError: HIP out of memory") is True
    assert detect_cuda_oom_in_output("CUBLAS_STATUS_ALLOC_FAILED", "") is True
    assert detect_cuda_oom_in_output("", "cudaErrorMemoryAllocation") is True
    assert detect_cuda_oom_in_output("", "ValueError: invalid literal") is False


# --- Ciclo de vida de GpuYieldManager con Basalt mockeado ---


class _FakeBasaltClient:
    def __init__(self) -> None:
        self.base_url = "http://127.0.0.1:8080"
        self.loaded = True
        self.processing = False

    async def health(self) -> dict[str, Any]:
        return {
            "online": self.loaded,
            "details": {"service": "basalt", "loaded": self.loaded, "model": "Qwen4-35B-A3B"},
        }

    async def slots_status(self) -> dict[str, Any]:
        return {"is_processing": self.processing, "slots": []}


@pytest.mark.asyncio
async def test_gpu_yield_manager_basalt_unload_wait_and_reload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = _FakeBasaltClient()
    calls: list[str] = []

    class _MockAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_MockAsyncClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> httpx.Response:
            calls.append(url)
            if url.endswith("/v1/unload"):
                fake_client.loaded = False
                return httpx.Response(200, json={"status": "unloaded"})
            if url.endswith("/v1/load"):
                fake_client.loaded = True
                return httpx.Response(200, json={"status": "loaded"})
            return httpx.Response(404)

    monkeypatch.setattr("app.gpu_yield.httpx.AsyncClient", _MockAsyncClient)
    monkeypatch.setattr(
        "app.gpu_yield.query_gpu_vram_realtime",
        lambda: {"gpu_available": True, "vram_used_mib": 1200, "vram_free_mib": 15000, "vram_total_mib": 16303},
    )
    # Simula un proceso externo (ComfyUI) activo en la primera comprobacion y libre en la segunda.
    ext_checks = iter([[{"pid": 99999, "name": "python.exe", "used_mib": 8000}], []])
    monkeypatch.setattr("app.gpu_yield.find_external_gpu_compute_apps", lambda: next(ext_checks, []))
    monkeypatch.setattr(
        "app.gpu_yield._check_comfyui_queue_and_free",
        lambda *a, **kw: {"online": False, "busy": False, "freed": False},
    )

    mgr = GpuYieldManager(
        llama_client=fake_client,  # type: ignore[arg-type]
        profile_path=tmp_path / "llama_profile.json",
        repo_root=tmp_path,
    )
    events: list[dict[str, Any]] = []

    async def _emit(ev: dict[str, Any]) -> None:
        events.append(ev)

    y_res = await mgr.yield_gpu(owner="CanalInfantil render", reason="command_keyword_match", emit_event=_emit)
    assert y_res["ok"] is True
    assert mgr.state == "yielded"
    assert fake_client.loaded is False
    assert any(u.endswith("/v1/unload") for u in calls)

    r_res = await mgr.restore_gpu(wait_for_external_gpu=True, max_wait_gpu_s=5.0, emit_event=_emit)
    assert r_res["ok"] is True
    assert mgr.state == "active"
    assert fake_client.loaded is True
    assert any(u.endswith("/v1/load") for u in calls)
    assert any(ev.get("type") == "gpu_yield_status" for ev in events)


@pytest.mark.asyncio
async def test_gpu_yield_manual_pause_and_ensure_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = _FakeBasaltClient()

    class _MockAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_MockAsyncClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> httpx.Response:
            if url.endswith("/v1/unload"):
                fake_client.loaded = False
                return httpx.Response(200, json={"status": "unloaded"})
            if url.endswith("/v1/load"):
                fake_client.loaded = True
                return httpx.Response(200, json={"status": "loaded"})
            return httpx.Response(404)

    monkeypatch.setattr("app.gpu_yield.httpx.AsyncClient", _MockAsyncClient)
    monkeypatch.setattr(
        "app.gpu_yield.query_gpu_vram_realtime",
        lambda: {"gpu_available": True, "vram_used_mib": 1000, "vram_free_mib": 15300, "vram_total_mib": 16303},
    )
    monkeypatch.setattr("app.gpu_yield.find_external_gpu_compute_apps", lambda: [])
    monkeypatch.setattr(
        "app.gpu_yield._check_comfyui_queue_and_free",
        lambda *a, **kw: {"online": False, "busy": False, "freed": False},
    )

    mgr = GpuYieldManager(
        llama_client=fake_client,  # type: ignore[arg-type]
        profile_path=tmp_path / "llama_profile.json",
        repo_root=tmp_path,
    )
    await mgr.yield_gpu(owner="usuario (manual)", manual=True)
    assert mgr.state == "yielded"
    assert mgr.manual is True

    # Un restore no forzado respeta la pausa manual
    keep = await mgr.restore_gpu(force=False)
    assert keep.get("still_yielded_manual") is True
    assert mgr.state == "yielded"

    # Al volver a chatear, ensure_ready_for_inference recarga automaticamente
    restored = await mgr.ensure_ready_for_inference()
    assert restored["ok"] is True
    assert mgr.state == "active"
    assert fake_client.loaded is True


@pytest.mark.asyncio
async def test_tool_executor_reactive_oom_retry_and_lazy_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = Storage(tmp_path / "test.sqlite")
    proj = storage.create_or_get_project(str(tmp_path), "Demo")
    sess = storage.create_session(proj["id"], "S1", "execute", "high")
    approvals = ApprovalManager()

    # Script que importa torch pero NO falla por VRAM -> 0% falsos positivos, NO debe ceder GPU
    gpu_script = tmp_path / "render_clip.py"
    gpu_script.write_text("import torch\nprint('rendered')\n", encoding="utf-8")

    yield_log: list[str] = []

    class _StubYieldMgr:
        def __init__(self) -> None:
            self.state = "active"

        async def yield_gpu(self, **kwargs: Any) -> dict[str, Any]:
            self.state = "yielded"
            yield_log.append(f"yield:{kwargs.get('reason')}")
            return {"ok": True}

        async def restore_gpu(self, **kwargs: Any) -> dict[str, Any]:
            self.state = "active"
            yield_log.append("restore")
            return {"ok": True}

    oom_attempts = {"count": 0}

    def _fake_exec(project_root: Path, cwd_rel: str, command: str, timeout_s: int, on_output: Any) -> tuple[int, str, str]:
        if "oom_script" in command:
            oom_attempts["count"] += 1
            if oom_attempts["count"] == 1:
                return 1, "", "RuntimeError: CUDA out of memory. Tried to allocate 2.00 GiB"
            return 0, f"retry_ok:{timeout_s}", ""
        return 0, f"done:{timeout_s}", ""

    monkeypatch.setattr("app.tools.execute_powershell_command", _fake_exec)

    events: list[dict[str, Any]] = []

    async def _emit(ev: dict[str, Any]) -> None:
        events.append(ev)

    # 1) Con auto_yield_gpu=False: NUNCA cede GPU automaticamente
    stub_off = _StubYieldMgr()
    executor_default = ToolExecutor(
        project_id=proj["id"],
        project_root=tmp_path,
        session_id=sess["id"],
        storage=storage,
        approvals=approvals,
        emit_event=_emit,
        command_policy="workspace_auto",
        gpu_yield=stub_off,  # type: ignore[arg-type]
    )
    raw_disabled = await executor_default.execute(
        "run_command",
        {"command": "python render_clip.py", "summary": "Render clip", "needs_gpu": True},
    )
    parsed_disabled = json.loads(raw_disabled)
    assert parsed_disabled["ok"] is True
    assert "gpu_yield" not in parsed_disabled
    assert yield_log == []

    raw_oom_off = await executor_default.execute(
        "run_command", {"command": "python oom_script.py", "summary": "Prueba OOM OFF"}
    )
    parsed_oom_off = json.loads(raw_oom_off)
    assert parsed_oom_off["ok"] is False
    assert "Liberar GPU" in parsed_oom_off.get("gpu_oom_hint", "")
    assert yield_log == []

    # 2) Con auto_yield_gpu=True:
    #    - Script con import torch que corre bien -> NO descarga el LLM (0% falsos positivos)
    stub_on = _StubYieldMgr()
    executor = ToolExecutor(
        project_id=proj["id"],
        project_root=tmp_path,
        session_id=sess["id"],
        storage=storage,
        approvals=approvals,
        emit_event=_emit,
        command_policy="workspace_auto",
        gpu_yield=stub_on,  # type: ignore[arg-type]
        auto_yield_gpu=True,
    )

    raw_ok = await executor.execute("run_command", {"command": "python render_clip.py", "summary": "Render clip"})
    parsed_ok = json.loads(raw_ok)
    assert parsed_ok["ok"] is True
    assert "gpu_yield" not in parsed_ok
    assert yield_log == []

    #    - Comando que SI falla con CUDA OOM -> cede GPU, reintenta 1 vez (timeout >= 1800) y deja en yielded (Lazy Restore)
    oom_attempts["count"] = 0
    raw_oom = await executor.execute("run_command", {"command": "python oom_script.py", "summary": "Prueba OOM"})
    parsed_oom = json.loads(raw_oom)
    assert parsed_oom["ok"] is True
    assert parsed_oom["stdout"] == "retry_ok:1800"
    assert "auto_yield_oom_retry" in parsed_oom.get("gpu_yield", "")
    assert yield_log == ["yield:cuda_oom_retry"]
    # Lazy Restore: NO recargo inmediatamente; queda listo para mas comandos GPU sin thrashing
    assert stub_on.state == "yielded"

    #    - Un segundo comando seguido corre con la GPU ya libre sin descargar ni recargar de nuevo
    raw_second = await executor.execute("run_command", {"command": "python render_clip.py", "summary": "Segundo clip"})
    assert json.loads(raw_second)["ok"] is True
    assert yield_log == ["yield:cuda_oom_retry"]
    storage.close()


@pytest.mark.asyncio
async def test_comfyui_queue_monitor_poll_yields_only_when_busy_and_llm_idle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = _FakeBasaltClient()
    queue_payload: dict[str, Any] = {"queue_running": [], "queue_pending": []}
    unloaded_calls: list[str] = []

    class _MockAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_MockAsyncClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, **kwargs: Any) -> httpx.Response:
            if url.endswith("/queue"):
                return httpx.Response(200, json=queue_payload)
            return httpx.Response(404)

        async def post(self, url: str, **kwargs: Any) -> httpx.Response:
            if url.endswith("/v1/unload"):
                unloaded_calls.append(url)
                fake_client.loaded = False
                return httpx.Response(200, json={"status": "unloaded"})
            return httpx.Response(404)

    monkeypatch.setattr("app.gpu_yield.httpx.AsyncClient", _MockAsyncClient)
    monkeypatch.setattr(
        "app.gpu_yield.query_gpu_vram_realtime",
        lambda: {"gpu_available": True, "vram_used_mib": 1000, "vram_free_mib": 15300, "vram_total_mib": 16303},
    )

    mgr = GpuYieldManager(
        llama_client=fake_client,  # type: ignore[arg-type]
        profile_path=tmp_path / "llama_profile.json",
        repo_root=tmp_path,
    )

    # 1. Cola vacia -> NO descarga
    r_idle = await mgr.poll_comfyui_once(is_enabled=lambda: True, is_llm_busy=lambda: False)
    assert r_idle["online"] is True and r_idle["yielded"] is False
    assert unloaded_calls == []

    # 2. Cola activa pero LLM generando -> difiere (no interrumpe respuesta)
    queue_payload["queue_running"] = [["job-1"]]
    r_busy_llm = await mgr.poll_comfyui_once(is_enabled=lambda: True, is_llm_busy=lambda: True)
    assert r_busy_llm["yielded"] is False and r_busy_llm["deferred"] == "llm_busy"
    assert unloaded_calls == []

    # 3. Cola activa y Auto-Yield desactivado -> NO descarga
    r_off = await mgr.poll_comfyui_once(is_enabled=lambda: False, is_llm_busy=lambda: False)
    assert r_off["yielded"] is False
    assert unloaded_calls == []

    # 4. Cola activa, Auto-Yield activado y LLM ocioso -> cede GPU automaticamente
    r_yield = await mgr.poll_comfyui_once(is_enabled=lambda: True, is_llm_busy=lambda: False)
    assert r_yield["yielded"] is True
    assert mgr.state == "yielded"
    assert mgr.reason == "comfyui_queue_active"
    assert len(unloaded_calls) == 1

    # 5. Siguiente poll ya cedido -> noop (Lazy Restore, no thrashing)
    r_again = await mgr.poll_comfyui_once(is_enabled=lambda: True, is_llm_busy=lambda: False)
    assert r_again["yielded"] is False
    assert len(unloaded_calls) == 1


@pytest.mark.asyncio
async def test_remote_llm_config_and_gpu_yield_disabled(tmp_path: Path) -> None:
    from app.config import Settings
    from app.llm_client import LlamaClient

    local_cfg = Settings(
        repo_root=tmp_path,
        llama_base_url="http://127.0.0.1:8080",
        db_path=tmp_path / "a.db",
        uploads_dir=tmp_path / "u",
        ctx_size=65536,
        compaction_threshold=0.75,
        max_iterations=50,
        default_image_max_px=1280,
        default_video_max_frames=12,
        command_timeout_s=60,
        profile={},
    )
    assert local_cfg.is_remote_llm is False

    remote_cfg = Settings(
        repo_root=tmp_path,
        llama_base_url="http://192.168.1.50:8080",
        db_path=tmp_path / "b.db",
        uploads_dir=tmp_path / "u2",
        ctx_size=65536,
        compaction_threshold=0.75,
        max_iterations=50,
        default_image_max_px=1280,
        default_video_max_frames=12,
        command_timeout_s=60,
        profile={},
        llama_api_key="gq4_secret_test",
    )
    assert remote_cfg.is_remote_llm is True

    client = LlamaClient(remote_cfg.llama_base_url, api_key=remote_cfg.llama_api_key)
    hdrs = client._auth_headers({"x-session-id": "sess-1"})
    assert hdrs == {"Authorization": "Bearer gq4_secret_test", "x-session-id": "sess-1"}

    mgr = GpuYieldManager(
        llama_client=client,
        profile_path=tmp_path / "p.json",
        repo_root=tmp_path,
        is_remote=True,
    )
    res_y = await mgr.yield_gpu(owner="test")
    res_r = await mgr.restore_gpu(force=True)
    assert res_y["ok"] is False and "remoto" in res_y["error"].lower()
    assert res_r["ok"] is False and "remoto" in res_r["error"].lower()


# --- Vigilante en vivo de contencion CUDA/VRAM (Windows WDDM Sysmem Fallback) ---


def test_detect_live_vram_contention_windows_wddm_and_zero_false_positives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    my_pid = os.getpid()

    # 1) VRAM holgada (1500 MiB libres) aunque haya python.exe en GPU -> NO hay contencion
    monkeypatch.setattr(
        "app.gpu_yield.query_gpu_vram_realtime",
        lambda: {"gpu_available": True, "vram_used_mib": 14500, "vram_free_mib": 1500, "vram_total_mib": 16303},
    )
    monkeypatch.setattr(
        "app.gpu_yield.query_gpu_compute_apps",
        lambda: [
            {"pid": my_pid, "name": "python.exe", "used_mib": 0},
            {"pid": 22800, "name": "basalt.exe", "used_mib": 0},
        ],
    )
    assert detect_live_vram_contention()["contended"] is False

    # 2) VRAM baja (200 MiB libres) pero solo basalt.exe y apps de escritorio ignoradas -> 0% falsos positivos
    monkeypatch.setattr(
        "app.gpu_yield.query_gpu_vram_realtime",
        lambda: {"gpu_available": True, "vram_used_mib": 15800, "vram_free_mib": 200, "vram_total_mib": 16303},
    )
    monkeypatch.setattr(
        "app.gpu_yield.query_gpu_compute_apps",
        lambda: [
            {"pid": my_pid, "name": "basalt.exe", "used_mib": 0},
            {"pid": my_pid, "name": "msedge.exe", "used_mib": 0},
            {"pid": my_pid, "name": "Antigravity IDE.exe", "used_mib": 0},
        ],
    )
    assert detect_live_vram_contention()["contended"] is False

    # 3) VRAM saturada (76 MiB libres) + python.exe CUDA con used_mib=0 (Windows WDDM [N/A]) -> SI detecta contencion
    monkeypatch.setattr(
        "app.gpu_yield.query_gpu_compute_apps",
        lambda: [
            {"pid": my_pid, "name": "basalt.exe", "used_mib": 0},
            {"pid": my_pid, "name": "python.exe", "used_mib": 0},
        ],
    )
    probe = detect_live_vram_contention()
    assert probe["contended"] is True
    assert len(probe["apps"]) == 1
    assert probe["apps"][0]["name"] == "python.exe"


@pytest.mark.asyncio
async def test_monitor_vram_contention_requires_sustained_hits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Secuencia: 1 pico aislado -> recupera -> 2 muestras sostenidas -> cede GPU
    probes = iter(
        [
            {"contended": True, "vram": {"vram_free_mib": 120}, "apps": [{"pid": 1, "name": "python.exe"}]},
            {"contended": False, "vram": {"vram_free_mib": 1500}, "apps": []},
            {"contended": True, "vram": {"vram_free_mib": 90}, "apps": [{"pid": 1, "name": "python.exe"}]},
            {"contended": True, "vram": {"vram_free_mib": 76}, "apps": [{"pid": 1, "name": "python.exe"}]},
        ]
    )
    monkeypatch.setattr(
        "app.gpu_yield.detect_live_vram_contention",
        lambda **kw: next(probes, {"contended": False, "vram": {"vram_free_mib": 1500}, "apps": []}),
    )

    calls: list[dict[str, Any]] = []

    class _StubMgr:
        state = "active"

        async def yield_gpu(self, **kwargs: Any) -> dict[str, Any]:
            self.state = "yielded"
            calls.append(kwargs)
            return {"ok": True}

    notified: list[dict[str, Any]] = []
    res = await monitor_vram_contention_and_yield(
        gpu_yield=_StubMgr(),
        owner="generate_milo_emotional_ref.py",
        on_yielded=notified.append,
        poll_interval_s=0.01,
        consecutive_hits=2,
    )
    assert res is not None and res["yielded"] is True
    assert res["vram_free_mib"] == 76
    assert res["app_names"] == "python.exe"
    assert len(calls) == 1 and calls[0]["reason"] == "vram_contention_live"
    assert len(notified) == 1


@pytest.mark.asyncio
async def test_tool_executor_live_vram_contention_yields_during_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time as _time

    storage = Storage(tmp_path / "test_live.sqlite")
    proj = storage.create_or_get_project(str(tmp_path), "Demo")
    sess = storage.create_session(proj["id"], "S1", "execute", "high")
    approvals = ApprovalManager()

    monkeypatch.setattr("app.tools.VRAM_CONTENTION_POLL_INTERVAL_S", 0.02)
    monkeypatch.setattr(
        "app.gpu_yield.detect_live_vram_contention",
        lambda **kw: {
            "contended": True,
            "vram": {"gpu_available": True, "vram_free_mib": 76, "vram_used_mib": 15920},
            "apps": [{"pid": 29480, "name": "python.exe", "used_mib": 0}],
        },
    )

    yield_reasons: list[str] = []

    class _StubMgr:
        def __init__(self) -> None:
            self.state = "active"

        async def yield_gpu(self, **kwargs: Any) -> dict[str, Any]:
            self.state = "yielded"
            yield_reasons.append(str(kwargs.get("reason") or ""))
            return {"ok": True}

    def _slow_wddm_exec(
        project_root: Path, cwd_rel: str, command: str, timeout_s: int, on_output: Any
    ) -> tuple[int, str, str]:
        # Simula un script PyTorch que NO falla con CUDA OOM (Windows Sysmem Fallback)
        # pero tarda lo suficiente como para que el vigilante NVML lo rescate en vivo.
        _time.sleep(0.12)
        return 0, "audio_ok", ""

    monkeypatch.setattr("app.tools.execute_powershell_command", _slow_wddm_exec)

    events: list[dict[str, Any]] = []

    async def _emit(ev: dict[str, Any]) -> None:
        events.append(ev)

    mgr = _StubMgr()
    executor = ToolExecutor(
        project_id=proj["id"],
        project_root=tmp_path,
        session_id=sess["id"],
        storage=storage,
        approvals=approvals,
        emit_event=_emit,
        command_policy="workspace_auto",
        gpu_yield=mgr,  # type: ignore[arg-type]
        auto_yield_gpu=True,
    )

    raw = await executor.execute(
        "run_command",
        {"command": "python tools/generate_milo_emotional_ref.py", "summary": "VoiceDesign Milo"},
    )
    parsed = json.loads(raw)
    assert parsed["ok"] is True
    assert parsed["stdout"] == "audio_ok"
    assert yield_reasons == ["vram_contention_live"]
    assert "auto_yield_vram_contention_live" in parsed.get("gpu_yield", "")
    assert mgr.state == "yielded"
    storage.close()


@pytest.mark.asyncio
async def test_comfyui_monitor_auto_restores_after_cooldown_and_respects_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = _FakeBasaltClient()
    comfy_state: dict[str, Any] = {"online": True, "running": [["job-1"]], "pending": []}
    vram_state: dict[str, Any] = {"gpu_available": True, "vram_used_mib": 1100, "vram_free_mib": 15200, "vram_total_mib": 16303}
    ext_cuda: list[dict[str, Any]] = []
    calls: list[str] = []

    class _MockAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_MockAsyncClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, **kwargs: Any) -> httpx.Response:
            if url.endswith("/queue"):
                if not comfy_state["online"]:
                    raise httpx.ConnectError("ComfyUI offline")
                return httpx.Response(
                    200,
                    json={"queue_running": comfy_state["running"], "queue_pending": comfy_state["pending"]},
                )
            return httpx.Response(404)

        async def post(self, url: str, **kwargs: Any) -> httpx.Response:
            calls.append(url)
            if url.endswith("/v1/unload"):
                fake_client.loaded = False
                return httpx.Response(200, json={"status": "unloaded"})
            if url.endswith("/v1/load"):
                fake_client.loaded = True
                return httpx.Response(200, json={"status": "loaded"})
            return httpx.Response(404)

    fake_clock = {"t": 100.0}
    monkeypatch.setattr("app.gpu_yield.httpx.AsyncClient", _MockAsyncClient)
    monkeypatch.setattr("app.gpu_yield.time.monotonic", lambda: fake_clock["t"])
    monkeypatch.setattr("app.gpu_yield.query_gpu_vram_realtime", lambda: dict(vram_state))
    monkeypatch.setattr("app.gpu_yield.find_active_external_cuda_apps", lambda: list(ext_cuda))
    monkeypatch.setattr("app.gpu_yield.find_external_gpu_compute_apps", lambda: [])
    monkeypatch.setattr(
        "app.gpu_yield._check_comfyui_queue_and_free",
        lambda *a, **kw: {"online": comfy_state["online"], "busy": bool(comfy_state["running"]), "freed": False},
    )

    mgr = GpuYieldManager(
        llama_client=fake_client,  # type: ignore[arg-type]
        profile_path=tmp_path / "llama_profile.json",
        repo_root=tmp_path,
        auto_restore_cooldown_s=12.0,
    )

    # 1) Ida: ComfyUI con trabajo -> cede GPU
    r1 = await mgr.poll_comfyui_once(is_enabled=lambda: True, is_llm_busy=lambda: False)
    assert r1["yielded"] is True and mgr.state == "yielded"

    # 2) Termina trabajo 1 y ComfyUI queda ocioso -> inicia cooldown (t=100)
    comfy_state["running"] = []
    r2 = await mgr.poll_comfyui_once(is_enabled=lambda: True, is_llm_busy=lambda: False)
    assert r2["restored"] is False and r2["cooldown_remaining_s"] == 12.0

    # 3) A los 8s entra trabajo 2 -> reinicia cooldown (cero thrashing entre renders!)
    fake_clock["t"] = 108.0
    comfy_state["running"] = [["job-2"]]
    r3 = await mgr.poll_comfyui_once(is_enabled=lambda: True, is_llm_busy=lambda: False)
    assert r3["busy"] is True and r3["restored"] is False and mgr._idle_since is None

    # 4) ComfyUI cierra (offline) pero hay un script CUDA externo -> NO inicia cooldown
    comfy_state["online"] = False
    comfy_state["running"] = []
    ext_cuda.append({"pid": 99999, "name": "python.exe", "used_mib": 0})
    r4 = await mgr.poll_comfyui_once(is_enabled=lambda: True, is_llm_busy=lambda: False)
    assert r4["busy"] is True and r4["restored"] is False and mgr._idle_since is None

    # 5) Termina el script CUDA pero el agente esta activo -> difiere
    ext_cuda.clear()
    r5 = await mgr.poll_comfyui_once(is_enabled=lambda: True, is_llm_busy=lambda: True)
    assert r5["deferred"] == "agent_active" and r5["restored"] is False

    # 6) Todo libre y agente ocioso -> empieza cooldown en t=120, espera a t=132 y auto-recarga Basalt
    fake_clock["t"] = 120.0
    r6 = await mgr.poll_comfyui_once(is_enabled=lambda: True, is_llm_busy=lambda: False)
    assert r6["restored"] is False and r6["cooldown_remaining_s"] == 12.0

    fake_clock["t"] = 132.5
    r7 = await mgr.poll_comfyui_once(is_enabled=lambda: True, is_llm_busy=lambda: False)
    assert r7["restored"] is True
    assert mgr.state == "active"
    assert fake_client.loaded is True
    assert any(u.endswith("/v1/load") for u in calls)

    # 7) Cesion manual (manual=True) -> NUNCA auto-recarga por monitor
    await mgr.yield_gpu(owner="usuario (manual)", manual=True)
    fake_clock["t"] = 200.0
    r8 = await mgr.poll_comfyui_once(is_enabled=lambda: True, is_llm_busy=lambda: False)
    assert r8["skipped"] == "manual_yield" and r8["restored"] is False
    assert mgr.state == "yielded"
