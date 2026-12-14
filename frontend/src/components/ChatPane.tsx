import { Fragment, memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowUp,
  Brain,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Cpu,
  FileText,
  Film,
  History,
  Image as ImageIcon,
  Loader2,
  Mic,
  MicOff,
  PauseCircle,
  Plus,
  RotateCcw,
  RotateCw,
  Search,
  Settings2,
  Shield,
  Sparkles,
  Terminal,
  UploadCloud,
  Wrench,
  X,
  XCircle,
} from 'lucide-react';
import { api } from '../api';
import { LocalWavRecorder } from '../utils/audioRecorder';
import { AskQuestionCard } from './AskQuestionCard';
import { FileTypeIcon } from './FileTypeIcon';
import { FloatingApprovalCard } from './FloatingApprovalCard';
import { copyTextToClipboard, MarkdownView } from './MarkdownView';
import { PendingFilesDock } from './PendingFilesDock';
import { TaskSummaryCard } from './TaskSummaryCard';
import type {
  AgentMode,
  Attachment,
  CommandApproval,
  DecisionType,
  DictationLanguage,
  DiffProposal,
  LiveToolEvent,
  LocalModelInfo,
  Message,
  PendingUserQuestion,
  QuestionAnswerPayload,
  ReasoningEffort,
  ReviewDecision,
  RunPhase,
  StreamingToolDraft,
  SubagentStatus,
  TaskStepItem,
} from '../types';

interface ChatPaneProps {
  projectId: string | null;
  projectRootPath?: string | null;
  isScratchWorkspace?: boolean;
  hasProject: boolean;
  hasSession: boolean;
  sessionId?: string | null;
  sessionTitle: string | null;
  onCreateSession: () => void;
  mode: AgentMode;
  onChangeMode: (mode: AgentMode) => void;
  messages: Message[];
  diffs: DiffProposal[];
  pendingCommands: CommandApproval[];
  pendingDiffs: DiffProposal[];
  pendingQuestion?: PendingUserQuestion | null;
  onDecideCommand: (approvalId: string, decision: DecisionType, alwaysAllowPrefix?: string) => Promise<void>;
  onDecideDiff: (diffId: string, decision: DecisionType) => Promise<void>;
  onAnswerQuestion?: (
    questionId: string,
    payload: { cancelled?: boolean; answers: QuestionAnswerPayload[] },
  ) => Promise<void>;
  onReviewFiles: (decision: ReviewDecision, relPath?: string) => Promise<void>;
  onRevertLastTurn?: () => Promise<void>;
  onRestoreCheckpoint?: (messageId: string, restoreChat: boolean) => Promise<void>;
  onDiffFileClick?: (diff: DiffProposal) => void;
  onOpenPendingDiff?: (relPath: string, diffText?: string) => void;
  compactedSummary: string | null;
  isRunning: boolean;
  runPhase: RunPhase;
  runStartedAt: number | null;
  streamThinking: string;
  streamContent: string;
  draftingTools: StreamingToolDraft[];
  liveTools: LiveToolEvent[];
  reasoningEffort: ReasoningEffort;
  onChangeReasoningEffort: (effort: ReasoningEffort) => void;
  localModels: LocalModelInfo[];
  activatingModelPath: string | null;
  onActivateModel: (modelPath: string) => Promise<void>;
  onOpenModelManager: () => void;
  subagentStatus: SubagentStatus | null;
  liveTaskSteps: TaskStepItem[];
  wsConnected?: boolean;
  interruptedNotice?: { kind: 'disconnect' | 'error' | 'max_iterations'; message: string } | null;
  dictationLanguage: DictationLanguage;
  autoRefineVoice: boolean;
  pendingAttachments: Attachment[];
  uploadingMedia: boolean;
  onUploadFiles: (files: File[]) => Promise<void>;
  onRemoveAttachment: (id: string) => void;
  onPreviewAttachment?: (
    attachmentId: string,
    filename?: string,
    kind?: 'image' | 'video' | 'pdf',
  ) => void;
  onSendMessage: (content: string) => void;
  onStopRun: () => void;
  onOpenProjectModal: () => void;
  onOpenFile: (path: string, line?: number) => void;
  insertTextRequest?: { text: string; nonce: number; replace?: boolean } | null;
  onReportError: (msg: string) => void;
  errorMsg: string | null;
  onDismissError: () => void;
}

interface SlashCommandItem {
  command: string;
  description: string;
}

interface ComposerTrigger {
  kind: 'file' | 'slash';
  query: string;
  start: number;
  end: number;
}

const SLASH_COMMANDS: SlashCommandItem[] = [
  { command: '/ejecutar', description: 'Cambiar a modo Ejecutar (edicion directa)' },
  { command: '/orquestador', description: 'Cambiar a modo Orquestador (subagentes)' },
  { command: '/plan', description: 'Cambiar a modo Plan (solo lectura)' },
  { command: '/nuevo', description: 'Iniciar nueva conversacion' },
  { command: '/modelos', description: 'Abrir gestor de modelos GGUF locales' },
  { command: '/limpiar', description: 'Limpiar el borrador actual' },
];

function detectComposerTrigger(text: string, caret: number): ComposerTrigger | null {
  const before = text.slice(0, caret);
  const slashMatch = /(?:^|\s)\/([^\s]*)$/.exec(before);
  if (slashMatch) {
    const query = slashMatch[1];
    return {
      kind: 'slash',
      query,
      start: caret - query.length - 1,
      end: caret,
    };
  }
  const atMatch = /(?:^|\s)@([^\s]*)$/.exec(before);
  if (atMatch) {
    const query = atMatch[1];
    return {
      kind: 'file',
      query,
      start: caret - query.length - 1,
      end: caret,
    };
  }
  return null;
}

function splitRelFile(relPath: string): { name: string; dir: string } {
  const idx = Math.max(relPath.lastIndexOf('/'), relPath.lastIndexOf('\\'));
  if (idx < 0) return { name: relPath, dir: '' };
  return { name: relPath.slice(idx + 1), dir: relPath.slice(0, idx) };
}

function joinDraftText(prefix: string, spoken: string): string {
  const cleanSpoken = spoken.trim();
  if (!cleanSpoken) return prefix;
  if (!prefix.trim()) return cleanSpoken;
  if (prefix.endsWith('\n') || prefix.endsWith(' ')) return `${prefix}${cleanSpoken}`;
  return `${prefix} ${cleanSpoken}`;
}

// Fase 1: memoizado para evitar re-renders cuando el texto de pensamiento no cambia.
const ThinkingBlock = memo(function ThinkingBlock({
  text,
  streaming = false,
  elapsedSec,
}: {
  text: string;
  streaming?: boolean;
  elapsedSec?: number;
}) {
  const [open, setOpen] = useState(streaming);

  useEffect(() => {
    if (streaming) setOpen(true);
  }, [streaming]);

  return (
    <div className="thinking-box">
      <button
        type="button"
        className="thinking-toggle"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        <span className={streaming ? 'active-shimmer' : undefined}>
          {streaming
            ? `Pensando${elapsedSec && elapsedSec > 0 ? ` ${formatDuration(elapsedSec)}` : ''}`
            : `Pensó (${text.length} car.)`}
        </span>
        {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
      </button>
      <div className={`ag-collapse ${open ? 'is-open' : ''}`}>
        <div className="ag-collapse-inner">
          <div className="thinking-body">{text}</div>
        </div>
      </div>
    </div>
  );
});

const CompactedContextBlock = memo(function CompactedContextBlock({ summary }: { summary: string }) {
  const [open, setOpen] = useState(false);

  return (
    <div className="thinking-box is-compacted">
      <button
        type="button"
        className="thinking-toggle"
        style={{ color: '#c4b5fd' }}
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        <span>
          Historial previo de esta sesion resumido automaticamente ({summary.length} caracteres)
        </span>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
      </button>
      <div className={`ag-collapse ${open ? 'is-open' : ''}`}>
        <div className="ag-collapse-inner">
          <div className="thinking-body">{summary}</div>
        </div>
      </div>
    </div>
  );
});

function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  const mins = Math.floor(s / 60);
  const rem = s % 60;
  return `${mins}m ${rem}s`;
}

function parseJsonObject(raw?: string): Record<string, unknown> {
  if (!raw) return {};
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

function computeDiffCountsFromText(diffText: string): { added: number; removed: number } {
  let added = 0;
  let removed = 0;
  for (const line of diffText.split('\n')) {
    if (line.startsWith('+') && !line.startsWith('+++')) added += 1;
    else if (line.startsWith('-') && !line.startsWith('---')) removed += 1;
  }
  return { added, removed };
}

function summarizeCommandFallback(command: string): string {
  const clean = command.replace(/\s+/g, ' ').trim();
  if (!clean) return 'comando';
  // Quitar prefijo comun de Set-Location o env var antes del comando principal
  const segments = clean.split(';').map((s) => s.trim()).filter(Boolean);
  const meaningful =
    segments.find((s) => !/^Set-Location\b/i.test(s) && !/^cd\b/i.test(s)) ?? segments[0] ?? clean;
  return meaningful.length > 56 ? `${meaningful.slice(0, 53)}...` : meaningful;
}

// Fase 1: memoizado para evitar re-renders de filas de herramientas estilo Antigravity.
const ToolCallCard = memo(function ToolCallCard({
  name,
  argsText,
  outputText,
  running = false,
  onOpenFile,
  onOpenDiff,
}: {
  name: string;
  argsText: string;
  outputText?: string;
  running?: boolean;
  onOpenFile?: (path: string, line?: number) => void;
  onOpenDiff?: (relPath: string, diffText?: string) => void;
}) {
  const [open, setOpen] = useState(false);

  const args = useMemo(() => parseJsonObject(argsText), [argsText]);
  const out = useMemo(() => parseJsonObject(outputText), [outputText]);

  const okState: boolean | null = typeof out.ok === 'boolean' ? out.ok : null;
  const relPath = String(out.rel_path ?? out.path ?? args.path ?? '').trim();
  const displayName = relPath || String(out.filename ?? args.attachment_id ?? '').trim();
  const baseName = displayName ? shortName(displayName) : '';

  const isRead = name === 'read_file' || name === 'inspect_image' || name === 'file_outline';
  const isEdit = name === 'edit_file' || name === 'write_file';
  const isCommand = name === 'run_command';

  // Calcular estadisticas para filas estilo Antigravity
  const readStart = Number(out.start_line ?? args.start_line ?? 0) || undefined;
  const readEnd = Number(out.end_line ?? args.end_line ?? 0) || undefined;
  const lineRange =
    readStart && readEnd ? `#L${readStart}-${readEnd}` : readStart ? `#L${readStart}` : '';

  let editVerb = name === 'edit_file' ? 'Editó' : 'Creó';
  if (typeof out.existed_before === 'boolean') {
    editVerb = out.existed_before ? 'Editó' : 'Creó';
  }
  const rawDiff = typeof out.diff === 'string' ? out.diff : '';
  let addedCount = typeof out.additions === 'number' ? out.additions : null;
  let removedCount = typeof out.deletions === 'number' ? out.deletions : null;
  if ((addedCount === null || removedCount === null) && rawDiff && rawDiff !== '(sin cambios)') {
    const counts = computeDiffCountsFromText(rawDiff);
    addedCount = counts.added;
    removedCount = counts.removed;
  }

  const commandText = String(out.command ?? args.command ?? '').trim();
  const commandLabel = String(out.summary ?? args.summary ?? '').trim() || summarizeCommandFallback(commandText);
  const exitCode = typeof out.exit_code === 'number' ? out.exit_code : null;

  const canDirectOpenFile = isRead && Boolean(relPath) && Boolean(onOpenFile) && okState !== false;
  const canDirectOpenDiff = isEdit && Boolean(relPath) && Boolean(onOpenDiff || onOpenFile) && okState !== false;

  function handlePrimaryClick() {
    if (canDirectOpenFile && onOpenFile) {
      onOpenFile(relPath, readStart);
      return;
    }
    if (canDirectOpenDiff) {
      if (onOpenDiff) onOpenDiff(relPath, rawDiff || undefined);
      else if (onOpenFile) onOpenFile(relPath);
      return;
    }
    setOpen((v) => !v);
  }

  let verb = name;
  let targetText = '';
  let iconNode: React.ReactNode = <Wrench size={12} style={{ color: 'var(--accent)', flexShrink: 0 }} />;

  if (isRead) {
    verb = name === 'inspect_image'
      ? (running ? 'Inspeccionando' : 'Inspeccionó')
      : name === 'file_outline'
        ? (running ? 'Mapeando' : 'Mapeó')
        : (running ? 'Analizando' : 'Analizó');
    targetText = baseName || relPath || 'archivo';
    iconNode = <FileTypeIcon name={targetText} size={13} />;
  } else if (isEdit) {
    verb = running ? (name === 'edit_file' ? 'Editando' : 'Creando') : editVerb;
    targetText = baseName || relPath || 'archivo';
    iconNode = <FileTypeIcon name={targetText} size={13} />;
  } else if (isCommand) {
    verb = running ? 'Ejecutando' : 'Ejecutó';
    targetText = commandLabel;
    iconNode = <Terminal size={12} style={{ color: 'var(--text-muted)', flexShrink: 0 }} />;
  } else if (name === 'grep_search') {
    verb = running ? 'Buscando' : 'Buscó';
    const q = String(args.query ?? '').trim();
    const p = args.path && String(args.path) !== '.' ? ` en ${shortName(args.path)}` : '';
    targetText = `${q ? `"${q.slice(0, 40)}"` : 'codigo'}${p}`;
    iconNode = <Search size={12} style={{ color: 'var(--text-muted)', flexShrink: 0 }} />;
  } else if (name === 'find_files') {
    verb = running ? 'Localizando' : 'Localizó';
    targetText = String(args.pattern ?? '*').trim();
    iconNode = <Search size={12} style={{ color: 'var(--text-muted)', flexShrink: 0 }} />;
  } else if (name === 'list_dir') {
    verb = running ? 'Listando' : 'Listó';
    targetText = String(args.path ?? '.').trim() || '.';
    iconNode = <FileTypeIcon name={targetText} size={13} />;
  } else if (name === 'save_artifact') {
    verb = running ? 'Guardando' : 'Guardó';
    targetText = String(args.filename ?? 'artifact.md');
    iconNode = <FileTypeIcon name={targetText} size={13} />;
  } else if (name === 'run_subagent') {
    verb = running ? 'Subagente' : 'Subagente';
    targetText = String(args.role ?? 'worker');
    iconNode = <Sparkles size={12} style={{ color: 'var(--accent)', flexShrink: 0 }} />;
  } else if (name === 'ask_question') {
    verb = running ? 'Consultando' : 'Consultó';
    targetText = 'al usuario';
    iconNode = <Brain size={12} style={{ color: 'var(--accent)', flexShrink: 0 }} />;
  }

  return (
    <div className={`tool-step-row-wrap ${okState === false ? 'has-error' : ''} ${running ? 'is-running' : ''}`}>
      <div className="tool-step-row">
        <button
          type="button"
          className={`tool-step-btn ${(canDirectOpenFile || canDirectOpenDiff) ? 'is-navigable' : ''}`}
          onClick={handlePrimaryClick}
          title={
            canDirectOpenFile
              ? `Abrir ${relPath}${lineRange ? ` (${lineRange})` : ''}`
              : canDirectOpenDiff
                ? `Ver cambios en ${relPath}`
                : 'Ver detalle de ejecucion'
          }
        >
          {isRead && <span className="tool-step-diamond" aria-hidden="true">◆</span>}
          {!isRead && running && <span className="pulse-dot" style={{ marginRight: '2px' }} />}
          <span className={`tool-step-verb ${running ? 'active-shimmer' : ''}`}>{verb}</span>
          {(isRead || isEdit || name === 'save_artifact') && iconNode}
          {!isRead && !isEdit && !isCommand && name !== 'save_artifact' && iconNode}
          <span
            className={`tool-step-target ${(isRead || isEdit || name === 'save_artifact') ? 'is-file' : ''} ${
              running ? 'active-shimmer' : ''
            }`}
          >
            {targetText}
          </span>
          {isRead && lineRange && <span className="tool-step-meta">{lineRange}</span>}
          {isEdit && addedCount !== null && removedCount !== null && (
            <span className="tool-step-diff-stats">
              <span className="diff-add">+{addedCount}</span>
              <span className="diff-del">-{removedCount}</span>
            </span>
          )}
          {isCommand && (
            <>
              <Shield size={11} className="tool-step-shield" />
              {exitCode !== null && exitCode !== 0 && (
                <span className="tool-step-exit-err">· Código {exitCode}</span>
              )}
            </>
          )}
          {okState === false && !isCommand && (
            <span className="tool-step-exit-err">· Error</span>
          )}
          {!canDirectOpenFile && !canDirectOpenDiff && (
            <span className="tool-step-chevron">
              {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
            </span>
          )}
        </button>

        {(canDirectOpenFile || canDirectOpenDiff) && Boolean(outputText) && (
          <button
            type="button"
            className="tool-step-inspect-btn"
            onClick={() => setOpen((v) => !v)}
            title="Ver argumentos y resultado"
            aria-label="Ver argumentos y resultado"
          >
            {open ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
          </button>
        )}
      </div>

      <div className={`ag-collapse ${open ? 'is-open' : ''}`}>
        <div className="ag-collapse-inner">
          <div className="tool-step-detail">
            {isCommand && commandText ? (
              <>
                <div className="tool-step-detail-label">Comando:</div>
                <pre className="tool-step-detail-pre">{commandText}</pre>
                {typeof out.stdout === 'string' && out.stdout.trim() && (
                  <>
                    <div className="tool-step-detail-label">Salida:</div>
                    <pre className="tool-step-detail-pre">{out.stdout}</pre>
                  </>
                )}
                {typeof out.stderr === 'string' && out.stderr.trim() && (
                  <>
                    <div className="tool-step-detail-label" style={{ color: 'var(--rose)' }}>Error:</div>
                    <pre className="tool-step-detail-pre">{out.stderr}</pre>
                  </>
                )}
                {typeof out.error === 'string' && out.error.trim() && (
                  <div style={{ color: 'var(--rose)' }}>{out.error}</div>
                )}
              </>
            ) : (
              <>
                <div className="tool-step-detail-label">Argumentos:</div>
                <pre className="tool-step-detail-pre">{argsText}</pre>
                {outputText && (
                  <>
                    <div className="tool-step-detail-label">Resultado:</div>
                    <pre className="tool-step-detail-pre">{outputText}</pre>
                  </>
                )}
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
});

function shortName(pathVal: unknown): string {
  const s = String(pathVal ?? '').trim();
  if (!s) return '';
  const parts = s.split(/[\\/]/);
  return parts[parts.length - 1] || s;
}

function formatActiveAction(
  activeTool: LiveToolEvent | null,
  draftingTools: StreamingToolDraft[],
  runPhase: RunPhase,
  subagentStatus: SubagentStatus | null = null,
): string {
  if (runPhase === 'waiting_approval') {
    return activeTool ? `Esperando aprobacion (${activeTool.name})` : 'Esperando aprobacion';
  }
  if (subagentStatus) {
    const stepStr =
      subagentStatus.step && subagentStatus.max_steps
        ? ` (${subagentStatus.step}/${subagentStatus.max_steps})`
        : '';
    return `Subagente ${subagentStatus.role}${stepStr}`;
  }
  if (activeTool?.status === 'running') {
    const args = activeTool.arguments ?? {};
    const fname = shortName(args.path ?? args.filename);
    switch (activeTool.name) {
      case 'read_file':
        return fname ? `Analizando ${fname}` : 'Analizando archivo';
      case 'file_outline':
        return fname ? `Mapeando ${fname}` : 'Mapeando simbolos';
      case 'inspect_image':
        return fname
          ? `Inspeccionando ${fname}`
          : (args.attachment_id ? 'Recuperando adjunto' : 'Inspeccionando imagen');
      case 'edit_file':
        return fname ? `Editando ${fname}` : 'Editando archivo';
      case 'write_file':
        return fname ? `Creando ${fname}` : 'Creando archivo';
      case 'grep_search':
        return args.query ? `Buscando "${String(args.query).slice(0, 28)}"` : 'Buscando en codigo';
      case 'find_files':
        return args.pattern ? `Localizando ${String(args.pattern)}` : 'Localizando archivos';
      case 'list_dir':
        return args.path ? `Listando ${shortName(args.path)}` : 'Listando carpeta';
      case 'run_command': {
        const summary = String(args.summary ?? '').trim();
        return summary ? `Ejecutando ${summary}` : 'Ejecutando comando';
      }
      case 'save_artifact':
        return fname ? `Guardando ${fname}` : 'Guardando plan';
      case 'run_subagent':
        return args.role ? `Subagente: ${String(args.role)}` : 'Ejecutando subagente';
      default:
        return `Ejecutando ${activeTool.name}`;
    }
  }
  if (draftingTools.length > 0) {
    const dt = draftingTools[draftingTools.length - 1];
    switch (dt.name) {
      case 'edit_file':
        return 'Editando archivo...';
      case 'write_file':
        return 'Creando archivo...';
      case 'read_file':
        return 'Analizando archivo...';
      case 'run_command':
        return 'Preparando comando...';
      default:
        return `Preparando ${dt.name}...`;
    }
  }
  switch (runPhase) {
    case 'prefill':
      return 'Analizando contexto';
    case 'thinking':
      return 'Pensando';
    case 'responding':
      return 'Escribiendo respuesta';
    case 'tool_exec':
      return 'Trabajando';
    default:
      return 'Trabajando';
  }
}

function extractBlockTaskSteps(stepMessages: Message[], liveTools: LiveToolEvent[]): TaskStepItem[] {
  let latest: TaskStepItem[] = [];
  for (const m of stepMessages) {
    for (const tc of m.tool_calls ?? []) {
      if (tc.function.name === 'update_steps') {
        try {
          const parsed = JSON.parse(tc.function.arguments) as { steps?: TaskStepItem[] };
          if (Array.isArray(parsed.steps)) latest = parsed.steps;
        } catch {
          // Ignorar JSON incompleto
        }
      }
    }
  }
  for (const lt of liveTools) {
    if (lt.name === 'update_steps' && Array.isArray(lt.arguments?.steps)) {
      latest = lt.arguments.steps as TaskStepItem[];
    }
  }
  return latest;
}

const TaskChecklistCard = memo(function TaskChecklistCard({
  steps,
  isActive = false,
}: {
  steps: TaskStepItem[];
  isActive?: boolean;
}) {
  if (steps.length === 0) return null;
  return (
    <div className="task-checklist-card" role="region" aria-label="Progreso de tareas">
      {steps.map((st, idx) => {
        const displayStatus = !isActive && st.status === 'in_progress' ? 'interrupted' : st.status;
        return (
          <div key={`${idx}-${st.title}`} className={`task-checklist-row status-${displayStatus}`}>
            <span className="task-checklist-icon" aria-hidden="true">
              {displayStatus === 'done' ? (
                <CheckCircle2 size={14} />
              ) : displayStatus === 'in_progress' ? (
                <span className="task-step-grid-loader">
                  <span />
                  <span />
                  <span />
                  <span />
                </span>
              ) : displayStatus === 'interrupted' ? (
                <PauseCircle size={14} />
              ) : displayStatus === 'failed' ? (
                <XCircle size={14} />
              ) : (
                <span className="task-step-circle" />
              )}
            </span>
            <span className="task-checklist-title">{st.title}</span>
          </div>
        );
      })}
    </div>
  );
});

// Fase 1: memoizado para evitar re-renders del panel de pasos de la tarea.
const TaskStepsCard = memo(function TaskStepsCard({
  stepMessages,
  toolResultById,
  checklistSteps = [],
  isRunning,
  runPhase,
  elapsedSec,
  blockDurationSec,
  streamThinking,
  draftingTools,
  liveTools,
  subagentStatus,
  onOpenFile,
  onOpenDiff,
}: {
  stepMessages: Message[];
  toolResultById: Map<string, string>;
  checklistSteps?: TaskStepItem[];
  isRunning: boolean;
  runPhase: RunPhase;
  elapsedSec: number;
  blockDurationSec?: number | null;
  streamThinking: string;
  draftingTools: StreamingToolDraft[];
  liveTools: LiveToolEvent[];
  subagentStatus: SubagentStatus | null;
  onOpenFile?: (path: string, line?: number) => void;
  onOpenDiff?: (relPath: string, diffText?: string) => void;
}) {
  const [open, setOpen] = useState(isRunning);
  const wasRunningRef = useRef(isRunning);

  // Replica Antigravity: expande el timeline en vivo mientras trabaja y colapsa al terminar.
  useEffect(() => {
    if (isRunning && !wasRunningRef.current) {
      setOpen(true);
    } else if (!isRunning && wasRunningRef.current) {
      setOpen(false);
    }
    wasRunningRef.current = isRunning;
  }, [isRunning]);

  const persistedToolCalls = stepMessages.flatMap((m) => m.tool_calls ?? []);
  const visiblePersistedTools = persistedToolCalls.filter((tc) => tc.function.name !== 'update_steps');
  const visibleLiveTools = liveTools.filter((lt) => lt.name !== 'update_steps');
  const visibleDraftingTools = draftingTools.filter((dt) => dt.name !== 'update_steps');

  const allToolNames = [
    ...visiblePersistedTools.map((tc) => tc.function.name),
    ...visibleLiveTools.map((lt) => lt.name),
    ...visibleDraftingTools.map((dt) => dt.name),
  ];
  const totalTools = allToolNames.length;
  const hasThinking = stepMessages.some((m) => Boolean(m.reasoning_content)) || Boolean(streamThinking);
  const hasTimelineItems =
    stepMessages.some(
      (sm) =>
        Boolean(sm.reasoning_content) ||
        Boolean((sm.tool_calls ?? []).some((tc) => tc.function.name !== 'update_steps')) ||
        Boolean(sm.content),
    ) ||
    visibleLiveTools.length > 0 ||
    visibleDraftingTools.length > 0 ||
    Boolean(streamThinking);

  const activeLiveTool =
    visibleLiveTools.find((lt) => lt.status === 'running') ??
    visibleLiveTools[visibleLiveTools.length - 1] ??
    null;

  const doneSteps = checklistSteps.filter((st) => st.status === 'done').length;
  const checklistCounter =
    checklistSteps.length > 0 ? `${doneSteps}/${checklistSteps.length} pasos` : '';

  const shownDuration = isRunning ? elapsedSec : (blockDurationSec ?? null);
  const durationLabel = shownDuration !== null && shownDuration > 0 ? formatDuration(shownDuration) : '';

  let rawLabel = '';
  if (isRunning) {
    rawLabel = formatActiveAction(activeLiveTool, visibleDraftingTools, runPhase, subagentStatus);
  } else if (totalTools > 0 || stepMessages.some((m) => Boolean(m.content))) {
    rawLabel = durationLabel ? `Trabajó ${durationLabel}` : `Trabajó (${totalTools} acciones)`;
  } else if (hasThinking) {
    rawLabel = durationLabel ? `Pensó ${durationLabel}` : 'Pensó';
  } else {
    rawLabel = 'Pasos de ejecución';
  }

  // Anti-gravity: truncar labels largos a maximo 60 chars para mantener textos cortos.
  const truncatedLabel = rawLabel.length > 60 ? rawLabel.slice(0, 57) + '...' : rawLabel;

  // Debounce breve (180ms) para evitar parpadeo en micro-transiciones sin frenar el vivo.
  const [labelText, setLabelText] = useState(truncatedLabel);
  const debounceRef = useRef<number | null>(null);
  useEffect(() => {
    if (debounceRef.current !== null) {
      window.clearTimeout(debounceRef.current);
    }
    debounceRef.current = window.setTimeout(() => {
      setLabelText(truncatedLabel);
      debounceRef.current = null;
    }, 180);
    return () => {
      if (debounceRef.current !== null) {
        window.clearTimeout(debounceRef.current);
      }
    };
  }, [truncatedLabel]);

  const showExpandedBody = open && hasTimelineItems;
  const headerText = isRunning && hasTimelineItems
    ? (durationLabel ? `Trabajando ${durationLabel}` : 'Trabajando')
    : labelText;
  const headerIsShimmering = isRunning && !showExpandedBody && runPhase !== 'waiting_approval';

  return (
    <div className={`task-steps-card ${isRunning ? 'running' : ''}`}>
      <button
        type="button"
        className="task-steps-toggle"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={showExpandedBody}
        title={labelText}
      >
        <span
          className={`task-steps-summary ${
            isRunning && runPhase === 'waiting_approval' ? 'waiting' : headerIsShimmering ? 'active-shimmer' : ''
          }`}
        >
          {headerText}
        </span>
        {isRunning && !hasTimelineItems && durationLabel && (
          <span className="task-steps-elapsed">{durationLabel}</span>
        )}
        {hasTimelineItems && (
          showExpandedBody ? (
            <ChevronDown size={13} style={{ flexShrink: 0, color: 'var(--text-muted)' }} />
          ) : (
            <ChevronRight size={13} style={{ flexShrink: 0, color: 'var(--text-muted)' }} />
          )
        )}
        {!isRunning && checklistCounter && (
          <>
            <span className="task-steps-meta-dot" aria-hidden="true">·</span>
            <span className="task-steps-progress-pill">{checklistCounter}</span>
          </>
        )}
      </button>

      <div className={`ag-collapse ${showExpandedBody ? 'is-open' : ''}`}>
        <div className="ag-collapse-inner">
          <div className="task-steps-body">
            {stepMessages.map((sm) => {
              const visibleCalls = (sm.tool_calls ?? []).filter((tc) => tc.function.name !== 'update_steps');
              if (!sm.reasoning_content && !(sm.content && visibleCalls.length > 0) && visibleCalls.length === 0) {
                return null;
              }
              return (
                <div key={sm.id} className="task-step-item">
                  {sm.reasoning_content && <ThinkingBlock text={sm.reasoning_content} />}
                  {sm.content && visibleCalls.length > 0 && (
                    <div className="task-step-note">{sm.content}</div>
                  )}
                  {visibleCalls.map((tc) => (
                    <ToolCallCard
                      key={tc.id}
                      name={tc.function.name}
                      argsText={tc.function.arguments}
                      outputText={toolResultById.get(tc.id)}
                      onOpenFile={onOpenFile}
                      onOpenDiff={onOpenDiff}
                    />
                  ))}
                </div>
              );
            })}

            {isRunning && (
              <>
                {streamThinking && (
                  <ThinkingBlock text={streamThinking} streaming elapsedSec={elapsedSec} />
                )}
                {visibleDraftingTools.map((dt) => (
                  <div key={dt.index} className="tool-step-row-wrap is-running">
                    <div className="tool-step-row">
                      <span className="tool-step-btn">
                        <span className="pulse-dot" style={{ marginRight: '2px' }} />
                        <span className="tool-step-verb active-shimmer">Preparando</span>
                        <span className="tool-step-target active-shimmer">{dt.name}</span>
                        <span className="tool-step-meta">({(dt.chars / 1024).toFixed(1)} KB...)</span>
                      </span>
                    </div>
                  </div>
                ))}
                {visibleLiveTools.map((lt) => (
                  <ToolCallCard
                    key={lt.tool_call_id}
                    name={lt.name}
                    argsText={JSON.stringify(lt.arguments)}
                    outputText={lt.output}
                    running={lt.status === 'running'}
                    onOpenFile={onOpenFile}
                    onOpenDiff={onOpenDiff}
                  />
                ))}
                {activeLiveTool?.status !== 'running' && visibleDraftingTools.length === 0 && (
                  <div className="task-steps-live-row">
                    <span className={runPhase === 'waiting_approval' ? 'task-steps-summary waiting' : 'active-shimmer'}>
                      {labelText}
                    </span>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
});

export const ChatPane = memo(function ChatPane({
  projectId,
  projectRootPath,
  isScratchWorkspace = false,
  hasProject,
  hasSession,
  sessionId = null,
  sessionTitle,
  onCreateSession,
  mode,
  onChangeMode,
  messages,
  diffs,
  pendingCommands,
  pendingDiffs,
  pendingQuestion = null,
  onDecideCommand,
  onDecideDiff,
  onAnswerQuestion,
  onReviewFiles,
  onRevertLastTurn,
  onRestoreCheckpoint,
  onDiffFileClick,
  onOpenPendingDiff,
  compactedSummary,
  isRunning,
  runPhase,
  runStartedAt,
  streamThinking,
  streamContent,
  draftingTools,
  liveTools,
  reasoningEffort,
  onChangeReasoningEffort,
  localModels,
  activatingModelPath,
  onActivateModel,
  onOpenModelManager,
  subagentStatus,
  liveTaskSteps,
  wsConnected = true,
  interruptedNotice = null,
  dictationLanguage,
  autoRefineVoice,
  pendingAttachments,
  uploadingMedia,
  onUploadFiles,
  onRemoveAttachment,
  onPreviewAttachment,
  onSendMessage,
  onStopRun,
  onOpenProjectModal,
  onOpenFile,
  insertTextRequest,
  onReportError,
  errorMsg,
  onDismissError,
}: ChatPaneProps) {
  const [draft, setDraft] = useState('');
  const [dragging, setDragging] = useState(false);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [dictationState, setDictationState] = useState<'idle' | 'recording' | 'refining'>('idle');
  const [dictationSec, setDictationSec] = useState(0);
  const [dictationNote, setDictationNote] = useState<string | null>(null);
  const [interimBusy, setInterimBusy] = useState(false);
  const [copiedMsgId, setCopiedMsgId] = useState<string | null>(null);
  const [checkpointMenuMsgId, setCheckpointMenuMsgId] = useState<string | null>(null);
  const [restoringCheckpoint, setRestoringCheckpoint] = useState(false);
  const [modelPopoverOpen, setModelPopoverOpen] = useState(false);
  const modelPopoverRef = useRef<HTMLDivElement | null>(null);
  const [composerTrigger, setComposerTrigger] = useState<ComposerTrigger | null>(null);
  const [triggerIndex, setTriggerIndex] = useState(0);
  const [projectFiles, setProjectFiles] = useState<string[]>([]);
  const [loadingFiles, setLoadingFiles] = useState(false);
  const loadedFilesProjectRef = useRef<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const shouldAutoScrollRef = useRef(true);
  const recorderRef = useRef<LocalWavRecorder | null>(null);
  const baseDraftRef = useRef('');
  const interimInFlightRef = useRef(false);
  const interimAbortRef = useRef<AbortController | null>(null);
  const dictationActiveRef = useRef(false);

  useEffect(() => {
    if (!modelPopoverOpen) return;
    const close = (ev: MouseEvent) => {
      if (modelPopoverRef.current && !modelPopoverRef.current.contains(ev.target as Node)) {
        setModelPopoverOpen(false);
      }
    };
    window.addEventListener('mousedown', close);
    return () => window.removeEventListener('mousedown', close);
  }, [modelPopoverOpen]);

  useEffect(() => {
    if (!insertTextRequest?.text) return;
    setDraft((prev) =>
      insertTextRequest.replace ? insertTextRequest.text : joinDraftText(prev, insertTextRequest.text),
    );
    textareaRef.current?.focus();
  }, [insertTextRequest]);

  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    const nextHeight = Math.min(220, Math.max(44, el.scrollHeight));
    el.style.height = `${nextHeight}px`;
    el.style.overflowY = el.scrollHeight > 220 ? 'auto' : 'hidden';
  }, [draft]);

  useEffect(() => {
    if (!isRunning || !runStartedAt) {
      setElapsedSec(0);
      return;
    }
    setElapsedSec(Math.max(0, Math.floor((Date.now() - runStartedAt) / 1000)));
    const id = window.setInterval(() => {
      setElapsedSec(Math.max(0, Math.floor((Date.now() - runStartedAt) / 1000)));
    }, 1000);
    return () => window.clearInterval(id);
  }, [isRunning, runStartedAt]);

  useEffect(() => {
    return () => {
      dictationActiveRef.current = false;
      interimAbortRef.current?.abort();
      if (recorderRef.current) {
        void recorderRef.current.stop();
        recorderRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (dictationState !== 'recording') return;
    let lastInterimAt = Date.now();
    const timer = window.setInterval(() => {
      const rec = recorderRef.current;
      if (!rec || !dictationActiveRef.current) return;
      setDictationSec(Math.floor(rec.getDurationSec()));

      const now = Date.now();
      if (
        now - lastInterimAt >= 1800 &&
        !interimInFlightRef.current &&
        rec.hasNewAudio() &&
        rec.hasSpeechActivity()
      ) {
        lastInterimAt = now;
        const wav = rec.exportWav();
        if (!wav) return;
        const ctrl = new AbortController();
        interimAbortRef.current = ctrl;
        interimInFlightRef.current = true;
        setInterimBusy(true);
        void api
          .transcribeAudio(wav, {
            projectId,
            language: dictationLanguage,
            interim: true,
            refine: false,
            signal: ctrl.signal,
          })
          .then((res) => {
            if (dictationActiveRef.current && res.text) {
              handleDictationTranscript(joinDraftText(baseDraftRef.current, res.text));
            }
          })
          .catch(() => {
            // Ignorar cancelacion o fallo parcial durante interim
          })
          .finally(() => {
            interimInFlightRef.current = false;
            setInterimBusy(false);
          });
      }
    }, 350);

    return () => window.clearInterval(timer);
  }, [dictationState, dictationLanguage, projectId]);

  async function toggleDictation() {
    if (dictationState === 'refining') return;

    if (dictationState === 'recording') {
      dictationActiveRef.current = false;
      interimAbortRef.current?.abort();
      setInterimBusy(false);
      const rec = recorderRef.current;
      recorderRef.current = null;
      if (!rec) {
        setDictationState('idle');
        return;
      }
      const { wav } = await rec.stop();
      setDictationSec(0);
      if (!wav) {
        setDictationState('idle');
        return;
      }
      setDictationState('refining');
      try {
        const res = await api.transcribeAudio(wav, {
          projectId,
          language: dictationLanguage,
          interim: false,
          refine: autoRefineVoice,
        });
        if (res.text) {
          handleDictationTranscript(joinDraftText(baseDraftRef.current, res.text));
          setDictationNote(res.refined ? 'Dictado corregido con Qwen4' : 'Dictado local (Whisper)');
          window.setTimeout(() => setDictationNote(null), 3500);
        }
      } catch (err) {
        onReportError(err instanceof Error ? err.message : 'Error transcribiendo audio local');
      } finally {
        setDictationState('idle');
        textareaRef.current?.focus();
      }
      return;
    }

    // Iniciar grabacion local
    setDictationNote(null);
    baseDraftRef.current = draft;
    const rec = new LocalWavRecorder();
    try {
      await rec.start();
      recorderRef.current = rec;
      dictationActiveRef.current = true;
      setDictationSec(0);
      setDictationState('recording');
    } catch (err) {
      onReportError(
        err instanceof Error
          ? err.message
          : 'No se pudo acceder al microfono. Revisa los permisos del navegador.',
      );
      setDictationState('idle');
    }
  }

  // Auto-scroll durante el streaming: solo si el usuario sigue al pie.
  // scrollPendingSendRef: el usuario acaba de enviar un mensaje; hay que
  // bajar al pie DESPUES de que el mensaje nuevo este renderizado (este
  // efecto corre tras el commit del DOM, a diferencia de hacerlo en
  // submitDraft, que ejecutaba antes de que el mensaje entrara al chat).
  useEffect(() => {
    if (scrollPendingSendRef.current) {
      scrollPendingSendRef.current = false;
      shouldAutoScrollRef.current = true;
      const el = scrollContainerRef.current;
      if (el) {
        el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
      }
      return;
    }
    if (!shouldAutoScrollRef.current) return;
    const el = scrollContainerRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [messages.length, streamContent, streamThinking, liveTools.length, draftingTools.length]);

  // Al recibir la respuesta final (isRunning pasa de true a false) se hace
  // UN SOLO scroll suave al final del chat. No se repite despues, asi el
  // usuario puede scrollear libremente hacia arriba sin que la UI lo fuerce.
  const scrollPendingSendRef = useRef(false);
  const prevRunningRef = useRef(isRunning);
  useEffect(() => {
    const wasRunning = prevRunningRef.current;
    prevRunningRef.current = isRunning;
    if (!wasRunning || isRunning) return;
    const el = scrollContainerRef.current;
    if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
  }, [isRunning]);

  // IDs de bloques que ya se montaron en esta sesion de chat. Los bloques
  // nuevos (respuesta final, resumen de archivos, etc.) entran con la
  // animacion fade-in descendente; los historicos se renderizan estaticos.
  const seenBlockKeysRef = useRef<Set<string>>(new Set());
  const animatedBlockKeysRef = useRef<Set<string>>(new Set());
  const seededSessionRef = useRef<string | null>(null);
  const seenFinalMsgIdsRef = useRef<Set<string>>(new Set());
  const freshFinalMsgIdsRef = useRef<Set<string>>(new Set());
  const streamedBlockKeysRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    seenBlockKeysRef.current = new Set();
    animatedBlockKeysRef.current = new Set();
    seededSessionRef.current = null;
    seenFinalMsgIdsRef.current = new Set();
    freshFinalMsgIdsRef.current = new Set();
    streamedBlockKeysRef.current = new Set();
  }, [projectId, sessionId]);

  function handleChatScroll() {
    const el = scrollContainerRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    const atBottom = distanceFromBottom <= 64;
    shouldAutoScrollRef.current = atBottom;
  }

  // Fase 1: memoizar el mapa de resultados de herramientas.
  // Antes se reconstruía un Map() iterando `messages` en CADA render;
  // ahora solo se recalcula cuando cambia la referencia de `messages`.
  const toolResultById = useMemo(() => {
    const map = new Map<string, string>();
    for (const m of messages) {
      if (m.role === 'tool' && m.tool_call_id) {
        map.set(m.tool_call_id, m.content ?? '');
      }
    }
    return map;
  }, [messages]);

  useEffect(() => {
    setProjectFiles([]);
    loadedFilesProjectRef.current = null;
    setComposerTrigger(null);
    setCheckpointMenuMsgId(null);
    setCopiedMsgId(null);
  }, [projectId, sessionId]);

  useEffect(() => {
    const cacheKey = `${projectId ?? ''}:${isScratchWorkspace ? (sessionId ?? '') : ''}:${diffs.length}`;
    if (
      composerTrigger?.kind !== 'file' ||
      !projectId ||
      (isScratchWorkspace && !sessionId) ||
      loadedFilesProjectRef.current === cacheKey
    ) {
      return;
    }
    let cancelled = false;
    setLoadingFiles(true);
    void api
      .listProjectFiles(projectId, isScratchWorkspace ? sessionId : null)
      .then((res) => {
        if (!cancelled) {
          loadedFilesProjectRef.current = cacheKey;
          setProjectFiles(res.files);
        }
      })
      .catch(() => {
        if (!cancelled) setProjectFiles([]);
      })
      .finally(() => {
        if (!cancelled) setLoadingFiles(false);
      });
    return () => {
      cancelled = true;
    };
  }, [composerTrigger?.kind, projectId, sessionId, isScratchWorkspace, diffs.length]);

  const slashSuggestions = useMemo(() => {
    if (composerTrigger?.kind !== 'slash') return [];
    const q = composerTrigger.query.toLowerCase();
    return SLASH_COMMANDS.filter((c) => c.command.slice(1).includes(q));
  }, [composerTrigger]);

  const fileSuggestions = useMemo(() => {
    if (composerTrigger?.kind !== 'file') return [];
    const q = composerTrigger.query.trim().toLowerCase();
    if (!q) {
      return projectFiles.slice(0, 12);
    }
    const scored: Array<{ path: string; rank: number }> = [];
    for (const p of projectFiles) {
      const lower = p.toLowerCase();
      const base = splitRelFile(lower).name;
      if (base.startsWith(q)) scored.push({ path: p, rank: 0 });
      else if (base.includes(q)) scored.push({ path: p, rank: 1 });
      else if (lower.includes(q)) scored.push({ path: p, rank: 2 });
    }
    scored.sort((a, b) => a.rank - b.rank || a.path.length - b.path.length);
    return scored.slice(0, 12).map((s) => s.path);
  }, [composerTrigger, projectFiles]);

  const suggestionCount =
    composerTrigger?.kind === 'slash'
      ? slashSuggestions.length
      : composerTrigger?.kind === 'file'
        ? fileSuggestions.length
        : 0;

  useEffect(() => {
    setTriggerIndex(0);
  }, [composerTrigger?.kind, composerTrigger?.query]);

  function applySlashCommand(item: SlashCommandItem, trigger: ComposerTrigger) {
    setComposerTrigger(null);
    if (item.command === '/limpiar') {
      setDraft('');
      textareaRef.current?.focus();
      return;
    }
    const next = (draft.slice(0, trigger.start) + draft.slice(trigger.end)).replace(/^\s+/, '');
    setDraft(next);
    if (item.command === '/ejecutar') onChangeMode('execute');
    else if (item.command === '/orquestador') onChangeMode('orchestrator');
    else if (item.command === '/plan') onChangeMode('plan');
    else if (item.command === '/nuevo') onCreateSession();
    else if (item.command === '/modelos') onOpenModelManager();
    window.requestAnimationFrame(() => textareaRef.current?.focus());
  }

  function applyFileMention(relPath: string, trigger: ComposerTrigger) {
    const inserted = `@${relPath} `;
    const next = draft.slice(0, trigger.start) + inserted + draft.slice(trigger.end);
    const nextCaret = trigger.start + inserted.length;
    setComposerTrigger(null);
    setDraft(next);
    window.requestAnimationFrame(() => {
      const ta = textareaRef.current;
      if (ta) {
        ta.focus();
        ta.setSelectionRange(nextCaret, nextCaret);
      }
    });
  }

  function submitDraft() {
    const trimmed = draft.trim();
    if (!trimmed || !hasSession || isRunning) return;
    shouldAutoScrollRef.current = true;
    setComposerTrigger(null);
    setDraft('');
    onSendMessage(trimmed);
    // Marcar que el proximo cambio de `messages` (cuando el mensaje ya este
    // en el DOM) debe llevar el scroll al pie. El scroll real lo hace el
    // efecto de auto-scroll, que corre despues del render.
    scrollPendingSendRef.current = true;
  }

  function handleKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (composerTrigger && suggestionCount > 0) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setTriggerIndex((i) => (i + 1) % suggestionCount);
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        setTriggerIndex((i) => (i - 1 + suggestionCount) % suggestionCount);
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        setComposerTrigger(null);
        return;
      }
      if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey)) {
        e.preventDefault();
        const clamped = Math.min(triggerIndex, suggestionCount - 1);
        if (composerTrigger.kind === 'slash' && slashSuggestions[clamped]) {
          applySlashCommand(slashSuggestions[clamped], composerTrigger);
        } else if (composerTrigger.kind === 'file' && fileSuggestions[clamped]) {
          applyFileMention(fileSuggestions[clamped], composerTrigger);
        }
        return;
      }
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      submitDraft();
    }
  }

  function syncTriggerAtCaret(text: string, caret: number | null) {
    if (caret === null) {
      setComposerTrigger(null);
      return;
    }
    setComposerTrigger(detectComposerTrigger(text, caret));
  }

  function handleDraftChange(e: React.ChangeEvent<HTMLTextAreaElement>) {
    const val = e.target.value;
    setDraft(val);
    syncTriggerAtCaret(val, e.target.selectionStart);
  }

  function handleDictationTranscript(text: string) {
    setDraft(text);
  }

  function isSupportedChatFile(f: File): boolean {
    const t = (f.type || '').toLowerCase();
    const n = f.name.toLowerCase();
    if (t.startsWith('image/') || t.startsWith('video/') || t === 'application/pdf') return true;
    return /\.(png|jpe?g|webp|gif|bmp|svg|mp4|mov|mkv|webm|avi|pdf)$/i.test(n);
  }

  async function handlePaste(e: React.ClipboardEvent<HTMLTextAreaElement>) {
    const files: File[] = [];
    for (const item of Array.from(e.clipboardData.items)) {
      if (item.kind === 'file') {
        const f = item.getAsFile();
        if (f && isSupportedChatFile(f)) {
          files.push(f);
        }
      }
    }
    if (files.length > 0 && hasProject) {
      e.preventDefault();
      await onUploadFiles(files);
    }
  }

  async function handleDrop(e: React.DragEvent<HTMLElement>) {
    e.preventDefault();
    setDragging(false);
    if (!hasProject) return;
    const dropped = Array.from(e.dataTransfer.files);
    const supported = dropped.filter(isSupportedChatFile);
    const rejected = dropped.filter((f) => !isSupportedChatFile(f));
    if (rejected.length > 0) {
      const names = rejected.map((f) => f.name).slice(0, 3).join(', ');
      onReportError(
        `Formato no compatible: ${names}. Puedes adjuntar imagenes, videos o archivos PDF.`,
      );
    }
    if (supported.length > 0) {
      await onUploadFiles(supported);
    }
  }

  const visibleMessages = messages.filter((m) => m.role !== 'tool');

  // Agrupa los mensajes en bloques de tarea estilo Antigravity:
  // cada mensaje de usuario inicia un bloque que reune los pasos intermedios
  // en un elemento colapsable, deja limpia la respuesta final y resume
  // al pie los archivos modificados (TaskSummaryCard).
  const taskBlocks = useMemo(() => {
    interface TaskBlock {
      key: string;
      userMsg: Message | null;
      assistantMsgs: Message[];
      startTs: number;
      endTs: number;
    }
    const rawBlocks: Array<{ userMsg: Message | null; assistantMsgs: Message[] }> = [];
    for (const m of visibleMessages) {
      if (m.role === 'user') {
        rawBlocks.push({ userMsg: m, assistantMsgs: [] });
      } else {
        if (rawBlocks.length === 0) {
          rawBlocks.push({ userMsg: null, assistantMsgs: [] });
        }
        rawBlocks[rawBlocks.length - 1].assistantMsgs.push(m);
      }
    }

    return rawBlocks.map((blk, idx): TaskBlock => {
      const nextUser = rawBlocks[idx + 1]?.userMsg ?? null;
      const startTs = blk.userMsg
        ? Date.parse(blk.userMsg.created_at)
        : blk.assistantMsgs[0]
          ? Date.parse(blk.assistantMsgs[0].created_at)
          : 0;
      const endTs = nextUser ? Date.parse(nextUser.created_at) : Number.POSITIVE_INFINITY;
      const key = blk.userMsg?.id ?? blk.assistantMsgs[0]?.id ?? `block-${idx}`;
      return { key, userMsg: blk.userMsg, assistantMsgs: blk.assistantMsgs, startTs, endTs };
    });
  }, [visibleMessages]);

  const diffsByBlockKey = useMemo(() => {
    const map = new Map<string, DiffProposal[]>();
    for (const blk of taskBlocks) {
      const inRange = diffs.filter((d) => {
        const ts = Date.parse(d.created_at);
        return ts >= blk.startTs && ts < blk.endTs;
      });
      if (inRange.length > 0) map.set(blk.key, inRange);
    }
    return map;
  }, [taskBlocks, diffs]);

  const sessionCacheKey = sessionId ?? '__none__';
  if (seededSessionRef.current !== sessionCacheKey) {
    seededSessionRef.current = sessionCacheKey;
    for (const b of taskBlocks) {
      const rMsgs = b.assistantMsgs.filter((m) => m.role !== 'error');
      const last = rMsgs[rMsgs.length - 1];
      if (last?.id && (!last.tool_calls || last.tool_calls.length === 0) && last.content) {
        seenFinalMsgIdsRef.current.add(last.id);
      }
    }
  }

  return (
    <main
      className="chat-pane"
      onDragOver={(e) => {
        e.preventDefault();
        if (hasProject) setDragging(true);
      }}
      onDragLeave={(e) => {
        if (e.currentTarget === e.target) setDragging(false);
      }}
      onDrop={handleDrop}
    >
      {dragging && (
        <div className="drop-overlay">
          <UploadCloud size={34} />
          <strong>Suelta imagenes, videos o PDFs para analizarlos con Qwen4</strong>
          <span style={{ fontSize: '12px', color: 'var(--text-secondary)' }}>
            Las capturas se optimizan y los PDFs extraen texto + paginas clave
          </span>
        </div>
      )}

      <div className="chat-pane-header">
        <span className="chat-pane-title" title={sessionTitle ?? 'Chat'}>
          {sessionTitle ?? 'Asistente GraviQwen 4'}
        </span>
        <button
          type="button"
          className="btn-icon-subtle"
          onClick={onCreateSession}
          disabled={!hasProject}
          title="Nueva conversacion"
          aria-label="Nueva conversacion"
        >
          <Plus size={14} />
        </button>
      </div>

      <div ref={scrollContainerRef} className="chat-messages" onScroll={handleChatScroll}>
        {!hasProject ? (
          <div className="empty-state">
            <h2 style={{ margin: '0 0 8px', fontSize: '18px' }}>GraviQwen 4: Agente local</h2>
            <p style={{ margin: '0 0 16px', color: 'var(--text-secondary)', fontSize: '13px' }}>
              Abre una carpeta de proyecto local para empezar a inspeccionar codigo, aprobar diffs y
              analizar capturas o videos con Qwen4-35B-A3B 100 % en local.
            </p>
            <button type="button" className="btn-primary" onClick={onOpenProjectModal}>
              Abrir carpeta de proyecto
            </button>
          </div>
        ) : (
          <>
            {compactedSummary && (
              <div className="msg-row">
                <CompactedContextBlock key={compactedSummary.slice(0, 64)} summary={compactedSummary} />
              </div>
            )}

            {visibleMessages.length === 0 && !isRunning && (
              isScratchWorkspace ? (
                <div className="chat-welcome-scratch">
                  <Cpu size={32} strokeWidth={1.6} style={{ color: 'var(--text-muted)', opacity: 0.65 }} />
                  <h2 className="chat-welcome-scratch-title">¿Qué construimos o analizamos hoy?</h2>
                  <p className="chat-welcome-scratch-sub">
                    Chat libre sin carpeta abierta en modo{' '}
                    {mode === 'plan'
                      ? 'Planificacion'
                      : mode === 'orchestrator'
                        ? 'Orquestador'
                        : 'Ejecucion'}
                    . Pega capturas (<kbd>Ctrl+V</kbd>), dicta por voz o arrastra videos cortos.
                  </p>
                </div>
              ) : (
                <div className="empty-state">
                  <h3 style={{ margin: '0 0 6px', fontSize: '15px' }}>
                    Sesion lista en modo{' '}
                    {mode === 'plan'
                      ? 'Planificacion'
                      : mode === 'orchestrator'
                        ? 'Orquestador'
                        : 'Ejecucion'}
                  </h3>
                  <p style={{ margin: 0, color: 'var(--text-secondary)', fontSize: '12.5px' }}>
                    Describe la tarea, pega una captura con Ctrl+V o arrastra un video corto para que
                    Qwen4 inspeccione el proyecto.
                  </p>
                </div>
              )
            )}

            {taskBlocks.map((blk, blkIdx) => {
              const isActiveBlock = isRunning && blkIdx === taskBlocks.length - 1;
              const isLatestBlock = blkIdx === taskBlocks.length - 1;
              const blockDiffs = diffsByBlockKey.get(blk.key) ?? [];

              const errorMsgs = blk.assistantMsgs.filter((m) => m.role === 'error');
              const realAssistantMsgs = blk.assistantMsgs.filter((m) => m.role !== 'error');

              const lastAsst = realAssistantMsgs[realAssistantMsgs.length - 1] ?? null;
              const hasFinalMsg =
                !isActiveBlock &&
                lastAsst !== null &&
                (!lastAsst.tool_calls || lastAsst.tool_calls.length === 0) &&
                Boolean(lastAsst.content);

              const finalMsg = hasFinalMsg ? lastAsst : null;
              const stepMessages = hasFinalMsg
                ? realAssistantMsgs.slice(0, -1)
                : realAssistantMsgs;

              const showStepsCard =
                isActiveBlock ||
                stepMessages.some(
                  (m) =>
                    Boolean(m.reasoning_content) ||
                    Boolean(m.tool_calls && m.tool_calls.length > 0) ||
                    Boolean(m.content),
                ) ||
                Boolean(finalMsg?.reasoning_content);

              const stepMsgsForCard =
                finalMsg?.reasoning_content && !stepMessages.includes(finalMsg)
                  ? [...stepMessages, { ...finalMsg, content: null, tool_calls: null }]
                  : stepMessages;

              // Animacion de entrada solo para bloques nuevos: la primera
              // vez que un bloque aparece en pantalla se marca como animado
              // y no se vuelve a animar en renders posteriores.
              const isNewBlock = !seenBlockKeysRef.current.has(blk.key);
              if (isNewBlock) {
                seenBlockKeysRef.current.add(blk.key);
                animatedBlockKeysRef.current.add(blk.key);
              }
              const enterAnim = isNewBlock ? ' msg-enter-anim' : '';

              const extractedSteps = extractBlockTaskSteps(
                stepMsgsForCard,
                isActiveBlock ? liveTools : [],
              );
              const blockChecklist =
                isLatestBlock && liveTaskSteps.length > 0 ? liveTaskSteps : extractedSteps;

              let blockDurationSec: number | null = null;
              if (!isActiveBlock && blk.userMsg?.created_at && lastAsst?.created_at) {
                const startMs = Date.parse(blk.userMsg.created_at);
                const endMs = Date.parse(lastAsst.created_at);
                if (Number.isFinite(startMs) && Number.isFinite(endMs) && endMs > startMs) {
                  blockDurationSec = Math.round((endMs - startMs) / 1000);
                }
              }

              const liveInterruptForBlock = isLatestBlock && !isRunning ? interruptedNotice : null;
              const hasIncompleteChecklist =
                !isActiveBlock &&
                blockChecklist.some((st) => st.status === 'in_progress' || st.status === 'pending');
              const isInterruptedBlock =
                !isActiveBlock &&
                !hasFinalMsg &&
                (stepMessages.length > 0 ||
                  blockChecklist.length > 0 ||
                  blockDiffs.length > 0 ||
                  errorMsgs.length > 0 ||
                  hasIncompleteChecklist ||
                  Boolean(liveInterruptForBlock));

              const showInterruptCard =
                errorMsgs.length > 0 ||
                Boolean(liveInterruptForBlock) ||
                isInterruptedBlock ||
                (isLatestBlock && hasIncompleteChecklist);

              if (isActiveBlock && streamContent.trim().length > 0) {
                streamedBlockKeysRef.current.add(blk.key);
              }
              let isFreshFinalMsg = false;
              if (finalMsg?.id) {
                if (!seenFinalMsgIdsRef.current.has(finalMsg.id)) {
                  seenFinalMsgIdsRef.current.add(finalMsg.id);
                  freshFinalMsgIdsRef.current.add(finalMsg.id);
                }
                isFreshFinalMsg = freshFinalMsgIdsRef.current.has(finalMsg.id);
              }
              const shouldCascadeFinal =
                isFreshFinalMsg && !streamedBlockKeysRef.current.has(blk.key);

              const showAssistantBubble =
                blockChecklist.length > 0 ||
                showStepsCard ||
                Boolean(finalMsg) ||
                (isActiveBlock && Boolean(streamContent));

              return (
                <Fragment key={blk.key}>
                  {blk.userMsg && (() => {
                    const userMsgId = blk.userMsg.id;
                    const userCreatedAt = String(blk.userMsg.created_at);
                    const diffsFromHere = diffs.filter(
                      (d) => d.status === 'approved' && String(d.created_at) >= userCreatedAt,
                    ).length;
                    const hasLaterTurns = blkIdx < taskBlocks.length - 1;
                    const canRestoreCheckpoint =
                      !isRunning &&
                      Boolean(onRestoreCheckpoint) &&
                      (diffsFromHere > 0 || hasLaterTurns);
                    const menuOpen = checkpointMenuMsgId === userMsgId;

                    return (
                      <div className={`msg-row msg-user-row${enterAnim}`}>
                        <div className="msg-user">
                          {blk.userMsg.attachments.length > 0 && (
                            <div style={{ display: 'flex', gap: '6px', marginBottom: '6px', flexWrap: 'wrap' }}>
                              {blk.userMsg.attachments.map((aid) => {
                                const preview = blk.userMsg?.attachment_previews?.[aid];
                                return preview ? (
                                  <button
                                    key={aid}
                                    type="button"
                                    className="attachment-thumb-btn"
                                    onClick={() => onPreviewAttachment?.(aid)}
                                    title="Haz clic para abrir vista previa"
                                  >
                                    <img
                                      src={preview}
                                      alt="Adjunto"
                                      className="attachment-thumb"
                                    />
                                  </button>
                                ) : (
                                  <button
                                    key={aid}
                                    type="button"
                                    className="pill attachment-pill-btn"
                                    onClick={() => onPreviewAttachment?.(aid)}
                                    title="Haz clic para abrir vista previa"
                                  >
                                    <FileText size={11} />
                                    <span>Adjunto {aid.slice(0, 6)}</span>
                                  </button>
                                );
                              })}
                            </div>
                          )}
                          <div style={{ whiteSpace: 'pre-wrap' }}>{blk.userMsg.content}</div>
                        </div>
                        {canRestoreCheckpoint && (
                          <div className="msg-user-actions">
                            {!menuOpen ? (
                              <button
                                type="button"
                                className="checkpoint-trigger-btn"
                                onClick={() => setCheckpointMenuMsgId(userMsgId)}
                                title="Restaurar archivos o rebobinar chat al estado previo a este mensaje"
                              >
                                <History size={11} />
                                <span>
                                  {diffsFromHere > 0
                                    ? `Checkpoint (${diffsFromHere} cambio${diffsFromHere === 1 ? '' : 's'})`
                                    : 'Rebobinar aqui'}
                                </span>
                              </button>
                            ) : (
                              <div className="checkpoint-menu" role="group" aria-label="Opciones de checkpoint">
                                {diffsFromHere > 0 && (
                                  <button
                                    type="button"
                                    className="checkpoint-menu-btn"
                                    disabled={restoringCheckpoint}
                                    onClick={async () => {
                                      if (!onRestoreCheckpoint) return;
                                      setRestoringCheckpoint(true);
                                      try {
                                        await onRestoreCheckpoint(userMsgId, false);
                                      } finally {
                                        setRestoringCheckpoint(false);
                                        setCheckpointMenuMsgId(null);
                                      }
                                    }}
                                  >
                                    Solo archivos ({diffsFromHere})
                                  </button>
                                )}
                                <button
                                  type="button"
                                  className="checkpoint-menu-btn is-danger"
                                  disabled={restoringCheckpoint}
                                  onClick={async () => {
                                    if (!onRestoreCheckpoint) return;
                                    setRestoringCheckpoint(true);
                                    try {
                                      await onRestoreCheckpoint(userMsgId, true);
                                    } finally {
                                      setRestoringCheckpoint(false);
                                      setCheckpointMenuMsgId(null);
                                    }
                                  }}
                                >
                                  {diffsFromHere > 0 ? 'Archivos + chat aqui' : 'Rebobinar chat aqui'}
                                </button>
                                <button
                                  type="button"
                                  className="checkpoint-menu-btn"
                                  disabled={restoringCheckpoint}
                                  onClick={() => setCheckpointMenuMsgId(null)}
                                >
                                  Cancelar
                                </button>
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })()}

                  {showAssistantBubble && (
                    <div className={`msg-row${enterAnim}`}>
                      <div className="msg-assistant">
                        {!isActiveBlock && !showStepsCard && finalMsg?.usage?.timings?.predicted_per_second != null && (
                          <div className="msg-header">
                            <span>Qwen4-35B-A3B</span>
                            <span style={{ fontFamily: 'var(--font-mono)' }}>
                              {finalMsg.usage.timings.predicted_per_second.toFixed(1)} tok/s
                            </span>
                          </div>
                        )}

                        {blockChecklist.length > 0 && (
                          <TaskChecklistCard steps={blockChecklist} isActive={isActiveBlock} />
                        )}

                        {showStepsCard && (
                          <TaskStepsCard
                            stepMessages={stepMsgsForCard}
                            toolResultById={toolResultById}
                            checklistSteps={blockChecklist}
                            isRunning={isActiveBlock}
                            runPhase={runPhase}
                            elapsedSec={elapsedSec}
                            blockDurationSec={blockDurationSec}
                            streamThinking={isActiveBlock ? streamThinking : ''}
                            draftingTools={isActiveBlock ? draftingTools : []}
                            liveTools={isActiveBlock ? liveTools : []}
                            subagentStatus={isActiveBlock ? subagentStatus : null}
                            onOpenFile={onOpenFile}
                            onOpenDiff={onOpenPendingDiff}
                          />
                        )}

                        {finalMsg?.content && (
                          <>
                            <div
                              className={`markdown-body${
                                shouldCascadeFinal ? ' final-response-reveal' : ''
                              }`}
                            >
                              <MarkdownView content={finalMsg.content} onOpenFile={onOpenFile} />
                            </div>
                            <div
                              className={`msg-footer-actions${
                                isFreshFinalMsg ? ' final-footer-reveal' : ''
                              }`}
                            >
                              <button
                                type="button"
                                className={`msg-footer-btn ${
                                  copiedMsgId === finalMsg.id ? 'copied' : ''
                                }`}
                                onClick={async () => {
                                  const ok = await copyTextToClipboard(finalMsg.content ?? '');
                                  if (ok) {
                                    setCopiedMsgId(finalMsg.id);
                                    window.setTimeout(() => setCopiedMsgId(null), 1600);
                                  }
                                }}
                                title="Copiar respuesta"
                                aria-label="Copiar respuesta"
                              >
                                {copiedMsgId === finalMsg.id ? (
                                  <Check size={13} />
                                ) : (
                                  <Copy size={13} />
                                )}
                                <span>
                                  {copiedMsgId === finalMsg.id ? 'Copiado' : 'Copiar'}
                                </span>
                              </button>
                              {finalMsg.usage?.timings?.predicted_per_second != null && (
                                <span className="msg-footer-meta">
                                  {finalMsg.usage.timings.predicted_per_second.toFixed(1)} tok/s
                                </span>
                              )}
                            </div>
                          </>
                        )}

                        {isActiveBlock && streamContent && (
                          <div className="markdown-body streaming-live">
                            <MarkdownView content={streamContent} onOpenFile={onOpenFile} />
                          </div>
                        )}
                      </div>
                    </div>
                  )}

                  {blockDiffs.length > 0 && (
                    <div className="msg-row">
                      <div className="turn-summary-stack">
                        <TaskSummaryCard files={blockDiffs} onFileClick={onDiffFileClick} />
                        {isLatestBlock &&
                          !isRunning &&
                          onRevertLastTurn &&
                          blockDiffs.some((d) => d.status === 'approved') && (
                            <button
                              type="button"
                              className="turn-undo-btn"
                              onClick={() => void onRevertLastTurn()}
                              title="Revertir los cambios aplicados en el ultimo turno"
                            >
                              <RotateCcw size={12} />
                              <span>Deshacer turno</span>
                            </button>
                          )}
                      </div>
                    </div>
                  )}

                  {showInterruptCard && (
                    <div className="msg-row">
                      <div
                        className={`turn-interrupt-card ${
                          errorMsgs.length > 0 || liveInterruptForBlock?.kind === 'error'
                            ? 'is-error'
                            : 'is-interrupted'
                        }`}
                        role="status"
                      >
                        <div className="turn-interrupt-main">
                          <AlertTriangle size={14} className="turn-interrupt-icon" />
                          <div className="turn-interrupt-text">
                            <strong>
                              {errorMsgs.length > 0
                                ? 'La ejecución terminó con error'
                                : liveInterruptForBlock?.kind === 'disconnect'
                                  ? 'Conexión perdida con el backend'
                                  : liveInterruptForBlock?.kind === 'max_iterations' ||
                                      hasIncompleteChecklist
                                    ? 'Tarea pausada con pasos pendientes'
                                    : 'Ejecución interrumpida antes de concluir'}
                            </strong>
                            {errorMsgs.map((em) => (
                              <div key={em.id} className="turn-interrupt-detail">
                                {em.content}
                              </div>
                            ))}
                            {liveInterruptForBlock && errorMsgs.length === 0 && (
                              <div className="turn-interrupt-detail">{liveInterruptForBlock.message}</div>
                            )}
                            {errorMsgs.length === 0 && !liveInterruptForBlock && (
                              <div className="turn-interrupt-detail">
                                {hasIncompleteChecklist
                                  ? 'Quedaron pasos pendientes en el checklist. Puedes pedirle que continue desde este punto.'
                                  : 'El turno terminó abruptamente sin completar una respuesta final.'}
                              </div>
                            )}
                          </div>
                        </div>
                        {isLatestBlock && !isRunning && (
                          <button
                            type="button"
                            className="turn-continue-btn"
                            disabled={!wsConnected}
                            onClick={() => onSendMessage('continua')}
                            title={
                              wsConnected
                                ? 'Enviar "continua" para retomar la tarea'
                                : 'Esperando reconexión con el backend'
                            }
                          >
                            <RotateCw size={12} />
                            <span>{wsConnected ? 'Continuar' : 'Esperando backend...'}</span>
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                </Fragment>
              );
            })}

            {isRunning && taskBlocks.length === 0 && (
              <div className="msg-row">
                <div className="msg-assistant">
                  {liveTaskSteps.length > 0 && <TaskChecklistCard steps={liveTaskSteps} isActive />}
                  <TaskStepsCard
                    stepMessages={[]}
                    toolResultById={toolResultById}
                    checklistSteps={liveTaskSteps}
                    isRunning
                    runPhase={runPhase}
                    elapsedSec={elapsedSec}
                    streamThinking={streamThinking}
                    draftingTools={draftingTools}
                    liveTools={liveTools}
                    subagentStatus={subagentStatus}
                    onOpenFile={onOpenFile}
                    onOpenDiff={onOpenPendingDiff}
                  />
                  {streamContent && (
                    <div className="markdown-body streaming-live">
                      <MarkdownView content={streamContent} onOpenFile={onOpenFile} />
                    </div>
                  )}
                </div>
              </div>
            )}
          </>
        )}
      </div>

      {pendingQuestion && onAnswerQuestion && (
        <AskQuestionCard pendingQuestion={pendingQuestion} onSubmit={onAnswerQuestion} />
      )}

      <FloatingApprovalCard
        pendingCommands={pendingCommands}
        pendingDiffs={pendingDiffs}
        onDecideCommand={onDecideCommand}
        onDecideDiff={onDecideDiff}
      />

      <PendingFilesDock
        diffs={diffs}
        projectRootPath={projectRootPath}
        onReviewFiles={onReviewFiles}
        onOpenFile={(path, diffText) =>
          onOpenPendingDiff ? onOpenPendingDiff(path, diffText) : onOpenFile(path)
        }
      />

      {errorMsg && (
        <div className="composer-error-wrap">
          <div className="error-banner composer-error-banner">
            <span>{errorMsg}</span>
            <button type="button" onClick={onDismissError} aria-label="Cerrar error">
              <X size={14} />
            </button>
          </div>
        </div>
      )}

      <div className="composer-wrap">
        <div className="composer-box" style={{ position: 'relative' }}>
          {composerTrigger && (
            <div className="composer-mention-popover" role="listbox" aria-label="Sugerencias del compositor">
              {composerTrigger.kind === 'slash' ? (
                slashSuggestions.length === 0 ? (
                  <div className="composer-mention-empty">Sin comandos coincidentes.</div>
                ) : (
                  slashSuggestions.map((cmd, idx) => (
                    <button
                      key={cmd.command}
                      type="button"
                      role="option"
                      aria-selected={idx === triggerIndex}
                      className={`composer-mention-item ${idx === triggerIndex ? 'active' : ''}`}
                      onMouseDown={(ev) => {
                        ev.preventDefault();
                        applySlashCommand(cmd, composerTrigger);
                      }}
                    >
                      <span className="composer-mention-cmd">{cmd.command}</span>
                      <span className="composer-mention-desc">{cmd.description}</span>
                    </button>
                  ))
                )
              ) : isScratchWorkspace ? (
                <div className="composer-mention-empty">Sin carpeta abierta. Abre un proyecto para mencionar archivos con @.</div>
              ) : loadingFiles && projectFiles.length === 0 ? (
                <div className="composer-mention-empty">Cargando archivos del proyecto...</div>
              ) : fileSuggestions.length === 0 ? (
                <div className="composer-mention-empty">Sin archivos coincidentes.</div>
              ) : (
                fileSuggestions.map((relPath, idx) => {
                  const { name, dir } = splitRelFile(relPath);
                  return (
                    <button
                      key={relPath}
                      type="button"
                      role="option"
                      aria-selected={idx === triggerIndex}
                      className={`composer-mention-item ${idx === triggerIndex ? 'active' : ''}`}
                      onMouseDown={(ev) => {
                        ev.preventDefault();
                        applyFileMention(relPath, composerTrigger);
                      }}
                    >
                      <span className="composer-mention-file-left">
                        <FileTypeIcon name={relPath} />
                        <span className="composer-mention-file-name">{name}</span>
                      </span>
                      {dir && <span className="composer-mention-file-dir">{dir}</span>}
                    </button>
                  );
                })
              )}
            </div>
          )}

          {pendingAttachments.length > 0 && (
            <div className="attachment-row">
              {pendingAttachments.map((att) => (
                <div key={att.id} className="attachment-chip">
                  <button
                    type="button"
                    className="attachment-chip-preview-btn"
                    onClick={() => onPreviewAttachment?.(att.id, att.original_filename, att.kind)}
                    title={`Previsualizar ${att.original_filename}`}
                  >
                    {att.preview_url ? (
                      <img
                        src={att.preview_url}
                        alt={att.original_filename}
                        className="attachment-thumb"
                      />
                    ) : att.kind === 'video' ? (
                      <Film size={13} style={{ color: 'var(--violet)' }} />
                    ) : att.kind === 'pdf' ? (
                      <FileText size={13} style={{ color: 'var(--amber)' }} />
                    ) : (
                      <ImageIcon size={13} style={{ color: 'var(--accent)' }} />
                    )}
                    <span>{att.original_filename}</span>
                    <span style={{ color: 'var(--text-muted)', fontSize: '11px' }}>
                      {att.kind === 'video'
                        ? `${att.frame_count} frames`
                        : att.kind === 'pdf'
                          ? `${att.metadata.page_count ?? att.frame_count} pags`
                          : `${att.metadata.width ?? '?'}x${att.metadata.height ?? '?'}`}
                    </span>
                  </button>
                  <button
                    type="button"
                    className="attachment-remove-btn"
                    onClick={() => onRemoveAttachment(att.id)}
                    aria-label={`Quitar ${att.original_filename}`}
                  >
                    <X size={10} />
                  </button>
                </div>
              ))}
            </div>
          )}

          {isScratchWorkspace && (
            <div className="composer-scratch-bar">
              <button
                type="button"
                className="composer-scratch-pill"
                onClick={onOpenProjectModal}
                title="Abrir una carpeta de proyecto local"
              >
                <span>Sin proyecto</span>
                <ChevronDown size={11} />
              </button>
            </div>
          )}

          {dictationState !== 'idle' && (
            <div
              className={`dictation-processing-bar ${dictationState}`}
              role="status"
              aria-live="polite"
            >
              {dictationState === 'recording' ? (
                <>
                  <span className="dictation-rec-dot" aria-hidden="true" />
                  <span>Escuchando ({dictationSec}s)</span>
                  {interimBusy && (
                    <>
                      <Loader2 size={11} className="spin" style={{ color: 'var(--violet)' }} />
                      <span className="dictation-processing-sub">Transcribiendo audio...</span>
                    </>
                  )}
                </>
              ) : (
                <>
                  <Loader2 size={12} className="spin" style={{ color: 'var(--violet)' }} />
                  <span>
                    {autoRefineVoice
                      ? 'Transcribiendo y puliendo con Qwen4...'
                      : 'Transcribiendo audio...'}
                  </span>
                </>
              )}
            </div>
          )}

          <textarea
            ref={textareaRef}
            className={`composer-input ${dictationState !== 'idle' ? 'dictation-busy' : ''}`}
            value={draft}
            onChange={handleDraftChange}
            onKeyDown={handleKeyDown}
            onClick={(e) => syncTriggerAtCaret(draft, e.currentTarget.selectionStart)}
            onPaste={handlePaste}
            placeholder={
              dictationState === 'recording'
                ? 'Escuchando... habla con claridad'
                : dictationState === 'refining'
                  ? 'Procesando dictado...'
                  : !hasProject
                    ? 'Conectando con el espacio de trabajo...'
                    : isScratchWorkspace
                      ? 'Pregunta lo que quieras (/ comandos, Enter enviar, Ctrl+V captura)...'
                      : 'Pregunta lo que quieras (@ archivo, / comandos, Enter enviar, Ctrl+V captura)...'
            }
            disabled={!hasSession || isRunning || dictationState !== 'idle'}
          />

          <div className="composer-footer">
            <div className="composer-controls">
              <input
                ref={fileInputRef}
                type="file"
                accept="image/*,video/*,.pdf,application/pdf"
                multiple
                hidden
                onChange={async (e) => {
                  const files = Array.from(e.target.files ?? []);
                  e.target.value = '';
                  if (files.length > 0) await onUploadFiles(files);
                }}
              />
              <button
                type="button"
                className="composer-icon-btn"
                onClick={() => fileInputRef.current?.click()}
                disabled={!hasProject || uploadingMedia || isRunning}
                title="Adjuntar captura, video o PDF"
                aria-label="Adjuntar archivo"
              >
                <Plus size={15} />
              </button>

              <select
                aria-label="Modo del agente"
                className="composer-pill-select"
                value={mode}
                onChange={(e) => onChangeMode(e.target.value as AgentMode)}
                title="Plan (solo lectura), Ejecutar (edicion directa) o Orquestador (subagentes)"
              >
                <option value="execute">Ejecutar</option>
                <option value="orchestrator">Orquestador</option>
                <option value="plan">Plan</option>
              </select>

              <select
                aria-label="Esfuerzo de razonamiento"
                className="composer-pill-select"
                value={reasoningEffort}
                onChange={(e) => onChangeReasoningEffort(e.target.value as ReasoningEffort)}
                title="Nivel de pensamiento (Auto elige Low/High por turno cuidando KV-cache)"
              >
                <option value="auto">Auto</option>
                <option value="off">Off</option>
                <option value="low">Low</option>
                <option value="high">High</option>
                <option value="xhigh">XHigh</option>
              </select>

              <div ref={modelPopoverRef} className="composer-model-wrap">
                <button
                  type="button"
                  className="composer-model-btn"
                  onClick={() => setModelPopoverOpen((v) => !v)}
                  disabled={Boolean(activatingModelPath)}
                  title="Cambiar o instalar modelo GGUF local"
                >
                  {activatingModelPath ? (
                    <Loader2 size={12} className="spin" style={{ color: 'var(--accent)' }} />
                  ) : (
                    <Cpu size={12} style={{ color: 'var(--accent)' }} />
                  )}
                  <span className="composer-model-label">
                    {activatingModelPath
                      ? 'Cargando...'
                      : (localModels.find((m) => m.is_active)?.name ?? 'Modelo local')}
                  </span>
                  <ChevronDown size={11} />
                </button>

                {modelPopoverOpen && (
                  <div className="composer-model-popover" role="menu" aria-label="Seleccionar modelo">
                    <div className="composer-model-pop-head">Modelos instalados</div>
                    {localModels.length === 0 ? (
                      <div style={{ padding: '6px 10px', fontSize: '11.5px', color: 'var(--text-muted)' }}>
                        Sin modelos detectados en C:\models
                      </div>
                    ) : (
                      localModels.map((m) => (
                        <button
                          key={m.id}
                          type="button"
                          className={`composer-model-option ${m.is_active ? 'active' : ''}`}
                          disabled={isRunning || Boolean(activatingModelPath)}
                          onClick={() => {
                            setModelPopoverOpen(false);
                            if (!m.is_active) void onActivateModel(m.path);
                          }}
                        >
                          <div style={{ minWidth: 0, textAlign: 'left' }}>
                            <div className="composer-model-opt-name">{m.name}</div>
                            <div className="composer-model-opt-meta">
                              {m.quant} · {m.size_gb} GB{m.supports_vision ? ' · Vision' : ''}
                            </div>
                          </div>
                          {m.is_active && <Check size={13} style={{ color: 'var(--emerald)', flexShrink: 0 }} />}
                        </button>
                      ))
                    )}
                    <div className="context-menu-sep" />
                    <button
                      type="button"
                      className="composer-model-option"
                      onClick={() => {
                        setModelPopoverOpen(false);
                        onOpenModelManager();
                      }}
                    >
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
                        <Settings2 size={13} style={{ color: 'var(--accent)' }} />
                        <span>Instalar o gestionar modelos...</span>
                      </span>
                    </button>
                  </div>
                )}
              </div>

              {dictationNote && <span className="dictation-status-pill">{dictationNote}</span>}
            </div>

            <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
              <button
                type="button"
                className={`composer-icon-btn ${dictationState === 'recording' ? 'recording' : ''} ${
                  dictationState === 'refining' ? 'refining' : ''
                }`}
                onClick={() => void toggleDictation()}
                disabled={!hasSession || isRunning || dictationState === 'refining'}
                title={
                  dictationState === 'recording'
                    ? `Detener dictado (${dictationSec}s)`
                    : dictationState === 'refining'
                      ? 'Transcribiendo y puliendo...'
                      : 'Dictar por voz (local)'
                }
                aria-label="Dictar por voz"
              >
                {dictationState === 'recording' ? (
                  <>
                    <MicOff size={14} />
                    <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)' }}>{dictationSec}s</span>
                  </>
                ) : dictationState === 'refining' ? (
                  <Sparkles size={14} />
                ) : (
                  <Mic size={14} />
                )}
              </button>

              {isRunning ? (
                <button
                  type="button"
                  className="composer-send-btn stop"
                  onClick={onStopRun}
                  title="Detener ejecucion"
                  aria-label="Detener"
                >
                  <svg width="11" height="11" viewBox="0 0 12 12" aria-hidden="true">
                    <rect x="1.5" y="1.5" width="9" height="9" rx="2.2" fill="currentColor" />
                  </svg>
                </button>
              ) : (
                <button
                  type="button"
                  className="composer-send-btn"
                  onClick={submitDraft}
                  disabled={!hasSession || !draft.trim() || uploadingMedia || dictationState !== 'idle'}
                  title="Enviar (Enter)"
                  aria-label="Enviar"
                >
                  <ArrowUp size={15} />
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </main>
  );
});
