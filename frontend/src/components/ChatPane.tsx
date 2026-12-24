import { memo, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useLazyCollapse } from '../utils/useLazyCollapse';
import {
  AlertTriangle,
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  Brain,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Copy,
  Cpu,
  Eye,
  FileText,
  Gauge,
  GitFork,
  History,
  ListPlus,
  Loader2,
  PauseCircle,
  Pencil,
  Plus,
  RotateCcw,
  RotateCw,
  Search,
  Send,
  Shield,
  Sparkles,
  Terminal,
  UploadCloud,
  Wrench,
  X,
  XCircle,
} from 'lucide-react';
import { ChatComposer } from './ChatComposer';
import { isSupportedChatFile } from './ChatComposerUtils';
import { AskQuestionCard } from './AskQuestionCard';
import { FileTypeIcon } from './FileTypeIcon';
import { FloatingApprovalCard } from './FloatingApprovalCard';
import { copyTextToClipboard, MarkdownView } from './MarkdownView';
import { PendingFilesDock } from './PendingFilesDock';
import { TaskSummaryCard } from './TaskSummaryCard';
import type {
  AgentMode,
  Attachment,
  BasaltPackInfo,
  BtwItem,
  ChatContentWidth,
  CommandApproval,
  CommandPolicy,
  DecisionType,
  DictationLanguage,
  DiffProposal,
  LiveToolEvent,
  LocalModelInfo,
  Message,
  PendingUserQuestion,
  PreviewGalleryPayload,
  QualityProfile,
  QuestionSubmitPayload,
  QueuedMessage,
  ReasoningEffort,
  ReviewDecision,
  RunPhase,
  SendShortcut,
  StreamingToolDraft,
  SubagentStatus,
  TaskStepItem,
  TurnVerificationSummary,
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
  onHandoffSession?: () => Promise<void> | void;
  handoffBusy?: boolean;
  onForkSession?: (upToMessageId: string) => Promise<void> | void;
  forkSourceSession?: { id: string; title: string } | null;
  forkedFromMissing?: boolean;
  onJumpToSession?: (sessionId: string) => void;
  onOpenContextInspector?: () => void;
  onCompactSession?: (focus?: string) => Promise<void> | void;
  onAskBtw?: (question: string) => Promise<void> | void;
  btwItems?: BtwItem[];
  onDismissBtw?: (id: string) => void;
  onClearBtw?: () => void;
  compactingBusy?: boolean;
  lastVerificationSummary?: TurnVerificationSummary | null;
  qualityProfile?: QualityProfile;
  onChangeQualityProfile?: (profile: QualityProfile) => void;
  commandPolicy?: CommandPolicy;
  onChangeCommandPolicy?: (policy: CommandPolicy) => void;
  projectName?: string | null;
  mode: AgentMode;
  onChangeMode: (mode: AgentMode) => void;
  messages: Message[];
  hasMoreMessages?: boolean;
  loadingOlderMessages?: boolean;
  onLoadOlderMessages?: () => Promise<void> | void;
  diffs: DiffProposal[];
  pendingCommands: CommandApproval[];
  pendingDiffs: DiffProposal[];
  pendingQuestion?: PendingUserQuestion | null;
  onDecideCommand: (approvalId: string, decision: DecisionType, alwaysAllowPrefix?: string) => Promise<void>;
  onDecideDiff: (diffId: string, decision: DecisionType) => Promise<void>;
  onAnswerQuestion?: (
    questionId: string,
    payload: QuestionSubmitPayload,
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
  basaltPacks?: BasaltPackInfo[];
  llmEngine?: string;
  activeModelLabel?: string | null;
  llmBaseUrl?: string | null;
  visionMode?: string | null;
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
  queuedMessages?: QueuedMessage[];
  onEnqueueMessage?: (content: string) => void;
  onRemoveQueuedMessage?: (id: string) => void;
  onEditQueuedMessage?: (id: string) => void;
  onSendQueuedNow?: (id: string) => void;
  sendShortcut?: SendShortcut;
  chatContentWidth?: ChatContentWidth;
  onStopRun: () => void;
  onOpenProjectModal: () => void;
  onOpenFile: (path: string, line?: number) => void;
  onOpenPreviewGallery?: (gallery: PreviewGalleryPayload) => void;
  insertTextRequest?: { text: string; nonce: number; replace?: boolean } | null;
  onReportError: (msg: string) => void;
  errorMsg: string | null;
  onDismissError: () => void;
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
  // Siempre inicia colapsado: el detalle de trabajo no debe aparecer expandido
  // mientras el agente procesa; el usuario puede abrirlo manualmente.
  const [open, setOpen] = useState(false);
  const bodyMounted = useLazyCollapse(open);

  return (
    <div className="thinking-box">
      <button
        type="button"
        className="thinking-toggle"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        <span>
          {streaming
            ? `Pensando${elapsedSec && elapsedSec > 0 ? ` ${formatDuration(elapsedSec)}` : ''}`
            : `Pensó (${text.length} car.)`}
        </span>
        {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
      </button>
      <div className={`ag-collapse ${open ? 'is-open' : ''}`}>
        <div className="ag-collapse-inner">
          {bodyMounted && <div className="thinking-body">{text}</div>}
        </div>
      </div>
    </div>
  );
});

const CompactedContextBlock = memo(function CompactedContextBlock({ summary }: { summary: string }) {
  const [open, setOpen] = useState(false);
  const bodyMounted = useLazyCollapse(open);

  return (
    <div className="compaction-boundary">
      <div className="compaction-boundary-line" aria-hidden="true" />
      <div className="compaction-boundary-center">
        <button
          type="button"
          className="compaction-boundary-pill"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
        >
          <Sparkles size={11} />
          <span>Contexto compactado ({summary.length} car.)</span>
          {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        </button>
      </div>
      <div className="compaction-boundary-line" aria-hidden="true" />
      <div className={`ag-collapse compaction-boundary-collapse ${open ? 'is-open' : ''}`}>
        <div className="ag-collapse-inner">
          {bodyMounted && <div className="thinking-body compaction-boundary-body">{summary}</div>}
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

function renderTextWithAutoLinks(text: string): ReactNode {
  if (!text || !/https?:\/\//i.test(text)) return text;
  const parts = text.split(/(https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"])/gi);
  return parts.map((part, idx) => {
    if (/^https?:\/\//i.test(part)) {
      return (
        <a
          key={idx}
          href={part}
          target="_blank"
          rel="noopener noreferrer"
          className="chat-auto-link"
        >
          {part}
        </a>
      );
    }
    return part;
  });
}

type GroupedToolEntry<T> =
  | { kind: 'single'; item: T }
  | { kind: 'subagent_group'; items: T[] };

function groupConsecutiveSubagentCalls<T>(
  items: T[],
  isSubagent: (item: T) => boolean,
): GroupedToolEntry<T>[] {
  const result: GroupedToolEntry<T>[] = [];
  let i = 0;
  while (i < items.length) {
    if (isSubagent(items[i])) {
      let j = i;
      while (j < items.length && isSubagent(items[j])) j += 1;
      if (j - i >= 2) {
        result.push({ kind: 'subagent_group', items: items.slice(i, j) });
        i = j;
        continue;
      }
    }
    result.push({ kind: 'single', item: items[i] });
    i += 1;
  }
  return result;
}

const SubagentGroupCard = memo(function SubagentGroupCard({
  items,
  onOpenFile,
  onOpenDiff,
  onOpenPreviewGallery,
}: {
  items: Array<{ id: string; argsText: string; outputText?: string; running?: boolean }>;
  onOpenFile?: (path: string, line?: number) => void;
  onOpenDiff?: (relPath: string, diffText?: string) => void;
  onOpenPreviewGallery?: (gallery: PreviewGalleryPayload) => void;
}) {
  const [open, setOpen] = useState(false);
  const bodyMounted = useLazyCollapse(open);
  const runningCount = items.filter((it) => it.running).length;
  const roles = useMemo(
    () => items.map((it) => String(parseJsonObject(it.argsText).role ?? 'worker').trim() || 'worker'),
    [items],
  );
  const shownRoles = roles.slice(0, 3);
  const extraCount = roles.length - shownRoles.length;

  return (
    <div className="subagent-group-card">
      <button
        type="button"
        className="subagent-group-toggle"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        <Sparkles size={12} style={{ color: 'var(--accent)', flexShrink: 0 }} />
        <span className="subagent-group-title">
          {items.length} subagentes{runningCount > 0 ? ` · ${runningCount} en curso` : ''}
        </span>
        <span className="subagent-group-roles">
          {shownRoles.map((r, idx) => (
            <span key={`${r}-${idx}`} className="subagent-group-chip" title={r}>
              {r}
            </span>
          ))}
          {extraCount > 0 && <span className="subagent-group-chip">+{extraCount}</span>}
        </span>
        {open ? (
          <ChevronDown size={12} style={{ flexShrink: 0, color: 'var(--text-muted)' }} />
        ) : (
          <ChevronRight size={12} style={{ flexShrink: 0, color: 'var(--text-muted)' }} />
        )}
      </button>
      <div className={`ag-collapse ${open ? 'is-open' : ''}`}>
        <div className="ag-collapse-inner">
          {bodyMounted && (
            <div className="subagent-group-body">
              {items.map((it) => (
                <ToolCallCard
                  key={it.id}
                  name="run_subagent"
                  argsText={it.argsText}
                  outputText={it.outputText}
                  running={Boolean(it.running)}
                  onOpenFile={onOpenFile}
                  onOpenDiff={onOpenDiff}
                  onOpenPreviewGallery={onOpenPreviewGallery}
                />
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
});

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
  onOpenPreviewGallery,
}: {
  name: string;
  argsText: string;
  outputText?: string;
  running?: boolean;
  onOpenFile?: (path: string, line?: number) => void;
  onOpenDiff?: (relPath: string, diffText?: string) => void;
  onOpenPreviewGallery?: (gallery: PreviewGalleryPayload) => void;
}) {
  const [open, setOpen] = useState(false);
  // Las salidas de herramientas pueden pesar decenas de KB; desmontar el
  // detalle plegado libera esos nodos del DOM en sesiones largas.
  const bodyMounted = useLazyCollapse(open);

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

  const previewGallery: PreviewGalleryPayload | null =
    name === 'present_preview' &&
    out &&
    typeof out.preview_gallery === 'object' &&
    out.preview_gallery !== null &&
    Array.isArray((out.preview_gallery as PreviewGalleryPayload).items)
      ? (out.preview_gallery as PreviewGalleryPayload)
      : null;

  const canDirectOpenPreview = Boolean(previewGallery && onOpenPreviewGallery && okState !== false);
  const canDirectOpenFile = isRead && Boolean(relPath) && Boolean(onOpenFile) && okState !== false;
  const canDirectOpenDiff = isEdit && Boolean(relPath) && Boolean(onOpenDiff || onOpenFile) && okState !== false;

  function handlePrimaryClick() {
    if (canDirectOpenPreview && previewGallery && onOpenPreviewGallery) {
      onOpenPreviewGallery(previewGallery);
      return;
    }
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
  } else if (name === 'present_preview') {
    const count = previewGallery?.items.length ?? (Array.isArray(args.items) ? args.items.length : 0);
    verb = running ? 'Preparando vista' : 'Presentó vista';
    targetText = `${previewGallery?.title ?? String(args.title ?? 'Vista interactiva')}${count > 0 ? ` (${count})` : ''}`;
    iconNode = <Eye size={12} style={{ color: 'var(--accent)', flexShrink: 0 }} />;
  } else if (name === 'run_subagent') {
    verb = running ? 'Subagente' : 'Subagente';
    targetText = String(args.role ?? 'worker');
    iconNode = <Sparkles size={12} style={{ color: 'var(--accent)', flexShrink: 0 }} />;
  } else if (name === 'ask_question') {
    const isClarify = Boolean(out && out.mode === 'clarify');
    verb = running ? 'Consultando' : isClarify ? 'Pausa consultiva' : 'Consultó';
    targetText = isClarify ? 'respondiendo tu duda' : 'al usuario';
    iconNode = <Brain size={12} style={{ color: 'var(--accent)', flexShrink: 0 }} />;
  }

  return (
    <div className={`tool-step-row-wrap ${okState === false ? 'has-error' : ''} ${running ? 'is-running' : ''}`}>
      <div className="tool-step-row">
        <button
          type="button"
          className={`tool-step-btn ${(canDirectOpenFile || canDirectOpenDiff || canDirectOpenPreview) ? 'is-navigable' : ''}`}
          onClick={handlePrimaryClick}
          title={
            canDirectOpenPreview
              ? `Abrir vista interactiva: ${previewGallery?.title ?? ''}`
              : canDirectOpenFile
                ? `Abrir ${relPath}${lineRange ? ` (${lineRange})` : ''}`
                : canDirectOpenDiff
                  ? `Ver cambios en ${relPath}`
                  : 'Ver detalle de ejecucion'
          }
        >
          {isRead && <span className="tool-step-diamond" aria-hidden="true">◆</span>}
          {!isRead && running && <span className="pulse-dot" style={{ marginRight: '2px' }} />}
          <span className="tool-step-verb">{verb}</span>
          {(isRead || isEdit || name === 'save_artifact') && iconNode}
          {!isRead && !isEdit && !isCommand && name !== 'save_artifact' && iconNode}
          <span
            className={`tool-step-target ${(isRead || isEdit || name === 'save_artifact') ? 'is-file' : ''}`}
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
          {!canDirectOpenFile && !canDirectOpenDiff && !canDirectOpenPreview && (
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
          {bodyMounted && (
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
          )}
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
      case 'present_preview':
        return 'Abriendo vista interactiva';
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
      case 'present_preview':
        return 'Preparando vista interactiva...';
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

function formatRelativeTime(iso?: string | null): string {
  if (!iso) return '';
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return '';
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 45) return 'ahora';
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `hace ${mins} min`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `hace ${hours} h`;
  const days = Math.floor(hours / 24);
  return `hace ${days} d`;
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

/**
 * Estilo Antigravity: solo promueve al flujo principal del chat notas breves de avance
 * emitidas en el momento exacto en que `update_steps` marca al menos un paso nuevo como `done`.
 * Toda la narracion intermedia de herramientas (`read_file`, `grep_search`, `write_file`, etc.)
 * permanece recogida dentro del cajon colapsable "Trabajando ... >".
 */
function extractMilestoneProgressNotes(stepMessages: Message[]): Message[] {
  const milestones: Message[] = [];
  let prevDoneCount = 0;
  let lastText = '';

  for (const sm of stepMessages) {
    const tcs = sm.tool_calls ?? [];
    let nextDoneCount = prevDoneCount;
    let hasUpdateSteps = false;

    for (const tc of tcs) {
      if (tc.function.name !== 'update_steps') continue;
      hasUpdateSteps = true;
      try {
        const parsed = JSON.parse(tc.function.arguments) as { steps?: TaskStepItem[] };
        if (Array.isArray(parsed.steps)) {
          nextDoneCount = parsed.steps.filter((st) => st.status === 'done').length;
        }
      } catch {
        // Ignorar JSON incompleto
      }
    }

    const text = (sm.content ?? '').trim();
    if (hasUpdateSteps && nextDoneCount > prevDoneCount && text && text !== lastText) {
      milestones.push(sm);
      lastText = text;
    }
    if (hasUpdateSteps) {
      prevDoneCount = nextDoneCount;
    }
  }
  return milestones;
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
  streamContent = '',
  onOpenFile,
  onOpenDiff,
  onOpenPreviewGallery,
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
  streamContent?: string;
  onOpenFile?: (path: string, line?: number) => void;
  onOpenDiff?: (relPath: string, diffText?: string) => void;
  onOpenPreviewGallery?: (gallery: PreviewGalleryPayload) => void;
}) {
  // Siempre inicia colapsado: mientras el agente trabaja solo se ve la fila
  // principal "Trabajando ..."; el timeline se monta solo si el usuario lo abre.
  const [open, setOpen] = useState(false);
  const bodyMounted = useLazyCollapse(open);
  const wasRunningRef = useRef(isRunning);

  // Si el usuario expandio el timeline durante la ejecucion, colapsar al terminar.
  useEffect(() => {
    if (!isRunning && wasRunningRef.current) {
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
    Boolean(streamThinking) ||
    Boolean(streamContent.trim());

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
        {checklistCounter && (
          <>
            <span className="task-steps-meta-dot" aria-hidden="true">·</span>
            <span className="task-steps-progress-pill">{checklistCounter}</span>
          </>
        )}
      </button>

      <div className={`ag-collapse ${showExpandedBody ? 'is-open' : ''}`}>
        <div className="ag-collapse-inner">
          {bodyMounted && (
          <div className="task-steps-body">
            {stepMessages.map((sm) => {
              const visibleCalls = (sm.tool_calls ?? []).filter((tc) => tc.function.name !== 'update_steps');
              const noteText = (sm.content ?? '').trim();
              if (!sm.reasoning_content && !(noteText && visibleCalls.length > 0) && visibleCalls.length === 0) {
                return null;
              }
              return (
                <div key={sm.id} className="task-step-item">
                  {sm.reasoning_content && <ThinkingBlock text={sm.reasoning_content} />}
                  {noteText && visibleCalls.length > 0 && (
                    <div className="step-thought-text">{noteText}</div>
                  )}
                  {groupConsecutiveSubagentCalls(
                    visibleCalls,
                    (tc) => tc.function.name === 'run_subagent',
                  ).map((entry, gIdx) =>
                    entry.kind === 'subagent_group' ? (
                      <SubagentGroupCard
                        key={`sg-${sm.id}-${gIdx}`}
                        items={entry.items.map((tc) => ({
                          id: tc.id,
                          argsText: tc.function.arguments,
                          outputText: toolResultById.get(tc.id),
                        }))}
                        onOpenFile={onOpenFile}
                        onOpenDiff={onOpenDiff}
                        onOpenPreviewGallery={onOpenPreviewGallery}
                      />
                    ) : (
                      <ToolCallCard
                        key={entry.item.id}
                        name={entry.item.function.name}
                        argsText={entry.item.function.arguments}
                        outputText={toolResultById.get(entry.item.id)}
                        onOpenFile={onOpenFile}
                        onOpenDiff={onOpenDiff}
                        onOpenPreviewGallery={onOpenPreviewGallery}
                      />
                    ),
                  )}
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
                        <span className="tool-step-verb">Preparando</span>
                        <span className="tool-step-target">{dt.name}</span>
                        <span className="tool-step-meta">({(dt.chars / 1024).toFixed(1)} KB...)</span>
                      </span>
                    </div>
                  </div>
                ))}
                {groupConsecutiveSubagentCalls(
                  visibleLiveTools,
                  (lt) => lt.name === 'run_subagent',
                ).map((entry, gIdx) =>
                  entry.kind === 'subagent_group' ? (
                    <SubagentGroupCard
                      key={`lsg-${gIdx}`}
                      items={entry.items.map((lt) => ({
                        id: lt.tool_call_id,
                        argsText: JSON.stringify(lt.arguments),
                        outputText: lt.output,
                        running: lt.status === 'running',
                      }))}
                      onOpenFile={onOpenFile}
                      onOpenDiff={onOpenDiff}
                      onOpenPreviewGallery={onOpenPreviewGallery}
                    />
                  ) : (
                    <ToolCallCard
                      key={entry.item.tool_call_id}
                      name={entry.item.name}
                      argsText={JSON.stringify(entry.item.arguments)}
                      outputText={entry.item.output}
                      running={entry.item.status === 'running'}
                      onOpenFile={onOpenFile}
                      onOpenDiff={onOpenDiff}
                      onOpenPreviewGallery={onOpenPreviewGallery}
                    />
                  ),
                )}
                {activeLiveTool?.status !== 'running' && visibleDraftingTools.length === 0 && (
                  <div className="task-steps-live-row">
                    <span className={runPhase === 'waiting_approval' ? 'task-steps-summary waiting' : undefined}>
                      {labelText}
                    </span>
                  </div>
                )}
              </>
            )}
            {/* El texto en streaming solo se ve aqui, dentro del cuerpo
                expandido: nunca debe aparecer debajo de la fila del timer. */}
            {isRunning && streamContent.trim().length > 0 && (
              <div className="markdown-body streaming-live task-steps-stream">
                <MarkdownView content={streamContent} onOpenFile={onOpenFile} />
              </div>
            )}
          </div>
          )}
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
  onHandoffSession,
  handoffBusy = false,
  onForkSession,
  forkSourceSession = null,
  forkedFromMissing = false,
  onJumpToSession,
  onOpenContextInspector,
  onCompactSession,
  onAskBtw,
  btwItems = [],
  onDismissBtw,
  onClearBtw,
  compactingBusy = false,
  lastVerificationSummary = null,
  qualityProfile = 'max_quality',
  onChangeQualityProfile,
  commandPolicy = 'smart',
  onChangeCommandPolicy,
  projectName = null,
  mode,
  onChangeMode,
  messages,
  hasMoreMessages = false,
  loadingOlderMessages = false,
  onLoadOlderMessages,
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
  basaltPacks = [],
  llmEngine = 'llama.cpp',
  activeModelLabel = null,
  llmBaseUrl = null,
  visionMode = null,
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
  queuedMessages = [],
  onEnqueueMessage,
  onRemoveQueuedMessage,
  onEditQueuedMessage,
  onSendQueuedNow,
  sendShortcut = 'enter',
  chatContentWidth = 'normal',
  onStopRun,
  onOpenProjectModal,
  onOpenFile,
  onOpenPreviewGallery,
  insertTextRequest,
  onReportError,
  errorMsg,
  onDismissError,
}: ChatPaneProps) {
  const [dragging, setDragging] = useState(false);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [copiedMsgId, setCopiedMsgId] = useState<string | null>(null);
  const [checkpointMenuMsgId, setCheckpointMenuMsgId] = useState<string | null>(null);
  const [restoringCheckpoint, setRestoringCheckpoint] = useState(false);
  const [chatFindOpen, setChatFindOpen] = useState(false);
  const [chatFindQuery, setChatFindQuery] = useState('');
  const [chatFindIdx, setChatFindIdx] = useState(0);
  const [showScrollTop, setShowScrollTop] = useState(false);
  const [showScrollBottom, setShowScrollBottom] = useState(false);
  const chatPaneRef = useRef<HTMLElement | null>(null);
  const chatFindInputRef = useRef<HTMLInputElement | null>(null);
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const shouldAutoScrollRef = useRef(true);
  // Ancla de posicion cuando se prependean mensajes antiguos: tras el render
  // se compensa el crecimiento del contenido para que la vista no salte.
  const prependAnchorRef = useRef<{ scrollHeight: number; scrollTop: number } | null>(null);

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

  // Auto-scroll durante el streaming: solo si el usuario sigue al pie.
  // scrollPendingSendRef: el usuario acaba de enviar un mensaje; hay que
  // bajar al pie DESPUES de que el mensaje nuevo este renderizado (este
  // efecto corre tras el commit del DOM, a diferencia de hacerlo en
  // submitDraft, que ejecutaba antes de que el mensaje entrara al chat).
  // Clave de la sesion ya scrolleada al pie: al abrir una sesion/pestaña
  // (o al llegar sus mensajes despues de una carga asincrona) se fuerza el
  // scroll al ultimo mensaje, ignorando shouldAutoScrollRef que pudo quedar
  // en false por un scroll manual en la sesion anterior.
  const lastScrolledSessionRef = useRef<string | null>(null);
  // Ventana de guarda tras cambiar de sesion: durante ella los eventos de
  // scroll NO desactivan shouldAutoScrollRef. Sin esta guarda, el scroll
  // programatico dispara handleChatScroll mientras el contenido aun esta
  // creciendo (markdown/imagenes) y la distancia al pie parece grande,
  // dejando el chat "en medio" al abrir una pestana.
  const sessionSwitchGuardUntilRef = useRef(0);
  useEffect(() => {
    const sessionKey = `${projectId ?? ''}:${sessionId ?? ''}`;
    if (lastScrolledSessionRef.current !== sessionKey) {
      lastScrolledSessionRef.current = sessionKey;
      shouldAutoScrollRef.current = true;
      sessionSwitchGuardUntilRef.current = Date.now() + 1500;
      const scrollToEnd = () => {
        const node = scrollContainerRef.current;
        if (node) node.scrollTop = node.scrollHeight;
      };
      // Varias pasadas: el DOM del nuevo historial puede no estar maquetado
      // aun (rAF) y los mensajes llegan despues de una carga asincrona.
      requestAnimationFrame(scrollToEnd);
      window.setTimeout(scrollToEnd, 250);
      window.setTimeout(scrollToEnd, 700);
      return;
    }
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
  }, [projectId, sessionId, messages.length, streamContent, streamThinking, liveTools.length, draftingTools.length]);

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

  // Estable (useCallback) para no romper el memo de ChatComposer: al enviar,
  // se fuerza el scroll al pie despues de que el mensaje nuevo este en el DOM.
  const handleBeforeSend = useCallback(() => {
    shouldAutoScrollRef.current = true;
    scrollPendingSendRef.current = true;
  }, []);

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
    // Al cambiar de sesion el chat debe abrirse siempre al pie.
    shouldAutoScrollRef.current = true;
  }, [projectId, sessionId]);

  function handleChatScroll() {
    const el = scrollContainerRef.current;
    if (!el) return;
    if (Date.now() < sessionSwitchGuardUntilRef.current) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    const atBottom = distanceFromBottom <= 64;
    shouldAutoScrollRef.current = atBottom;
    const nextTop = el.scrollTop > 320;
    const nextBottom = distanceFromBottom > 180;
    setShowScrollTop((prev) => (prev === nextTop ? prev : nextTop));
    setShowScrollBottom((prev) => (prev === nextBottom ? prev : nextBottom));
    // Cerca del inicio: pedir la siguiente pagina de mensajes antiguos.
    if (
      el.scrollTop < 120 &&
      hasMoreMessages &&
      !loadingOlderMessages &&
      !prependAnchorRef.current &&
      onLoadOlderMessages
    ) {
      prependAnchorRef.current = { scrollHeight: el.scrollHeight, scrollTop: el.scrollTop };
      void onLoadOlderMessages();
    }
  }

  // Tras prependear mensajes antiguos, restaurar la posicion de lectura
  // compensando el alto nuevo del contenido (evita el salto hacia arriba).
  useEffect(() => {
    const anchor = prependAnchorRef.current;
    if (!anchor) return;
    prependAnchorRef.current = null;
    const el = scrollContainerRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight - anchor.scrollHeight + anchor.scrollTop;
  }, [messages.length]);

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
    setCheckpointMenuMsgId(null);
    setCopiedMsgId(null);
    setShowScrollTop(false);
    setShowScrollBottom(false);
    setChatFindOpen(false);
    setChatFindQuery('');
    setChatFindIdx(0);
  }, [projectId, sessionId]);

  useEffect(() => {
    if (!chatFindOpen) return;
    window.requestAnimationFrame(() => {
      chatFindInputRef.current?.focus();
      chatFindInputRef.current?.select();
    });
  }, [chatFindOpen]);

  const visionSupported = visionMode !== 'off';

  async function handleDrop(e: React.DragEvent<HTMLElement>) {
    e.preventDefault();
    setDragging(false);
    if (!hasProject) return;
    if (!visionSupported) {
      onReportError('El modelo actual arrancó sin visión. Pulsa V en el Panel de Servicios para adjuntar imágenes o archivos visuales.');
      return;
    }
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

  // Fase 2 (rendimiento): memoizado para que escribir en el compositor no
  // invalide taskBlocks/diffsByBlockKey ni re-renderice todo el historial.
  const visibleMessages = useMemo(() => messages.filter((m) => m.role !== 'tool'), [messages]);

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

  const matchedBlockKeys = useMemo(() => {
    if (!chatFindOpen) return [] as string[];
    const q = chatFindQuery.trim().toLowerCase();
    if (!q) return [] as string[];
    const hits: string[] = [];
    for (const blk of taskBlocks) {
      const userMatch = (blk.userMsg?.content ?? '').toLowerCase().includes(q);
      const asstMatch =
        !userMatch &&
        blk.assistantMsgs.some(
          (m) =>
            (m.content ?? '').toLowerCase().includes(q) ||
            (m.reasoning_content ?? '').toLowerCase().includes(q),
        );
      if (userMatch || asstMatch) hits.push(blk.key);
    }
    return hits;
  }, [chatFindOpen, taskBlocks, chatFindQuery]);

  const matchedBlockKeySet = useMemo(() => new Set(matchedBlockKeys), [matchedBlockKeys]);
  const safeFindIdx =
    matchedBlockKeys.length > 0 ? Math.min(chatFindIdx, matchedBlockKeys.length - 1) : 0;
  const currentMatchedBlockKey =
    matchedBlockKeys.length > 0 ? matchedBlockKeys[safeFindIdx] : null;

  useEffect(() => {
    if (!chatFindOpen || !currentMatchedBlockKey) return;
    const container = scrollContainerRef.current;
    if (!container) return;
    const nodes = container.querySelectorAll<HTMLElement>('[data-block-key]');
    for (const node of nodes) {
      if (node.dataset.blockKey === currentMatchedBlockKey) {
        node.scrollIntoView({ behavior: 'smooth', block: 'center' });
        break;
      }
    }
  }, [chatFindOpen, currentMatchedBlockKey, safeFindIdx]);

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
      ref={chatPaneRef}
      tabIndex={-1}
      data-chat-width={chatContentWidth}
      className="chat-pane"
      onKeyDown={(e) => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f') {
          if (chatPaneRef.current?.contains(document.activeElement)) {
            e.preventDefault();
            e.stopPropagation();
            setChatFindOpen(true);
            window.requestAnimationFrame(() => {
              chatFindInputRef.current?.focus();
              chatFindInputRef.current?.select();
            });
          }
        }
      }}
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
          <strong>
            {visionSupported
              ? 'Suelta imágenes, videos o PDFs para analizarlos'
              : 'Visión desactivada en el modelo actual'}
          </strong>
          <span style={{ fontSize: '12px', color: 'var(--text-secondary)' }}>
            {visionSupported
              ? 'Las capturas se optimizan y los PDFs extraen texto y páginas clave'
              : 'Pulsa V en el Panel de Servicios para activar imágenes y archivos visuales'}
          </span>
        </div>
      )}

      <div className="chat-pane-header">
        <span className="chat-pane-title" title={sessionTitle ?? 'Chat'}>
          {sessionTitle ?? 'Asistente GraviQwen 4'}
        </span>
        <div className="chat-pane-header-actions">
          {hasSession && (
            <button
              type="button"
              className="btn-icon-subtle"
              onClick={() => {
                setChatFindOpen(true);
                window.requestAnimationFrame(() => {
                  chatFindInputRef.current?.focus();
                  chatFindInputRef.current?.select();
                });
              }}
              title="Buscar en esta conversación (Ctrl+F)"
              aria-label="Buscar en esta conversación"
            >
              <Search size={13} />
            </button>
          )}
          {onOpenContextInspector && hasSession && (
            <button
              type="button"
              className="chat-handoff-btn"
              onClick={onOpenContextInspector}
              disabled={compactingBusy}
              title="Ver uso real de la ventana de contexto y compactar (/context)"
            >
              <Gauge size={12} />
              <span>{compactingBusy ? 'Compactando...' : 'Contexto'}</span>
            </button>
          )}
          {onHandoffSession && hasSession && visibleMessages.length >= 2 && (
            <button
              type="button"
              className="chat-handoff-btn"
              onClick={() => void onHandoffSession()}
              disabled={isRunning || Boolean(handoffBusy)}
              title="Genera un relevo limpio con decisiones, archivos y pendientes y abre una sesion nueva con contexto fresco"
            >
              <Sparkles size={12} />
              <span>{handoffBusy ? 'Preparando...' : 'Sesión fresca'}</span>
            </button>
          )}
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
      </div>

      {(forkSourceSession || forkedFromMissing) && (
        <div className="fork-origin-banner" role="note">
          <span className="fork-origin-text">
            <GitFork size={12} style={{ color: 'var(--accent)', flexShrink: 0 }} />
            <span>
              {forkSourceSession
                ? `Bifurcada de "${forkSourceSession.title}"`
                : 'Conversación bifurcada de una sesión eliminada'}
            </span>
          </span>
          {forkSourceSession && onJumpToSession && (
            <button
              type="button"
              className="fork-origin-btn"
              onClick={() => onJumpToSession(forkSourceSession.id)}
              title="Volver a la conversación original"
            >
              <ArrowLeft size={11} />
              <span>Original</span>
            </button>
          )}
        </div>
      )}

      {chatFindOpen && (
        <div className="chat-find-bar" role="search" aria-label="Buscar en el chat">
          <div className="chat-find-input-wrap">
            <Search size={12} style={{ color: 'var(--text-muted)', flexShrink: 0 }} />
            <input
              ref={chatFindInputRef}
              type="text"
              className="chat-find-input"
              value={chatFindQuery}
              onChange={(e) => {
                setChatFindQuery(e.target.value);
                setChatFindIdx(0);
              }}
              onKeyDown={(e) => {
                if (e.key === 'Escape') {
                  e.preventDefault();
                  setChatFindOpen(false);
                } else if (e.key === 'Enter' && matchedBlockKeys.length > 0) {
                  e.preventDefault();
                  const step = e.shiftKey ? -1 : 1;
                  setChatFindIdx((prev) => (prev + step + matchedBlockKeys.length) % matchedBlockKeys.length);
                }
              }}
              placeholder="Buscar en mensajes..."
            />
          </div>
          <span className="chat-find-count">
            {matchedBlockKeys.length > 0 ? `${safeFindIdx + 1}/${matchedBlockKeys.length}` : '0/0'}
          </span>
          <button
            type="button"
            className="btn-icon-subtle"
            disabled={matchedBlockKeys.length === 0}
            onClick={() =>
              setChatFindIdx((prev) => (prev - 1 + matchedBlockKeys.length) % matchedBlockKeys.length)
            }
            title="Coincidencia anterior (Shift+Enter)"
            aria-label="Coincidencia anterior"
          >
            <ChevronUp size={13} />
          </button>
          <button
            type="button"
            className="btn-icon-subtle"
            disabled={matchedBlockKeys.length === 0}
            onClick={() => setChatFindIdx((prev) => (prev + 1) % matchedBlockKeys.length)}
            title="Siguiente coincidencia (Enter)"
            aria-label="Siguiente coincidencia"
          >
            <ChevronDown size={13} />
          </button>
          <button
            type="button"
            className="btn-icon-subtle"
            onClick={() => {
              setChatFindOpen(false);
              setChatFindQuery('');
              setChatFindIdx(0);
            }}
            title="Cerrar búsqueda (Escape)"
            aria-label="Cerrar búsqueda"
          >
            <X size={13} />
          </button>
        </div>
      )}

      <div className="chat-messages-shell">
      <div ref={scrollContainerRef} className="chat-messages" onScroll={handleChatScroll}>
        {!hasProject ? (
          <div className="empty-state">
            <h2 style={{ margin: '0 0 8px', fontSize: '18px' }}>GraviQwen 4: Agente local</h2>
            <p style={{ margin: '0 0 16px', color: 'var(--text-secondary)', fontSize: '13px' }}>
              Abre una carpeta de proyecto local para empezar a inspeccionar codigo, aprobar diffs y
              analizar capturas o videos con {activeModelLabel || 'el modelo local'} 100 % en local.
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
                    {activeModelLabel || 'el modelo local'} inspeccione el proyecto.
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

              const isSearchMatch = matchedBlockKeySet.has(blk.key);
              const isSearchCurrent = currentMatchedBlockKey === blk.key;
              return (
                <div
                  key={blk.key}
                  data-block-key={blk.key}
                  className={`chat-turn-block${isSearchMatch ? ' is-search-match' : ''}${
                    isSearchCurrent ? ' is-search-current' : ''
                  }`}
                >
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
                          <div style={{ whiteSpace: 'pre-wrap' }}>
                            {renderTextWithAutoLinks(blk.userMsg.content ?? '')}
                          </div>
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
                            <span>{activeModelLabel || 'Modelo local'}</span>
                            <span style={{ fontFamily: 'var(--font-mono)' }}>
                              {finalMsg.usage.timings.predicted_per_second.toFixed(1)} tok/s
                            </span>
                          </div>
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
                            streamContent={isActiveBlock ? streamContent : ''}
                            onOpenFile={onOpenFile}
                            onOpenDiff={onOpenPendingDiff}
                            onOpenPreviewGallery={onOpenPreviewGallery}
                          />
                        )}

                        {blockChecklist.length > 0 && (
                          <TaskChecklistCard steps={blockChecklist} isActive={isActiveBlock} />
                        )}

                        {extractMilestoneProgressNotes(stepMsgsForCard).map((sm) => (
                          <div key={`prog-${sm.id}`} className="markdown-body turn-progress-note">
                            <MarkdownView content={sm.content ?? ''} onOpenFile={onOpenFile} />
                          </div>
                        ))}

                        {(() => {
                          if (!onOpenPreviewGallery) return null;
                          const galleries: PreviewGalleryPayload[] = [];
                          const seenIds = new Set<string>();
                          for (const sm of stepMsgsForCard) {
                            for (const tc of sm.tool_calls ?? []) {
                              if (tc.function.name !== 'present_preview') continue;
                              const parsedOut = parseJsonObject(toolResultById.get(tc.id));
                              const pg = parsedOut.preview_gallery as PreviewGalleryPayload | undefined;
                              if (pg && pg.id && Array.isArray(pg.items) && pg.items.length > 0 && !seenIds.has(pg.id)) {
                                seenIds.add(pg.id);
                                galleries.push(pg);
                              }
                            }
                          }
                          if (galleries.length === 0) return null;
                          return galleries.map((g) => (
                            <div key={g.id} className="chat-preview-card">
                              <div className="chat-preview-card-main">
                                <div className="chat-preview-card-title">
                                  <Sparkles size={13} style={{ color: 'var(--accent)', flexShrink: 0 }} />
                                  <span>{g.title}</span>
                                  <span className="pill">
                                    {g.items.length} {g.items.length === 1 ? 'diseño' : 'diseños'}
                                  </span>
                                </div>
                                <div className="chat-preview-card-chips">
                                  {g.items.map((it, idx) => (
                                    <button
                                      key={`${it.path}:${idx}`}
                                      type="button"
                                      className="chat-preview-chip"
                                      onClick={() => onOpenPreviewGallery({ ...g, active_index: idx })}
                                      title={it.description || it.path}
                                    >
                                      <span className="chat-preview-chip-num">{idx + 1}</span>
                                      <span>{it.title}</span>
                                    </button>
                                  ))}
                                </div>
                              </div>
                              <button
                                type="button"
                                className="btn-primary chat-preview-open-btn"
                                onClick={() => onOpenPreviewGallery(g)}
                              >
                                <Eye size={13} />
                                <span>Abrir vista interactiva</span>
                              </button>
                            </div>
                          ));
                        })()}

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
                              </button>
                              {!isRunning && blk.userMsg?.content && (
                                <button
                                  type="button"
                                  className="msg-footer-btn"
                                  onClick={() => onSendMessage(blk.userMsg?.content ?? '')}
                                  title="Reintentar esta petición"
                                  aria-label="Reintentar esta petición"
                                >
                                  <RotateCcw size={12} />
                                </button>
                              )}
                              {!isRunning && onForkSession && (
                                <button
                                  type="button"
                                  className="msg-footer-btn"
                                  onClick={() => void onForkSession(finalMsg.id)}
                                  title="Bifurcar conversación desde este turno"
                                  aria-label="Bifurcar desde este turno"
                                >
                                  <GitFork size={12} />
                                </button>
                              )}
                              {finalMsg.created_at && (
                                <span className="msg-footer-time" title={new Date(finalMsg.created_at).toLocaleString()}>
                                  {formatRelativeTime(finalMsg.created_at)}
                                </span>
                              )}
                              {finalMsg.usage?.timings?.predicted_per_second != null && (
                                <span className="msg-footer-meta">
                                  {finalMsg.usage.timings.predicted_per_second.toFixed(1)} tok/s
                                </span>
                              )}
                            </div>
                            {isLatestBlock &&
                              !isRunning &&
                              lastVerificationSummary &&
                              lastVerificationSummary.edited_files.length > 0 && (
                                <div className="turn-verification-strip" role="status">
                                  {Object.keys(lastVerificationSummary.unresolved_syntax_warnings ?? {}).length > 0 ? (
                                    <span className="verify-pill is-warn">
                                      <AlertTriangle size={11} />
                                      <span>
                                        Advertencias sintácticas sin resolver (
                                        {Object.keys(lastVerificationSummary.unresolved_syntax_warnings ?? {}).length})
                                      </span>
                                    </span>
                                  ) : lastVerificationSummary.verified ? (
                                    <span className="verify-pill is-ok">
                                      <CheckCircle2 size={11} />
                                      <span>
                                        Verificado ({lastVerificationSummary.verification_commands.length}{' '}
                                        {lastVerificationSummary.verification_commands.length === 1 ? 'prueba' : 'pruebas'})
                                      </span>
                                    </span>
                                  ) : (
                                    <span className="verify-pill is-neutral">
                                      <AlertTriangle size={11} />
                                      <span>Sin pruebas ejecutadas tras editar</span>
                                    </span>
                                  )}
                                  {lastVerificationSummary.reviewed && (
                                    <span className="verify-pill is-ok">
                                      <Shield size={11} />
                                      <span>Diff auditado</span>
                                    </span>
                                  )}
                                </div>
                              )}
                          </>
                        )}

                      </div>
                    </div>
                  )}

                  {blockDiffs.length > 0 && (
                    <div className="msg-row">
                      <div className="turn-summary-stack">
                        <TaskSummaryCard
                          files={blockDiffs}
                          onFileClick={onDiffFileClick}
                          onReviewAll={
                            onDiffFileClick
                              ? () => {
                                  const firstUnreviewed = blockDiffs.find(
                                    (d) => d.status === 'approved' && d.review_status === 'unreviewed',
                                  );
                                  if (firstUnreviewed) {
                                    onDiffFileClick(firstUnreviewed);
                                  } else {
                                    const firstApproved = blockDiffs.find((d) => d.status === 'approved');
                                    if (firstApproved) onDiffFileClick(firstApproved);
                                  }
                                }
                              : undefined
                          }
                        />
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

                  {isActiveBlock && (() => {
                    const runningToolsCount = liveTools.filter(
                      (lt) => lt.status === 'running' && lt.name !== 'update_steps',
                    ).length;
                    const activeSub = subagentStatus ? 1 : 0;
                    const totalRunning = runningToolsCount + activeSub;
                    if (totalRunning === 0) return null;
                    const activeLabel =
                      activeSub > 0 && subagentStatus
                        ? `Subagente ${subagentStatus.role}`
                        : liveTools.find((lt) => lt.status === 'running' && lt.name !== 'update_steps')?.name ?? '';
                    return (
                      <div className="msg-row">
                        <div className="turn-running-tasks" role="status" aria-live="polite">
                          <span className="pulse-dot" />
                          <span>
                            {totalRunning} {totalRunning === 1 ? 'tarea en ejecución' : 'tareas en ejecución'}
                            {activeLabel ? ` · ${activeLabel}` : ''}
                          </span>
                        </div>
                      </div>
                    );
                  })()}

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
                </div>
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
                    streamContent={streamContent}
                    onOpenFile={onOpenFile}
                    onOpenDiff={onOpenPendingDiff}
                  />
                </div>
              </div>
            )}
          </>
        )}
      </div>
      {(showScrollTop || showScrollBottom) && (
        <div className="chat-scroll-fabs">
          {showScrollTop && (
            <button
              type="button"
              className="chat-scroll-fab"
              onClick={() => {
                scrollContainerRef.current?.scrollTo({ top: 0, behavior: 'smooth' });
              }}
              title="Ir al inicio de la conversación"
              aria-label="Ir al inicio"
            >
              <ArrowUp size={14} />
            </button>
          )}
          {showScrollBottom && (
            <button
              type="button"
              className="chat-scroll-fab"
              onClick={() => {
                shouldAutoScrollRef.current = true;
                const el = scrollContainerRef.current;
                if (el) el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
              }}
              title="Ir al final de la conversación"
              aria-label="Ir al final"
            >
              <ArrowDown size={14} />
            </button>
          )}
        </div>
      )}
      </div>

      {pendingQuestion && onAnswerQuestion && (
        <AskQuestionCard pendingQuestion={pendingQuestion} onSubmit={onAnswerQuestion} modelLabel={activeModelLabel} />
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
        latestTurnStartedAt={
          taskBlocks.length > 0 ? (taskBlocks[taskBlocks.length - 1].userMsg?.created_at ?? null) : null
        }
        onReviewFiles={onReviewFiles}
        onOpenFile={(path, diffText) =>
          onOpenPendingDiff ? onOpenPendingDiff(path, diffText) : onOpenFile(path)
        }
        onOpenConsolidatedDiff={
          onOpenPendingDiff
            ? (combinedDiff, fileCount) =>
                onOpenPendingDiff(`Todos los cambios (${fileCount})`, combinedDiff)
            : undefined
        }
      />

      {btwItems.length > 0 && (
        <div className="btw-dock" aria-label="Preguntas rápidas al margen">
          <div className="btw-dock-header">
            <span className="btw-dock-title">
              <Sparkles size={11} />
              <span>Respuestas al margen (/btw) · Sin historial / KV intacto</span>
            </span>
            {onClearBtw && btwItems.length > 1 && (
              <button type="button" className="btw-clear-btn" onClick={onClearBtw}>
                Cerrar todas
              </button>
            )}
          </div>
          <div className="btw-dock-list">
            {btwItems.map((item) => (
              <div key={item.id} className="btw-card">
                <div className="btw-card-head">
                  <span className="btw-card-q">{item.question}</span>
                  <div className="btw-card-meta">
                    {typeof item.elapsedMs === 'number' && (
                      <span>{(item.elapsedMs / 1000).toFixed(1)}s</span>
                    )}
                    {onDismissBtw && (
                      <button
                        type="button"
                        className="btn-icon-subtle"
                        onClick={() => onDismissBtw(item.id)}
                        aria-label="Cerrar respuesta al margen"
                      >
                        <X size={12} />
                      </button>
                    )}
                  </div>
                </div>
                {item.loading ? (
                  <div className="btw-card-loading">
                    <Loader2 size={12} className="spin" />
                    <span>Consultando contexto actual sin modificar la sesión...</span>
                  </div>
                ) : item.error ? (
                  <div className="btw-card-error">{item.error}</div>
                ) : (
                  <div className="btw-card-body">
                    <MarkdownView content={item.answer ?? ''} />
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {queuedMessages.length > 0 && (
        <div className="queue-dock" aria-label="Mensajes en cola">
          <div className="queue-dock-header">
            <span className="queue-dock-title">
              <ListPlus size={12} />
              <span>En cola ({queuedMessages.length})</span>
            </span>
            <span className="queue-dock-sub">
              {isRunning ? 'Se enviará al terminar este turno' : 'Listo para enviar'}
            </span>
          </div>
          <div className="queue-dock-list">
            {queuedMessages.map((item, idx) => (
              <div key={item.id} className="queue-item">
                <span className="queue-item-idx">#{idx + 1}</span>
                <span className="queue-item-text" title={item.content}>
                  {item.content}
                </span>
                <div className="queue-item-actions">
                  {!isRunning && onSendQueuedNow && (
                    <button
                      type="button"
                      className="btn-icon-subtle"
                      onClick={() => onSendQueuedNow(item.id)}
                      title="Enviar ahora"
                      aria-label="Enviar mensaje en cola ahora"
                    >
                      <Send size={12} />
                    </button>
                  )}
                  {onEditQueuedMessage && (
                    <button
                      type="button"
                      className="btn-icon-subtle"
                      onClick={() => onEditQueuedMessage(item.id)}
                      title="Editar en el compositor"
                      aria-label="Editar mensaje en cola"
                    >
                      <Pencil size={12} />
                    </button>
                  )}
                  {onRemoveQueuedMessage && (
                    <button
                      type="button"
                      className="btn-icon-subtle"
                      onClick={() => onRemoveQueuedMessage(item.id)}
                      title="Quitar de la cola"
                      aria-label="Quitar mensaje en cola"
                    >
                      <X size={12} />
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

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

      <ChatComposer
        projectId={projectId}
        sessionId={sessionId}
        isScratchWorkspace={isScratchWorkspace}
        hasProject={hasProject}
        hasSession={hasSession}
        isRunning={isRunning}
        diffsLength={diffs.length}
        mode={mode}
        onChangeMode={onChangeMode}
        reasoningEffort={reasoningEffort}
        onChangeReasoningEffort={onChangeReasoningEffort}
        qualityProfile={qualityProfile}
        onChangeQualityProfile={onChangeQualityProfile}
        commandPolicy={commandPolicy}
        onChangeCommandPolicy={onChangeCommandPolicy}
        projectName={projectName}
        localModels={localModels}
        basaltPacks={basaltPacks}
        llmEngine={llmEngine}
        activeModelLabel={activeModelLabel}
        llmBaseUrl={llmBaseUrl}
        visionMode={visionMode}
        activatingModelPath={activatingModelPath}
        onActivateModel={onActivateModel}
        onOpenModelManager={onOpenModelManager}
        onCreateSession={onCreateSession}
        onOpenContextInspector={onOpenContextInspector}
        onCompactSession={onCompactSession}
        onAskBtw={onAskBtw}
        dictationLanguage={dictationLanguage}
        autoRefineVoice={autoRefineVoice}
        pendingAttachments={pendingAttachments}
        uploadingMedia={uploadingMedia}
        onUploadFiles={onUploadFiles}
        onRemoveAttachment={onRemoveAttachment}
        onPreviewAttachment={onPreviewAttachment}
        onSendMessage={onSendMessage}
        onEnqueueMessage={onEnqueueMessage}
        sendShortcut={sendShortcut}
        onStopRun={onStopRun}
        onOpenProjectModal={onOpenProjectModal}
        onReportError={onReportError}
        insertTextRequest={insertTextRequest}
        onBeforeSend={handleBeforeSend}
      />
    </main>
  );
});
