import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowUp,
  Check,
  ChevronDown,
  Cpu,
  Film,
  FileText,
  Image as ImageIcon,
  Loader2,
  Mic,
  MicOff,
  Plus,
  Settings2,
  Shield,
  Sparkles,
  X,
} from 'lucide-react';
import { api } from '../api';
import { LocalWavRecorder } from '../utils/audioRecorder';
import { FileTypeIcon } from './FileTypeIcon';
import type {
  AgentMode,
  Attachment,
  BasaltPackInfo,
  DictationLanguage,
  LocalModelInfo,
  QualityProfile,
  ReasoningEffort,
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
  localModels: LocalModelInfo[];
  basaltPacks?: BasaltPackInfo[];
  llmEngine?: string;
  activeModelLabel?: string | null;
  llmBaseUrl?: string | null;
  activatingModelPath: string | null;
  onActivateModel: (modelPath: string) => Promise<void>;
  onOpenModelManager: () => void;
  onCreateSession: () => void;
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
  onReportError: (msg: string) => void;
  insertTextRequest?: { text: string; nonce: number; replace?: boolean } | null;
  /** Avisa a ChatPane que el usuario envio un mensaje (para forzar scroll al pie). */
  onBeforeSend?: () => void;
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
  localModels,
  basaltPacks = [],
  llmEngine = 'llama.cpp',
  activeModelLabel = null,
  llmBaseUrl = null,
  activatingModelPath,
  onActivateModel,
  onOpenModelManager,
  onCreateSession,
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
  onReportError,
  insertTextRequest,
  onBeforeSend,
}: ChatComposerProps) {
  const [draft, setDraft] = useState('');
  const [dictationState, setDictationState] = useState<'idle' | 'recording' | 'refining'>('idle');
  const [dictationSec, setDictationSec] = useState(0);
  const [dictationNote, setDictationNote] = useState<string | null>(null);
  const [interimBusy, setInterimBusy] = useState(false);
  const [modelPopoverOpen, setModelPopoverOpen] = useState(false);
  const modelPopoverRef = useRef<HTMLDivElement | null>(null);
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

            {onChangeQualityProfile && (
              <button
                type="button"
                className={`composer-quality-btn ${qualityProfile === 'max_quality' ? 'is-max' : ''}`}
                disabled={isRunning}
                onClick={() =>
                  onChangeQualityProfile(qualityProfile === 'max_quality' ? 'standard' : 'max_quality')
                }
                title={
                  qualityProfile === 'max_quality'
                    ? 'Perfil Máxima Calidad ACTIVO: razonamiento High, compuerta de verificación estricta y auditoría adversarial automática de diffs. Clic para volver a Estándar.'
                    : 'Activar perfil Máxima Calidad (High + compuerta de verificación + revisor adversarial automático de diffs)'
                }
              >
                <Shield size={11} />
                <span>{qualityProfile === 'max_quality' ? 'Máx. calidad' : 'Estándar'}</span>
              </button>
            )}

            <div ref={modelPopoverRef} className="composer-model-wrap">
              <button
                type="button"
                className="composer-model-btn"
                onClick={() => setModelPopoverOpen((v) => !v)}
                disabled={Boolean(activatingModelPath)}
                title={
                  llmEngine === 'basalt'
                    ? 'Motor activo: Basalt (NVFP4 + DFlash 2) — Clic para ver detalles o gestionar modelos'
                    : 'Cambiar o instalar modelo GGUF local'
                }
              >
                {activatingModelPath ? (
                  <Loader2 size={12} className="spin" style={{ color: 'var(--accent)' }} />
                ) : (
                  <Cpu size={12} style={{ color: llmEngine === 'basalt' ? 'var(--emerald)' : 'var(--accent)' }} />
                )}
                <span className="composer-model-label">
                  {activatingModelPath
                    ? 'Cargando...'
                    : llmEngine === 'basalt'
                      ? `Basalt · ${activeModelLabel || basaltPacks.find((p) => p.is_active)?.name || 'Qwen4-35B-A3B'}`
                      : (localModels.find((m) => m.is_active)?.name ?? activeModelLabel ?? 'Modelo local')}
                </span>
                <ChevronDown size={11} />
              </button>

              {modelPopoverOpen && (
                <div className="composer-model-popover" role="menu" aria-label="Seleccionar modelo">
                  {llmEngine === 'basalt' ? (
                    <>
                      <div className="composer-model-pop-head">Motor activo: Basalt (Blackwell)</div>
                      <div style={{ padding: '6px 10px', fontSize: '11.5px', color: 'var(--text-secondary)', lineHeight: 1.4 }}>
                        <div style={{ fontWeight: 600, color: 'var(--text-primary)' }}>
                          {basaltPacks.find((p) => p.is_active)?.name ?? activeModelLabel ?? 'Qwen4-35B-A3B-NVFP4'}
                        </div>
                        <div style={{ color: 'var(--text-muted)', fontSize: '11px' }}>
                          NVFP4 · DFlash 2 · Visión dinámica
                        </div>
                        {llmBaseUrl && (
                          <a
                            href={llmBaseUrl}
                            target="_blank"
                            rel="noreferrer"
                            style={{ display: 'inline-block', marginTop: '4px', fontSize: '11px', color: 'var(--accent)' }}
                          >
                            Abrir monitor Basalt ↗
                          </a>
                        )}
                      </div>
                      <div className="composer-model-pop-head" style={{ borderTop: '1px solid var(--border-subtle)', marginTop: '4px', paddingTop: '6px' }}>
                        GGUF (requiere llama-server · tecla E)
                      </div>
                    </>
                  ) : (
                    <div className="composer-model-pop-head">Modelos instalados (llama-server)</div>
                  )}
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
                        disabled={isRunning || Boolean(activatingModelPath) || llmEngine === 'basalt'}
                        title={
                          llmEngine === 'basalt'
                            ? 'Cambia a llama-server (tecla E en el Panel de Servicios) para activar GGUF'
                            : undefined
                        }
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
  );
});