"""Estado compartido inyectado en los routers FastAPI."""

from __future__ import annotations

import dataclasses
from pathlib import Path

from ..agent_loop import AgentOrchestrator
from ..approvals import ApprovalManager
from ..config import Settings
from ..gpu_yield import GpuYieldManager
from ..llm_client import LlamaClient
from ..model_manager import ModelManager
from ..speech import SpeechTranscriber
from ..storage import Storage
from ..ws_hub import WebSocketHub


@dataclasses.dataclass
class AppState:
    """Dependencias compartidas por todos los routers."""

    cfg: Settings
    storage: Storage
    llama: LlamaClient
    transcriber: SpeechTranscriber
    approvals: ApprovalManager
    orchestrator: AgentOrchestrator
    hub: WebSocketHub
    model_mgr: ModelManager
    profile_path: Path
    gpu_yield: GpuYieldManager