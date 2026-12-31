"""Aplicacion FastAPI principal del orquestador Qwen4 Local Antigravity.

Las rutas viven en el paquete ``app.routers`` (system, projects, sessions,
media, ws). Este modulo solo construye el estado compartido (``AppState``),
el lifespan y los middlewares, y registra cada router.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from .agent_loop import AgentOrchestrator
from .approvals import ApprovalManager
from .config import PROFILE_PATH, Settings, load_ui_settings
from .gpu_yield import GpuYieldManager
from .llm_client import LlamaClient
from .model_manager import ModelManager
from .skill_manager import run_skill_curator
from .speech import SpeechTranscriber
from .storage import Storage
from .ws_hub import WebSocketHub
from .routers import media, projects, sessions, system, ws
from .routers.deps import AppState


def create_app(
    *,
    settings: Settings | None = None,
    llama_client: LlamaClient | None = None,
    transcriber: SpeechTranscriber | None = None,
) -> FastAPI:
    cfg = settings or Settings.load()
    storage = Storage(cfg.db_path)
    llama = llama_client or LlamaClient(cfg.llama_base_url, api_key=cfg.llama_api_key)
    speech_transcriber = transcriber or SpeechTranscriber(
        model_size=cfg.whisper_model,
        device=cfg.whisper_device,
        compute_type=cfg.whisper_compute_type,
    )
    approvals = ApprovalManager()
    profile_path = cfg.repo_root / "config" / "llama_profile.json"
    if cfg.models_dir == Path(r"C:\models") and PROFILE_PATH.exists():
        profile_path = PROFILE_PATH
    gpu_yield = GpuYieldManager(
        llama_client=llama,
        profile_path=profile_path,
        repo_root=cfg.repo_root,
        is_remote=cfg.is_remote_llm,
    )
    orchestrator = AgentOrchestrator(
        settings=cfg,
        storage=storage,
        llama_client=llama,
        approvals=approvals,
        gpu_yield=None if cfg.is_remote_llm else gpu_yield,
    )
    hub = WebSocketHub()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        preload_task: asyncio.Task[Any] | None = None
        if (
            isinstance(speech_transcriber, SpeechTranscriber)
            and not os.environ.get("PYTEST_CURRENT_TEST")
            and os.environ.get("QWEN4_PRELOAD_WHISPER", "1") == "1"
        ):
            ui_cfg = load_ui_settings(cfg.ui_settings_path)
            chosen_whisper = str(ui_cfg.get("whisper_model") or cfg.whisper_model)
            preload_task = asyncio.create_task(asyncio.to_thread(speech_transcriber.preload, chosen_whisper))
        if not os.environ.get("PYTEST_CURRENT_TEST") and not cfg.is_remote_llm:
            gpu_yield.start_comfyui_monitor(
                is_enabled=lambda: bool(load_ui_settings(cfg.ui_settings_path).get("auto_yield_gpu", False)),
                is_llm_busy=orchestrator.has_active_runs,
            )
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            asyncio.create_task(
                asyncio.to_thread(
                    run_skill_curator,
                    global_skills_dir=cfg.db_path.parent / "skills",
                )
            )
        try:
            yield
        finally:
            await orchestrator.cancel_background_reviews(mark_owed=False)
            await gpu_yield.stop_comfyui_monitor()
            if preload_task is not None and not preload_task.done():
                preload_task.cancel()
            aclose = getattr(llama, "aclose", None)
            if callable(aclose):
                await aclose()
            storage.close()

    app = FastAPI(
        title="Qwen4 Local Antigravity Backend",
        version="0.1.0",
        lifespan=lifespan,
        telemetry={"tracing": False, "metrics": False, "logs": False, "operation_spans": False},
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:3000",
            "http://localhost:3000",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    app.state.settings = cfg
    app.state.storage = storage
    app.state.llama = llama
    app.state.transcriber = speech_transcriber
    app.state.approvals = approvals
    app.state.orchestrator = orchestrator
    app.state.hub = hub
    app.state.gpu_yield = gpu_yield
    model_mgr = ModelManager(models_dir=cfg.models_dir, profile_path=profile_path, repo_root=cfg.repo_root)
    app.state.model_manager = model_mgr

    st = AppState(
        cfg=cfg,
        storage=storage,
        llama=llama,
        transcriber=speech_transcriber,
        approvals=approvals,
        orchestrator=orchestrator,
        hub=hub,
        model_mgr=model_mgr,
        profile_path=profile_path,
        gpu_yield=gpu_yield,
    )

    system.register(app, st)
    projects.register(app, st)
    sessions.register(app, st)
    media.register(app, st)
    ws.register(app, st)

    return app


app = create_app()