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
)
from app.storage import Storage
from app.tools import ToolExecutor


# --- Detector automatico de cargas GPU/IA ---


def test_detect_explicit_flags_and_non_gpu_commands(tmp_path: Path) -> None:
    assert detect_command_needs_gpu("git status", tmp_path).needs_gpu is False
    assert detect_command_needs_gpu("pytest -q", tmp_path).needs_gpu is False
    assert detect_command_needs_gpu("python scripts/comfy_autopilot.py --help", tmp_path).needs_gpu is False
    assert detect_command_needs_gpu("python -m py_compile scripts/comfy_autopilot.py", tmp_path).needs_gpu is False

    res_true = detect_command_needs_gpu("echo hola", tmp_path, explicit_needs_gpu=True)
    assert res_true.needs_gpu is True
    assert res_true.reason == "declared_by_agent"

    res_false = detect_command_needs_gpu(
        "python scripts/comfy_autopilot.py --ep EP015",
        tmp_path,
        explicit_needs_gpu=False,
    )
    assert res_false.needs_gpu is False
    assert res_false.reason == "explicitly_disabled"


def test_detect_command_keywords_and_static_python_imports(tmp_path: Path) -> None:
    # Coincidencia directa por comando
    res_kw = detect_command_needs_gpu("python scripts/generate_music.py --ep EP015", tmp_path)
    assert res_kw.needs_gpu is True
    assert res_kw.reason == "command_keyword_match"

    res_ffmpeg = detect_command_needs_gpu("ffmpeg -hwaccel cuda -i a.mp4 -c:v h264_nvenc b.mp4", tmp_path)
    assert res_ffmpeg.needs_gpu is True

    # Script generico sin palabra clave en el nombre pero con import torch directo
    s1 = tmp_path / "run_job.py"
    s1.write_text("import torch\nprint(torch.cuda.is_available())\n", encoding="utf-8")
    res_s1 = detect_command_needs_gpu("python run_job.py", tmp_path)
    assert res_s1.needs_gpu is True
    assert res_s1.matched_script == "run_job.py"

    # Script wrapper ligero que importa modulo local con ComfyClient (1 salto)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "src" / "engine.py").write_text(
        "class ComfyClient:\n    url = 'http://127.0.0.1:8188/prompt'\n",
        encoding="utf-8",
    )
    (tmp_path / "launch.py").write_text("from src.engine import ComfyClient\nprint('ok')\n", encoding="utf-8")
    res_hop = detect_command_needs_gpu("python launch.py --all", tmp_path)
    assert res_hop.needs_gpu is True
    assert res_hop.matched_script == "launch.py"

    # Script normal sin GPU
    (tmp_path / "plain.py").write_text("import json\nprint(json.dumps({'ok': True}))\n", encoding="utf-8")
    assert detect_command_needs_gpu("python plain.py", tmp_path).needs_gpu is False

    # Falsos positivos corregidos: uv run pytest, python -m pytest y scripts dentro de tests/
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_mock_ai.py").write_text(
        "import torch\nURL = 'http://127.0.0.1:8188/prompt'\n",
        encoding="utf-8",
    )
    assert detect_command_needs_gpu("uv run pytest tests/test_mock_ai.py -q", tmp_path).needs_gpu is False
    assert (
        detect_command_needs_gpu(r".\.venv\Scripts\python.exe -m pytest tests/test_mock_ai.py -q", tmp_path).needs_gpu
        is False
    )
    assert detect_command_needs_gpu("python tests/test_mock_ai.py", tmp_path).needs_gpu is False


def test_detect_cuda_oom_patterns() -> None:
    assert detect_cuda_oom_in_output("", "torch.cuda.OutOfMemoryError: CUDA out of memory") is True
    assert detect_cuda_oom_in_output("CUBLAS_STATUS_ALLOC_FAILED", "") is True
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
async def test_tool_executor_auto_yield_and_oom_hint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = Storage(tmp_path / "test.sqlite")
    proj = storage.create_or_get_project(str(tmp_path), "Demo")
    sess = storage.create_session(proj["id"], "S1", "execute", "high")
    approvals = ApprovalManager()

    # Script que importa torch -> debe disparar Auto-Yield automaticamente
    gpu_script = tmp_path / "render_clip.py"
    gpu_script.write_text("import torch\nprint('rendered')\n", encoding="utf-8")

    yield_log: list[str] = []

    class _StubYieldMgr:
        state = "active"

        async def yield_gpu(self, **kwargs: Any) -> dict[str, Any]:
            yield_log.append(f"yield:{kwargs.get('reason')}")
            return {"ok": True}

        async def restore_gpu(self, **kwargs: Any) -> dict[str, Any]:
            yield_log.append("restore")
            return {"ok": True}

    def _fake_exec(project_root: Path, cwd_rel: str, command: str, timeout_s: int, on_output: Any) -> tuple[int, str, str]:
        if "oom_script" in command:
            return 1, "", "RuntimeError: CUDA out of memory. Tried to allocate 2.00 GiB"
        return 0, f"done:{timeout_s}", ""

    monkeypatch.setattr("app.tools.execute_powershell_command", _fake_exec)

    events: list[dict[str, Any]] = []

    async def _emit(ev: dict[str, Any]) -> None:
        events.append(ev)

    # 1) Por defecto (auto_yield_gpu=False): NUNCA cede GPU automaticamente (ni por heuristica ni needs_gpu=True)
    executor_default = ToolExecutor(
        project_id=proj["id"],
        project_root=tmp_path,
        session_id=sess["id"],
        storage=storage,
        approvals=approvals,
        emit_event=_emit,
        command_policy="workspace_auto",
        gpu_yield=_StubYieldMgr(),  # type: ignore[arg-type]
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

    # 2) Con auto_yield_gpu=True: dispara Auto-Yield y extiende timeout a >= 1800s
    executor = ToolExecutor(
        project_id=proj["id"],
        project_root=tmp_path,
        session_id=sess["id"],
        storage=storage,
        approvals=approvals,
        emit_event=_emit,
        command_policy="workspace_auto",
        gpu_yield=_StubYieldMgr(),  # type: ignore[arg-type]
        auto_yield_gpu=True,
    )

    raw_ok = await executor.execute("run_command", {"command": "python render_clip.py", "summary": "Render clip"})
    parsed_ok = json.loads(raw_ok)
    assert parsed_ok["ok"] is True
    assert parsed_ok["stdout"] == "done:1800"
    assert "auto_yield" in parsed_ok.get("gpu_yield", "")
    assert yield_log == ["yield:python_script_gpu_import:render_clip.py", "restore"]

    # Comando sin senales GPU que devuelve CUDA OOM -> debe incluir gpu_oom_hint con needs_gpu=true
    raw_oom = await executor.execute("run_command", {"command": "python oom_script.py", "summary": "Prueba OOM"})
    parsed_oom = json.loads(raw_oom)
    assert parsed_oom["ok"] is False
    assert "needs_gpu=true" in parsed_oom.get("gpu_oom_hint", "")
    storage.close()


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
