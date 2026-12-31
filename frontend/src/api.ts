import type {
  AgentMode,
  Attachment,
  AutoLearnedMemoryItem,
  BasaltPackInfo,
  BasaltUpdateJob,
  CommandApproval,
  DecisionType,
  DiffProposal,
  FileKind,
  FileTreeEntry,
  GitChangeItem,
  HfCatalogItem,
  HfInspectResult,
  HfSearchResult,
  LocalModelInfo,
  MemoryItem,
  ModelInstallJob,
  Project,
  QuestionSubmitPayload,
  ReasoningEffort,
  ReviewDecision,
  SearchMatch,
  SearchProjectOptions,
  Session,
  SessionBtwResponse,
  SessionCompactResponse,
  SessionContextBreakdown,
  SessionDetail,
  SessionForkResponse,
  SessionSearchResult,
  SkillItem,
  SkillScope,
  MessagesPage,
  Telemetry,
  UiSettings,
  UpdatesRadarPayload,
} from './types';

const API_BASE = (import.meta.env.VITE_API_BASE as string | undefined)?.replace(/\/$/, '') ?? '';

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, init);
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try {
      const data = (await resp.json()) as { detail?: string };
      if (data.detail) msg = data.detail;
    } catch {
      // Ignorar cuerpo no JSON
    }
    throw new Error(msg);
  }
  return (await resp.json()) as T;
}

export function buildSessionWsUrl(sessionId: string): string {
  if (API_BASE) {
    const wsBase = API_BASE.replace(/^http/i, 'ws');
    return `${wsBase}/ws/sessions/${sessionId}`;
  }
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}/ws/sessions/${sessionId}`;
}

export function buildTerminalWsUrl(
  projectId: string,
  shell = 'powershell',
  cwd = '.',
  sessionId?: string | null,
): string {
  const params = new URLSearchParams({ shell, cwd });
  if (sessionId) params.set('session_id', sessionId);
  if (API_BASE) {
    const wsBase = API_BASE.replace(/^http/i, 'ws');
    return `${wsBase}/ws/terminal/${projectId}?${params.toString()}`;
  }
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}/ws/terminal/${projectId}?${params.toString()}`;
}

export const api = {
  getTelemetry: () => request<Telemetry>('/api/telemetry'),

  buildDiagnosticsZipUrl: () => '/api/system/diagnostics.zip',

  releaseGpuYield: () =>
    request<{ ok: boolean; state: string; owner?: string | null }>('/api/gpu/yield/release', {
      method: 'POST',
    }),

  restoreGpuYield: () =>
    request<{ ok: boolean; state: string; engine?: string | null }>('/api/gpu/yield/restore', {
      method: 'POST',
    }),

  getSystemUpdates: (force = false) =>
    request<UpdatesRadarPayload>(`/api/system/updates?force=${force ? 'true' : 'false'}`),

  startBasaltUpdate: () =>
    request<{ ok: boolean; job: BasaltUpdateJob }>('/api/system/basalt/update', { method: 'POST' }),

  getBasaltUpdateStatus: () =>
    request<{ job: BasaltUpdateJob | null }>('/api/system/basalt/update'),

  cancelBasaltUpdate: (jobId: string) =>
    request<{ ok: boolean }>(`/api/system/basalt/update/${jobId}/cancel`, { method: 'POST' }),

  deleteBasaltPrevious: (jobId: string) =>
    request<{ ok: boolean; deleted: string }>(`/api/system/basalt/update/${jobId}/delete-previous`, { method: 'POST' }),

  listModels: () =>
    request<{
      models_dir: string;
      catalog: HfCatalogItem[];
      local: LocalModelInfo[];
      basalt_packs?: BasaltPackInfo[];
      active_engine?: string;
      active_engine_model?: string | null;
      llm_base_url?: string;
    }>('/api/models'),

  searchHfModels: (query: string, limit?: number) => {
    const params = new URLSearchParams({ q: query });
    if (limit !== undefined) params.set('limit', String(limit));
    return request<{ results: HfSearchResult[] }>(`/api/models/search?${params.toString()}`);
  },

  inspectHfRepo: (repo: string) =>
    request<HfInspectResult>('/api/models/inspect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ repo }),
    }),

  installModel: (payload: {
    repo: string;
    variant_name: string;
    files: { path: string; size_bytes: number }[];
    mmproj_file?: { path: string; filename: string; size_bytes: number } | null;
  }) =>
    request<{ ok: boolean; job: ModelInstallJob }>('/api/models/install', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  getInstallStatus: (jobId: string) => request<ModelInstallJob>(`/api/models/install/${jobId}`),

  cancelInstall: (jobId: string) =>
    request<{ ok: boolean }>(`/api/models/install/${jobId}/cancel`, { method: 'POST' }),

  activateModel: (
    modelPath: string,
    opts?: { nCpuMoe?: number; ctxSize?: number; enableVision?: boolean },
  ) =>
    request<{
      ok: boolean;
      active_model: string;
      active_model_name: string;
      ctx_size: number;
      n_cpu_moe: number;
      supports_vision: boolean;
    }>('/api/models/activate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        model_path: modelPath,
        ...(opts?.nCpuMoe !== undefined ? { n_cpu_moe: opts.nCpuMoe } : {}),
        ...(opts?.ctxSize !== undefined ? { ctx_size: opts.ctxSize } : {}),
        ...(opts?.enableVision !== undefined ? { enable_vision: opts.enableVision } : {}),
      }),
    }),

  deleteModel: (modelPath: string) =>
    request<{ ok: boolean; deleted: string[] }>('/api/models/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model_path: modelPath }),
    }),

  getSettings: () => request<{ path: string; settings: UiSettings }>('/api/settings'),

  updateSettings: (updates: Partial<UiSettings>) =>
    request<{ path: string; settings: UiSettings }>('/api/settings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(updates),
    }),

  browseDirectory: (path?: string, showHidden = false) => {
    const params = new URLSearchParams();
    if (path) params.set('path', path);
    if (showHidden) params.set('show_hidden', 'true');
    const qs = params.toString() ? `?${params.toString()}` : '';
    return request<{
      current_path: string;
      parent_path: string | null;
      drives: string[];
      quick_paths: Array<{ label: string; path: string }>;
      directories: Array<{ name: string; path: string; hidden: boolean }>;
      breadcrumbs: Array<{ name: string; path: string }>;
    }>(`/api/system/browse${qs}`);
  },

  pickNativeFolder: (initialDir?: string) =>
    request<{ cancelled: boolean; path: string | null }>('/api/system/pick-folder', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ initial_dir: initialDir || null }),
    }),

  listProjects: () => request<Project[]>('/api/projects'),

  deleteProject: (projectId: string) =>
    request<{ ok: boolean; deleted: string }>(`/api/projects/${projectId}`, { method: 'DELETE' }),

  getScratchProject: () => request<Project>('/api/projects/scratch'),

  openProject: (rootPath: string, name?: string) =>
    request<Project>('/api/projects', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ root_path: rootPath, name }),
    }),

  getProjectTree: (projectId: string, path = '.', sessionId?: string | null) => {
    const params = new URLSearchParams({ path });
    if (sessionId) params.set('session_id', sessionId);
    return request<{ project_id: string; path?: string; entries: FileTreeEntry[]; workspace_root?: string }>(
      `/api/projects/${projectId}/tree?${params.toString()}`,
    );
  },

  listProjectFiles: (projectId: string, sessionId?: string | null) => {
    const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : '';
    return request<{ project_id: string; files: string[] }>(
      `/api/projects/${projectId}/files${qs}`,
    );
  },

  resolveProjectFile: (projectId: string, ref: string, sessionId?: string | null) => {
    const params = new URLSearchParams({ ref });
    if (sessionId) params.set('session_id', sessionId);
    return request<{ path: string }>(
      `/api/projects/${projectId}/resolve-file?${params.toString()}`,
    );
  },

  readProjectFile: (projectId: string, path: string, sessionId?: string | null) => {
    const params = new URLSearchParams({ path });
    if (sessionId) params.set('session_id', sessionId);
    return request<{ path: string; kind?: FileKind; content: string }>(
      `/api/projects/${projectId}/file?${params.toString()}`,
    );
  },

  writeProjectFile: (projectId: string, path: string, content: string, sessionId?: string | null) =>
    request<{ ok: boolean; path: string; size: number }>(
      `/api/projects/${projectId}/file`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, content, ...(sessionId ? { session_id: sessionId } : {}) }),
      },
    ),

  buildRawFileUrl: (projectId: string, path: string, sessionId?: string | null) => {
    const params = new URLSearchParams({ path });
    if (sessionId) params.set('session_id', sessionId);
    return `${API_BASE}/api/projects/${projectId}/raw?${params.toString()}`;
  },

  buildPreviewFileUrl: (projectId: string, path: string, sessionId?: string | null) => {
    const encodedPath = path
      .replace(/\\/g, '/')
      .split('/')
      .filter(Boolean)
      .map((seg) => encodeURIComponent(seg))
      .join('/');
    // El prefijo de sesion va en la RUTA (no en el query) para que los sub-recursos
    // relativos (css/, js/) la hereden al resolverse contra esta URL.
    if (sessionId) {
      return `${API_BASE}/api/projects/${projectId}/preview/session_${encodeURIComponent(sessionId)}/${encodedPath}`;
    }
    return `${API_BASE}/api/projects/${projectId}/preview/${encodedPath}`;
  },

  runTerminalCommand: (projectId: string, command: string, cwd = '.', sessionId?: string | null) =>
    request<{ ok: boolean; exit_code: number; stdout: string; stderr: string; cwd: string }>(
      `/api/projects/${projectId}/terminal`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ command, cwd, ...(sessionId ? { session_id: sessionId } : {}) }),
      },
    ),

  searchProject: (projectId: string, query: string, opts: SearchProjectOptions = {}) => {
    const params = new URLSearchParams({
      query,
      path: opts.path ?? '.',
      case_sensitive: String(Boolean(opts.caseSensitive)),
      whole_word: String(Boolean(opts.wholeWord)),
      use_regex: String(Boolean(opts.useRegex)),
      include_glob: opts.includeGlob ?? '',
      exclude_glob: opts.excludeGlob ?? '',
      include_ignored: String(Boolean(opts.includeIgnored)),
    });
    if (opts.sessionId) params.set('session_id', opts.sessionId);
    return request<{ matches: SearchMatch[]; truncated: boolean; error?: string }>(
      `/api/projects/${projectId}/search?${params.toString()}`,
      opts.signal ? { signal: opts.signal } : undefined,
    );
  },

  replaceInProject: (
    projectId: string,
    payload: {
      query: string;
      replacement: string;
      path?: string;
      case_sensitive?: boolean;
      whole_word?: boolean;
      use_regex?: boolean;
      preserve_case?: boolean;
      include_glob?: string;
      exclude_glob?: string;
      include_ignored?: boolean;
      target_path?: string;
      target_line?: number;
      session_id?: string | null;
    },
  ) =>
    request<{ ok: boolean; files_modified: number; replacements: number; modified_paths: string[] }>(
      `/api/projects/${projectId}/replace`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  getGitStatus: (projectId: string) =>
    request<{ is_git_repo: boolean; branch: string | null; changes: GitChangeItem[] }>(
      `/api/projects/${projectId}/git/status`,
    ),

  getGitDiff: (projectId: string, path: string) =>
    request<{ path: string; status: string; diff_text: string }>(
      `/api/projects/${projectId}/git/diff?path=${encodeURIComponent(path)}`,
    ),

  createFsItem: (projectId: string, path: string, isDir: boolean, sessionId?: string | null) =>
    request<{ ok: boolean; path: string; is_dir: boolean }>(
      `/api/projects/${projectId}/fs/create`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, is_dir: isDir, ...(sessionId ? { session_id: sessionId } : {}) }),
      },
    ),

  renameFsItem: (projectId: string, oldPath: string, newPath: string, sessionId?: string | null) =>
    request<{ ok: boolean; path: string }>(
      `/api/projects/${projectId}/fs/rename`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          old_path: oldPath,
          new_path: newPath,
          ...(sessionId ? { session_id: sessionId } : {}),
        }),
      },
    ),

  copyFsItem: (projectId: string, srcPath: string, dstPath: string, sessionId?: string | null) =>
    request<{ ok: boolean; path: string }>(
      `/api/projects/${projectId}/fs/copy`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          src_path: srcPath,
          dst_path: dstPath,
          ...(sessionId ? { session_id: sessionId } : {}),
        }),
      },
    ),

  deleteFsItem: (projectId: string, path: string, sessionId?: string | null) => {
    const params = new URLSearchParams({ path });
    if (sessionId) params.set('session_id', sessionId);
    return request<{ ok: boolean; deleted: string }>(
      `/api/projects/${projectId}/fs?${params.toString()}`,
      {
        method: 'DELETE',
      },
    );
  },

  revealFsItem: (projectId: string, path: string, sessionId?: string | null) =>
    request<{ ok: boolean; path: string }>(
      `/api/projects/${projectId}/fs/reveal`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, ...(sessionId ? { session_id: sessionId } : {}) }),
      },
    ),

  listSessions: (projectId: string) => request<Session[]>(`/api/projects/${projectId}/sessions`),

  createSession: (
    projectId: string,
    payload: { title?: string; mode?: AgentMode; reasoning_effort?: ReasoningEffort },
  ) =>
    request<Session>(`/api/projects/${projectId}/sessions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  getSessionDetail: (sessionId: string, limit = 80) =>
    request<SessionDetail>(`/api/sessions/${sessionId}?limit=${limit}`),

  getSessionMessages: (sessionId: string, opts?: { beforeRowid?: number | null; limit?: number }) => {
    const params = new URLSearchParams();
    params.set('limit', String(opts?.limit ?? 80));
    if (opts?.beforeRowid) params.set('before_rowid', String(opts.beforeRowid));
    return request<MessagesPage>(`/api/sessions/${sessionId}/messages?${params.toString()}`);
  },

  cancelSession: (sessionId: string) =>
    request<{ ok: boolean; cancelled: boolean }>(`/api/sessions/${sessionId}/cancel`, {
      method: 'POST',
    }),

  deleteSession: (sessionId: string) =>
    request<{ ok: boolean; deleted: boolean; session_id: string }>(`/api/sessions/${sessionId}`, {
      method: 'DELETE',
    }),

  updateSession: (
    sessionId: string,
    patch: { title?: string; pinned?: boolean; archived?: boolean },
  ) =>
    request<Session>(`/api/sessions/${sessionId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    }),

  renameSession: (sessionId: string, title: string) =>
    request<Session>(`/api/sessions/${sessionId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title }),
    }),

  forkSession: (
    sessionId: string,
    payload: { up_to_message_id?: string | null; title?: string | null } = {},
  ) =>
    request<SessionForkResponse>(`/api/sessions/${sessionId}/fork`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  searchSessions: (projectId: string, query: string, limit = 40) =>
    request<{ results: SessionSearchResult[] }>(
      `/api/projects/${projectId}/sessions/search?q=${encodeURIComponent(query)}&limit=${limit}`,
    ),

  exportSessionMarkdown: (sessionId: string) =>
    request<{ session_id: string; title: string; markdown: string }>(
      `/api/sessions/${sessionId}/export`,
    ),

  handoffSession: (sessionId: string) =>
    request<{ session: Session; handoff_summary: string }>(
      `/api/sessions/${sessionId}/handoff`,
      { method: 'POST' },
    ),

  getSessionContext: (sessionId: string) =>
    request<SessionContextBreakdown>(`/api/sessions/${sessionId}/context`),

  compactSession: (sessionId: string, focus = '', keepRecent?: number) =>
    request<SessionCompactResponse>(`/api/sessions/${sessionId}/compact`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        focus,
        ...(keepRecent !== undefined ? { keep_recent: keepRecent } : {}),
      }),
    }),

  askBtw: (sessionId: string, question: string) =>
    request<SessionBtwResponse>(`/api/sessions/${sessionId}/btw`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question }),
    }),

  listUserMemories: (query?: string) => {
    const params = new URLSearchParams();
    if (query && query.trim()) params.set('q', query.trim());
    const qs = params.toString();
    return request<{ memories: MemoryItem[] }>(`/api/memories/user${qs ? `?${qs}` : ''}`);
  },

  upsertUserMemory: (payload: { title: string; content: string; category?: string }) =>
    request<{ ok: boolean; memory: MemoryItem }>('/api/memories/user', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  deleteUserMemory: (memoryId: string) =>
    request<{ ok: boolean; deleted: boolean; id: string }>(`/api/memories/user/${memoryId}`, {
      method: 'DELETE',
    }),

  listProjectMemories: (projectId: string, query?: string) => {
    const params = new URLSearchParams();
    if (query && query.trim()) params.set('q', query.trim());
    const qs = params.toString();
    return request<{ memories: MemoryItem[] }>(
      `/api/projects/${projectId}/memories${qs ? `?${qs}` : ''}`,
    );
  },

  upsertProjectMemory: (
    projectId: string,
    payload: { title: string; content: string; category?: string },
  ) =>
    request<{ ok: boolean; memory: MemoryItem }>(`/api/projects/${projectId}/memories`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  deleteProjectMemory: (projectId: string, memoryId: string) =>
    request<{ ok: boolean; deleted: boolean; id: string }>(
      `/api/projects/${projectId}/memories/${memoryId}`,
      { method: 'DELETE' },
    ),

  undoMemoryChange: (item: AutoLearnedMemoryItem) =>
    request<{ ok: boolean; reverted: string; id?: string; memory?: MemoryItem }>(
      '/api/memories/undo',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          kind: item.kind ?? 'memory',
          scope: item.scope,
          id: item.id,
          project_id: item.project_id ?? null,
          name: item.name ?? null,
          action: item.action,
          previous: item.previous ?? null,
          previous_content: item.previous_content ?? null,
        }),
      },
    ),

  listSkills: (projectId?: string | null, includeArchived = true) => {
    const params = new URLSearchParams();
    if (projectId) params.set('project_id', projectId);
    params.set('include_archived', includeArchived ? 'true' : 'false');
    return request<{ skills: SkillItem[] }>(`/api/skills?${params.toString()}`);
  },

  upsertSkill: (payload: {
    scope: SkillScope;
    project_id?: string | null;
    name: string;
    description: string;
    body: string;
  }) =>
    request<{ ok: boolean; scope: SkillScope; name: string; action: string }>('/api/skills', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  lockSkill: (scope: SkillScope, name: string, locked: boolean, projectId?: string | null) =>
    request<{ ok: boolean; locked: boolean }>(`/api/skills/${scope}/${encodeURIComponent(name)}/lock`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ locked, project_id: projectId ?? null }),
    }),

  restoreSkill: (scope: SkillScope, name: string, projectId?: string | null) => {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    return request<{ ok: boolean; state: string }>(
      `/api/skills/${scope}/${encodeURIComponent(name)}/restore${qs}`,
      { method: 'POST' },
    );
  },

  deleteSkill: (scope: SkillScope, name: string, projectId?: string | null) => {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    return request<{ ok: boolean; deleted: boolean }>(
      `/api/skills/${scope}/${encodeURIComponent(name)}${qs}`,
      { method: 'DELETE' },
    );
  },

  curateSkills: (projectId?: string | null) => {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    return request<{ ok: boolean; marked_stale: string[]; archived: string[] }>(
      `/api/skills/curate${qs}`,
      { method: 'POST' },
    );
  },

  decideDiff: (diffId: string, decision: DecisionType) =>
    request<{ ok: boolean; resolved_live: boolean; decision?: DecisionType; diff?: DiffProposal }>(
      `/api/diffs/${diffId}/decision`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ decision }),
      },
    ),

  revertDiff: (diffId: string) =>
    request<{ ok: boolean; diff: DiffProposal }>(`/api/diffs/${diffId}/revert`, {
      method: 'POST',
    }),

  reviewSessionDiffs: (sessionId: string, decision: ReviewDecision, relPath?: string) =>
    request<{ ok: boolean; decision: ReviewDecision; diffs: DiffProposal[] }>(
      `/api/sessions/${sessionId}/diffs/review`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ decision, ...(relPath ? { rel_path: relPath } : {}) }),
      },
    ),

  revertLastTurnDiffs: (sessionId: string) =>
    request<{ ok: boolean; reverted_count: number; diffs: DiffProposal[] }>(
      `/api/sessions/${sessionId}/diffs/revert-last-turn`,
      {
        method: 'POST',
      },
    ),

  restoreCheckpoint: (sessionId: string, messageId: string, restoreChat: boolean) =>
    request<{
      ok: boolean;
      message_id: string;
      restore_chat: boolean;
      restored_prompt: string;
      reverted_count: number;
      reverted_paths: string[];
      diffs: DiffProposal[];
    }>(`/api/sessions/${sessionId}/checkpoints/restore`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message_id: messageId, restore_chat: restoreChat }),
    }),

  decideCommand: (approvalId: string, decision: DecisionType, alwaysAllowPrefix?: string) =>
    request<{
      ok: boolean;
      resolved_live: boolean;
      decision?: DecisionType;
      approval?: CommandApproval;
      updated_settings?: UiSettings;
    }>(
      `/api/approvals/${approvalId}/decision`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          decision,
          ...(alwaysAllowPrefix ? { always_allow_prefix: alwaysAllowPrefix } : {}),
        }),
      },
    ),

  answerUserQuestion: (
    questionId: string,
    payload: QuestionSubmitPayload,
  ) =>
    request<{ ok: boolean; resolved: boolean; question_id: string }>(
      `/api/questions/${questionId}/answer`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  uploadMedia: (
    projectId: string,
    file: File,
    options?: { keepOriginal?: boolean; fps?: number; maxFrames?: number },
  ) => {
    const form = new FormData();
    form.append('project_id', projectId);
    form.append('file', file);
    form.append('keep_original', String(Boolean(options?.keepOriginal)));
    form.append('fps', String(options?.fps ?? 1.0));
    form.append('max_frames', String(options?.maxFrames ?? 12));
    return request<Attachment>('/api/uploads/media', {
      method: 'POST',
      body: form,
    });
  },

  getAttachmentInfo: (attachmentId: string) =>
    request<Attachment>(`/api/uploads/attachments/${encodeURIComponent(attachmentId)}`),

  buildAttachmentRawUrl: (attachmentId: string) =>
    `${API_BASE}/api/uploads/attachments/${encodeURIComponent(attachmentId)}/raw`,

  transcribeAudio: (
    blob: Blob,
    options?: {
      projectId?: string | null;
      sessionId?: string | null;
      draftContext?: string | null;
      language?: string;
      interim?: boolean;
      refine?: boolean;
      signal?: AbortSignal;
    },
  ) => {
    const form = new FormData();
    form.append('file', blob, 'dictation.wav');
    if (options?.projectId) form.append('project_id', options.projectId);
    if (options?.sessionId) form.append('session_id', options.sessionId);
    if (options?.draftContext?.trim()) form.append('draft_context', options.draftContext.trim());
    form.append('language', options?.language ?? 'es');
    form.append('interim', String(Boolean(options?.interim)));
    form.append('refine', String(options?.refine ?? true));
    return request<{
      raw_text: string;
      text: string;
      refined: boolean;
      language: string;
      duration_s: number;
    }>('/api/audio/transcribe', {
      method: 'POST',
      body: form,
      signal: options?.signal,
    });
  },
};
