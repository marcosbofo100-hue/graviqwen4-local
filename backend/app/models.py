"""Esquemas Pydantic v2 para la API REST y eventos WebSocket."""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


ReasoningEffort = Literal["auto", "off", "low", "high", "xhigh"]
AgentMode = Literal["plan", "execute", "orchestrator"]
QualityProfile = Literal["standard", "max_quality"]
DiffPolicy = Literal["ask", "auto"]
DecisionType = Literal["approve", "reject"]
ReviewDecision = Literal["accept", "reject"]
DiffReviewStatus = Literal["unreviewed", "accepted", "rejected", "reverted"]
StepStatus = Literal["pending", "in_progress", "done", "failed", "skipped"]
SendShortcut = Literal["enter", "ctrl_enter"]
ChatContentWidth = Literal["compact", "normal", "wide"]


class TaskStepOut(BaseModel):
    title: str
    status: StepStatus = "pending"


class ProjectCreate(BaseModel):
    root_path: str
    name: str | None = None


class PickFolderIn(BaseModel):
    initial_dir: str | None = None


class MemoryUpsertIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=1200)
    category: str = "convention"


class MemoryUndoIn(BaseModel):
    kind: Literal["memory", "skill"] = "memory"
    scope: Literal["user", "project", "global"]
    id: str = Field(min_length=1)
    project_id: str | None = None
    name: str | None = None
    action: Literal["created", "updated"] = "created"
    previous: dict[str, Any] | None = None
    previous_content: str | None = None


class SkillUpsertIn(BaseModel):
    scope: Literal["global", "project"] = "global"
    project_id: str | None = None
    name: str = Field(min_length=2, max_length=64)
    description: str = Field(min_length=1, max_length=240)
    body: str = Field(min_length=1, max_length=32000)


class SkillLockIn(BaseModel):
    locked: bool
    project_id: str | None = None


class ProjectOut(BaseModel):
    id: str
    name: str
    root_path: str
    is_scratch: bool = False
    git: dict[str, Any] = Field(default_factory=dict)
    created_at: str
    updated_at: str


class SessionCreate(BaseModel):
    title: str = "Nueva sesion"
    mode: AgentMode = "execute"
    reasoning_effort: ReasoningEffort = "auto"


class SessionRenameIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    pinned: bool | None = None
    archived: bool | None = None


class SessionForkIn(BaseModel):
    up_to_message_id: str | None = None
    title: str | None = Field(default=None, max_length=120)


class SessionOut(BaseModel):
    id: str
    project_id: str
    title: str
    mode: AgentMode
    reasoning_effort: ReasoningEffort
    total_prompt_tokens: int
    total_completion_tokens: int
    compacted_summary: str | None = None
    pinned: bool = False
    archived: bool = False
    forked_from_session_id: str | None = None
    forked_from_message_id: str | None = None
    steps: list[TaskStepOut] = Field(default_factory=list)
    created_at: str
    updated_at: str


class MessageOut(BaseModel):
    id: str
    session_id: str
    role: str
    content: str | None = None
    reasoning_content: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    attachments: list[str] = Field(default_factory=list)
    usage: dict[str, Any] | None = None
    created_at: str


class AttachmentOut(BaseModel):
    id: str
    project_id: str
    kind: Literal["image", "video"]
    original_filename: str
    frame_count: int
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class DiffProposalOut(BaseModel):
    id: str
    session_id: str
    project_id: str
    rel_path: str
    diff_text: str
    existed_before: bool
    status: str
    review_status: DiffReviewStatus = "accepted"
    created_at: str
    resolved_at: str | None = None


class CommandApprovalOut(BaseModel):
    id: str
    session_id: str
    project_id: str
    command: str
    cwd_rel: str
    status: str
    risk_level: str | None = None
    risk_reason: str | None = None
    suggested_prefix: str | None = None
    summary: str | None = None
    exit_code: int | None = None
    stdout: str | None = None
    stderr: str | None = None
    created_at: str
    resolved_at: str | None = None


class ArtifactOut(BaseModel):
    id: str
    session_id: str
    project_id: str
    filename: str
    title: str
    content: str
    created_at: str


class DecisionIn(BaseModel):
    decision: DecisionType
    always_allow_prefix: str | None = None


class DiffReviewIn(BaseModel):
    decision: ReviewDecision
    rel_path: str | None = None


class CheckpointRestoreIn(BaseModel):
    message_id: str
    restore_chat: bool = False


class SessionCompactIn(BaseModel):
    focus: str = ""
    keep_recent: int | None = Field(default=None, ge=2, le=30)


class SessionBtwIn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


class FileWriteIn(BaseModel):
    path: str
    content: str
    session_id: str | None = None


class FsCreateIn(BaseModel):
    path: str
    is_dir: bool = False
    session_id: str | None = None


class FsRenameIn(BaseModel):
    old_path: str
    new_path: str
    session_id: str | None = None


class FsCopyIn(BaseModel):
    src_path: str
    dst_path: str
    session_id: str | None = None


class FsRevealIn(BaseModel):
    path: str
    session_id: str | None = None


class TerminalExecIn(BaseModel):
    command: str
    cwd: str = "."
    session_id: str | None = None


class SearchReplaceIn(BaseModel):
    query: str
    replacement: str = ""
    path: str = "."
    case_sensitive: bool = False
    whole_word: bool = False
    use_regex: bool = False
    preserve_case: bool = False
    include_glob: str = ""
    exclude_glob: str = ""
    session_id: str | None = None
    include_ignored: bool = False
    target_path: str | None = None
    target_line: int | None = None


class ModelInspectIn(BaseModel):
    repo: str


class ModelInstallIn(BaseModel):
    repo: str
    variant_name: str
    files: list[dict[str, Any]]
    mmproj_file: dict[str, Any] | None = None


class ModelActivateIn(BaseModel):
    model_path: str
    n_cpu_moe: int | None = None
    ctx_size: int | None = None
    enable_vision: bool = True


class ModelDeleteIn(BaseModel):
    model_path: str


ThemeName = Literal["system", "antigravity", "midnight", "monokai", "light"]
DictationLanguage = Literal["es", "en", "auto"]
WhisperModelName = Literal["small", "medium", "large-v3-turbo"]
CommandPolicy = Literal["strict", "smart", "workspace_auto"]


class UiSettingsIn(BaseModel):
    theme: ThemeName | None = None
    mode: AgentMode | None = None
    reasoning_effort: ReasoningEffort | None = None
    quality_profile: QualityProfile | None = None
    diff_policy: DiffPolicy | None = None
    auto_approve_readonly_cmds: bool | None = None
    auto_yield_gpu: bool | None = None
    auto_learn_memory: bool | None = None
    command_policy: CommandPolicy | None = None
    allowed_command_prefixes: list[str] | None = None
    keep_original_image: bool | None = None
    sound_enabled: bool | None = None
    dictation_language: DictationLanguage | None = None
    auto_refine_voice: bool | None = None
    whisper_model: WhisperModelName | None = None
    sidebar_width: int | None = None
    chat_width: int | None = None
    chat_content_width: ChatContentWidth | None = None
    send_shortcut: SendShortcut | None = None
    terminal_height: int | None = None
    sidebar_open: bool | None = None
    terminal_open: bool | None = None
    chat_open: bool | None = None
    editor_shortcuts: dict[str, str] | None = None


class EditorContextIn(BaseModel):
    active_file: str | None = None
    cursor_line: int | None = None
    cursor_col: int | None = None
    open_files: list[str] = Field(default_factory=list)


class ChatTurnRequest(BaseModel):
    content: str
    mode: AgentMode = "execute"
    reasoning_effort: ReasoningEffort = "auto"
    quality_profile: QualityProfile = "standard"
    diff_policy: DiffPolicy = "auto"
    auto_approve_readonly_cmds: bool = True
    auto_yield_gpu: bool | None = None
    command_policy: CommandPolicy | None = None
    attachments: list[str] = Field(default_factory=list)
    editor_context: EditorContextIn | None = None


class QuestionAnswerItem(BaseModel):
    question: str
    selected: list[str] = Field(default_factory=list)
    custom_text: str = ""


class QuestionResponseIn(BaseModel):
    cancelled: bool = False
    mode: Literal["answer", "clarify"] = "answer"
    clarification_question: str = ""
    answers: list[QuestionAnswerItem] = Field(default_factory=list)


class TelemetryOut(BaseModel):
    llama_server_online: bool
    llama_is_processing: bool = False
    llama_base_url: str
    llm_engine: str = "llama.cpp"
    llm_engine_label: str = "llama-server"
    active_model_label: str | None = None
    vision_mode: str | None = None
    drafter: str | None = None
    vram_used_mib: int | None = None
    vram_free_mib: int | None = None
    vram_total_mib: int | None = None
    gpu_utilization_pct: int | None = None
    ram_used_gb: float
    ram_available_gb: float
    ram_total_gb: float
    ctx_size: int
    last_gen_tps: float | None = None
    last_prompt_tps: float | None = None
    active_model: str | None = None
    n_cpu_moe: int | None = None
    mtp_enabled: bool | None = None
    gpu_yield_state: str = "active"
    gpu_yield_owner: str | None = None
    gpu_yield_manual: bool = False
    llm_loading: bool = False
    llm_load_percent: int | None = None
    llm_is_remote: bool = False
