import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { api, buildSessionWsUrl } from './api';
import { playApprovalChime, playDoneChime, playErrorTone, unlockAudio } from './sound';
import { loadPersistedTabs, savePersistedTabs } from './utils/tabPersistence';
import { loadPersistedDirs, savePersistedDirs } from './utils/dirPersistence';
import {
  readInitialTabLocation,
  readPreferredSessionForProject,
  writeTabProject,
  writeTabSession,
} from './utils/tabSessionState';
import { ChatPane } from './components/ChatPane';
import { AutoLearnToast, type AutoLearnNotification } from './components/AutoLearnToast';
import { EditorPane } from './components/EditorPane';
import { isWebPreviewablePath } from './components/HtmlPreviewFrame';
import { ResizeHandle } from './components/ResizeHandle';
import { Sidebar } from './components/Sidebar';
import { TelemetryBar } from './components/TelemetryBar';
import { TerminalPanel, type BottomPanelTab } from './components/TerminalPanel';
import { TopBar } from './components/TopBar';

const ModelManagerModal = lazy(() =>
  import('./components/ModelManagerModal').then((m) => ({ default: m.ModelManagerModal })),
);
const OpenProjectModal = lazy(() =>
  import('./components/OpenProjectModal').then((m) => ({ default: m.OpenProjectModal })),
);
const QuickOpenModal = lazy(() =>
  import('./components/QuickOpenModal').then((m) => ({ default: m.QuickOpenModal })),
);
const ContextInspectorModal = lazy(() =>
  import('./components/ContextInspectorModal').then((m) => ({ default: m.ContextInspectorModal })),
);
const MemoryManagerModal = lazy(() =>
  import('./components/MemoryManagerModal').then((m) => ({ default: m.MemoryManagerModal })),
);
const SettingsModal = lazy(() =>
  import('./components/SettingsModal').then((m) => ({ default: m.SettingsModal })),
);

function useEventCallback<Args extends unknown[], R>(fn: (...args: Args) => R): (...args: Args) => R {
  const ref = useRef(fn);
  useLayoutEffect(() => {
    ref.current = fn;
  });
  return useCallback((...args: Args) => ref.current(...args), []);
}
import type {
  AgentMode,
  Artifact,
  Attachment,
  AutoLearnedMemoryItem,
  BasaltPackInfo,
  BtwItem,
  CommandApproval,
  CommandPolicy,
  DecisionType,
  DiffProposal,
  EditorTab,
  FileTreeEntry,
  GitChangeItem,
  PreviewGalleryItem,
  PreviewGalleryPayload,
  HfCatalogItem,
  LiveToolEvent,
  LocalModelInfo,
  MemoryModalTab,
  Message,
  PendingUserQuestion,
  Project,
  QualityProfile,
  QuestionSubmitPayload,
  QueuedMessage,
  ReasoningEffort,
  ReviewDecision,
  RunPhase,
  Session,
  SessionContextBreakdown,
  StreamingToolDraft,
  SubagentStatus,
  TaskStepItem,
  Telemetry,
  TerminalEntry,
  TurnVerificationSummary,
  UiSettings,
  WsEvent,
} from './types';

const DEFAULT_UI_SETTINGS: UiSettings = {
  theme: 'antigravity',
  mode: 'execute',
  reasoning_effort: 'auto',
  quality_profile: 'max_quality',
  diff_policy: 'auto',
  auto_approve_readonly_cmds: true,
  auto_yield_gpu: false,
  auto_learn_memory: true,
  command_policy: 'smart',
  allowed_command_prefixes: [],
  keep_original_image: false,
  sound_enabled: true,
  dictation_language: 'es',
  auto_refine_voice: true,
  whisper_model: 'small',
  sidebar_width: 250,
  chat_width: 440,
  chat_content_width: 'normal',
  send_shortcut: 'enter',
  terminal_height: 210,
  sidebar_open: true,
  terminal_open: true,
  chat_open: true,
};

export function App() {
  const [uiSettings, setUiSettings] = useState<UiSettings>(DEFAULT_UI_SETTINGS);
  const [settingsPath, setSettingsPath] = useState<string>('config/ui_settings.json');
  const [settingsModalOpen, setSettingsModalOpen] = useState(false);
  const [memoryModalOpen, setMemoryModalOpen] = useState(false);
  const [memoryModalTab, setMemoryModalTab] = useState<MemoryModalTab>('user');
  const [autoLearnNotice, setAutoLearnNotice] = useState<AutoLearnNotification | null>(null);
  const [quickOpenVisible, setQuickOpenVisible] = useState(false);

  const [projects, setProjects] = useState<Project[]>([]);
  const [activeProject, setActiveProject] = useState<Project | null>(null);
  const [treeByDir, setTreeByDir] = useState<Record<string, FileTreeEntry[]>>({});
  const [scratchWorkspaceRoot, setScratchWorkspaceRoot] = useState<string | null>(null);
  const [expandedDirs, setExpandedDirs] = useState<Record<string, boolean>>({});
  const [loadingDirs, setLoadingDirs] = useState<Record<string, boolean>>({});
  const [sessions, setSessions] = useState<Session[]>([]);
  const [activeSession, setActiveSession] = useState<Session | null>(null);

  const [messages, setMessages] = useState<Message[]>([]);
  // Paginacion inversa del historial: solo se cargan los ultimos mensajes
  // al abrir la sesion; los anteriores se piden al scrollear hacia arriba.
  const [hasMoreMessages, setHasMoreMessages] = useState(false);
  const [loadingOlderMessages, setLoadingOlderMessages] = useState(false);
  const oldestRowidRef = useRef<number | null>(null);
  const loadingOlderRef = useRef(false);
  const [diffs, setDiffs] = useState<DiffProposal[]>([]);
  const [commands, setCommands] = useState<CommandApproval[]>([]);
  const [artifacts, setArtifacts] = useState<Artifact[]>([]);

  const [mode, setMode] = useState<AgentMode>('execute');
  const [reasoningEffort, setReasoningEffort] = useState<ReasoningEffort>('auto');
  const [qualityProfile, setQualityProfile] = useState<QualityProfile>('max_quality');
  const [handoffBusy, setHandoffBusy] = useState(false);
  const [contextInspectorOpen, setContextInspectorOpen] = useState(false);
  const [contextBreakdown, setContextBreakdown] = useState<SessionContextBreakdown | null>(null);
  const [contextLoading, setContextLoading] = useState(false);
  const [contextError, setContextError] = useState<string | null>(null);
  const [compactingBusy, setCompactingBusy] = useState(false);
  const [btwBySession, setBtwBySession] = useState<Record<string, BtwItem[]>>({});
  const [queuedMessagesBySession, setQueuedMessagesBySession] = useState<Record<string, QueuedMessage[]>>({});
  const queuedBySessionRef = useRef<Record<string, QueuedMessage[]>>({});
  queuedBySessionRef.current = queuedMessagesBySession;
  const sessionsRef = useRef<Session[]>([]);
  sessionsRef.current = sessions;
  const handleSendMessageRef = useRef<
    (content: string, options?: { usePendingAttachments?: boolean }) => void
  >(() => {});
  const [lastVerificationBySession, setLastVerificationBySession] = useState<
    Record<string, TurnVerificationSummary>
  >({});

  const [isRunning, setIsRunning] = useState(false);
  const isRunningRef = useRef(isRunning);
  useEffect(() => {
    isRunningRef.current = isRunning;
  }, [isRunning]);
  const [runPhase, setRunPhase] = useState<RunPhase>('prefill');
  const [runStartedAt, setRunStartedAt] = useState<number | null>(null);
  const [streamThinking, setStreamThinking] = useState('');
  const [streamContent, setStreamContent] = useState('');
  const [draftingTools, setDraftingTools] = useState<StreamingToolDraft[]>([]);
  const [liveTools, setLiveTools] = useState<LiveToolEvent[]>([]);
  const [subagentStatus, setSubagentStatus] = useState<SubagentStatus | null>(null);
  const [liveTaskSteps, setLiveTaskSteps] = useState<TaskStepItem[]>([]);
  const [pendingQuestion, setPendingQuestion] = useState<PendingUserQuestion | null>(null);
  const [sessionInterruptNote, setSessionInterruptNote] = useState<{
    sessionId: string;
    kind: 'disconnect' | 'error' | 'max_iterations';
    message: string;
  } | null>(null);

  const [modelsDir, setModelsDir] = useState('C:\\models');
  const [localModels, setLocalModels] = useState<LocalModelInfo[]>([]);
  const [basaltPacks, setBasaltPacks] = useState<BasaltPackInfo[]>([]);
  const [modelCatalog, setModelCatalog] = useState<HfCatalogItem[]>([]);
  const [modelManagerOpen, setModelManagerOpen] = useState(false);
  const [modelManagerLoaded, setModelManagerLoaded] = useState(false);
  const [activatingModelPath, setActivatingModelPath] = useState<string | null>(null);

  const [pendingAttachments, setPendingAttachments] = useState<Attachment[]>([]);
  const [uploadingMedia, setUploadingMedia] = useState(false);

  // Editor central con pestanas (codigo, imagenes, videos, audio, planes)
  const [openTabs, setOpenTabs] = useState<EditorTab[]>([]);
  const [activeTabId, setActiveTabId] = useState<string | null>(null);
  const [selectedFilePath, setSelectedFilePath] = useState<string | null>(null);
  const [previewReloadSignal, setPreviewReloadSignal] = useState<number>(0);

  // Panel inferior central (Terminal, Aprobaciones y Diffs, Salida), sidebar y chat derecho
  // En pantallas angostas (movil) los paneles laterales arrancan cerrados y se abren como overlay
  const [sidebarOpen, setSidebarOpen] = useState(() => !window.matchMedia('(max-width: 900px)').matches);
  const [terminalOpen, setTerminalOpen] = useState(true);
  const [bottomTab, setBottomTab] = useState<BottomPanelTab>('terminal');
  const [terminalEntries, setTerminalEntries] = useState<TerminalEntry[]>([]);
  const [terminalCwd, setTerminalCwd] = useState<string>('.');
  const [openTerminalNonce, setOpenTerminalNonce] = useState(0);
  const [outputLines, setOutputLines] = useState<string[]>([]);
  const [chatOpen, setChatOpen] = useState(() => !window.matchMedia('(max-width: 900px)').matches);
  const [gitBranch, setGitBranch] = useState<string | null>(null);
  const [gitChanges, setGitChanges] = useState<GitChangeItem[]>([]);
  const [chatInsertReq, setChatInsertReq] = useState<{ text: string; nonce: number; replace?: boolean } | null>(null);
  const [sidebarFocusSearchNonce, setSidebarFocusSearchNonce] = useState<number>(0);

  const [sidebarWidth, setSidebarWidth] = useState<number>(250);
  const [chatWidth, setChatWidth] = useState<number>(440);
  const [terminalHeight, setTerminalHeight] = useState<number>(210);

  const [projectModalOpen, setProjectModalOpen] = useState(false);
  const [telemetry, setTelemetry] = useState<Telemetry | null>(null);
  const [gpuYieldBusy, setGpuYieldBusy] = useState(false);
  const [updateAlertLabel, setUpdateAlertLabel] = useState<string | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const wsRef = useRef<WebSocket | null>(null);
  const soundEnabledRef = useRef(uiSettings.sound_enabled);
  const uiSettingsRef = useRef(uiSettings);
  const openTabsRef = useRef(openTabs);
  const activeTabIdRef = useRef(activeTabId);
  const activeProjectRef = useRef(activeProject);
  const activeSessionRef = useRef(activeSession);
  const pendingQuestionRef = useRef(pendingQuestion);
  const workspaceSeqRef = useRef(0);
  const sessionSeqRef = useRef(0);
  const tabChannelRef = useRef<BroadcastChannel | null>(null);
  const restoringWorkspaceRef = useRef(false);
  const handleSelectFileRef = useRef<(path: string, line?: number) => Promise<void>>(async () => {});
  const handleOpenPreviewGalleryRef = useRef<(gallery: PreviewGalleryPayload) => void>(() => {});
  const settingsTimerRef = useRef<number | null>(null);

  useEffect(() => {
    soundEnabledRef.current = uiSettings.sound_enabled;
    uiSettingsRef.current = uiSettings;
    if (uiSettings.theme === 'system') {
      const mq =
        typeof window !== 'undefined' && typeof window.matchMedia === 'function'
          ? window.matchMedia('(prefers-color-scheme: light)')
          : null;
      const applySystemTheme = () => {
        document.documentElement.dataset.theme = mq?.matches ? 'light' : 'antigravity';
      };
      applySystemTheme();
      if (mq) {
        mq.addEventListener('change', applySystemTheme);
        return () => mq.removeEventListener('change', applySystemTheme);
      }
      return undefined;
    }
    document.documentElement.dataset.theme = uiSettings.theme;
    return undefined;
  }, [uiSettings]);

  useEffect(() => {
    openTabsRef.current = openTabs;
  }, [openTabs]);

  useEffect(() => {
    activeTabIdRef.current = activeTabId;
  }, [activeTabId]);

  useEffect(() => {
    activeProjectRef.current = activeProject;
  }, [activeProject]);

  useEffect(() => {
    activeSessionRef.current = activeSession;
  }, [activeSession]);

  useEffect(() => {
    pendingQuestionRef.current = pendingQuestion;
  }, [pendingQuestion]);

  const notifyProjectSessionsChanged = useCallback((projectId: string) => {
    try {
      tabChannelRef.current?.postMessage({ type: 'sessions_changed', projectId });
    } catch {
      // Ignorar si BroadcastChannel no esta disponible
    }
  }, []);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof BroadcastChannel === 'undefined') return;
    const ch = new BroadcastChannel('graviqwen4.sessions');
    tabChannelRef.current = ch;
    ch.onmessage = (ev) => {
      const payload = ev.data as { type?: string; projectId?: string } | null;
      const curProj = activeProjectRef.current;
      if (payload?.type === 'sessions_changed' && curProj && payload.projectId === curProj.id) {
        void api
          .listSessions(curProj.id)
          .then((list) => {
            if (activeProjectRef.current?.id === curProj.id) {
              setSessions(list);
            }
          })
          .catch(() => {});
      }
    };
    return () => {
      tabChannelRef.current = null;
      ch.close();
    };
  }, []);

  const reloadCleanFileTabs = useCallback((paths: string[]) => {
    const cleanSet = new Set(paths);
    for (const tab of openTabsRef.current) {
      if (tab.kind === 'file' && cleanSet.has(tab.path) && tab.content === tab.savedContent) {
        void handleSelectFileRef.current(tab.path);
      }
    }
  }, []);

  // Persistir tabs abiertos en localStorage (debounced 500ms)
  const tabSaveTimerRef = useRef<number | null>(null);
  useEffect(() => {
    if (!activeProject || activeProject.is_scratch || restoringWorkspaceRef.current) return;
    if (tabSaveTimerRef.current !== null) {
      window.clearTimeout(tabSaveTimerRef.current);
    }
    tabSaveTimerRef.current = window.setTimeout(() => {
      if (restoringWorkspaceRef.current) return;
      const filePaths = openTabs
        .filter((t): t is EditorTab & { kind: 'file' } => t.kind === 'file' && !t.id.startsWith('attachment:'))
        .map((t) => t.path);
      savePersistedTabs(activeProject.id, filePaths, activeTabId);
    }, 500);
    return () => {
      if (tabSaveTimerRef.current !== null) {
        window.clearTimeout(tabSaveTimerRef.current);
      }
    };
  }, [openTabs, activeTabId, activeProject]);

  // Persistir carpetas expandidas en localStorage (debounced 500ms)
  const dirSaveTimerRef = useRef<number | null>(null);
  useEffect(() => {
    if (!activeProject || activeProject.is_scratch || restoringWorkspaceRef.current) return;
    if (dirSaveTimerRef.current !== null) {
      window.clearTimeout(dirSaveTimerRef.current);
    }
    dirSaveTimerRef.current = window.setTimeout(() => {
      if (restoringWorkspaceRef.current) return;
      savePersistedDirs(activeProject.id, expandedDirs);
    }, 500);
    return () => {
      if (dirSaveTimerRef.current !== null) {
        window.clearTimeout(dirSaveTimerRef.current);
      }
    };
  }, [expandedDirs, activeProject]);

  const persistUiSettings = useCallback(async (updates: Partial<UiSettings>) => {
    setUiSettings((prev) => ({ ...prev, ...updates }));
    if (updates.mode) setMode(updates.mode);
    if (updates.reasoning_effort) setReasoningEffort(updates.reasoning_effort);
    if (updates.quality_profile) setQualityProfile(updates.quality_profile);
    try {
      const res = await api.updateSettings(updates);
      setUiSettings(res.settings);
      setSettingsPath(res.path);
    } catch {
      // Mantener cambio local si falla red transitoriamente
    }
  }, []);

  const schedulePersistLayout = useCallback(
    (updates: Partial<UiSettings>) => {
      if (settingsTimerRef.current !== null) {
        window.clearTimeout(settingsTimerRef.current);
      }
      settingsTimerRef.current = window.setTimeout(() => {
        void persistUiSettings(updates);
      }, 350);
    },
    [persistUiSettings],
  );

  const appendOutput = useCallback((line: string) => {
    const ts = new Date().toLocaleTimeString();
    setOutputLines((prev) => [...prev.slice(-199), `[${ts}] ${line}`]);
  }, []);

  const refreshModels = useCallback(async () => {
    try {
      const res = await api.listModels();
      setModelsDir(res.models_dir);
      setLocalModels(res.local);
      setBasaltPacks(res.basalt_packs ?? []);
      setModelCatalog(res.catalog);
    } catch {
      // Silenciar si el backend aun esta iniciando
    }
  }, []);

  const refreshTelemetry = useCallback(async () => {
    try {
      const data = await api.getTelemetry();
      setTelemetry(data);
    } catch {
      // Silenciar fallo transitorio si el backend no responde aun
    }
  }, []);

  useEffect(() => {
    if (telemetry?.llm_engine) {
      void refreshModels();
    }
  }, [telemetry?.llm_engine, telemetry?.active_model_label, refreshModels]);

  const prevLoadedSessionRef = useRef<string | null>(null);

  const handleToggleGpuYield = useCallback(async () => {
    if (gpuYieldBusy) return;
    const isYielded = (telemetry?.gpu_yield_state ?? 'active') !== 'active';
    setGpuYieldBusy(true);
    try {
      if (isYielded) {
        await api.restoreGpuYield();
      } else {
        await api.releaseGpuYield();
      }
      await refreshTelemetry();
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      appendOutput(`GPU Yield: ${msg}`);
    } finally {
      setGpuYieldBusy(false);
    }
  }, [gpuYieldBusy, telemetry?.gpu_yield_state, refreshTelemetry, appendOutput]);
  const loadSessionDetail = useCallback(
    async (
      sessionId: string,
      opts?: { expectedProjectId?: string; expectedWorkspaceSeq?: number },
    ) => {
      const reqSeq = ++sessionSeqRef.current;
      const expectedProjId = opts?.expectedProjectId ?? activeProjectRef.current?.id ?? null;
      const expectedWsSeq = opts?.expectedWorkspaceSeq ?? workspaceSeqRef.current;
      const isSwitchingSession = prevLoadedSessionRef.current !== sessionId;
      const isScratchActive = Boolean(activeProjectRef.current?.is_scratch);
      if (isScratchActive && prevLoadedSessionRef.current && isSwitchingSession) {
        setOpenTabs([]);
        setActiveTabId(null);
        setSelectedFilePath(null);
        setTreeByDir({});
        setExpandedDirs({});
        setLoadingDirs({});
        setScratchWorkspaceRoot(null);
      }

      // Solo la pagina mas reciente: el resto del historial se carga al
      // scrollear hacia arriba (loadOlderMessages).
      const detail = await api.getSessionDetail(sessionId, 80);
      if (sessionSeqRef.current !== reqSeq || workspaceSeqRef.current !== expectedWsSeq) {
        return null;
      }
      const currentProj = activeProjectRef.current;
      if (
        !currentProj ||
        currentProj.id !== detail.session.project_id ||
        (expectedProjId && expectedProjId !== detail.session.project_id)
      ) {
        return null;
      }

      prevLoadedSessionRef.current = detail.session.id;
      activeSessionRef.current = detail.session;
      writeTabSession(detail.session.project_id, detail.session.id, Boolean(currentProj.is_scratch));

      if (isSwitchingSession || !detail.is_running) {
        setStreamThinking('');
        setStreamContent('');
        setDraftingTools([]);
        setLiveTools([]);
        setSubagentStatus(null);
      }
      if (isSwitchingSession) {
        setRunStartedAt(detail.is_running ? Date.now() : null);
        setRunPhase(detail.is_running ? 'thinking' : 'prefill');
        setSessionInterruptNote(null);
      }

      setActiveSession(detail.session);
      setMode(detail.session.mode);
      setReasoningEffort(detail.session.reasoning_effort);
      setMessages(detail.messages);
      setHasMoreMessages(Boolean(detail.has_more_messages));
      oldestRowidRef.current = detail.oldest_rowid ?? null;
      setDiffs(detail.diffs);
      setCommands(detail.command_approvals);
      setArtifacts(detail.artifacts);
      setLiveTaskSteps(detail.session.steps ?? []);
      setPendingQuestion(detail.pending_question ?? null);
      setIsRunning(detail.is_running);
      setSessions((prev) =>
        prev.map((s) =>
          s.id === detail.session.id
            ? {
                ...detail.session,
                is_running: detail.is_running,
                has_pending_question: Boolean(detail.pending_question),
              }
            : s,
        ),
      );

      if (activeProjectRef.current?.is_scratch && activeProjectRef.current.id === detail.session.project_id) {
        try {
          const treeRes = await api.getProjectTree(detail.session.project_id, '.', detail.session.id);
          if (
            sessionSeqRef.current === reqSeq &&
            workspaceSeqRef.current === expectedWsSeq &&
            prevLoadedSessionRef.current === detail.session.id
          ) {
            setTreeByDir({ '.': treeRes.entries });
            setScratchWorkspaceRoot(treeRes.workspace_root ?? null);
          }
        } catch {
          // Ignorar si el arbol temporal aun no esta listo
        }
      }

      return detail;
    },
    [],
  );

  // Carga la pagina de mensajes anteriores (scrollear hacia arriba en el chat).
  // Los mensajes nuevos se prependean conservando sus ids para no duplicar.
  const loadOlderMessages = useCallback(async () => {
    const sid = activeSessionRef.current?.id;
    if (!sid || loadingOlderRef.current) return;
    const before = oldestRowidRef.current;
    if (before == null) return;
    loadingOlderRef.current = true;
    setLoadingOlderMessages(true);
    try {
      const page = await api.getSessionMessages(sid, { beforeRowid: before, limit: 80 });
      if (activeSessionRef.current?.id !== sid) return;
      setMessages((prev) => {
        const known = new Set(prev.map((m) => m.id));
        const fresh = page.messages.filter((m) => !known.has(m.id));
        return fresh.length ? [...fresh, ...prev] : prev;
      });
      oldestRowidRef.current = page.oldest_rowid;
      setHasMoreMessages(page.has_more);
    } catch {
      // Fallo transitorio: el usuario puede reintentar scrolleando de nuevo.
    } finally {
      loadingOlderRef.current = false;
      setLoadingOlderMessages(false);
    }
  }, []);

  const expandedDirsRef = useRef(expandedDirs);
  useEffect(() => {
    expandedDirsRef.current = expandedDirs;
  }, [expandedDirs]);

  const refreshTree = useCallback(async (projectId: string, sessionIdOverride?: string | null) => {
    const sid =
      sessionIdOverride !== undefined
        ? sessionIdOverride
        : activeProjectRef.current?.id === projectId && activeProjectRef.current?.is_scratch
          ? (activeSessionRef.current?.id ?? null)
          : null;
    const dirsToRefresh = [
      '.',
      ...Object.keys(expandedDirsRef.current).filter((k) => expandedDirsRef.current[k]),
    ];
    const results = await Promise.all(
      dirsToRefresh.map(async (dir) => {
        try {
          const res = await api.getProjectTree(projectId, dir, sid);
          return [dir, res.entries, res.workspace_root] as const;
        } catch {
          return [dir, null, undefined] as const;
        }
      }),
    );
    const rootMeta = results.find(([dir]) => dir === '.');
    if (
      rootMeta?.[2] &&
      activeProjectRef.current?.id === projectId &&
      activeProjectRef.current?.is_scratch
    ) {
      setScratchWorkspaceRoot(rootMeta[2]);
    }
    setTreeByDir((prev) => {
      const next = { ...prev };
      for (const [dir, entries] of results) {
        if (entries !== null) next[dir] = entries;
      }
      return next;
    });
  }, []);

  const refreshGit = useCallback(async (projectId: string) => {
    if (activeProjectRef.current?.id === projectId && activeProjectRef.current?.is_scratch) {
      setGitBranch(null);
      setGitChanges([]);
      return;
    }
    try {
      const res = await api.getGitStatus(projectId);
      setGitBranch(res.is_git_repo ? res.branch : null);
      setGitChanges(res.changes ?? []);
    } catch {
      setGitBranch(null);
      setGitChanges([]);
    }
  }, []);

  const loadProjectWorkspace = useCallback(
    async (project: Project, preferredSessionId?: string | null) => {
      const prevProj = activeProjectRef.current;
      if (prevProj && prevProj.id !== project.id && !prevProj.is_scratch) {
        const prevPaths = openTabsRef.current
          .filter((t): t is EditorTab & { kind: 'file' } => t.kind === 'file' && !t.id.startsWith('attachment:'))
          .map((t) => t.path);
        savePersistedTabs(prevProj.id, prevPaths, activeTabIdRef.current);
        savePersistedDirs(prevProj.id, expandedDirsRef.current);
      }

      const wsSeq = ++workspaceSeqRef.current;
      sessionSeqRef.current += 1;
      restoringWorkspaceRef.current = true;
      writeTabProject(project.id, Boolean(project.is_scratch));

      // Limpiar sesion previa sincronicamente antes de activar el nuevo proyecto
      // para evitar renders intermedios con project nuevo + session vieja de otro proyecto.
      prevLoadedSessionRef.current = null;
      activeProjectRef.current = project;
      activeSessionRef.current = null;
      setActiveProject(project);
      setActiveSession(null);
      setSessions([]);
      setMessages([]);
      setDiffs([]);
      setCommands([]);
      setArtifacts([]);
      setLiveTaskSteps([]);
      setPendingQuestion(null);
      setIsRunning(false);
      setRunStartedAt(null);
      setRunPhase('prefill');
      setStreamThinking('');
      setStreamContent('');
      setDraftingTools([]);
      setLiveTools([]);
      setSubagentStatus(null);
      setSessionInterruptNote(null);

      setOpenTabs([]);
      setActiveTabId(null);
      setSelectedFilePath(null);
      setPendingAttachments([]);
      setTreeByDir({});
      setScratchWorkspaceRoot(null);
      setExpandedDirs({});
      setLoadingDirs({});
      setTerminalEntries([]);
      setTerminalCwd('.');

      try {
        if (project.is_scratch) {
          setGitBranch(null);
          setGitChanges([]);
          const sessList = await api.listSessions(project.id);
          if (workspaceSeqRef.current !== wsSeq) return;
          if (sessList.length > 0) {
            setSessions(sessList);
            const candidateSid =
              preferredSessionId && sessList.some((s) => s.id === preferredSessionId)
                ? preferredSessionId
                : readPreferredSessionForProject(project.id, true);
            const candidateObj = candidateSid ? sessList.find((s) => s.id === candidateSid) : undefined;
            const explicitUrlPick = Boolean(preferredSessionId && preferredSessionId === candidateSid);
            const targetSessionId =
              candidateObj && (explicitUrlPick || !candidateObj.archived)
                ? candidateObj.id
                : (sessList.find((s) => !s.archived)?.id ?? sessList[0].id);
            await loadSessionDetail(targetSessionId, {
              expectedProjectId: project.id,
              expectedWorkspaceSeq: wsSeq,
            });
          } else {
            const created = await api.createSession(project.id, {
              title: 'Chat libre',
              mode: uiSettingsRef.current.mode,
              reasoning_effort: uiSettingsRef.current.reasoning_effort,
            });
            if (workspaceSeqRef.current !== wsSeq) return;
            setSessions([created]);
            await loadSessionDetail(created.id, {
              expectedProjectId: project.id,
              expectedWorkspaceSeq: wsSeq,
            });
          }
          return;
        }

        const [treeRes, sessList] = await Promise.all([
          api.getProjectTree(project.id, '.'),
          api.listSessions(project.id),
        ]);
        if (workspaceSeqRef.current !== wsSeq) return;
        setTreeByDir({ '.': treeRes.entries });
        void refreshGit(project.id);

        // Restaurar carpetas expandidas persistidas
        const persistedDirs = loadPersistedDirs(project.id);
        if (persistedDirs && persistedDirs.length > 0) {
          const dirsMap: Record<string, boolean> = {};
          for (const dir of persistedDirs) {
            dirsMap[dir] = true;
          }
          setExpandedDirs(dirsMap);
          const dirResults = await Promise.allSettled(
            persistedDirs.map(async (dir) => {
              const res = await api.getProjectTree(project.id, dir);
              return [dir, res.entries] as const;
            }),
          );
          if (workspaceSeqRef.current !== wsSeq) return;
          setTreeByDir((prev) => {
            const next = { ...prev };
            for (const result of dirResults) {
              if (result.status === 'fulfilled') {
                const [dir, entries] = result.value;
                next[dir] = entries;
              }
            }
            return next;
          });
        }

        // Restaurar tabs persistidos en paralelo
        const persisted = loadPersistedTabs(project.id);
        if (persisted && persisted.filePaths.length > 0) {
          const fileResults = await Promise.allSettled(
            persisted.filePaths.map((filePath) => api.readProjectFile(project.id, filePath)),
          );
          if (workspaceSeqRef.current !== wsSeq) return;
          const restoredTabs: EditorTab[] = [];
          let lastActiveTabId: string | null = null;
          for (const result of fileResults) {
            if (result.status !== 'fulfilled') continue;
            const res = result.value;
            const fKind =
              res.kind && ['image', 'video', 'audio', 'pdf', 'binary'].includes(res.kind)
                ? res.kind
                : 'text';
            const rawUrl =
              fKind === 'image' || fKind === 'video' || fKind === 'audio' || fKind === 'pdf'
                ? api.buildRawFileUrl(project.id, res.path)
                : undefined;
            const previewUrl =
              fKind === 'text' && isWebPreviewablePath(res.path)
                ? api.buildPreviewFileUrl(project.id, res.path)
                : undefined;
            const tabId = `file:${res.path}`;
            restoredTabs.push({
              id: tabId,
              kind: 'file',
              path: res.path,
              fileKind: fKind,
              content: res.content,
              savedContent: res.content,
              rawUrl,
              previewUrl,
              scrollNonce: 1,
            });
            if (persisted.activeTabId === tabId) {
              lastActiveTabId = tabId;
            }
          }
          if (restoredTabs.length > 0) {
            setOpenTabs(restoredTabs);
            const fallbackActive = restoredTabs[restoredTabs.length - 1].id;
            const resolvedActive = lastActiveTabId || fallbackActive;
            setActiveTabId(resolvedActive);
            const activeTabItem = restoredTabs.find((t) => t.id === resolvedActive);
            if (activeTabItem && activeTabItem.kind === 'file') {
              setSelectedFilePath(activeTabItem.path);
            }
          }
        }

        // Restaurar ultima sesion activa recordada para esta pestana/proyecto (o la mas reciente)
        if (sessList.length > 0) {
          setSessions(sessList);
          const candidateSid =
            preferredSessionId && sessList.some((s) => s.id === preferredSessionId)
              ? preferredSessionId
              : readPreferredSessionForProject(project.id, false);
          const candidateObj = candidateSid ? sessList.find((s) => s.id === candidateSid) : undefined;
          const explicitUrlPick = Boolean(preferredSessionId && preferredSessionId === candidateSid);
          const targetSessionId =
            candidateObj && (explicitUrlPick || !candidateObj.archived)
              ? candidateObj.id
              : (sessList.find((s) => !s.archived)?.id ?? sessList[0].id);
          await loadSessionDetail(targetSessionId, {
            expectedProjectId: project.id,
            expectedWorkspaceSeq: wsSeq,
          });
        } else {
          const created = await api.createSession(project.id, {
            title: 'Sesion inicial',
            mode: uiSettingsRef.current.mode,
            reasoning_effort: uiSettingsRef.current.reasoning_effort,
          });
          if (workspaceSeqRef.current !== wsSeq) return;
          setSessions([created]);
          await loadSessionDetail(created.id, {
            expectedProjectId: project.id,
            expectedWorkspaceSeq: wsSeq,
          });
        }
      } finally {
        if (workspaceSeqRef.current === wsSeq) {
          restoringWorkspaceRef.current = false;
        }
      }
    },
    [loadSessionDetail, refreshGit],
  );

  // Carga inicial de settings JSON + proyectos + modelos + polling de telemetria (pausado si la pestana esta oculta)
  useEffect(() => {
    void refreshTelemetry();
    void refreshModels();
    api
      .getSystemUpdates(false)
      .then((res) => {
        if (res.basalt.update_available && res.basalt.latest_version) {
          setUpdateAlertLabel(`Basalt ${res.basalt.latest_version}`);
        } else if (res.summary.qwen_new_gen_count > 0) {
          setUpdateAlertLabel(`Nuevo Qwen (${res.summary.qwen_new_gen_count})`);
        } else {
          setUpdateAlertLabel(null);
        }
      })
      .catch(() => {});
    const tick = () => {
      if (!document.hidden) {
        void refreshTelemetry();
      }
    };
    const onVisibility = () => {
      if (!document.hidden) {
        void refreshTelemetry();
      }
    };
    const timer = window.setInterval(tick, 2500);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [refreshTelemetry, refreshModels]);

  useEffect(() => {
    let mounted = true;
    async function init() {
      try {
        try {
          const cfgRes = await api.getSettings();
          if (mounted && cfgRes.settings) {
            setUiSettings(cfgRes.settings);
            setSettingsPath(cfgRes.path);
            setSidebarWidth(Math.max(180, Math.min(480, cfgRes.settings.sidebar_width || 250)));
            setChatWidth(Math.max(300, Math.min(720, cfgRes.settings.chat_width || 440)));
            setTerminalHeight(Math.max(110, Math.min(460, cfgRes.settings.terminal_height || 210)));
            const isNarrowScreen = window.matchMedia('(max-width: 900px)').matches;
            setSidebarOpen(isNarrowScreen ? false : (cfgRes.settings.sidebar_open ?? true));
            setTerminalOpen(cfgRes.settings.terminal_open);
            setChatOpen(isNarrowScreen ? false : (cfgRes.settings.chat_open ?? true));
            setMode(cfgRes.settings.mode);
            setReasoningEffort(cfgRes.settings.reasoning_effort);
            if (cfgRes.settings.quality_profile === 'max_quality' || cfgRes.settings.quality_profile === 'standard') {
              setQualityProfile(cfgRes.settings.quality_profile);
            }
          }
        } catch {
          // Usar defaults si /api/settings aun no responde
        }

        const list = await api.listProjects();
        if (!mounted) return;
        setProjects(list);
        const tabTarget = readInitialTabLocation();
        const savedProjId = tabTarget.projectId;

        if (savedProjId === '__scratch__' || list.length === 0) {
          const scratch = await api.getScratchProject();
          if (!mounted) return;
          await loadProjectWorkspace(scratch, tabTarget.sessionId);
        } else {
          const foundSaved = savedProjId ? list.find((p) => p.id === savedProjId) : undefined;
          await loadProjectWorkspace(foundSaved ?? list[0], foundSaved ? tabTarget.sessionId : null);
        }
      } catch (err) {
        if (mounted) {
          setErrorMsg(err instanceof Error ? err.message : 'No se pudo conectar con el backend');
        }
      }
    }
    void init();
    return () => {
      mounted = false;
    };
  }, [loadProjectWorkspace]);

  // Conexion WebSocket reactiva con reconexion automatica por sesion activa
  useEffect(() => {
    if (!activeSession?.id) {
      setWsConnected(false);
      return;
    }
    const sid = activeSession.id;
    const projId = activeSession.project_id;
    let closedByEffect = false;
    let reconnectTimer: number | null = null;
    let disconnectGraceTimer: number | null = null;
    let lostConnectionDuringRun = false;

    function connectWs() {
      if (closedByEffect) return;
      const ws = new WebSocket(buildSessionWsUrl(sid));
      wsRef.current = ws;

      ws.onopen = () => {
        if (closedByEffect || activeSessionRef.current?.id !== sid) return;
        if (disconnectGraceTimer !== null) {
          window.clearTimeout(disconnectGraceTimer);
          disconnectGraceTimer = null;
        }
        setWsConnected(true);
        const wasInterrupted = lostConnectionDuringRun;
        lostConnectionDuringRun = false;
        void loadSessionDetail(sid, { expectedProjectId: projId }).then((detail) => {
          if (closedByEffect || !detail || activeSessionRef.current?.id !== sid) return;
          if (detail.is_running) {
            setSessionInterruptNote((prev) => (prev?.sessionId === sid ? null : prev));
            return;
          }
          if (!wasInterrupted) return;
          setRunStartedAt(null);
          setStreamThinking('');
          setStreamContent('');
          setDraftingTools([]);
          setLiveTools([]);
          setSubagentStatus(null);
          const notice =
            'El backend se reinició o perdió la conexión durante la ejecución. Puedes pedirle que continúe.';
          appendOutput(notice);
          setSessionInterruptNote({ sessionId: sid, kind: 'disconnect', message: notice });
        });
      };
      ws.onclose = () => {
        if (closedByEffect) return;
        if (isRunningRef.current && activeSessionRef.current?.id === sid) {
          lostConnectionDuringRun = true;
          if (disconnectGraceTimer !== null) window.clearTimeout(disconnectGraceTimer);
          disconnectGraceTimer = window.setTimeout(() => {
            disconnectGraceTimer = null;
            if (closedByEffect || activeSessionRef.current?.id !== sid) return;
            setIsRunning(false);
            setRunStartedAt(null);
            setStreamThinking('');
            setStreamContent('');
            setDraftingTools([]);
            setLiveTools([]);
            setSubagentStatus(null);
            if (soundEnabledRef.current) playErrorTone();
            const notice =
              'Se perdió la conexión con el backend (servidor detenido o caído). Cuando vuelva a estar activo podrás pulsar Continuar.';
            appendOutput(notice);
            setSessionInterruptNote({ sessionId: sid, kind: 'disconnect', message: notice });
          }, 2500);
        }
        setWsConnected(false);
        if (wsRef.current === ws) wsRef.current = null;
        reconnectTimer = window.setTimeout(connectWs, 2000);
      };
      ws.onerror = () => {
        if (!closedByEffect) setWsConnected(false);
      };
      ws.onmessage = (rawEvent) => {
        if (closedByEffect || activeSessionRef.current?.id !== sid) return;
        const ev = JSON.parse(rawEvent.data as string) as WsEvent;
        if (ev.session_id && ev.session_id !== sid) return;
        const curProj = activeProjectRef.current;
        const sameProject = Boolean(curProj && curProj.id === projId);

        switch (ev.type) {
          case 'user_message_saved':
            if (ev.message) {
              const saved = ev.message;
              setMessages((prev) => (prev.some((m) => m.id === saved.id) ? prev : [...prev, saved]));
            }
            break;
          case 'iteration_started':
            setIsRunning(true);
            setRunPhase('prefill');
            setStreamThinking('');
            setStreamContent('');
            setDraftingTools([]);
            setLiveTools([]);
            if (ev.iteration) appendOutput(`Iteracion #${ev.iteration} iniciada`);
            if (ev.iteration === 1) notifyProjectSessionsChanged(projId);
            break;
          case 'llm_phase':
            if (ev.phase) setRunPhase(ev.phase);
            break;
          case 'thinking_delta':
            setRunPhase('thinking');
            if (ev.delta) setStreamThinking((prev) => prev + ev.delta);
            break;
          case 'tool_call_progress':
            setRunPhase('tool_draft');
            if (typeof ev.index === 'number') {
              const draft: StreamingToolDraft = {
                index: ev.index,
                name: ev.name || 'tool',
                chars: ev.chars ?? 0,
                preview: ev.preview ?? '',
              };
              setDraftingTools((prev) => {
                const idx = prev.findIndex((x) => x.index === draft.index);
                if (idx === -1) return [...prev, draft];
                const copy = [...prev];
                copy[idx] = draft;
                return copy;
              });
            }
            break;
          case 'content_delta':
            setRunPhase('responding');
            if (ev.delta) setStreamContent((prev) => prev + ev.delta);
            break;
          case 'tool_call_started':
            setRunPhase('tool_exec');
            setDraftingTools([]);
            if (ev.tool_call_id && ev.name) {
              const toolCallId = ev.tool_call_id;
              const name = ev.name;
              appendOutput(`Herramienta: ${name}`);
              setLiveTools((prev) => [
                ...prev,
                {
                  tool_call_id: toolCallId,
                  name,
                  arguments: ev.arguments ?? {},
                  status: 'running',
                },
              ]);
            }
            break;
          case 'tool_call_finished':
            if (ev.tool_call_id) {
              setLiveTools((prev) =>
                prev.map((lt) =>
                  lt.tool_call_id === ev.tool_call_id
                    ? { ...lt, status: 'done', output: ev.output }
                    : lt,
                ),
              );
            }
            if (
              sameProject &&
              curProj &&
              ev.name &&
              ['write_file', 'edit_file', 'delete_file', 'run_command', 'delegate_subagent'].includes(
                ev.name,
              )
            ) {
              void refreshTree(curProj.id, sid);
              if (['write_file', 'edit_file'].includes(ev.name)) {
                setPreviewReloadSignal((n) => n + 1);
              }
            }
            break;
          case 'assistant_message':
            if (ev.message) {
              const msg = ev.message;
              setMessages((prev) => (prev.some((m) => m.id === msg.id) ? prev : [...prev, msg]));
              setStreamThinking('');
              setStreamContent('');
              setDraftingTools([]);
              setLiveTools([]);
            }
            break;
          case 'diff_proposed':
            if (ev.diff) {
              const d = ev.diff;
              setDiffs((prev) => (prev.some((x) => x.id === d.id) ? prev : [d, ...prev]));
              setRunPhase('waiting_approval');
              setChatOpen(true);
              appendOutput(`Diff pendiente: ${d.rel_path}`);
              if (soundEnabledRef.current) playApprovalChime();
            }
            break;
          case 'diff_applied':
            if (ev.diff) {
              const d = ev.diff;
              setDiffs((prev) => {
                const exists = prev.some((x) => x.id === d.id);
                return exists ? prev.map((x) => (x.id === d.id ? d : x)) : [d, ...prev];
              });
              appendOutput(`Diff aplicado: ${d.rel_path}`);
              if (sameProject && curProj) {
                reloadCleanFileTabs([d.rel_path]);
                void refreshTree(curProj.id, sid);
                if (isWebPreviewablePath(d.rel_path)) {
                  setPreviewReloadSignal((n) => n + 1);
                }
              }
            }
            break;
          case 'diff_rejected':
            if (ev.diff_id) {
              setDiffs((prev) =>
                prev.map((x) =>
                  x.id === ev.diff_id ? { ...x, status: 'rejected', review_status: 'rejected' } : x,
                ),
              );
            }
            break;
          case 'diff_reverted':
            if (ev.diff) {
              const rev = ev.diff;
              setDiffs((prev) => prev.map((x) => (x.id === rev.id ? rev : x)));
              if (sameProject && curProj) {
                reloadCleanFileTabs([rev.rel_path]);
                void refreshTree(curProj.id, sid);
                void refreshGit(curProj.id);
              }
            }
            break;
          case 'diffs_reviewed':
            if (Array.isArray(ev.diffs) && ev.diffs.length > 0) {
              const byId = new Map(ev.diffs.map((d) => [d.id, d]));
              setDiffs((prev) => prev.map((x) => byId.get(x.id) ?? x));
              if (ev.decision === 'reject' && sameProject && curProj) {
                reloadCleanFileTabs(ev.diffs.map((d) => d.rel_path));
                void refreshTree(curProj.id, sid);
                void refreshGit(curProj.id);
              }
            }
            break;
          case 'context_compacted':
            if (typeof ev.summary === 'string') {
              const nextSummary = ev.summary;
              setActiveSession((prev) =>
                prev && prev.id === sid ? { ...prev, compacted_summary: nextSummary } : prev,
              );
              setSessions((prev) =>
                prev.map((s) => (s.id === sid ? { ...s, compacted_summary: nextSummary } : s)),
              );
            }
            break;
          case 'checkpoint_restored':
            if (Array.isArray(ev.reverted_paths) && ev.reverted_paths.length > 0 && sameProject && curProj) {
              reloadCleanFileTabs(ev.reverted_paths);
              void refreshTree(curProj.id, sid);
              void refreshGit(curProj.id);
            }
            if (ev.restore_chat) {
              void loadSessionDetail(sid, { expectedProjectId: projId });
            } else if (Array.isArray(ev.diffs) && ev.diffs.length > 0) {
              const byId = new Map(ev.diffs.map((d) => [d.id, d]));
              setDiffs((prev) => prev.map((x) => byId.get(x.id) ?? x));
            }
            break;
          case 'command_approval_required':
            if (ev.approval) {
              const cmd = ev.approval;
              setCommands((prev) => (prev.some((x) => x.id === cmd.id) ? prev : [cmd, ...prev]));
              setRunPhase('waiting_approval');
              setChatOpen(true);
              appendOutput(`Comando pendiente de aprobacion: ${cmd.command}`);
              if (soundEnabledRef.current) playApprovalChime();
            }
            break;
          case 'command_auto_approved':
          case 'command_executing':
            if (ev.approval) {
              const cmd = ev.approval;
              setCommands((prev) => {
                const exists = prev.some((x) => x.id === cmd.id);
                return exists ? prev.map((x) => (x.id === cmd.id ? cmd : x)) : [cmd, ...prev];
              });
              if (ev.type === 'command_executing') {
                setRunPhase('tool_exec');
              }
            }
            break;
          case 'command_output':
            if (ev.approval_id && ev.chunk) {
              const aid = ev.approval_id;
              const chunkText = ev.chunk;
              const streamName = ev.stream === 'stderr' ? 'stderr' : 'stdout';
              setCommands((prev) =>
                prev.map((x) =>
                  x.id === aid
                    ? { ...x, [streamName]: `${x[streamName] ?? ''}${chunkText}` }
                    : x,
                ),
              );
              const trimmed = chunkText.trimEnd();
              if (trimmed) appendOutput(trimmed);
            }
            break;
          case 'command_finished':
            if (ev.approval) {
              const cmd = ev.approval;
              setCommands((prev) => prev.map((x) => (x.id === cmd.id ? cmd : x)));
              setTerminalEntries((prev) => [
                ...prev.slice(-99),
                {
                  id: cmd.id,
                  command: cmd.command,
                  cwd: cmd.cwd_rel,
                  exit_code: cmd.exit_code ?? -1,
                  stdout: cmd.stdout ?? '',
                  stderr: cmd.stderr ?? '',
                  timestamp: cmd.resolved_at ?? cmd.created_at,
                  source: 'agent',
                },
              ]);
              if (sameProject && curProj) {
                void refreshTree(curProj.id, sid);
              }
            }
            break;
          case 'command_rejected':
            if (ev.approval_id) {
              setCommands((prev) =>
                prev.map((x) => (x.id === ev.approval_id ? { ...x, status: 'rejected' } : x)),
              );
            }
            break;
          case 'artifact_saved':
            if (ev.artifact) {
              const art = ev.artifact;
              setArtifacts((prev) => (prev.some((x) => x.id === art.id) ? prev : [art, ...prev]));
              appendOutput(`Artefacto guardado: ${art.filename}`);
              // Si el artefacto se guardo tambien en el proyecto, abrirlo como archivo y refrescar arbol
              if (ev.project_path && sameProject && curProj) {
                void refreshTree(curProj.id, sid);
                void handleSelectFileRef.current(ev.project_path);
              }
            }
            break;
          case 'preview_ready':
            if (ev.preview_gallery && Array.isArray(ev.preview_gallery.items) && ev.preview_gallery.items.length > 0) {
              const gallery = ev.preview_gallery;
              appendOutput(`Vista interactiva lista: ${gallery.title} (${gallery.items.length})`);
              if (sameProject && curProj) {
                void refreshTree(curProj.id, sid);
              }
              handleOpenPreviewGalleryRef.current(gallery);
            }
            break;
          case 'subagent_started':
            setSubagentStatus({ role: ev.role || 'Subagente', mode: ev.mode || 'readonly' });
            appendOutput(`Subagente iniciado: ${ev.role ?? 'Subagente'} (${ev.mode ?? 'readonly'})`);
            break;
          case 'subagent_step':
            setSubagentStatus((prev) => ({
              role: ev.role || prev?.role || 'Subagente',
              mode: prev?.mode || 'readonly',
              step: ev.step,
              max_steps: ev.max_steps,
            }));
            break;
          case 'subagent_finished':
            setSubagentStatus(null);
            appendOutput(`Subagente finalizado: ${ev.role ?? 'Subagente'}`);
            break;
          case 'task_steps_updated':
            if (Array.isArray(ev.steps)) {
              setLiveTaskSteps(ev.steps);
            }
            break;
          case 'user_question_required':
            if (ev.question) {
              setPendingQuestion(ev.question);
              setRunPhase('waiting_approval');
              setChatOpen(true);
              notifyProjectSessionsChanged(projId);
              if (soundEnabledRef.current) playApprovalChime();
            }
            break;
          case 'user_question_resolved':
            if (!ev.question_id || pendingQuestionRef.current?.id === ev.question_id) {
              setPendingQuestion(null);
              setRunPhase('thinking');
              notifyProjectSessionsChanged(projId);
            }
            break;
          case 'run_finished': {
            lostConnectionDuringRun = false;
            setPendingQuestion(null);
            const verRaw = (ev as { verification?: TurnVerificationSummary }).verification;
            if (verRaw && typeof verRaw === 'object') {
              setLastVerificationBySession((prev) => ({ ...prev, [sid]: verRaw }));
            }
            if (ev.reason === 'max_iterations') {
              setSessionInterruptNote({
                sessionId: sid,
                kind: 'max_iterations',
                message:
                  'Se alcanzo el limite de iteraciones del turno y quedo trabajo o resumen pendiente. Haz clic en Continuar para retomarlo.',
              });
              if (soundEnabledRef.current) playErrorTone();
            } else if (ev.reason === 'loop_detected') {
              setSessionInterruptNote({
                sessionId: sid,
                kind: 'error',
                message:
                  'Se detuvo automaticamente un bucle repetitivo de herramientas o errores para evitar ciclos sin avance.',
              });
              if (soundEnabledRef.current) playErrorTone();
            } else if (ev.reason === 'stall_detected') {
              setSessionInterruptNote({
                sessionId: sid,
                kind: 'error',
                message:
                  'La tarea se detuvo por estancamiento (varios pasos seguidos sin progreso verificable). Revisa el diagnostico y decide si ajustar instrucciones.',
              });
              if (soundEnabledRef.current) playErrorTone();
            } else if (soundEnabledRef.current) {
              playDoneChime();
            }
            appendOutput(`Turno finalizado (${ev.reason ?? 'completed'})`);
            setIsRunning(false);
            setRunStartedAt(null);
            setStreamThinking('');
            setStreamContent('');
            setDraftingTools([]);
            setLiveTools([]);
            setSubagentStatus(null);
            notifyProjectSessionsChanged(projId);
            if (sameProject && curProj) {
              void refreshTree(curProj.id, sid);
            }
            void loadSessionDetail(sid, { expectedProjectId: projId });
            void refreshTelemetry();
            const finishedCleanly = !ev.reason || ev.reason === 'completed';
            if (finishedCleanly && activeSessionRef.current?.id === sid) {
              const queueNow = queuedBySessionRef.current[sid] ?? [];
              if (queueNow.length > 0) {
                window.setTimeout(() => {
                  if (activeSessionRef.current?.id !== sid) return;
                  if (isRunningRef.current) return;
                  if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
                  const latestQueue = queuedBySessionRef.current[sid] ?? [];
                  if (latestQueue.length === 0) return;
                  const nextItem = latestQueue[0];
                  const rest = latestQueue.slice(1);
                  queuedBySessionRef.current = { ...queuedBySessionRef.current, [sid]: rest };
                  setQueuedMessagesBySession((prev) => ({ ...prev, [sid]: rest }));
                  handleSendMessageRef.current(nextItem.content, { usePendingAttachments: false });
                }, 120);
              }
            }
            break;
          }
          case 'gpu_yield_status': {
            const msg = typeof (ev as { message?: unknown }).message === 'string'
              ? String((ev as { message?: string }).message)
              : '';
            if (msg) appendOutput(`[GPU] ${msg}`);
            void refreshTelemetry();
            break;
          }
          case 'memory_auto_learned': {
            const learned = Array.isArray(ev.items) ? ev.items : [];
            if (learned.length > 0) {
              setAutoLearnNotice({
                id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
                items: learned,
              });
              appendOutput(
                `[Memoria] Aprendido automáticamente: ${learned.map((it) => `${it.scope}:${it.title}`).join(', ')}`,
              );
            }
            break;
          }
          case 'run_cancelled':
            lostConnectionDuringRun = false;
            setPendingQuestion(null);
            appendOutput('Turno cancelado por el usuario');
            setIsRunning(false);
            setRunStartedAt(null);
            setStreamThinking('');
            setStreamContent('');
            setDraftingTools([]);
            setLiveTools([]);
            setSubagentStatus(null);
            notifyProjectSessionsChanged(projId);
            if (sameProject && curProj) {
              void refreshTree(curProj.id, sid);
            }
            void loadSessionDetail(sid, { expectedProjectId: projId });
            void refreshTelemetry();
            break;
          case 'error': {
            lostConnectionDuringRun = false;
            setPendingQuestion(null);
            if (soundEnabledRef.current) playErrorTone();
            const errDetail = ev.detail ?? 'Error en la ejecucion del agente';
            appendOutput(`ERROR: ${errDetail}`);
            setIsRunning(false);
            setRunStartedAt(null);
            setDraftingTools([]);
            setLiveTools([]);
            setSubagentStatus(null);
            if (ev.message) {
              const savedErr = ev.message;
              setMessages((prev) => (prev.some((m) => m.id === savedErr.id) ? prev : [...prev, savedErr]));
              setSessionInterruptNote(null);
            } else {
              setSessionInterruptNote({ sessionId: sid, kind: 'error', message: errDetail });
            }
            notifyProjectSessionsChanged(projId);
            void loadSessionDetail(sid, { expectedProjectId: projId });
            break;
          }
          default:
            break;
        }
      };
    }

    connectWs();

    return () => {
      closedByEffect = true;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      if (disconnectGraceTimer !== null) window.clearTimeout(disconnectGraceTimer);
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
    };
  }, [
    activeSession?.id,
    activeSession?.project_id,
    loadSessionDetail,
    notifyProjectSessionsChanged,
    refreshTelemetry,
    refreshTree,
    refreshGit,
    reloadCleanFileTabs,
    appendOutput,
  ]);

  async function handleOpenPath(rootPath: string) {
    const opened = await api.openProject(rootPath);
    const list = await api.listProjects();
    setProjects(list);
    await loadProjectWorkspace(opened);
  }

  async function handleSelectProject(projectId: string) {
    if (projectId === '__scratch__') {
      const scratch = await api.getScratchProject();
      await loadProjectWorkspace(scratch);
      return;
    }
    const found = projects.find((p) => p.id === projectId);
    if (found) {
      await loadProjectWorkspace(found);
    }
  }

  async function handleDeleteProject(project: Project) {
    const confirmed = window.confirm(
      `Quitar "${project.name}" de la lista de recientes?\n\n` +
        'No se borran los archivos del disco; solo se elimina el proyecto de la app ' +
        '(sesiones, historial y diffs asociados).',
    );
    if (!confirmed) return;
    try {
      await api.deleteProject(project.id);
    } catch (err) {
      window.alert(`No se pudo quitar el proyecto: ${err instanceof Error ? err.message : String(err)}`);
      return;
    }
    const list = await api.listProjects();
    setProjects(list);
    // Si era el proyecto activo, cambiar a 'Sin proyecto' para no dejar una sesion huerfana.
    if (activeProject?.id === project.id) {
      const scratch = await api.getScratchProject();
      await loadProjectWorkspace(scratch);
    }
  }

  async function handleCreateSession() {
    if (!activeProject) return;
    const created = await api.createSession(activeProject.id, {
      title: `Sesion ${sessions.length + 1}`,
      mode,
      reasoning_effort: reasoningEffort,
    });
    setSessions((prev) => sortSessionsList([created, ...prev]));
    notifyProjectSessionsChanged(activeProject.id);
    await loadSessionDetail(created.id, { expectedProjectId: activeProject.id });
  }

  async function handleHandoffSession() {
    if (!activeProject || !activeSession || isRunning || handoffBusy) return;
    setHandoffBusy(true);
    setErrorMsg(null);
    try {
      const res = await api.handoffSession(activeSession.id);
      const created = res.session;
      setSessions((prev) => sortSessionsList([created, ...prev]));
      notifyProjectSessionsChanged(activeProject.id);
      await loadSessionDetail(created.id, { expectedProjectId: activeProject.id });
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo generar la sesion fresca.');
    } finally {
      setHandoffBusy(false);
    }
  }

  async function refreshContextBreakdown(sessionId: string) {
    setContextLoading(true);
    setContextError(null);
    try {
      const data = await api.getSessionContext(sessionId);
      setContextBreakdown(data);
    } catch (err) {
      setContextError(err instanceof Error ? err.message : 'No se pudo obtener el uso de contexto.');
    } finally {
      setContextLoading(false);
    }
  }

  async function handleOpenContextInspector() {
    if (!activeSession) return;
    setContextInspectorOpen(true);
    await refreshContextBreakdown(activeSession.id);
  }

  async function handleCompactSession(focus = '') {
    if (!activeSession || compactingBusy) return;
    if (isRunning) {
      setErrorMsg('Espera o detén la ejecución actual antes de compactar el contexto.');
      return;
    }
    const sid = activeSession.id;
    setCompactingBusy(true);
    setErrorMsg(null);
    setContextError(null);
    try {
      const res = await api.compactSession(sid, focus);
      if (res.session) {
        setActiveSession((prev) => (prev && prev.id === sid ? res.session : prev));
        setSessions((prev) => prev.map((s) => (s.id === sid ? res.session : s)));
      }
      if (contextInspectorOpen) {
        await refreshContextBreakdown(sid);
      }
      if (!res.compacted) {
        setContextError('Aún hay pocos mensajes para compactar.');
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'No se pudo compactar la sesión.';
      setErrorMsg(msg);
      setContextError(msg);
    } finally {
      setCompactingBusy(false);
    }
  }

  async function handleAskBtw(question: string) {
    if (!activeSession) return;
    const cleanQ = question.trim();
    if (!cleanQ) return;
    const sid = activeSession.id;
    const itemId = `btw-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    const pending: BtwItem = { id: itemId, question: cleanQ, loading: true };
    setBtwBySession((prev) => ({
      ...prev,
      [sid]: [...(prev[sid] ?? []).slice(-3), pending],
    }));
    try {
      const res = await api.askBtw(sid, cleanQ);
      setBtwBySession((prev) => ({
        ...prev,
        [sid]: (prev[sid] ?? []).map((x) =>
          x.id === itemId
            ? { ...x, loading: false, answer: res.answer, elapsedMs: res.elapsed_ms }
            : x,
        ),
      }));
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'No se pudo responder la pregunta rápida.';
      setBtwBySession((prev) => ({
        ...prev,
        [sid]: (prev[sid] ?? []).map((x) =>
          x.id === itemId ? { ...x, loading: false, error: msg } : x,
        ),
      }));
    }
  }

  function handleDismissBtw(itemId: string) {
    if (!activeSession) return;
    const sid = activeSession.id;
    setBtwBySession((prev) => ({
      ...prev,
      [sid]: (prev[sid] ?? []).filter((x) => x.id !== itemId),
    }));
  }

  function handleClearBtw() {
    if (!activeSession) return;
    const sid = activeSession.id;
    setBtwBySession((prev) => ({ ...prev, [sid]: [] }));
  }

  function handleEnqueueMessage(content: string) {
    if (!activeSession) return;
    const clean = content.trim();
    if (!clean) return;
    const sid = activeSession.id;
    const id =
      typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    const nextItem: QueuedMessage = { id, content: clean, createdAt: Date.now() };
    setQueuedMessagesBySession((prev) => ({
      ...prev,
      [sid]: [...(prev[sid] ?? []), nextItem],
    }));
  }

  function handleRemoveQueuedMessage(id: string) {
    if (!activeSession) return;
    const sid = activeSession.id;
    setQueuedMessagesBySession((prev) => ({
      ...prev,
      [sid]: (prev[sid] ?? []).filter((item) => item.id !== id),
    }));
  }

  function handleEditQueuedMessage(id: string) {
    if (!activeSession) return;
    const sid = activeSession.id;
    const target = (queuedBySessionRef.current[sid] ?? []).find((item) => item.id === id);
    if (!target) return;
    setQueuedMessagesBySession((prev) => ({
      ...prev,
      [sid]: (prev[sid] ?? []).filter((item) => item.id !== id),
    }));
    setChatInsertReq({ text: target.content, nonce: Date.now(), replace: true });
  }

  function handleSendQueuedNow(id: string) {
    if (!activeSession || isRunning) return;
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) {
      setErrorMsg('WebSocket no conectado. Verifica que el backend FastAPI este corriendo.');
      return;
    }
    const sid = activeSession.id;
    const target = (queuedBySessionRef.current[sid] ?? []).find((item) => item.id === id);
    if (!target) return;
    const rest = (queuedBySessionRef.current[sid] ?? []).filter((item) => item.id !== id);
    queuedBySessionRef.current = { ...queuedBySessionRef.current, [sid]: rest };
    setQueuedMessagesBySession((prev) => ({ ...prev, [sid]: rest }));
    handleSendMessage(target.content, { usePendingAttachments: false });
  }

  async function handleDeleteSession(sessionId: string) {
    const target = sessions.find((s) => s.id === sessionId);
    const label = target?.title ?? sessionId;
    const ok = window.confirm(
      `¿Eliminar la sesion "${label}"?\n\nSe borraran tambien sus mensajes, diffs y artefactos. Esta accion no se puede deshacer.`,
    );
    if (!ok) return;
    try {
      await api.deleteSession(sessionId);
      const remaining = sessions.filter((s) => s.id !== sessionId);
      setSessions(remaining);
      setBtwBySession((prev) => {
        if (!(sessionId in prev)) return prev;
        const copy = { ...prev };
        delete copy[sessionId];
        return copy;
      });
      if (sessionId in queuedBySessionRef.current) {
        const qCopy = { ...queuedBySessionRef.current };
        delete qCopy[sessionId];
        queuedBySessionRef.current = qCopy;
      }
      setQueuedMessagesBySession((prev) => {
        if (!(sessionId in prev)) return prev;
        const copy = { ...prev };
        delete copy[sessionId];
        return copy;
      });
      if (activeProject) notifyProjectSessionsChanged(activeProject.id);
      if (activeSession?.id === sessionId) {
        if (remaining.length > 0) {
          await loadSessionDetail(remaining[0].id, { expectedProjectId: activeProject?.id });
        } else {
          setActiveSession(null);
          setMessages([]);
          setDiffs([]);
          setCommands([]);
          setArtifacts([]);
          setIsRunning(false);
        }
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo eliminar la sesion');
    }
  }

  function sortSessionsList(list: Session[]): Session[] {
    return [...list].sort((a, b) => {
      const archDiff = Number(Boolean(a.archived)) - Number(Boolean(b.archived));
      if (archDiff !== 0) return archDiff;
      const pinDiff = Number(Boolean(b.pinned)) - Number(Boolean(a.pinned));
      if (pinDiff !== 0) return pinDiff;
      return String(b.updated_at || '').localeCompare(String(a.updated_at || ''));
    });
  }

  async function handleTogglePinSession(sessionId: string, pinned: boolean) {
    try {
      const updated = await api.updateSession(sessionId, { pinned });
      setSessions((prev) => sortSessionsList(prev.map((s) => (s.id === sessionId ? updated : s))));
      setActiveSession((prev) => (prev?.id === sessionId ? updated : prev));
      notifyProjectSessionsChanged(updated.project_id);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo fijar la sesión');
    }
  }

  async function handleToggleArchiveSession(sessionId: string, archived: boolean) {
    try {
      const patch = archived ? { archived: true, pinned: false } : { archived: false };
      const updated = await api.updateSession(sessionId, patch);
      const nextList = sortSessionsList(
        sessionsRef.current.map((s) => (s.id === sessionId ? updated : s)),
      );
      const nextActiveCandidate =
        archived && activeSessionRef.current?.id === sessionId
          ? (nextList.find((s) => !s.archived && s.id !== sessionId)?.id ?? null)
          : null;
      sessionsRef.current = nextList;
      setSessions(nextList);
      setActiveSession((prev) => (prev?.id === sessionId ? updated : prev));
      notifyProjectSessionsChanged(updated.project_id);
      if (nextActiveCandidate) {
        void loadSessionDetail(nextActiveCandidate, { expectedProjectId: updated.project_id });
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo archivar la sesión');
    }
  }

  async function handleForkSession(upToMessageId: string) {
    if (!activeSession || !activeProject || isRunning) return;
    try {
      const res = await api.forkSession(activeSession.id, { up_to_message_id: upToMessageId });
      const forked = res.session;
      setSessions((prev) => sortSessionsList([forked, ...prev.filter((s) => s.id !== forked.id)]));
      writeTabSession(activeProject.id, forked.id, Boolean(activeProject.is_scratch));
      await loadSessionDetail(forked.id, { expectedProjectId: activeProject.id });
      notifyProjectSessionsChanged(activeProject.id);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo bifurcar la sesión');
    }
  }

  async function handleRenameSession(sessionId: string, title: string) {
    const clean = title.trim();
    if (!clean) return;
    try {
      const updated = await api.renameSession(sessionId, clean);
      setSessions((prev) => prev.map((s) => (s.id === sessionId ? updated : s)));
      setActiveSession((prev) => (prev?.id === sessionId ? updated : prev));
      notifyProjectSessionsChanged(updated.project_id);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo renombrar la sesion');
    }
  }

  async function handleExportSession(sessionId: string) {
    try {
      const res = await api.exportSessionMarkdown(sessionId);
      const safeName = (res.title || 'sesion')
        .toLowerCase()
        .replace(/[^a-z0-9-_]+/g, '-')
        .replace(/^-+|-+$/g, '') || 'sesion';
      const blob = new Blob([res.markdown], { type: 'text/markdown;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${safeName}.md`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      appendOutput(`Sesion exportada a Markdown: ${safeName}.md`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo exportar la sesion');
    }
  }

  async function handleToggleDir(dirPath: string) {
    if (!activeProject) return;
    const scratchSid = activeProject.is_scratch ? (activeSession?.id ?? null) : null;
    const willExpand = !expandedDirs[dirPath];
    setExpandedDirs((prev) => ({ ...prev, [dirPath]: willExpand }));
    if (willExpand && !treeByDir[dirPath]) {
      setLoadingDirs((prev) => ({ ...prev, [dirPath]: true }));
      try {
        const res = await api.getProjectTree(activeProject.id, dirPath, scratchSid);
        setTreeByDir((prev) => ({ ...prev, [dirPath]: res.entries }));
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : `No se pudo abrir la carpeta: ${dirPath}`);
      } finally {
        setLoadingDirs((prev) => {
          const copy = { ...prev };
          delete copy[dirPath];
          return copy;
        });
      }
    }
  }

  /**
   * Expande en cascada todas las carpetas ancestro de `relPath` (de la raiz hacia
   * el directorio padre), cargando el arbol de las que aun no se han abierto.
   * Se usa al abrir un archivo desde busqueda para que el explorador muestre
   * el archivo visible y se pueda hacer focus sobre el.
   */
  async function handleRevealPath(relPath: string) {
    if (!activeProject) return;
    const normalized = relPath.replace(/\\/g, '/');
    const lastSlash = normalized.lastIndexOf('/');
    if (lastSlash < 0) return; // archivo en la raiz: no hay carpetas que expandir
    const ancestors: string[] = [];
    let dir = normalized.slice(0, lastSlash);
    while (dir.length > 0) {
      ancestors.unshift(dir);
      const idx = dir.lastIndexOf('/');
      dir = idx >= 0 ? dir.slice(0, idx) : '';
    }
    for (const ancestor of ancestors) {
      if (!expandedDirsRef.current[ancestor]) {
        await handleToggleDir(ancestor);
      }
    }
  }

  async function handleSelectFile(path: string, line?: number) {
    if (!activeProject) return;
    const scratchSessionId = activeProject.is_scratch ? (activeSession?.id ?? null) : null;
    try {
      let res: { path: string; kind?: 'text' | 'image' | 'video' | 'audio' | 'pdf' | 'binary'; content: string };
      try {
        res = await api.readProjectFile(activeProject.id, path, scratchSessionId);
      } catch {
        const resolved = await api.resolveProjectFile(activeProject.id, path, scratchSessionId);
        res = await api.readProjectFile(activeProject.id, resolved.path, scratchSessionId);
      }
      const tabId = `file:${res.path}`;
      // Asegurar que los archivos de texto sean editables incluso si el backend no devuelve kind
      // o devuelve un valor inesperado. Solo marcar como no-texto si es explícitamente binario/multimedia.
      const fKind = res.kind && ['image', 'video', 'audio', 'pdf', 'binary'].includes(res.kind)
        ? res.kind
        : 'text';
      const rawUrl =
        fKind === 'image' || fKind === 'video' || fKind === 'audio' || fKind === 'pdf'
          ? api.buildRawFileUrl(activeProject.id, res.path, scratchSessionId)
          : undefined;
      const previewUrl =
        fKind === 'text' && isWebPreviewablePath(res.path)
          ? api.buildPreviewFileUrl(activeProject.id, res.path, scratchSessionId)
          : undefined;

      setSelectedFilePath(res.path);
      setOpenTabs((prev) => {
        const idx = prev.findIndex((t) => t.id === tabId);
        if (idx >= 0) {
          const copy = [...prev];
          const existing = copy[idx];
          if (existing.kind === 'file') {
            const isDirty = existing.content !== existing.savedContent;
            const newScrollNonce = (existing.scrollNonce ?? 0) + 1;
            copy[idx] = {
              ...existing,
              fileKind: fKind,
              rawUrl,
              previewUrl,
              line,
              scrollNonce: newScrollNonce,
              ...(isDirty ? {} : { content: res.content, savedContent: res.content }),
            };
          }
          return copy;
        }
        return [
          ...prev,
          {
            id: tabId,
            kind: 'file',
            path: res.path,
            fileKind: fKind,
            content: res.content,
            savedContent: res.content,
            rawUrl,
            previewUrl,
            line,
            scrollNonce: 1,
          },
        ];
      });
      setActiveTabId(tabId);
      // Reveal en el explorador: expandir carpetas ancestro y hacer focus al archivo.
      void handleRevealPath(res.path);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : `No se pudo abrir el archivo: ${path}`);
    }
  }
  handleSelectFileRef.current = handleSelectFile;

  function handleSelectArtifact(art: Artifact) {
    const tabId = `artifact:${art.id}`;
    setOpenTabs((prev) => {
      if (prev.some((t) => t.id === tabId)) return prev;
      return [...prev, { id: tabId, kind: 'artifact', artifact: art }];
    });
    setActiveTabId(tabId);
  }

  function handleOpenPreviewGallery(gallery: PreviewGalleryPayload) {
    if (!gallery || !Array.isArray(gallery.items) || gallery.items.length === 0) return;
    const tabId = `preview:${gallery.id}`;
    const safeIdx = Math.max(0, Math.min(gallery.items.length - 1, gallery.active_index ?? 0));
    setOpenTabs((prev) => {
      const idx = prev.findIndex((t) => t.id === tabId);
      const nextTab: EditorTab = {
        id: tabId,
        kind: 'preview',
        title: gallery.title,
        items: gallery.items,
        activeIndex: safeIdx,
      };
      if (idx >= 0) {
        const copy = [...prev];
        copy[idx] = nextTab;
        return copy;
      }
      return [...prev, nextTab];
    });
    setActiveTabId(tabId);
  }
  handleOpenPreviewGalleryRef.current = handleOpenPreviewGallery;

  function handleUpdatePreviewTabIndex(tabId: string, activeIndex: number) {
    setOpenTabs((prev) =>
      prev.map((t) => (t.id === tabId && t.kind === 'preview' ? { ...t, activeIndex } : t)),
    );
  }

  async function handleLoadPreviewFileContent(path: string): Promise<string> {
    if (!activeProject) throw new Error('No hay proyecto activo');
    const scratchSid = activeProject.is_scratch ? (activeSession?.id ?? null) : null;
    const res = await api.readProjectFile(activeProject.id, path, scratchSid);
    return res.content;
  }

  function handleBuildExternalPreviewUrl(path: string): string | null {
    if (!activeProject) return null;
    const scratchSid = activeProject.is_scratch ? (activeSession?.id ?? null) : null;
    return api.buildPreviewFileUrl(activeProject.id, path, scratchSid);
  }

  function handleChoosePreviewDesign(item: PreviewGalleryItem, galleryTitle: string) {
    const prompt = `Me quedo con la alternativa "${item.title}" (${item.path}) de "${galleryTitle}". Continuemos trabajando sobre este diseño.`;
    setChatOpen(true);
    if (!isRunningRef.current) {
      void handleSendMessage(prompt);
    } else {
      setChatInsertReq({ text: prompt, nonce: Date.now(), replace: true });
    }
  }

  function handleCloseTab(tabId: string) {
    setOpenTabs((prev) => {
      const idx = prev.findIndex((t) => t.id === tabId);
      const next = prev.filter((t) => t.id !== tabId);
      if (activeTabId === tabId) {
        const fallback = next[Math.min(idx, next.length - 1)] ?? null;
        setActiveTabId(fallback?.id ?? null);
        setSelectedFilePath(fallback?.kind === 'file' ? fallback.path : null);
      }
      return next;
    });
  }

  function handleCloseOtherTabs(tabId: string) {
    setOpenTabs((prev) => {
      const tabToKeep = prev.find((t) => t.id === tabId);
      const next = tabToKeep ? [tabToKeep] : [];
      setActiveTabId(tabId);
      setSelectedFilePath(tabToKeep?.kind === 'file' ? tabToKeep.path : null);
      return next;
    });
  }

  function handleCloseTabsToRight(tabId: string) {
    setOpenTabs((prev) => {
      const idx = prev.findIndex((t) => t.id === tabId);
      if (idx === -1) return prev;
      const next = prev.slice(0, idx + 1);
      setActiveTabId(tabId);
      const tab = next[next.length - 1];
      setSelectedFilePath(tab?.kind === 'file' ? tab.path : null);
      return next;
    });
  }

  function handleCloseAllTabs() {
    setOpenTabs([]);
    setActiveTabId(null);
    setSelectedFilePath(null);
  }

  function handleCloseSavedTabs() {
    setOpenTabs((prev) => {
      const next = prev.filter((t) => {
        if (t.kind !== 'file' || t.fileKind !== 'text') return true;
        return t.content !== t.savedContent;
      });
      if (activeTabId && !next.find((t) => t.id === activeTabId)) {
        const fallback = next[next.length - 1] ?? null;
        setActiveTabId(fallback?.id ?? null);
        setSelectedFilePath(fallback?.kind === 'file' ? fallback.path : null);
      }
      return next;
    });
  }

  const handleChangeTabContent = useCallback((tabId: string, content: string) => {
    setOpenTabs((prev) =>
      prev.map((t) => (t.id === tabId && t.kind === 'file' ? { ...t, content } : t)),
    );
  }, []);

  const handleUpdateTabCursor = useCallback(
    (tabId: string, cursorOffset: number, selectionLen = 0) => {
      setOpenTabs((prev) => {
        const target = prev.find((t) => t.id === tabId);
        if (
          !target ||
          target.kind !== 'file' ||
          (target.cursorOffset === cursorOffset && (target.selectionLen ?? 0) === selectionLen)
        ) {
          return prev;
        }
        return prev.map((t) =>
          t.id === tabId && t.kind === 'file' ? { ...t, cursorOffset, selectionLen } : t,
        );
      });
    },
    [],
  );

  const handleUpdateTabScroll = useCallback((tabId: string, scrollTop: number) => {
    setOpenTabs((prev) =>
      prev.map((t) => (t.id === tabId && t.kind === 'file' ? { ...t, scrollTop } : t)),
    );
  }, []);

  async function handleSaveFileTab(tabId: string) {
    if (!activeProject) return;
    const tab = openTabs.find((t) => t.id === tabId);
    if (!tab || tab.kind !== 'file' || tab.fileKind !== 'text') return;
    const scratchSessionId = activeProject.is_scratch ? (activeSession?.id ?? null) : null;
    try {
      await api.writeProjectFile(activeProject.id, tab.path, tab.content, scratchSessionId);
      setOpenTabs((prev) =>
        prev.map((t) =>
          t.id === tabId && t.kind === 'file' ? { ...t, savedContent: t.content } : t,
        ),
      );
      appendOutput(`Archivo guardado: ${tab.path}`);
      void refreshGit(activeProject.id);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : `No se pudo guardar ${tab.path}`);
    }
  }

  function handleOpenModifiedFileDiff(relPath: string, diffTextOverride?: string) {
    const matching = diffs
      .filter(
        (d) =>
          d.rel_path === relPath &&
          d.status !== 'rejected' &&
          d.status !== 'reverted',
      )
      .slice()
      .reverse();

    const combinedText =
      diffTextOverride ??
      (matching.length > 0 ? matching.map((d) => d.diff_text).join('\n\n') : '');

    if (!combinedText) {
      void handleOpenGitDiff(relPath);
      return;
    }

    const isConsolidated = Boolean(
      diffTextOverride &&
        matching.length === 0 &&
        (relPath.startsWith('Todos los cambios') || diffTextOverride.includes('\ndiff --git ')),
    );
    const hasUnreviewed = isConsolidated
      ? diffs.some(
          (d) =>
            d.status !== 'rejected' &&
            d.status !== 'reverted' &&
            (d.review_status === 'unreviewed' || d.status === 'pending'),
        )
      : matching.some((d) => d.review_status === 'unreviewed' || d.status === 'pending');
    const tabId = isConsolidated ? 'diff:__consolidated__' : `diff:${relPath}`;
    const nextTab: EditorTab = {
      id: tabId,
      kind: 'diff',
      path: relPath,
      status: hasUnreviewed ? 'Por revisar' : 'Aceptado',
      diffText: combinedText,
      ...(isConsolidated ? { isConsolidated: true } : {}),
    };

    setOpenTabs((prev) => {
      const idx = prev.findIndex((t) => t.id === tabId);
      if (idx >= 0) {
        const copy = [...prev];
        copy[idx] = nextTab;
        return copy;
      }
      return [...prev, nextTab];
    });
    setActiveTabId(tabId);
  }

  async function handleOpenGitDiff(path: string) {
    if (!activeProject) return;
    try {
      const res = await api.getGitDiff(activeProject.id, path);
      const tabId = `diff:${res.path}`;
      setOpenTabs((prev) => {
        const idx = prev.findIndex((t) => t.id === tabId);
        const nextTab: EditorTab = {
          id: tabId,
          kind: 'diff',
          path: res.path,
          status: res.status,
          diffText: res.diff_text,
        };
        if (idx >= 0) {
          const copy = [...prev];
          copy[idx] = nextTab;
          return copy;
        }
        return [...prev, nextTab];
      });
      setActiveTabId(tabId);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : `No se pudo cargar diff de ${path}`);
    }
  }

  async function handleCreateFsItem(path: string, isDir: boolean) {
    if (!activeProject) return;
    const scratchSid = activeProject.is_scratch ? (activeSession?.id ?? null) : null;
    try {
      const res = await api.createFsItem(activeProject.id, path, isDir, scratchSid);
      await refreshTree(activeProject.id, scratchSid);
      if (!activeProject.is_scratch) void refreshGit(activeProject.id);
      if (!isDir) {
        await handleSelectFile(res.path);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : `No se pudo crear ${path}`);
    }
  }

  async function handleRenameFsItem(oldPath: string, newPath: string) {
    if (!activeProject) return;
    const scratchSid = activeProject.is_scratch ? (activeSession?.id ?? null) : null;
    try {
      const res = await api.renameFsItem(activeProject.id, oldPath, newPath, scratchSid);
      setOpenTabs((prev) =>
        prev.map((t) =>
          t.kind === 'file' && t.path === oldPath
            ? { ...t, id: `file:${res.path}`, path: res.path }
            : t,
        ),
      );
      await refreshTree(activeProject.id, scratchSid);
      if (!activeProject.is_scratch) void refreshGit(activeProject.id);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : `No se pudo renombrar ${oldPath}`);
    }
  }

  async function handleCopyFsItem(srcPath: string, dstPath: string) {
    if (!activeProject) return;
    const scratchSid = activeProject.is_scratch ? (activeSession?.id ?? null) : null;
    try {
      await api.copyFsItem(activeProject.id, srcPath, dstPath, scratchSid);
      await refreshTree(activeProject.id, scratchSid);
      if (!activeProject.is_scratch) void refreshGit(activeProject.id);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : `No se pudo copiar ${srcPath}`);
    }
  }

  async function handleDeleteFsItem(path: string) {
    if (!activeProject) return;
    const scratchSid = activeProject.is_scratch ? (activeSession?.id ?? null) : null;
    try {
      await api.deleteFsItem(activeProject.id, path, scratchSid);
      setOpenTabs((prev) =>
        prev.filter((t) => !(t.kind === 'file' && (t.path === path || t.path.startsWith(`${path}/`)))),
      );
      await refreshTree(activeProject.id, scratchSid);
      if (!activeProject.is_scratch) void refreshGit(activeProject.id);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : `No se pudo eliminar ${path}`);
    }
  }

  async function handleUploadFiles(files: File[]) {
    if (!activeProject) return;
    setUploadingMedia(true);
    setErrorMsg(null);
    try {
      const uploaded: Attachment[] = [];
      for (const f of files) {
        const att = await api.uploadMedia(activeProject.id, f, {
          keepOriginal: uiSettings.keep_original_image,
        });
        uploaded.push(att);
      }
      setPendingAttachments((prev) => [...prev, ...uploaded]);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Error subiendo archivo multimedia');
    } finally {
      setUploadingMedia(false);
    }
  }

  async function handlePreviewAttachment(
    attachmentId: string,
    filename?: string,
    kind?: 'image' | 'video' | 'pdf',
  ) {
    try {
      let resolvedName = filename;
      let resolvedKind = kind;
      if (!resolvedName || !resolvedKind) {
        const info = await api.getAttachmentInfo(attachmentId);
        resolvedName = info.original_filename;
        resolvedKind = info.kind;
      }
      const tabId = `attachment:${attachmentId}`;
      const fKind = resolvedKind === 'pdf' ? 'pdf' : resolvedKind === 'video' ? 'video' : 'image';
      const rawUrl = api.buildAttachmentRawUrl(attachmentId);
      setOpenTabs((prev) => {
        if (prev.some((t) => t.id === tabId)) return prev;
        return [
          ...prev,
          {
            id: tabId,
            kind: 'file',
            path: resolvedName || `Adjunto_${attachmentId.slice(0, 6)}`,
            fileKind: fKind,
            content: '',
            savedContent: '',
            rawUrl,
          },
        ];
      });
      setActiveTabId(tabId);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo previsualizar el adjunto');
    }
  }

  function handleSendMessage(
    content: string,
    options?: { usePendingAttachments?: boolean },
  ) {
    if (!activeSession || !wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) {
      setErrorMsg('WebSocket no conectado. Verifica que el backend FastAPI este corriendo.');
      return;
    }
    unlockAudio();
    setErrorMsg(null);
    setSessionInterruptNote(null);
    setLastVerificationBySession((prev) => {
      if (!prev[activeSession.id]) return prev;
      const next = { ...prev };
      delete next[activeSession.id];
      return next;
    });
    setIsRunning(true);
    setRunPhase('prefill');
    setRunStartedAt(Date.now());
    setStreamThinking('');
    setStreamContent('');
    setDraftingTools([]);
    setLiveTools([]);

    const usePending = options?.usePendingAttachments !== false;
    const attachmentIds = usePending ? pendingAttachments.map((a) => a.id) : [];
    if (usePending) {
      setPendingAttachments([]);
    }

    const openFilePaths = openTabs
      .filter((t): t is EditorTab & { kind: 'file' } => t.kind === 'file')
      .map((t) => t.path)
      .slice(0, 12);
    const activeEditorPath =
      activeTab?.kind === 'file' || activeTab?.kind === 'diff' ? activeTab.path : null;
    const editorContext =
      activeEditorPath || openFilePaths.length > 0
        ? {
            active_file: activeEditorPath,
            cursor_line: activeTab?.kind === 'file' && editorCursor ? editorCursor.line : null,
            cursor_col: activeTab?.kind === 'file' && editorCursor ? editorCursor.col : null,
            open_files: openFilePaths,
          }
        : null;

    wsRef.current.send(
      JSON.stringify({
        action: 'start_turn',
        content,
        mode,
        reasoning_effort: reasoningEffort,
        quality_profile: qualityProfile,
        diff_policy: uiSettings.diff_policy,
        auto_approve_readonly_cmds: uiSettings.auto_approve_readonly_cmds,
        auto_yield_gpu: Boolean(uiSettings.auto_yield_gpu),
        command_policy: uiSettings.command_policy,
        attachments: attachmentIds,
        ...(editorContext ? { editor_context: editorContext } : {}),
      }),
    );
  }

  async function handleStopRun() {
    if (!activeSession) return;
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ action: 'cancel' }));
    } else {
      await api.cancelSession(activeSession.id);
    }
  }

  async function handleDecideDiff(diffId: string, decision: DecisionType) {
    try {
      const res = await api.decideDiff(diffId, decision);
      if (res.diff) {
        const updated = res.diff;
        setDiffs((prev) => prev.map((d) => (d.id === diffId ? updated : d)));
        if (updated.status === 'approved' && activeProject) {
          void refreshTree(activeProject.id);
        }
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo procesar la decision del diff');
    }
  }

  async function handleRevertDiff(diffId: string) {
    try {
      const res = await api.revertDiff(diffId);
      setDiffs((prev) => prev.map((d) => (d.id === diffId ? res.diff : d)));
      reloadCleanFileTabs([res.diff.rel_path]);
      if (activeProject) {
        await refreshTree(activeProject.id);
        await refreshGit(activeProject.id);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo revertir el diff');
    }
  }

  async function handleReviewFiles(decision: ReviewDecision, relPath?: string) {
    if (!activeSession) return;
    try {
      const res = await api.reviewSessionDiffs(activeSession.id, decision, relPath);
      if (res.diffs.length > 0) {
        const byId = new Map(res.diffs.map((d) => [d.id, d]));
        setDiffs((prev) => prev.map((d) => byId.get(d.id) ?? d));
        const affectedPaths = new Set(res.diffs.map((d) => d.rel_path));
        const nextStatus = decision === 'accept' ? 'Aceptado' : 'Revertido';
        setOpenTabs((prev) =>
          prev.map((t) =>
            t.kind === 'diff' && affectedPaths.has(t.path) ? { ...t, status: nextStatus } : t,
          ),
        );
      }
      if (decision === 'reject' && activeProject) {
        await Promise.all([refreshTree(activeProject.id), refreshGit(activeProject.id)]);
        const revertedPaths = Array.from(new Set(res.diffs.map((d) => d.rel_path)));
        reloadCleanFileTabs(revertedPaths);
        appendOutput(
          revertedPaths.length === 1
            ? `Cambios revertidos: ${revertedPaths[0]}`
            : `Cambios revertidos en ${revertedPaths.length} archivos`,
        );
      } else if (decision === 'accept') {
        appendOutput(
          relPath ? `Cambios aceptados: ${relPath}` : 'Todos los cambios de archivos aceptados',
        );
      }
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : 'No se pudo completar la revision de cambios',
      );
    }
  }

  async function handleRevertLastTurn() {
    if (!activeSession) return;
    try {
      const res = await api.revertLastTurnDiffs(activeSession.id);
      if (res.diffs.length > 0) {
        const byId = new Map(res.diffs.map((d) => [d.id, d]));
        setDiffs((prev) => prev.map((d) => byId.get(d.id) ?? d));
        const revertedPaths = Array.from(new Set(res.diffs.map((d) => d.rel_path)));
        setOpenTabs((prev) =>
          prev.map((t) =>
            t.kind === 'diff' && revertedPaths.includes(t.path)
              ? { ...t, status: 'Revertido' }
              : t,
          ),
        );
        if (activeProject) {
          await Promise.all([refreshTree(activeProject.id), refreshGit(activeProject.id)]);
        }
        reloadCleanFileTabs(revertedPaths);
        appendOutput(`Turno deshecho: ${res.reverted_count} cambio(s) revertido(s)`);
      } else {
        appendOutput('No hay cambios aplicables en el ultimo turno para deshacer.');
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo deshacer el ultimo turno');
    }
  }

  async function handleRestoreCheckpoint(messageId: string, restoreChat: boolean) {
    if (!activeSession) return;
    try {
      const res = await api.restoreCheckpoint(activeSession.id, messageId, restoreChat);
      if (res.reverted_paths.length > 0) {
        const revertedSet = new Set(res.reverted_paths);
        setOpenTabs((prev) =>
          prev.map((t) =>
            t.kind === 'diff' && revertedSet.has(t.path) ? { ...t, status: 'Revertido' } : t,
          ),
        );
        if (activeProject) {
          await Promise.all([
            refreshTree(activeProject.id, activeProject.is_scratch ? activeSession.id : null),
            refreshGit(activeProject.id),
          ]);
        }
        reloadCleanFileTabs(res.reverted_paths);
      }
      if (res.restore_chat) {
        setSessionInterruptNote(null);
        await loadSessionDetail(activeSession.id);
        if (res.restored_prompt) {
          setChatInsertReq({ text: res.restored_prompt, nonce: Date.now(), replace: true });
        }
        appendOutput(
          `Checkpoint restaurado (chat + ${res.reverted_count} cambio(s) de archivo revertido(s))`,
        );
      } else {
        if (res.diffs.length > 0) {
          const byId = new Map(res.diffs.map((d) => [d.id, d]));
          setDiffs((prev) => prev.map((d) => byId.get(d.id) ?? d));
        }
        appendOutput(
          `Archivos revertidos al checkpoint (${res.reverted_count} cambio(s) en ${res.reverted_paths.length} archivo(s))`,
        );
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo restaurar el checkpoint');
    }
  }

  async function handleActivateModel(modelPath: string, opts?: { enableVision?: boolean }) {
    setActivatingModelPath(modelPath);
    try {
      const res = await api.activateModel(modelPath, opts);
      appendOutput(
        `Modelo activo cambiado a: ${res.active_model_name} (ctx=${res.ctx_size}, ncmoe=${res.n_cpu_moe}, vision=${res.supports_vision ? 'on' : 'off'})`,
      );
      await Promise.all([refreshModels(), refreshTelemetry()]);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo cambiar el modelo');
    } finally {
      setActivatingModelPath(null);
    }
  }

  async function handleDecideCommand(
    approvalId: string,
    decision: DecisionType,
    alwaysAllowPrefix?: string,
  ) {
    try {
      const res = await api.decideCommand(approvalId, decision, alwaysAllowPrefix);
      if (res.updated_settings) {
        setUiSettings(res.updated_settings);
      }
      if (res.approval) {
        const updated = res.approval;
        setCommands((prev) => prev.map((c) => (c.id === approvalId ? updated : c)));
      } else if (res.resolved_live) {
        setCommands((prev) =>
          prev.map((c) =>
            c.id === approvalId
              ? { ...c, status: decision === 'approve' ? 'approved' : 'rejected' }
              : c,
          ),
        );
        if (decision === 'approve') setRunPhase('tool_exec');
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo ejecutar o rechazar el comando');
    }
  }

  const activeTab = useMemo(
    () => openTabs.find((t) => t.id === activeTabId) ?? openTabs[openTabs.length - 1] ?? null,
    [openTabs, activeTabId],
  );

  const editorCursor = useMemo(() => {
    if (!activeTab || activeTab.kind !== 'file' || activeTab.fileKind !== 'text') {
      return null;
    }
    const text = activeTab.content;
    const offset = Math.max(0, Math.min(activeTab.cursorOffset ?? 0, text.length));
    let line = 1;
    let lastNl = -1;
    for (let i = 0; i < offset; i += 1) {
      if (text.charCodeAt(i) === 10) {
        line += 1;
        lastNl = i;
      }
    }
    return {
      line,
      col: offset - lastNl,
      selected: activeTab.selectionLen ?? 0,
    };
  }, [activeTab]);

  const currentContextTokens = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      const pt = messages[i]?.usage?.prompt_tokens;
      if (typeof pt === 'number' && pt > 0) {
        return pt;
      }
    }
    return 0;
  }, [messages]);

  const pendingCommands = useMemo(
    () => commands.filter((c) => c.status === 'pending'),
    [commands],
  );
  const pendingDiffs = useMemo(
    () => diffs.filter((d) => d.status === 'pending'),
    [diffs],
  );
  const pendingCount = pendingDiffs.length + pendingCommands.length;

  const interruptedNotice = useMemo(
    () =>
      sessionInterruptNote && sessionInterruptNote.sessionId === activeSession?.id
        ? { kind: sessionInterruptNote.kind, message: sessionInterruptNote.message }
        : null,
    [sessionInterruptNote, activeSession?.id],
  );

  // Callbacks estables para que React.memo en paneles hijos funcione sin invalidarse en cada render
  const stableSelectProject = useEventCallback((id: string) => void handleSelectProject(id));
  const stableDeleteProject = useEventCallback((project: Project) => void handleDeleteProject(project));
  const stableOpenProjectModal = useCallback(() => setProjectModalOpen(true), []);
  const stableToggleSidebar = useEventCallback(() => {
    const next = !sidebarOpen;
    setSidebarOpen(next);
    void persistUiSettings({ sidebar_open: next });
  });
  const stableToggleTerminal = useEventCallback(() => {
    const next = !terminalOpen;
    setTerminalOpen(next);
    void persistUiSettings({ terminal_open: next });
  });
  const stableToggleChat = useEventCallback(() => {
    const next = !chatOpen;
    setChatOpen(next);
    void persistUiSettings({ chat_open: next });
  });
  const stableOpenApprovals = useCallback(() => {
    setTerminalOpen(true);
    setBottomTab('approvals');
  }, []);
  const stableOpenSettings = useCallback(() => setSettingsModalOpen(true), []);
  const stableOpenMemory = useEventCallback(() => {
    setMemoryModalTab(activeProject && !activeProject.is_scratch ? 'project' : 'user');
    setMemoryModalOpen(true);
  });

  const stableSelectFile = useEventCallback((path: string, line?: number) => {
    void handleSelectFile(path, line);
  });
  const stableToggleDir = useEventCallback((dirPath: string) => {
    void handleToggleDir(dirPath);
  });
  const stableCollapseAllDirs = useCallback(() => setExpandedDirs({}), []);
  const stableRefreshTree = useEventCallback(() => {
    if (activeProject) void refreshTree(activeProject.id);
  });
  const stableRefreshGit = useEventCallback(() => {
    if (activeProject) void refreshGit(activeProject.id);
  });
  const stableOpenGitDiff = useEventCallback((path: string) => {
    void handleOpenGitDiff(path);
  });
  const stableCreateFsItem = useEventCallback(handleCreateFsItem);
  const stableRenameFsItem = useEventCallback(handleRenameFsItem);
  const stableCopyFsItem = useEventCallback(handleCopyFsItem);
  const stableDeleteFsItem = useEventCallback(handleDeleteFsItem);
  const stableOpenInTerminal = useCallback((cwdRel: string) => {
    setTerminalCwd(cwdRel || '.');
    setOpenTerminalNonce((n) => n + 1);
    setTerminalOpen(true);
    setBottomTab('terminal');
  }, []);
  const stableAddToChat = useCallback((relPath: string) => {
    setChatOpen(true);
    setChatInsertReq({ text: `@${relPath}`, nonce: Date.now() });
  }, []);
  const stableFilesReplaced = useEventCallback((modifiedPaths: string[]) => {
    if (activeProject) {
      void refreshTree(activeProject.id);
      void refreshGit(activeProject.id);
    }
    reloadCleanFileTabs(modifiedPaths);
  });
  const stableSelectSession = useEventCallback((sid: string) => {
    void loadSessionDetail(sid);
  });
  const stableCreateSession = useEventCallback(() => {
    void handleCreateSession();
  });
  const stableDeleteSession = useEventCallback((sid: string) => {
    void handleDeleteSession(sid);
  });
  const stableRenameSession = useEventCallback((sid: string, title: string) =>
    handleRenameSession(sid, title),
  );
  const stableExportSession = useEventCallback((sid: string) => handleExportSession(sid));
  const stableTogglePinSession = useEventCallback((sid: string, pinned: boolean) =>
    handleTogglePinSession(sid, pinned),
  );
  const stableToggleArchiveSession = useEventCallback((sid: string, archived: boolean) =>
    handleToggleArchiveSession(sid, archived),
  );
  const stableForkSession = useEventCallback((upToMessageId: string) =>
    handleForkSession(upToMessageId),
  );
  const forkSourceSession = useMemo(() => {
    const srcId = activeSession?.forked_from_session_id;
    if (!srcId) return null;
    const found = sessions.find((s) => s.id === srcId);
    return found ? { id: found.id, title: found.title } : null;
  }, [activeSession?.forked_from_session_id, sessions]);
  const forkedFromMissing = Boolean(
    activeSession?.forked_from_session_id && !forkSourceSession,
  );
  const stableSelectArtifact = useEventCallback(handleSelectArtifact);

  const stableSelectTab = useEventCallback((tid: string) => {
    setActiveTabId(tid);
    const found = openTabs.find((t) => t.id === tid);
    setSelectedFilePath(found?.kind === 'file' ? found.path : null);
  });
  const stableCloseTab = useEventCallback(handleCloseTab);
  const stableCloseOtherTabs = useEventCallback(handleCloseOtherTabs);
  const stableCloseTabsToRight = useEventCallback(handleCloseTabsToRight);
  const stableCloseAllTabs = useEventCallback(handleCloseAllTabs);
  const stableCloseSavedTabs = useEventCallback(handleCloseSavedTabs);
  const stableSaveFileTab = useEventCallback(handleSaveFileTab);
  const stableFindInProject = useCallback(() => setSidebarFocusSearchNonce(Date.now()), []);
  const stableQuickOpen = useCallback(() => setQuickOpenVisible(true), []);

  const stableCloseTerminal = useEventCallback(() => {
    setTerminalOpen(false);
    void persistUiSettings({ terminal_open: false });
  });
  const stableClearOutput = useCallback(() => setOutputLines([]), []);
  const stableDecideDiff = useEventCallback(handleDecideDiff);
  const stableRevertDiff = useEventCallback(handleRevertDiff);
  const stableDecideCommand = useEventCallback(handleDecideCommand);
  const stableAnswerQuestion = useEventCallback(
    async (
      questionId: string,
      payload: QuestionSubmitPayload,
    ) => {
      const targetSid = activeSessionRef.current?.id;
      const targetProjId = activeSessionRef.current?.project_id;
      try {
        await api.answerUserQuestion(questionId, payload);
        setPendingQuestion(null);
        setRunPhase(payload.cancelled ? 'prefill' : 'thinking');
        if (targetProjId) notifyProjectSessionsChanged(targetProjId);
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'No se pudo enviar la respuesta de la consulta';
        if (msg.includes('404') || msg.toLowerCase().includes('expirada') || msg.toLowerCase().includes('encontrada')) {
          setPendingQuestion(null);
          if (targetSid && targetProjId) {
            void loadSessionDetail(targetSid, { expectedProjectId: targetProjId });
          }
          return;
        }
        setErrorMsg(msg);
      }
    },
  );

  const stableChangeMode = useEventCallback((nextMode: AgentMode) => {
    setMode(nextMode);
    void persistUiSettings({ mode: nextMode });
  });
  const stableReviewFiles = useEventCallback(handleReviewFiles);
  const stableRevertLastTurn = useEventCallback(handleRevertLastTurn);
  const stableRestoreCheckpoint = useEventCallback(handleRestoreCheckpoint);
  const stableDiffFileClick = useEventCallback((diff: DiffProposal) => {
    if (diff.status === 'pending') {
      setTerminalOpen(true);
      setBottomTab('approvals');
    } else {
      handleOpenModifiedFileDiff(diff.rel_path);
    }
  });
  const stableOpenPendingDiff = useEventCallback((relPath: string, combinedDiffText?: string) => {
    handleOpenModifiedFileDiff(relPath, combinedDiffText);
  });
  const stableChangeReasoningEffort = useEventCallback((effort: ReasoningEffort) => {
    setReasoningEffort(effort);
    void persistUiSettings({ reasoning_effort: effort });
  });
  const stableChangeQualityProfile = useEventCallback((profile: QualityProfile) => {
    setQualityProfile(profile);
    void persistUiSettings({ quality_profile: profile });
  });
  const stableChangeCommandPolicy = useEventCallback((policy: CommandPolicy) => {
    void persistUiSettings({ command_policy: policy });
  });
  const stableHandoffSession = useEventCallback(handleHandoffSession);
  const stableOpenContextInspector = useEventCallback(handleOpenContextInspector);
  const stableCompactSession = useEventCallback(handleCompactSession);
  const stableAskBtw = useEventCallback(handleAskBtw);
  const stableDismissBtw = useEventCallback(handleDismissBtw);
  const stableClearBtw = useEventCallback(handleClearBtw);
  const stableActivateModel = useEventCallback(handleActivateModel);
  const stableOpenModelManager = useEventCallback(() => {
    void refreshModels();
    setModelManagerLoaded(true);
    setModelManagerOpen(true);
  });
  const stableUploadFiles = useEventCallback(handleUploadFiles);
  const stablePreviewAttachment = useEventCallback(handlePreviewAttachment);
  const stableRemoveAttachment = useCallback(
    (id: string) => setPendingAttachments((prev) => prev.filter((a) => a.id !== id)),
    [],
  );
  handleSendMessageRef.current = handleSendMessage;

  const stableSendMessage = useEventCallback(handleSendMessage);
  const stableEnqueueMessage = useEventCallback(handleEnqueueMessage);
  const stableRemoveQueuedMessage = useEventCallback(handleRemoveQueuedMessage);
  const stableEditQueuedMessage = useEventCallback(handleEditQueuedMessage);
  const stableSendQueuedNow = useEventCallback(handleSendQueuedNow);
  const stableStopRun = useEventCallback(() => {
    void handleStopRun();
  });
  const stableReportError = useCallback((msg: string) => setErrorMsg(msg), []);
  const stableDismissError = useCallback(() => setErrorMsg(null), []);
  const stableOpenPreviewGallery = useEventCallback(handleOpenPreviewGallery);
  const stableUpdatePreviewTabIndex = useEventCallback(handleUpdatePreviewTabIndex);
  const stableLoadPreviewFileContent = useEventCallback(handleLoadPreviewFileContent);
  const stableBuildExternalPreviewUrl = useEventCallback(handleBuildExternalPreviewUrl);
  const stableChoosePreviewDesign = useEventCallback(handleChoosePreviewDesign);

  useEffect(() => {
    if (pendingCount > 0) {
      document.title = `(${pendingCount}) Aprobacion pendiente · GraviQwen 4`;
    } else if (isRunning) {
      document.title = 'Ejecutando... · GraviQwen 4';
    } else {
      document.title = 'GraviQwen 4 IDE';
    }
  }, [pendingCount, isRunning]);

  const scratchSessionId = activeProject?.is_scratch ? (activeSession?.id ?? null) : null;
  const hasScratchFiles = Boolean(scratchSessionId && (treeByDir['.']?.length ?? 0) > 0);
  const explorerHasFolder = Boolean(activeProject && (!activeProject.is_scratch || hasScratchFiles));
  const scratchFolderName = scratchWorkspaceRoot
    ? (scratchWorkspaceRoot.replace(/\\/g, '/').split('/').filter(Boolean).pop() ?? null)
    : scratchSessionId
      ? `session_${scratchSessionId}`
      : null;
  const explorerProjectName = activeProject?.is_scratch
    ? (scratchFolderName ?? activeSession?.title ?? activeProject.name)
    : (activeProject?.name ?? null);
  const explorerProjectRootPath = activeProject?.is_scratch
    ? (scratchWorkspaceRoot ??
      (scratchFolderName && activeProject.root_path
        ? `${activeProject.root_path}\\${scratchFolderName}`
        : activeProject.root_path))
    : (activeProject?.root_path ?? null);

  return (
    <div className="app-shell">
      <TopBar
        projects={projects}
        activeProject={activeProject}
        onSelectProject={stableSelectProject}
        onOpenProjectModal={stableOpenProjectModal}
        sidebarOpen={sidebarOpen}
        onToggleSidebar={stableToggleSidebar}
        terminalOpen={terminalOpen}
        onToggleTerminal={stableToggleTerminal}
        chatOpen={chatOpen}
        onToggleChat={stableToggleChat}
        pendingCount={pendingCount}
        onOpenApprovals={stableOpenApprovals}
        onOpenMemory={stableOpenMemory}
        onOpenSettings={stableOpenSettings}
        gpuYieldBusy={gpuYieldBusy}
        onToggleGpuYield={handleToggleGpuYield}
        updateAlertLabel={updateAlertLabel}
        onOpenModels={stableOpenModelManager}
        telemetry={telemetry}
      />

      <div
        className={`workspace-grid ${sidebarOpen ? '' : 'sidebar-collapsed'} ${
          chatOpen ? '' : 'chat-collapsed'
        }`}
        style={
          {
            '--sidebar-w': `${sidebarWidth}px`,
            '--chat-w': `${chatWidth}px`,
          } as React.CSSProperties
        }
      >
        {sidebarOpen && (
          <>
            <Sidebar
              projectId={activeProject?.id ?? null}
              projectName={explorerProjectName}
              projectRootPath={explorerProjectRootPath}
              treeByDir={treeByDir}
              expandedDirs={expandedDirs}
              loadingDirs={loadingDirs}
              selectedFilePath={selectedFilePath}
              onSelectFile={stableSelectFile}
              onToggleDir={stableToggleDir}
              onCollapseAllDirs={stableCollapseAllDirs}
              onRefreshTree={stableRefreshTree}
              gitBranch={gitBranch}
              gitChanges={gitChanges}
              onRefreshGit={stableRefreshGit}
              onOpenGitDiff={stableOpenGitDiff}
              onCreateFsItem={stableCreateFsItem}
              onRenameFsItem={stableRenameFsItem}
              onCopyFsItem={stableCopyFsItem}
              onDeleteFsItem={stableDeleteFsItem}
              onOpenInTerminal={stableOpenInTerminal}
              onAddToChat={stableAddToChat}
              onFilesReplaced={stableFilesReplaced}
              sessions={sessions}
              activeSessionId={activeSession?.id ?? null}
              onSelectSession={stableSelectSession}
              onCreateSession={stableCreateSession}
              onDeleteSession={stableDeleteSession}
              onRenameSession={stableRenameSession}
              onExportSession={stableExportSession}
              onTogglePinSession={stableTogglePinSession}
              onToggleArchiveSession={stableToggleArchiveSession}
              artifacts={artifacts}
              onSelectArtifact={stableSelectArtifact}
              hasProject={Boolean(activeProject)}
              hasFolderOpen={explorerHasFolder}
              sessionId={scratchSessionId}
              isTemporaryFolder={Boolean(activeProject?.is_scratch && hasScratchFiles)}
              onOpenProjectModal={stableOpenProjectModal}
              focusSearchNonce={sidebarFocusSearchNonce}
            />

            <ResizeHandle
              direction="right"
              onResize={(deltaX) => {
                setSidebarWidth((prev) => {
                  const next = Math.max(180, Math.min(480, prev + deltaX));
                  schedulePersistLayout({ sidebar_width: next });
                  return next;
                });
              }}
            />
          </>
        )}

        <div
          className="center-workbench"
          style={
            {
              '--terminal-h': `${terminalHeight}px`,
            } as React.CSSProperties
          }
        >
          <EditorPane
            tabs={openTabs}
            activeTabId={activeTabId}
            onSelectTab={stableSelectTab}
            onCloseTab={stableCloseTab}
            onCloseOtherTabs={stableCloseOtherTabs}
            onCloseTabsToRight={stableCloseTabsToRight}
            onCloseAllTabs={stableCloseAllTabs}
            onCloseSavedTabs={stableCloseSavedTabs}
            onChangeFileContent={handleChangeTabContent}
            onSaveFileTab={stableSaveFileTab}
            onOpenFile={stableSelectFile}
            onFindInProject={stableFindInProject}
            onUpdateTabCursor={handleUpdateTabCursor}
            onUpdateTabScroll={handleUpdateTabScroll}
            onQuickOpen={stableQuickOpen}
            editorShortcuts={uiSettings.editor_shortcuts}
            projects={projects}
            hasFolderOpen={Boolean(activeProject && !activeProject.is_scratch)}
            onOpenProjectModal={stableOpenProjectModal}
            onSelectProject={stableSelectProject}
            onDeleteProject={stableDeleteProject}
            previewReloadSignal={previewReloadSignal}
            onUpdatePreviewTabIndex={stableUpdatePreviewTabIndex}
            onLoadPreviewFileContent={stableLoadPreviewFileContent}
            onBuildExternalPreviewUrl={stableBuildExternalPreviewUrl}
            onChoosePreviewDesign={stableChoosePreviewDesign}
            bothPanelsOpen={sidebarOpen && chatOpen}
          />

          {terminalOpen && (
            <ResizeHandle
              direction="up"
              onResize={(deltaY) => {
                setTerminalHeight((prev) => {
                  const next = Math.max(110, Math.min(460, prev - deltaY));
                  schedulePersistLayout({ terminal_height: next });
                  return next;
                });
              }}
            />
          )}
          <TerminalPanel
            activeTab={bottomTab}
            onChangeTab={setBottomTab}
            onClosePanel={stableCloseTerminal}
            projectId={activeProject?.id ?? null}
            sessionId={activeProject?.is_scratch ? (activeSession?.id ?? null) : null}
            terminalCwd={terminalCwd}
            openTerminalNonce={openTerminalNonce}
            terminalOpen={terminalOpen}
            terminalEntries={terminalEntries}
            outputLines={outputLines}
            onClearOutput={stableClearOutput}
            diffs={diffs}
            commands={commands}
            onDecideDiff={stableDecideDiff}
            onRevertDiff={stableRevertDiff}
            onDecideCommand={stableDecideCommand}
          />
        </div>

        {chatOpen && (
          <>
            <ResizeHandle
              direction="left"
              onResize={(deltaX) => {
                setChatWidth((prev) => {
                  const next = Math.max(300, Math.min(720, prev - deltaX));
                  schedulePersistLayout({ chat_width: next });
                  return next;
                });
              }}
            />

            <ChatPane
              projectId={activeProject?.id ?? null}
              projectRootPath={activeProject?.root_path ?? null}
              isScratchWorkspace={Boolean(activeProject?.is_scratch)}
              hasProject={Boolean(activeProject)}
              hasSession={Boolean(activeSession)}
              sessionId={activeSession?.id ?? null}
              sessionTitle={activeSession?.title ?? null}
              onCreateSession={stableCreateSession}
              onHandoffSession={stableHandoffSession}
              handoffBusy={handoffBusy}
              onForkSession={stableForkSession}
              forkSourceSession={forkSourceSession}
              forkedFromMissing={forkedFromMissing}
              onJumpToSession={stableSelectSession}
              onOpenContextInspector={stableOpenContextInspector}
              onCompactSession={stableCompactSession}
              onAskBtw={stableAskBtw}
              btwItems={activeSession ? (btwBySession[activeSession.id] ?? []) : []}
              onDismissBtw={stableDismissBtw}
              onClearBtw={stableClearBtw}
              compactingBusy={compactingBusy}
              lastVerificationSummary={
                activeSession ? (lastVerificationBySession[activeSession.id] ?? null) : null
              }
              qualityProfile={qualityProfile}
              onChangeQualityProfile={stableChangeQualityProfile}
              commandPolicy={uiSettings.command_policy}
              onChangeCommandPolicy={stableChangeCommandPolicy}
              projectName={activeProject && !activeProject.is_scratch ? activeProject.name : null}
              mode={mode}
              onChangeMode={stableChangeMode}
              messages={messages}
              hasMoreMessages={hasMoreMessages}
              loadingOlderMessages={loadingOlderMessages}
              onLoadOlderMessages={loadOlderMessages}
              diffs={diffs}
              pendingCommands={pendingCommands}
              pendingDiffs={pendingDiffs}
              pendingQuestion={pendingQuestion}
              onDecideCommand={stableDecideCommand}
              onDecideDiff={stableDecideDiff}
              onAnswerQuestion={stableAnswerQuestion}
              onReviewFiles={stableReviewFiles}
              onRevertLastTurn={stableRevertLastTurn}
              onRestoreCheckpoint={stableRestoreCheckpoint}
              onDiffFileClick={stableDiffFileClick}
              onOpenPendingDiff={stableOpenPendingDiff}
              compactedSummary={activeSession?.compacted_summary ?? null}
              isRunning={isRunning}
              runPhase={runPhase}
              runStartedAt={runStartedAt}
              streamThinking={streamThinking}
              streamContent={streamContent}
              draftingTools={draftingTools}
              liveTools={liveTools}
              reasoningEffort={reasoningEffort}
              onChangeReasoningEffort={stableChangeReasoningEffort}
              localModels={localModels}
              basaltPacks={basaltPacks}
              llmEngine={telemetry?.llm_engine}
              activeModelLabel={telemetry?.active_model_label}
              llmBaseUrl={telemetry?.llama_base_url}
              visionMode={telemetry?.vision_mode ?? null}
              activatingModelPath={activatingModelPath}
              onActivateModel={stableActivateModel}
              onOpenModelManager={stableOpenModelManager}
              subagentStatus={subagentStatus}
              liveTaskSteps={liveTaskSteps}
              wsConnected={wsConnected}
              interruptedNotice={interruptedNotice}
              dictationLanguage={uiSettings.dictation_language}
              autoRefineVoice={uiSettings.auto_refine_voice}
              pendingAttachments={pendingAttachments}
              uploadingMedia={uploadingMedia}
              onUploadFiles={stableUploadFiles}
              onRemoveAttachment={stableRemoveAttachment}
              onPreviewAttachment={stablePreviewAttachment}
              onSendMessage={stableSendMessage}
              queuedMessages={activeSession ? (queuedMessagesBySession[activeSession.id] ?? []) : []}
              onEnqueueMessage={stableEnqueueMessage}
              onRemoveQueuedMessage={stableRemoveQueuedMessage}
              onEditQueuedMessage={stableEditQueuedMessage}
              onSendQueuedNow={stableSendQueuedNow}
              sendShortcut={uiSettings.send_shortcut ?? 'enter'}
              chatContentWidth={uiSettings.chat_content_width ?? 'normal'}
              onStopRun={stableStopRun}
              onOpenProjectModal={stableOpenProjectModal}
              onOpenFile={stableSelectFile}
              onOpenPreviewGallery={stableOpenPreviewGallery}
              insertTextRequest={chatInsertReq}
              onReportError={stableReportError}
              errorMsg={errorMsg}
              onDismissError={stableDismissError}
            />
          </>
        )}
      </div>

      <TelemetryBar
        telemetry={telemetry}
        session={activeSession}
        currentContextTokens={currentContextTokens}
        wsConnected={wsConnected}
        editorCursor={editorCursor}
      />

      <AutoLearnToast
        notification={autoLearnNotice}
        onUndoItem={async (item: AutoLearnedMemoryItem) => {
          try {
            await api.undoMemoryChange(item);
            appendOutput(`[Memoria] Deshecho: ${item.title}`);
          } catch (err) {
            setErrorMsg(err instanceof Error ? err.message : 'No se pudo deshacer la memoria.');
          }
        }}
        onOpenMemory={(tab) => {
          setMemoryModalTab(tab);
          setMemoryModalOpen(true);
        }}
        onDismiss={() => setAutoLearnNotice(null)}
      />

      <Suspense fallback={null}>
        {memoryModalOpen && (
          <MemoryManagerModal
            open={memoryModalOpen}
            projectId={activeProject && !activeProject.is_scratch ? activeProject.id : null}
            projectName={activeProject && !activeProject.is_scratch ? activeProject.name : null}
            initialTab={memoryModalTab}
            onClose={() => setMemoryModalOpen(false)}
          />
        )}

        {projectModalOpen && (
          <OpenProjectModal
            open={projectModalOpen}
            projects={projects}
            initialDir={activeProject && !activeProject.is_scratch ? activeProject.root_path : undefined}
            onClose={() => setProjectModalOpen(false)}
            onOpenPath={handleOpenPath}
          />
        )}

        {settingsModalOpen && (
          <SettingsModal
            open={settingsModalOpen}
            settings={uiSettings}
            settingsPath={settingsPath}
            onUpdateSettings={persistUiSettings}
            onClose={() => setSettingsModalOpen(false)}
            activeModelLabel={telemetry?.active_model_label}
          />
        )}

        {modelManagerLoaded && (
          <ModelManagerModal
            isOpen={modelManagerOpen}
            modelsDir={modelsDir}
            localModels={localModels}
            basaltPacks={basaltPacks}
            activeEngine={telemetry?.llm_engine}
            activeEngineModel={telemetry?.active_model_label}
            llmBaseUrl={telemetry?.llama_base_url}
            catalog={modelCatalog}
            activatingPath={activatingModelPath}
            onClose={() => setModelManagerOpen(false)}
            onActivateModel={stableActivateModel}
            onRefreshModels={refreshModels}
            onReportError={stableReportError}
          />
        )}

        {quickOpenVisible && (
          <QuickOpenModal
            visible={quickOpenVisible}
            projectId={activeProject?.id ?? null}
            sessionId={scratchSessionId}
            onClose={() => setQuickOpenVisible(false)}
            onOpenFile={(path: string) => {
              setQuickOpenVisible(false);
              stableSelectFile(path);
            }}
          />
        )}

        {contextInspectorOpen && (
          <ContextInspectorModal
            open={contextInspectorOpen}
            data={contextBreakdown}
            loading={contextLoading}
            compacting={compactingBusy}
            isRunning={isRunning}
            errorMsg={contextError}
            onRefresh={() => (activeSession ? refreshContextBreakdown(activeSession.id) : undefined)}
            onCompact={handleCompactSession}
            onOpenFile={(fp) => stableSelectFile(fp)}
            onClose={() => setContextInspectorOpen(false)}
          />
        )}
      </Suspense>
    </div>
  );
}
export default App;
