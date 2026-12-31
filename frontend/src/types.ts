export type AgentMode = 'plan' | 'execute' | 'orchestrator';
export type ReasoningEffort = 'auto' | 'off' | 'low' | 'high' | 'xhigh';
export type QualityProfile = 'standard' | 'max_quality';
export type DiffPolicy = 'ask' | 'auto';
export type CommandPolicy = 'strict' | 'smart' | 'workspace_auto';
export type DecisionType = 'approve' | 'reject';
export type DiffReviewStatus = 'unreviewed' | 'accepted' | 'rejected' | 'reverted';
export type ReviewDecision = 'accept' | 'reject';
export type ThemeName = 'system' | 'antigravity' | 'midnight' | 'monokai' | 'light';
export type SendShortcut = 'enter' | 'ctrl_enter';
export type ChatContentWidth = 'compact' | 'normal' | 'wide';
export type DictationLanguage = 'es' | 'en' | 'auto';
export type WhisperModelName = 'small' | 'medium' | 'large-v3-turbo';
export type FileKind = 'text' | 'image' | 'video' | 'audio' | 'pdf' | 'binary';

export interface UiSettings {
  theme: ThemeName;
  mode: AgentMode;
  reasoning_effort: ReasoningEffort;
  quality_profile?: QualityProfile;
  diff_policy: DiffPolicy;
  auto_approve_readonly_cmds: boolean;
  auto_yield_gpu?: boolean;
  auto_learn_memory?: boolean;
  command_policy: CommandPolicy;
  allowed_command_prefixes: string[];
  keep_original_image: boolean;
  sound_enabled: boolean;
  dictation_language: DictationLanguage;
  auto_refine_voice: boolean;
  whisper_model: WhisperModelName;
  sidebar_width: number;
  chat_width: number;
  chat_content_width?: ChatContentWidth;
  send_shortcut?: SendShortcut;
  terminal_height: number;
  sidebar_open: boolean;
  terminal_open: boolean;
  chat_open: boolean;
  editor_shortcuts?: Record<string, string>;
}

export interface GitChangeItem {
  path: string;
  status: 'M' | 'U' | 'A' | 'D' | 'R' | string;
}

export interface SearchMatch {
  path: string;
  line: number;
  text: string;
  highlights?: [number, number][];
}

export interface SearchProjectOptions {
  path?: string;
  caseSensitive?: boolean;
  wholeWord?: boolean;
  useRegex?: boolean;
  includeGlob?: string;
  excludeGlob?: string;
  includeIgnored?: boolean;
  sessionId?: string | null;
  signal?: AbortSignal;
}

export interface GitSummary {
  is_git_repo: boolean;
  branch?: string | null;
  dirty_count?: number;
}

export interface Project {
  id: string;
  name: string;
  root_path: string;
  is_scratch?: boolean;
  git: GitSummary;
  created_at: string;
  updated_at: string;
}

export interface FileTreeEntry {
  path: string;
  name: string;
  is_dir: boolean;
  depth: number;
  size: number | null;
  has_children?: boolean;
}

export type TaskStepStatus = 'pending' | 'in_progress' | 'done' | 'failed' | 'skipped';

export interface TaskStepItem {
  title: string;
  status: TaskStepStatus;
}

export interface TurnVerificationSummary {
  edited_files: string[];
  verified: boolean;
  verification_commands: string[];
  reviewed: boolean;
  quality_profile?: QualityProfile;
  unresolved_syntax_warnings?: Record<string, string>;
}

export interface Session {
  id: string;
  project_id: string;
  title: string;
  mode: AgentMode;
  reasoning_effort: ReasoningEffort;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  compacted_summary: string | null;
  pinned?: boolean;
  archived?: boolean;
  forked_from_session_id?: string | null;
  forked_from_message_id?: string | null;
  steps?: TaskStepItem[];
  is_running?: boolean;
  has_pending_question?: boolean;
  created_at: string;
  updated_at: string;
}

export interface ToolCallItem {
  id: string;
  type: 'function';
  function: {
    name: string;
    arguments: string;
  };
}

export interface Message {
  id: string;
  session_id: string;
  role: 'user' | 'assistant' | 'tool' | 'system' | 'error';
  content: string | null;
  reasoning_content: string | null;
  tool_calls: ToolCallItem[] | null;
  tool_call_id: string | null;
  attachments: string[];
  attachment_previews?: Record<string, string> | null;
  usage: {
    prompt_tokens?: number;
    completion_tokens?: number;
    timings?: {
      prompt_per_second?: number;
      predicted_per_second?: number;
    };
  } | null;
  created_at: string;
}

export interface DiffProposal {
  id: string;
  session_id: string;
  project_id: string;
  rel_path: string;
  diff_text: string;
  existed_before: boolean;
  status: 'pending' | 'approved' | 'rejected' | 'reverted';
  review_status?: DiffReviewStatus;
  created_at: string;
  resolved_at: string | null;
}

export interface CommandApproval {
  id: string;
  session_id: string;
  project_id: string;
  command: string;
  cwd_rel: string;
  status: 'pending' | 'approved' | 'rejected' | 'executed';
  risk_level?: string | null;
  risk_reason?: string | null;
  suggested_prefix?: string | null;
  summary?: string | null;
  exit_code: number | null;
  stdout: string | null;
  stderr: string | null;
  created_at: string;
  resolved_at: string | null;
}

export interface Artifact {
  id: string;
  session_id: string;
  project_id: string;
  filename: string;
  title: string;
  content: string;
  created_at: string;
}

export interface Attachment {
  id: string;
  project_id: string;
  kind: 'image' | 'video' | 'pdf';
  original_filename: string;
  frame_count: number;
  preview_url?: string | null;
  metadata: {
    original_width?: number;
    original_height?: number;
    width?: number;
    height?: number;
    resized?: boolean;
    fps?: number;
    max_frames?: number;
    page_count?: number;
    rendered_pages?: number;
    has_text?: boolean;
    text_truncated?: boolean;
  };
  created_at: string;
}

export interface SessionDetail {
  session: Session;
  messages: Message[];
  has_more_messages?: boolean;
  oldest_rowid?: number | null;
  diffs: DiffProposal[];
  command_approvals: CommandApproval[];
  artifacts: Artifact[];
  is_running: boolean;
  pending_question?: PendingUserQuestion | null;
}

export interface MessagesPage {
  messages: Message[];
  has_more: boolean;
  oldest_rowid: number | null;
}

export interface Telemetry {
  llama_server_online: boolean;
  llama_is_processing?: boolean;
  llama_base_url: string;
  llm_engine?: 'basalt' | 'llama.cpp' | string;
  llm_engine_label?: string;
  active_model_label?: string | null;
  vision_mode?: string | null;
  drafter?: string | null;
  vram_used_mib: number | null;
  vram_free_mib: number | null;
  vram_total_mib: number | null;
  gpu_utilization_pct?: number | null;
  ram_used_gb: number;
  ram_available_gb: number;
  ram_total_gb: number;
  ctx_size: number;
  last_gen_tps: number | null;
  last_prompt_tps: number | null;
  active_model: string | null;
  n_cpu_moe: number | null;
  mtp_enabled: boolean | null;
  gpu_yield_state?: string;
  gpu_yield_owner?: string | null;
  gpu_yield_manual?: boolean;
  llm_loading?: boolean;
  llm_load_percent?: number | null;
  llm_is_remote?: boolean;
}

export interface BasaltPackInfo {
  id: string;
  name: string;
  folder: string;
  quant: string;
  path: string;
  size_bytes: number;
  size_gb: number;
  supports_vision: boolean;
  is_active: boolean;
}

export interface RadarModelFile {
  name: string;
  size_gb: number;
  size_bytes: number;
}

export interface RadarModelItem {
  repo: string;
  name: string;
  url: string;
  last_modified?: string | null;
  min_size_gb?: number | null;
  files: RadarModelFile[];
  fit: 'compatible' | 'tight' | 'too_large' | 'unknown';
  fit_label: string;
  installed: boolean;
}

export interface BasaltUpdateJob {
  job_id: string;
  version: string;
  release_name: string;
  asset_name: string;
  dest_dir: string;
  total_bytes: number;
  bytes_downloaded: number;
  percent: number;
  status: 'queued' | 'downloading' | 'extracting' | 'completed' | 'failed' | 'cancelled';
  speed_mbps: number;
  error: string | null;
  previous_dir: string | null;
}

export interface UpdatesRadarPayload {
  checked_at: number;
  from_cache: boolean;
  hardware: {
    vram_total_mib: number;
    vram_total_gb: number;
    ram_total_gb: number;
  };
  basalt: {
    installed: boolean;
    version?: string | null;
    path?: string | null;
    latest_version?: string | null;
    published_at?: string | null;
    release_url: string;
    release_name?: string | null;
    update_available: boolean;
  };
  models: RadarModelItem[];
  qwen_upstream: { repo: string; url: string; last_modified?: string | null }[];
  errors: string[];
  summary: {
    basalt_update_available: boolean;
    compatible_uninstalled_count: number;
    qwen_new_gen_count: number;
    has_alert: boolean;
  };
}

export interface LocalModelInfo {
  id: string;
  name: string;
  folder: string;
  quant: string;
  path: string;
  mmproj_path: string | null;
  supports_vision: boolean;
  shards: number;
  size_bytes: number;
  size_gb: number;
  recommended_n_cpu_moe: number;
  recommended_ctx_size: number;
  is_active: boolean;
}

export interface HfCatalogItem {
  repo: string;
  name: string;
  description: string;
  recommended_note: string;
  kind?: 'gguf' | 'basalt';
}

export interface HfSearchResult {
  repo: string;
  name: string;
  author: string;
  downloads: number;
  likes: number;
  updated_at: string;
  tags: string[];
}

export interface HfRepoVariant {
  id: string;
  name: string;
  quant: string;
  files: { path: string; size_bytes: number }[];
  size_bytes: number;
  size_gb: number;
  shards: number;
}

export interface HfInspectResult {
  repo: string;
  variants: HfRepoVariant[];
  mmproj_files: { path: string; filename: string; size_bytes: number }[];
}

export interface ModelInstallJob {
  job_id: string;
  repo: string;
  variant_name: string;
  dest_dir: string;
  total_bytes: number;
  bytes_downloaded: number;
  percent: number;
  status: 'queued' | 'downloading' | 'completed' | 'failed' | 'cancelled';
  current_file: string;
  speed_mbps: number;
  error: string | null;
}

export interface SubagentStatus {
  role: string;
  mode: string;
  step?: number;
  max_steps?: number;
}

export interface QueuedMessage {
  id: string;
  content: string;
  createdAt: number;
}

export type ViewerTarget =
  | { kind: 'file'; path: string; content: string; line?: number }
  | { kind: 'artifact'; artifact: Artifact }
  | null;

export interface PreviewGalleryItem {
  path: string;
  title: string;
  description?: string;
  kind?: 'html' | 'svg';
}

export interface PreviewGalleryPayload {
  id: string;
  title: string;
  items: PreviewGalleryItem[];
  active_index?: number;
}

export type EditorTab =
  | {
      id: string;
      kind: 'file';
      path: string;
      fileKind: FileKind;
      content: string;
      savedContent: string;
      rawUrl?: string;
      previewUrl?: string;
      line?: number;
      scrollNonce?: number;
      cursorOffset?: number;
      selectionLen?: number;
      scrollTop?: number;
    }
  | {
      id: string;
      kind: 'artifact';
      artifact: Artifact;
    }
  | {
      id: string;
      kind: 'diff';
      path: string;
      status: string;
      diffText: string;
      isConsolidated?: boolean;
    }
  | {
      id: string;
      kind: 'preview';
      title: string;
      items: PreviewGalleryItem[];
      activeIndex: number;
    };

export interface TerminalEntry {
  id: string;
  command: string;
  cwd: string;
  exit_code: number;
  stdout: string;
  stderr: string;
  timestamp: string;
  source: 'user' | 'agent';
}

export type RunPhase =
  | 'prefill'
  | 'thinking'
  | 'tool_draft'
  | 'responding'
  | 'tool_exec'
  | 'waiting_approval';

export interface StreamingToolDraft {
  index: number;
  name: string;
  chars: number;
  preview: string;
}

export interface LiveToolEvent {
  tool_call_id: string;
  name: string;
  arguments: Record<string, unknown>;
  status: 'running' | 'done';
  output?: string;
}

export interface WsEvent {
  type: string;
  session_id?: string;
  delta?: string;
  phase?: RunPhase;
  index?: number;
  chars?: number;
  preview?: string;
  iteration?: number;
  message?: Message;
  diff?: DiffProposal;
  diffs?: DiffProposal[];
  diff_id?: string;
  decision?: string;
  rel_path?: string;
  approval?: CommandApproval;
  approval_id?: string;
  stream?: 'stdout' | 'stderr';
  chunk?: string;
  artifact?: Artifact;
  preview_gallery?: PreviewGalleryPayload;
  tool_call_id?: string;
  name?: string;
  arguments?: Record<string, unknown>;
  output?: string;
  summary?: string;
  reason?: string;
  detail?: string;
  role?: string;
  mode?: string;
  step?: number;
  max_steps?: number;
  steps?: TaskStepItem[];
  question?: PendingUserQuestion;
  question_id?: string;
  project_path?: string;
  message_id?: string;
  restore_chat?: boolean;
  reverted_paths?: string[];
  gpu_yield?: Record<string, unknown>;
  items?: AutoLearnedMemoryItem[];
}

export interface PendingQuestionItem {
  question: string;
  options: string[];
  is_multi_select: boolean;
}

export interface PendingUserQuestion {
  id: string;
  session_id: string;
  questions: PendingQuestionItem[];
}

export interface QuestionAnswerPayload {
  question: string;
  selected: string[];
  custom_text: string;
}

export interface QuestionSubmitPayload {
  cancelled?: boolean;
  mode?: 'answer' | 'clarify';
  clarification_question?: string;
  answers: QuestionAnswerPayload[];
}

export interface SessionSearchResult {
  message_id: string;
  session_id: string;
  session_title: string;
  role: string;
  snippet: string;
  created_at: string;
}

export interface SessionContextBreakdown {
  session_id: string;
  mode: AgentMode;
  system_tokens: number;
  compacted_summary_tokens: number;
  conversation_tokens: number;
  tool_outputs_tokens: number;
  media_tokens: number;
  tool_schemas_tokens: number;
  total_tokens: number;
  effective_ctx_size: number;
  compaction_threshold: number;
  usage_pct: number;
  prunable_tool_count: number;
  prunable_tool_tokens: number;
  kv_prefix_frozen: boolean;
  has_compacted_summary: boolean;
  message_count: number;
  active_files: string[];
}

export interface SessionCompactResponse {
  ok: boolean;
  compacted: boolean;
  summary: string;
  tokens_before: number;
  tokens_after: number;
  effective_ctx_size: number;
  session: Session;
}

export interface SessionBtwResponse {
  ok: boolean;
  question: string;
  answer: string;
  elapsed_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
}

export interface BtwItem {
  id: string;
  question: string;
  answer?: string;
  error?: string;
  loading: boolean;
  elapsedMs?: number;
}

export interface SessionForkResponse {
  session: Session;
  copied_messages: number;
}

export type MemoryScope = 'user' | 'project';
export type SkillScope = 'global' | 'project';
export type MemoryModalTab = 'user' | 'project' | 'skills';

export interface MemoryItem {
  id: string;
  scope: MemoryScope;
  project_id?: string | null;
  category: string;
  title: string;
  content: string;
  source_session_id?: string | null;
  auto_learned?: boolean;
  verified?: boolean;
  created_at: string;
  updated_at: string;
}

export interface SkillItem {
  id: string;
  name: string;
  slug: string;
  scope: SkillScope;
  description: string;
  body?: string;
  state: 'active' | 'stale' | 'archived';
  archived: boolean;
  locked: boolean;
  auto_learned: boolean;
  uses: number;
  last_used_at?: string | null;
  updated_at: string;
  path?: string;
}

export interface AutoLearnedMemoryItem {
  kind?: 'memory' | 'skill';
  id: string;
  scope: 'user' | 'project' | 'global';
  project_id?: string | null;
  name?: string;
  category: string;
  title: string;
  content: string;
  action: 'created' | 'updated';
  previous?: {
    category?: string;
    title?: string;
    content?: string;
    auto_learned?: boolean;
  } | null;
  previous_content?: string | null;
}
