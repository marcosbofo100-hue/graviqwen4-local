import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowRight,
  AtSign,
  Check,
  ChevronDown,
  Compass,
  ExternalLink,
  Film,
  FileText,
  FolderOpen,
  Image as ImageIcon,
  ListPlus,
  Loader2,
  Lock,
  Mic,
  MicOff,
  Paperclip,
  Plus,
  Settings2,
  Shield,
  Sparkles,
  Terminal,
  X,
  Zap,
} from 'lucide-react';
import { api } from '../api';
import { LocalWavRecorder } from '../utils/audioRecorder';
import { FileTypeIcon } from './FileTypeIcon';
import type {
  AgentMode,
  Attachment,
  BasaltPackInfo,
  CommandPolicy,
  DictationLanguage,
  LocalModelInfo,
  QualityProfile,
  ReasoningEffort,
  SendShortcut,
} from '../types';
import {
  SLASH_COMMANDS,
  detectComposerTrigger,
  isSupportedChatFile,
  joinDraftText,
  splitRelFile,
} from './ChatComposerUtils';
import type { ComposerTrigger, SlashCommandItem } from './ChatComposerUtils';

interface ChatComposerProps {
  projectId: string | null;
  sessionId: string | null;
  isScratchWorkspace: boolean;
  hasProject: boolean;
  hasSession: boolean;
  isRunning: boolean;
  diffsLength: number;
  mode: AgentMode;
  onChangeMode: (mode: AgentMode) => void;
  reasoningEffort: ReasoningEffort;
  onChangeReasoningEffort: (effort: ReasoningEffort) => void;
  qualityProfile?: QualityProfile;
  onChangeQualityProfile?: (profile: QualityProfile) => void;
  commandPolicy?: CommandPolicy;
  onChangeCommandPolicy?: (policy: CommandPolicy) => void;
  projectName?: string | null;
  localModels: LocalModelInfo[];
  basaltPacks?: BasaltPackInfo[];
  llmEngine?: string;
  activeModelLabel?: string | null;
  llmBaseUrl?: string | null;
  visionMode?: string | null;
  activatingModelPath: string | null;
  onActivateModel: (modelPath: string) => Promise<void>;
  onOpenModelManager: () => void;
  onCreateSession: () => void;
  onOpenContextInspector?: () => void;
  onCompactSession?: (focus?: string) => Promise<void> | void;
  onAskBtw?: (question: string) => Promise<void> | void;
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
  onEnqueueMessage?: (content: string) => void;
  sendShortcut?: SendShortcut;
  onStopRun: () => void;
  onOpenProjectModal: () => void;
  onReportError: (msg: string) => void;
  insertTextRequest?: { text: string; nonce: number; replace?: boolean } | null;
  /** Avisa a ChatPane que el usuario envio un mensaje (para forzar scroll al pie). */
  onBeforeSend?: () => void;
}

const EFFORT_OPTIONS: { value: ReasoningEffort; label: string }[] = [
  { value: 'auto', label: 'Auto' },
  { value: 'off', label: 'Off' },
  { value: 'low', label: 'Low' },
  { value: 'high', label: 'High' },
  { value: 'xhigh', label: 'XHigh' },
];

const MODE_OPTIONS: { value: AgentMode; label: string }[] = [
  { value: 'execute', label: 'Ejecutar' },
  { value: 'plan', label: 'Plan' },
  { value: 'orchestrator', label: 'Orquestador' },
];

const PERMISSION_OPTIONS: {
  value: CommandPolicy;
  label: string;
  shortLabel: string;
  description: string;
  badge?: string;
}[] = [
  {
    value: 'strict',
    label: 'Pedir revisión',
    shortLabel: 'Revisión',
    description: 'Pide confirmación antes de ejecutar comandos.',
  },
  {
    value: 'smart',
    label: 'Auto',
    shortLabel: 'Auto',
    badge: 'Recomendado',
    description: 'Decide comandos seguros y pregunta en acciones sensibles.',
  },
  {
    value: 'workspace_auto',
    label: 'Turbo',
    shortLabel: 'Turbo',
    description: 'Ejecuta todos los comandos automáticamente sin pedir autorización.',
  },
];

function formatShortModelName(raw?: string | null): string {
  const clean = (raw ?? '').trim().replace(/\.(basalt|gguf)$/i, '');
  if (!clean) return 'Modelo local';
  if (/muse[-_ ]?glimmer/i.test(clean)) {
    const ver = clean.match(/glimmer[-_ ]?(\d+(?:\.\d+)?)/i)?.[1];
    return ver ? `Muse Glimmer ${ver}` : 'Muse Glimmer';
  }
  if (/qwen4[-_ ]?35b/i.test(clean)) return 'Qwen 4 35B';
  if (/qwen3[-_ ]?14b/i.test(clean)) return 'Qwen 3 14B';
  if (/qwen3[-_ ]?8b/i.test(clean)) return 'Qwen 3 8B';
  return clean
    .replace(/-(?:NVFP4|MXFP8|FP8|STQ-[0-9.]+bpw(?:-Attn[0-9.]+)?|UD-[A-Z0-9_]+|I?Q\d_[A-Z0-9_]+)$/i, '')
    .replace(/[-_]+/g, ' ')
    .trim();
}

function formatDynamicQuant(raw?: string | null, fallbackQuant?: string): string {
  const src = `${raw ?? ''} ${fallbackQuant ?? ''}`;
  const stq = src.match(/STQ[-_]?([0-9]+(?:\.[0-9]+)?bpw)/i);
  if (stq) return `STQ ${stq[1].toLowerCase()}`;
  if (/NVFP4/i.test(src)) return 'NVFP4';
  if (/MXFP8/i.test(src)) return 'MXFP8';
  if (/FP8/i.test(src)) return 'FP8';
  const gguf = src.match(/(UD-[A-Z0-9_]+|I?Q\d_[A-Z0-9_]+)/i);
  if (gguf) return gguf[1].toUpperCase();
  return (fallbackQuant || 'Basalt').toUpperCase();
}

// Fase 2 (rendimiento): el compositor vive en su propio componente memoizado.
// Antes, `draft` vivia en ChatPane y CADA tecla re-renderizaba todo el
// historial de mensajes (bloques, tarjetas de pasos, markdown). Ahora escribir
// solo re-renderiza esta caja; el historial queda intacto mientras no cambien
// los mensajes o el streaming.
export const ChatComposer = memo(function ChatComposer({
  projectId,
  sessionId,
  isScratchWorkspace,
  hasProject,
  hasSession,
  isRunning,
  diffsLength,
  mode,
  onChangeMode,
  reasoningEffort,
  onChangeReasoningEffort,
  qualityProfile = 'max_quality',
  onChangeQualityProfile,
  commandPolicy = 'smart',
  onChangeCommandPolicy,
  projectName = null,
  localModels,
  basaltPacks = [],
  llmEngine = 'llama.cpp',
  activeModelLabel = null,
  llmBaseUrl = null,
  visionMode = null,
  activatingModelPath,
  onActivateModel,
  onOpenModelManager,
  onCreateSession,
  onOpenContextInspector,
  onCompactSession,
  onAskBtw,
  dictationLanguage,
  autoRefineVoice,
  pendingAttachments,
  uploadingMedia,
  onUploadFiles,
  onRemoveAttachment,
  onPreviewAttachment,
  onSendMessage,
  onEnqueueMessage,
  sendShortcut = 'enter',
  onStopRun,
  onOpenProjectModal,
  onReportError,
  insertTextRequest,
  onBeforeSend,
}: ChatComposerProps) {
  const [draft, setDraft] = useState('');
  const [dictationState, setDictationState] = useState<'idle' | 'recording' | 'refining'>('idle');
  const [dictationSec, setDictationSec] = useState(0);
  const [dictationNote, setDictationNote] = useState<string | null>(null);
  const [interimBusy, setInterimBusy] = useState(false);
  const [activePopover, setActivePopover] = useState<'add' | 'model' | 'permissions' | null>(null);
  const footerRef = useRef<HTMLDivElement | null>(null);
  const [composerTrigger, setComposerTrigger] = useState<ComposerTrigger | null>(null);
  const [triggerIndex, setTriggerIndex] = useState(0);
  const [projectFiles, setProjectFiles] = useState<string[]>([]);
  const [loadingFiles, setLoadingFiles] = useState(false);
  const loadedFilesProjectRef = useRef<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const recorderRef = useRef<LocalWavRecorder | null>(null);
  const baseDraftRef = useRef('');
  const interimInFlightRef = useRef(false);
  const interimAbortRef = useRef<AbortController | null>(null);
  const dictationActiveRef = useRef(false);

  const visionSupported = visionMode !== 'off';
  const isBasalt = llmEngine === 'basalt';
  const activeBasaltPack = basaltPacks.find((p) => p.is_active) ?? null;
  const activeGgufModel = !isBasalt ? (localModels.find((m) => m.is_active) ?? null) : null;
  const rawActiveModelName = isBasalt
    ? (activeModelLabel || activeBasaltPack?.name || 'Modelo local')
    : (activeGgufModel?.name ?? activeModelLabel ?? 'Modelo local');
  const shortModelName = formatShortModelName(rawActiveModelName);
  const activeQuantLabel = formatDynamicQuant(rawActiveModelName, activeBasaltPack?.quant ?? activeGgufModel?.quant);
  const effectiveEffortLabel =
    qualityProfile === 'max_quality' && reasoningEffort === 'auto'
      ? 'High'
      : (EFFORT_OPTIONS.find((e) => e.value === reasoningEffort)?.label ?? 'Auto');
  const activePermOption =
    PERMISSION_OPTIONS.find((p) => p.value === commandPolicy) ?? PERMISSION_OPTIONS[1];
  const permPillLabel =
    mode === 'plan'
      ? 'Plan'
      : mode === 'orchestrator'
        ? `Orq · ${activePermOption.shortLabel}`
        : activePermOption.shortLabel;

  useEffect(() => {
    if (!activePopover) return;
    const onPointerDown = (ev: MouseEvent) => {
      if (footerRef.current && !footerRef.current.contains(ev.target as Node)) {
        setActivePopover(null);
      }
    };
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') setActivePopover(null);
    };
    window.addEventListener('mousedown', onPointerDown);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('mousedown', onPointerDown);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [activePopover]);

  function insertPrefixTrigger(char: '@' | '/') {
    setActivePopover(null);
    const el = textareaRef.current;
    const base = draft;
    const needsSpace = base.length > 0 && !/\s$/.test(base);
    const next = `${base}${needsSpace ? ' ' : ''}${char}`;
    setDraft(next);
    syncTriggerAtCaret(next, next.length);
    window.requestAnimationFrame(() => {
      el?.focus();
      el?.setSelectionRange(next.length, next.length);
    });
  }

  useEffect(() => {
    if (!insertTextRequest?.text) return;
    setDraft((prev) =>
      insertTextRequest.replace ? insertTextRequest.text : joinDraftText(prev, insertTextRequest.text),
    );
    textareaRef.current?.focus();
  }, [insertTextRequest]);

  // Auto-resize optimizado: se lee scrollHeight UNA sola vez por tecla.
  // La version anterior hacia height='auto' -> read -> write -> read,
  // provocando DOS forced synchronous layouts por pulsacion; en sesiones
  // largas (600+ mensajes en el DOM) eso se pagia en cada tecla.
  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    const scrollH = el.scrollHeight; // unico forced layout de la tecla
    const nextHeight = Math.min(220, Math.max(44, scrollH));
    el.style.overflowY = scrollH > 220 ? 'auto' : 'hidden';
    const nextPx = `${nextHeight}px`;
    if (el.style.height !== nextPx) {
      el.style.height = nextPx;
    }
  }, [draft]);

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
          sessionId,
          draftContext: baseDraftRef.current,
          language: dictationLanguage,
          interim: false,
          refine: autoRefineVoice,
        });
        if (res.text) {
          handleDictationTranscript(joinDraftText(baseDraftRef.current, res.text));
          setDictationNote(res.refined ? `Dictado corregido con ${shortModelName}` : 'Dictado local (Whisper)');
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

  useEffect(() => {
    setProjectFiles([]);
    loadedFilesProjectRef.current = null;
    setComposerTrigger(null);
  }, [projectId, sessionId]);

  useEffect(() => {
    const cacheKey = `${projectId ?? ''}:${isScratchWorkspace ? (sessionId ?? '') : ''}:${diffsLength}`;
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
  }, [composerTrigger?.kind, projectId, sessionId, isScratchWorkspace, diffsLength]);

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
    if (item.command === '/context') {
      onOpenContextInspector?.();
      window.requestAnimationFrame(() => textareaRef.current?.focus());
      return;
    }
    if (item.command === '/btw') {
      const updated = next.trim() ? `/btw ${next.trim()}` : '/btw ';
      setDraft(updated);
      window.requestAnimationFrame(() => {
        const ta = textareaRef.current;
        if (ta) {
          ta.focus();
          ta.setSelectionRange(updated.length, updated.length);
        }
      });
      return;
    }
    if (item.command === '/compact') {
      const updated = next.trim() ? `/compact ${next.trim()}` : '/compact ';
      setDraft(updated);
      window.requestAnimationFrame(() => {
        const ta = textareaRef.current;
        if (ta) {
          ta.focus();
          ta.setSelectionRange(updated.length, updated.length);
        }
      });
      return;
    }
    if (item.command === '/grill-me') {
      const rest = next.trimStart();
      const prefix = /^\/plan\b/i.test(rest) ? '/plan /grill-me ' : '/grill-me ';
      const body = rest.replace(/^\/plan\s*/i, '').replace(/^\/grill-me\s*/i, '');
      const updated = `${prefix}${body}`;
      setDraft(updated);
      window.requestAnimationFrame(() => {
        const ta = textareaRef.current;
        if (ta) {
          ta.focus();
          ta.setSelectionRange(prefix.length, prefix.length);
        }
      });
      return;
    }
    if (item.command === '/learn') {
      const updated = next.trim() ? `/learn ${next.trim()}` : '/learn ';
      setDraft(updated);
      window.requestAnimationFrame(() => {
        const ta = textareaRef.current;
        if (ta) {
          ta.focus();
          ta.setSelectionRange(updated.length, updated.length);
        }
      });
      return;
    }
    if (item.command === '/ejecutar') onChangeMode('execute');
    else if (item.command === '/orquestador') onChangeMode('orchestrator');
    else if (item.command === '/plan') onChangeMode('plan');
    else if (item.command === '/nuevo') onCreateSession();
    else if (item.command === '/modelos') onOpenModelManager();
    else if (item.command === '/revisar') {
      setDraft('Revisa los cambios recientes con `git diff`, verifica posibles bugs o regresiones y dime si todo está listo.');
    } else if (item.command === '/pruebas') {
      setDraft('Ejecuta las pruebas y verificación de sintaxis/compilación del proyecto y corrige cualquier error.');
    }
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
    if (!trimmed || !hasSession) return;
    if (trimmed === '/context') {
      setComposerTrigger(null);
      setDraft('');
      onOpenContextInspector?.();
      return;
    }
    if (/^\/btw(?:\s+|$)/i.test(trimmed)) {
      const q = trimmed.replace(/^\/btw\s*/i, '').trim();
      if (!q) {
        onReportError('Escribe tu pregunta rápida después de /btw (ej. /btw ¿qué archivo maneja auth?).');
        return;
      }
      setComposerTrigger(null);
      setDraft('');
      void onAskBtw?.(q);
      return;
    }
    if (/^\/compact(?:\s+|$)/i.test(trimmed)) {
      if (isRunning) {
        onReportError('Espera o detén la ejecución actual antes de usar /compact.');
        return;
      }
      const focus = trimmed.replace(/^\/compact\s*/i, '').trim();
      setComposerTrigger(null);
      setDraft('');
      void onCompactSession?.(focus);
      return;
    }
    if (isRunning) {
      if (onEnqueueMessage) {
        setComposerTrigger(null);
        setDraft('');
        onEnqueueMessage(trimmed);
      }
      return;
    }
    setComposerTrigger(null);
    setDraft('');
    // Marcar que el proximo cambio de `messages` (cuando el mensaje ya este
    // en el DOM) debe llevar el scroll al pie. El scroll real lo hace el
    // efecto de auto-scroll en ChatPane, que corre despues del render.
    onBeforeSend?.();
    onSendMessage(trimmed);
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
    const isSendCombo =
      sendShortcut === 'ctrl_enter'
        ? e.key === 'Enter' && (e.ctrlKey || e.metaKey)
        : e.key === 'Enter' && !e.shiftKey;
    if (isSendCombo) {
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
      if (!visionSupported) {
        onReportError('El modelo actual arrancó sin visión. Pulsa V en el Panel de Servicios para adjuntar imágenes o archivos visuales.');
        return;
      }
      await onUploadFiles(files);
    }
  }

  return (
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
                    ? `Transcribiendo y puliendo con ${shortModelName}...`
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
                  : isRunning
                    ? 'Escribe el siguiente mensaje para ponerlo en cola (o /btw para preguntar al margen)...'
                    : sendShortcut === 'ctrl_enter'
                      ? 'Pregunta lo que quieras, / para acciones (Ctrl+Enter para enviar)'
                      : isScratchWorkspace
                        ? 'Pregunta lo que quieras, / para acciones'
                        : 'Pregunta lo que quieras, @ para mencionar archivos, / para acciones'
          }
          disabled={!hasSession || dictationState !== 'idle'}
        />

        <div ref={footerRef} className="composer-footer">
          <div className="composer-footer-left">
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

            {/* Boton [+] con popover estilo Antigravity ("Agregar contexto") */}
            <div className="composer-pop-wrap">
              <button
                type="button"
                className={`composer-icon-btn ${activePopover === 'add' ? 'is-open' : ''}`}
                onClick={() => setActivePopover((p) => (p === 'add' ? null : 'add'))}
                disabled={isRunning}
                title="Agregar contexto (archivos, carpeta, @menciones, /acciones)"
                aria-label="Agregar contexto"
                aria-expanded={activePopover === 'add'}
              >
                <Plus size={15} />
              </button>

              {activePopover === 'add' && (
                <div className="composer-popover composer-add-popover" role="menu" aria-label="Agregar contexto">
                  <div className="composer-pop-title">Agregar contexto</div>

                  <button
                    type="button"
                    className={`composer-pop-row ${!visionSupported ? 'is-unavailable' : ''}`}
                    disabled={!hasProject || uploadingMedia || !visionSupported}
                    title={
                      visionSupported
                        ? 'Adjuntar imagen, captura, video o PDF'
                        : 'No disponible: el modelo actual arrancó sin visión. Pulsa V en el Panel de Servicios para activarla.'
                    }
                    onClick={() => {
                      setActivePopover(null);
                      fileInputRef.current?.click();
                    }}
                  >
                    <Paperclip size={14} className="composer-pop-row-icon" />
                    <div className="composer-pop-row-body">
                      <div className="composer-pop-row-head">
                        <span>Archivos</span>
                        {!visionSupported && <span className="composer-pop-badge is-warn">Visión OFF</span>}
                      </div>
                      <div className="composer-pop-row-sub">
                        {visionSupported
                          ? 'Imágenes, capturas, video o PDF'
                          : 'Modelo sin visión (pulsa V en el Panel)'}
                      </div>
                    </div>
                  </button>

                  <button
                    type="button"
                    className="composer-pop-row"
                    onClick={() => {
                      setActivePopover(null);
                      onOpenProjectModal();
                    }}
                  >
                    <FolderOpen size={14} className="composer-pop-row-icon" />
                    <div className="composer-pop-row-body">
                      <div className="composer-pop-row-head">
                        <span>Carpeta</span>
                        <span className="composer-pop-badge">{projectName || 'Sin proyecto'}</span>
                      </div>
                    </div>
                  </button>

                  <button
                    type="button"
                    className="composer-pop-row"
                    disabled={isScratchWorkspace || !hasSession}
                    title={isScratchWorkspace ? 'Abre una carpeta de proyecto para mencionar archivos' : 'Mencionar archivos del proyecto con @'}
                    onClick={() => insertPrefixTrigger('@')}
                  >
                    <AtSign size={14} className="composer-pop-row-icon" />
                    <div className="composer-pop-row-body">
                      <div className="composer-pop-row-head">
                        <span>Menciones</span>
                        {isScratchWorkspace && <span className="composer-pop-badge">Abre carpeta</span>}
                      </div>
                    </div>
                  </button>

                  <button
                    type="button"
                    className="composer-pop-row"
                    disabled={!hasSession}
                    onClick={() => insertPrefixTrigger('/')}
                  >
                    <Terminal size={14} className="composer-pop-row-icon" />
                    <div className="composer-pop-row-body">
                      <div className="composer-pop-row-head">
                        <span>Acciones</span>
                        <span className="composer-pop-badge">/</span>
                      </div>
                    </div>
                  </button>
                </div>
              )}
            </div>

            {/* Pildora unificada de Modelo + Razonamiento + Max. calidad */}
            <div className="composer-pop-wrap">
              <button
                type="button"
                className={`composer-model-btn ${activePopover === 'model' ? 'is-open' : ''}`}
                onClick={() => setActivePopover((p) => (p === 'model' ? null : 'model'))}
                disabled={Boolean(activatingModelPath)}
                aria-expanded={activePopover === 'model'}
                title={
                  isBasalt
                    ? `Basalt · ${rawActiveModelName} (${activeQuantLabel}) · Razonamiento ${effectiveEffortLabel}${qualityProfile === 'max_quality' ? ' · Máx. calidad' : ''}`
                    : `${rawActiveModelName} · Razonamiento ${effectiveEffortLabel}`
                }
              >
                {activatingModelPath ? (
                  <Loader2 size={13} className="spin" style={{ color: 'var(--accent)', flexShrink: 0 }} />
                ) : (
                  <Sparkles
                    size={13}
                    style={{ color: isBasalt ? 'var(--emerald)' : 'var(--accent)', flexShrink: 0 }}
                  />
                )}
                <span className="composer-model-label">
                  {activatingModelPath ? 'Cargando...' : shortModelName}
                </span>
                {!activatingModelPath && (
                  <span className="composer-model-effort">{effectiveEffortLabel}</span>
                )}
                {!activatingModelPath && qualityProfile === 'max_quality' && (
                  <Shield
                    size={11}
                    className="composer-model-quality-icon"
                    aria-label="Máxima calidad activa"
                  />
                )}
                <ChevronDown size={11} style={{ color: 'var(--text-muted)', flexShrink: 0 }} />
              </button>

              {activePopover === 'model' && (
                <div className="composer-popover composer-model-popover" role="menu" aria-label="Modelo y razonamiento">
                  <div className="composer-pop-title-row">
                    <span>Modelo</span>
                    <span className="composer-pop-engine-pill">
                      {isBasalt ? 'Basalt' : 'llama-server'}
                    </span>
                  </div>

                  {/* Packs Basalt */}
                  {(basaltPacks.length > 0 || isBasalt) && (
                    <div className="composer-pop-group">
                      {basaltPacks.length > 0 ? (
                        basaltPacks.map((pack) => {
                          const packActive = isBasalt && pack.is_active;
                          const packQuant = formatDynamicQuant(pack.name, pack.quant);
                          return (
                            <div
                              key={pack.id}
                              className={`composer-model-row ${packActive ? 'is-active' : 'is-passive'}`}
                              title={
                                packActive
                                  ? `${pack.name} · Activo en Basalt`
                                  : `Pulsa E en el Panel de Servicios para cambiar a ${formatShortModelName(pack.name)}`
                              }
                            >
                              <Sparkles
                                size={13}
                                style={{
                                  color: packActive ? 'var(--emerald)' : 'var(--text-muted)',
                                  flexShrink: 0,
                                }}
                              />
                              <div className="composer-model-row-main">
                                <div className="composer-model-row-top">
                                  <span className="composer-model-opt-name">
                                    {formatShortModelName(pack.name)}
                                  </span>
                                  <span className="composer-pop-badge">{packQuant}</span>
                                </div>
                                <div className="composer-model-opt-meta">
                                  {pack.size_gb} GB · DFlash 2
                                  {packActive
                                    ? visionSupported
                                      ? ' · Visión ON'
                                      : ' · Visión OFF'
                                    : ' · Tecla E en Panel'}
                                </div>
                              </div>
                              {packActive && (
                                <Check size={13} style={{ color: 'var(--emerald)', flexShrink: 0 }} />
                              )}
                            </div>
                          );
                        })
                      ) : (
                        <div className="composer-model-row is-active">
                          <Sparkles size={13} style={{ color: 'var(--emerald)', flexShrink: 0 }} />
                          <div className="composer-model-row-main">
                            <div className="composer-model-row-top">
                              <span className="composer-model-opt-name">{shortModelName}</span>
                              <span className="composer-pop-badge">{activeQuantLabel}</span>
                            </div>
                            <div className="composer-model-opt-meta">
                              DFlash 2 · {visionSupported ? 'Visión ON' : 'Visión OFF'}
                            </div>
                          </div>
                          <Check size={13} style={{ color: 'var(--emerald)', flexShrink: 0 }} />
                        </div>
                      )}
                    </div>
                  )}

                  {/* Modelos GGUF */}
                  {localModels.length > 0 && (
                    <div className="composer-pop-group">
                      <div className="composer-pop-subhead">
                        {isBasalt ? 'GGUF (requiere llama-server · tecla E)' : 'Modelos locales (GGUF)'}
                      </div>
                      {localModels.map((m) => {
                        const isActiveGguf = !isBasalt && m.is_active;
                        return (
                          <button
                            key={m.id}
                            type="button"
                            className={`composer-model-option ${isActiveGguf ? 'active' : ''}`}
                            disabled={isRunning || Boolean(activatingModelPath) || isBasalt}
                            title={
                              isBasalt
                                ? 'Cambia a llama-server (tecla E en el Panel) para activar modelos GGUF'
                                : `Activar ${m.name}`
                            }
                            onClick={() => {
                              setActivePopover(null);
                              if (!isActiveGguf) void onActivateModel(m.path);
                            }}
                          >
                            <div style={{ minWidth: 0, textAlign: 'left' }}>
                              <div className="composer-model-opt-name">{formatShortModelName(m.name)}</div>
                              <div className="composer-model-opt-meta">
                                {m.quant} · {m.size_gb} GB{m.supports_vision ? ' · Visión' : ''}
                              </div>
                            </div>
                            {isActiveGguf && (
                              <Check size={13} style={{ color: 'var(--emerald)', flexShrink: 0 }} />
                            )}
                          </button>
                        );
                      })}
                    </div>
                  )}

                  {/* Razonamiento y perfil de calidad integrados */}
                  <div className="composer-pop-sep" />
                  <div className="composer-pop-section">
                    <div className="composer-pop-subhead">Esfuerzo de razonamiento</div>
                    <div className="composer-segmented" role="group" aria-label="Esfuerzo de razonamiento">
                      {EFFORT_OPTIONS.map((opt) => (
                        <button
                          key={opt.value}
                          type="button"
                          className={`composer-seg-btn ${reasoningEffort === opt.value ? 'is-active' : ''}`}
                          disabled={isRunning}
                          onClick={() => onChangeReasoningEffort(opt.value)}
                        >
                          {opt.label}
                        </button>
                      ))}
                    </div>

                    {onChangeQualityProfile && (
                      <button
                        type="button"
                        className={`composer-quality-row ${qualityProfile === 'max_quality' ? 'is-on' : ''}`}
                        disabled={isRunning}
                        onClick={() =>
                          onChangeQualityProfile(
                            qualityProfile === 'max_quality' ? 'standard' : 'max_quality',
                          )
                        }
                      >
                        <Shield size={13} className="composer-quality-row-icon" />
                        <div className="composer-quality-row-text">
                          <span className="composer-quality-row-title">Máxima calidad</span>
                          <span className="composer-quality-row-sub">
                            Razonamiento High + verificación y auditoría de diffs
                          </span>
                        </div>
                        <span
                          className={`composer-toggle-pill ${qualityProfile === 'max_quality' ? 'is-on' : ''}`}
                          aria-hidden="true"
                        />
                      </button>
                    )}
                  </div>

                  {/* Pie del popover */}
                  <div className="composer-pop-sep" />
                  <div className="composer-pop-footer">
                    {isBasalt && llmBaseUrl && (
                      <a
                        href={llmBaseUrl}
                        target="_blank"
                        rel="noreferrer"
                        className="composer-pop-foot-link"
                        onClick={() => setActivePopover(null)}
                      >
                        <ExternalLink size={12} />
                        <span>Monitor Basalt</span>
                      </a>
                    )}
                    <button
                      type="button"
                      className="composer-pop-foot-link"
                      onClick={() => {
                        setActivePopover(null);
                        onOpenModelManager();
                      }}
                    >
                      <Settings2 size={12} />
                      <span>Gestionar modelos...</span>
                    </button>
                  </div>
                </div>
              )}
            </div>

            {dictationNote && <span className="dictation-status-pill">{dictationNote}</span>}
          </div>

          <div className="composer-footer-right">
            {/* Pildora de Permisos y Modo (derecha, estilo Antigravity) */}
            <div className="composer-pop-wrap">
              <button
                type="button"
                className={`composer-perm-btn ${activePopover === 'permissions' ? 'is-open' : ''} ${
                  mode === 'plan' ? 'is-plan' : commandPolicy === 'workspace_auto' ? 'is-turbo' : ''
                }`}
                onClick={() => setActivePopover((p) => (p === 'permissions' ? null : 'permissions'))}
                disabled={isRunning}
                aria-expanded={activePopover === 'permissions'}
                title={`Modo: ${MODE_OPTIONS.find((m) => m.value === mode)?.label} · Permisos: ${activePermOption.label}`}
              >
                {mode === 'plan' ? (
                  <Compass size={12} />
                ) : commandPolicy === 'strict' ? (
                  <Lock size={12} />
                ) : commandPolicy === 'workspace_auto' ? (
                  <Zap size={12} />
                ) : (
                  <Shield size={12} />
                )}
                <span>{permPillLabel}</span>
                <ChevronDown size={11} style={{ color: 'var(--text-muted)' }} />
              </button>

              {activePopover === 'permissions' && (
                <div
                  className="composer-popover composer-perm-popover"
                  role="menu"
                  aria-label="Modo y permisos locales"
                >
                  <div className="composer-pop-section">
                    <div className="composer-pop-subhead">Modo</div>
                    <div className="composer-segmented" role="group" aria-label="Modo del agente">
                      {MODE_OPTIONS.map((opt) => (
                        <button
                          key={opt.value}
                          type="button"
                          className={`composer-seg-btn ${mode === opt.value ? 'is-active' : ''}`}
                          onClick={() => onChangeMode(opt.value)}
                        >
                          {opt.label}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="composer-pop-sep" />
                  <div className="composer-pop-title">Permisos locales</div>
                  {PERMISSION_OPTIONS.map((opt) => {
                    const isSelected = commandPolicy === opt.value;
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        className={`composer-pop-row ${isSelected ? 'is-selected' : ''}`}
                        onClick={() => {
                          onChangeCommandPolicy?.(opt.value);
                          setActivePopover(null);
                        }}
                      >
                        {opt.value === 'strict' ? (
                          <Lock size={14} className="composer-pop-row-icon" />
                        ) : opt.value === 'workspace_auto' ? (
                          <Zap size={14} className="composer-pop-row-icon" />
                        ) : (
                          <Shield size={14} className="composer-pop-row-icon" />
                        )}
                        <div className="composer-pop-row-body">
                          <div className="composer-pop-row-head">
                            <span>{opt.label}</span>
                            {opt.badge && <span className="composer-pop-badge">{opt.badge}</span>}
                          </div>
                          <div className="composer-pop-row-sub">{opt.description}</div>
                        </div>
                        {isSelected && <Check size={13} className="composer-pop-check" />}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>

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
                    ? `Transcribiendo y puliendo con ${shortModelName}...`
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
              <div className="composer-running-actions">
                {onEnqueueMessage && (
                  <button
                    type="button"
                    className="composer-enqueue-btn"
                    onClick={submitDraft}
                    disabled={!hasSession || !draft.trim() || dictationState !== 'idle'}
                    title={
                      sendShortcut === 'ctrl_enter'
                        ? 'Añadir a la cola (Ctrl+Enter)'
                        : 'Añadir a la cola para enviarse al terminar este turno'
                    }
                    aria-label="Encolar mensaje"
                  >
                    <ListPlus size={14} />
                    <span>Encolar</span>
                  </button>
                )}
                <button
                  type="button"
                  className="composer-send-btn stop"
                  onClick={onStopRun}
                  title="Detener ejecución"
                  aria-label="Detener"
                >
                  <svg width="11" height="11" viewBox="0 0 12 12" aria-hidden="true">
                    <rect x="1.5" y="1.5" width="9" height="9" rx="2.2" fill="currentColor" />
                  </svg>
                </button>
              </div>
            ) : (
              <button
                type="button"
                className="composer-send-btn"
                onClick={submitDraft}
                disabled={!hasSession || !draft.trim() || uploadingMedia || dictationState !== 'idle'}
                title={sendShortcut === 'ctrl_enter' ? 'Enviar (Ctrl+Enter)' : 'Enviar (Enter)'}
                aria-label="Enviar"
              >
                <ArrowRight size={15} />
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
});