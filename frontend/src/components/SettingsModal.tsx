import { useEffect, useState } from 'react';
import {
  Check,
  Copy,
  Download,
  FileJson,
  Loader2,
  Palette,
  RefreshCw,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
  Trash2,
  Volume2,
  X,
  Zap,
} from 'lucide-react';
import { api } from '../api';
import { copyTextToClipboard } from './MarkdownView';
import { DEFAULT_EDITOR_SHORTCUTS, formatShortcut } from './EditorPane';
import type {
  AgentMode,
  ChatContentWidth,
  CommandPolicy,
  DictationLanguage,
  QualityProfile,
  ReasoningEffort,
  SendShortcut,
  ThemeName,
  UiSettings,
  WhisperModelName,
} from '../types';

interface SettingsModalProps {
  open: boolean;
  settings: UiSettings;
  settingsPath: string;
  onUpdateSettings: (updates: Partial<UiSettings>) => Promise<void>;
  onClose: () => void;
  activeModelLabel?: string | null;
}

type SettingsTabId = 'preferences' | 'agent' | 'system';

const EDITOR_ACTIONS: Array<{ id: string; label: string; desc: string }> = [
  { id: 'save', label: 'Guardar archivo activo', desc: 'Guarda el archivo abierto en el editor.' },
  { id: 'find', label: 'Buscar en el archivo', desc: 'Abre la barra de búsqueda del archivo actual.' },
  { id: 'replace', label: 'Buscar y reemplazar', desc: 'Abre la barra de búsqueda con el campo de reemplazo.' },
  { id: 'goto_line', label: 'Ir a línea', desc: 'Salta a una línea concreta del archivo activo.' },
  { id: 'quick_open', label: 'Apertura rápida (Quick Open)', desc: 'Busca archivos del proyecto por nombre.' },
  { id: 'find_in_project', label: 'Buscar en el proyecto', desc: 'Enfoca la búsqueda global en la barra lateral.' },
  { id: 'toggle_wrap', label: 'Ajustar texto (word wrap)', desc: 'Activa o desactiva el ajuste de línea del editor.' },
];

const THEMES: Array<{
  id: ThemeName;
  name: string;
  desc: string;
  swatches: [string, string, string];
}> = [
  {
    id: 'system',
    name: 'Sistema',
    desc: 'Sigue automáticamente el tema de Windows',
    swatches: ['#181818', '#f1f5f9', '#3b82f6'],
  },
  {
    id: 'antigravity',
    name: 'Antigravity',
    desc: 'Grafito oscuro neutro predeterminado',
    swatches: ['#181818', '#1f1f1f', '#3b82f6'],
  },
  {
    id: 'midnight',
    name: 'Azul Noche',
    desc: 'Azul marino profundo de alto confort',
    swatches: ['#0b1120', '#0f172a', '#60a5fa'],
  },
  {
    id: 'monokai',
    name: 'Monokai Carbon',
    desc: 'Carbono cálido de alto contraste',
    swatches: ['#19181a', '#221f22', '#ffd866'],
  },
  {
    id: 'light',
    name: 'Claro',
    desc: 'Superficie luminosa para día',
    swatches: ['#f1f5f9', '#ffffff', '#2563eb'],
  },
];

function SettingSwitch({
  checked,
  onChange,
  label,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      className={`settings-switch ${checked ? 'is-on' : ''}`}
      onClick={() => onChange(!checked)}
    >
      <span className="settings-switch-thumb" />
    </button>
  );
}

export function SettingsModal({
  open,
  settings,
  settingsPath,
  onUpdateSettings,
  onClose,
  activeModelLabel = null,
}: SettingsModalProps) {
  const modelName = activeModelLabel || 'el modelo activo';
  const [activeTab, setActiveTab] = useState<SettingsTabId>('preferences');
  const [settingsQuery, setSettingsQuery] = useState('');
  const [savedNotice, setSavedNotice] = useState(false);
  const [copiedPath, setCopiedPath] = useState(false);
  const [diagState, setDiagState] = useState<'idle' | 'loading' | 'done' | 'error'>('idle');
  const [recordingAction, setRecordingAction] = useState<string | null>(null);
  const [shortcutConflict, setShortcutConflict] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (recordingAction) return;
      if (ev.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose, recordingAction]);

  useEffect(() => {
    if (!open) {
      setSettingsQuery('');
      setRecordingAction(null);
      setShortcutConflict(null);
    }
  }, [open]);

  // Grabación de combinaciones de teclas para atajos del editor.
  useEffect(() => {
    if (!recordingAction) return;
    const onKeyDown = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopPropagation();
      const key = e.key.toLowerCase();
      if (key === 'escape') {
        setRecordingAction(null);
        setShortcutConflict(null);
        return;
      }
      if (['control', 'shift', 'alt', 'meta'].includes(key)) return;
      const mods: string[] = [];
      if (e.ctrlKey || e.metaKey) mods.push('ctrl');
      if (e.shiftKey) mods.push('shift');
      if (e.altKey) mods.push('alt');
      if (mods.length === 0) {
        setShortcutConflict('La combinación debe incluir al menos un modificador (Ctrl, Shift o Alt).');
        return;
      }
      const combo = [...mods, key].join('+');
      const current = { ...DEFAULT_EDITOR_SHORTCUTS, ...(settings.editor_shortcuts ?? {}) };
      const clashId = Object.keys(current).find((id) => id !== recordingAction && current[id] === combo);
      if (clashId) {
        const clashLabel = EDITOR_ACTIONS.find((a) => a.id === clashId)?.label ?? clashId;
        setShortcutConflict(`Conflicto: ${formatShortcut(combo)} ya está asignado a "${clashLabel}".`);
        return;
      }
      setShortcutConflict(null);
      setRecordingAction(null);
      void applyUpdate({ editor_shortcuts: { ...current, [recordingAction]: combo } });
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [recordingAction, settings.editor_shortcuts]);

  if (!open) return null;

  const activeQuality: QualityProfile = settings.quality_profile ?? 'max_quality';
  const prefixes = settings.allowed_command_prefixes ?? [];
  const stripAccents = (s: string) =>
    s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  const normQuery = stripAccents(settingsQuery.trim());
  const isSearching = normQuery.length > 0;

  function matchesQuery(...keywords: string[]): boolean {
    if (!isSearching) return true;
    return keywords.some((kw) => stripAccents(kw).includes(normQuery));
  }

  async function applyUpdate(updates: Partial<UiSettings>) {
    await onUpdateSettings(updates);
    setSavedNotice(true);
    window.setTimeout(() => setSavedNotice(false), 1600);
  }

  async function handleDownloadDiagnostics() {
    setDiagState('loading');
    try {
      const resp = await fetch(api.buildDiagnosticsZipUrl());
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'graviqwen4-diagnostics.zip';
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setDiagState('done');
      window.setTimeout(() => setDiagState('idle'), 2200);
    } catch {
      setDiagState('error');
      window.setTimeout(() => setDiagState('idle'), 2500);
    }
  }

  const navItems: Array<{
    id: SettingsTabId;
    label: string;
    icon: typeof Palette;
    badge?: string | number;
  }> = [
    { id: 'preferences', label: 'Preferencias', icon: Palette },
    {
      id: 'agent',
      label: 'Agente',
      icon: Sparkles,
      badge: activeQuality === 'max_quality' ? 'Máx' : prefixes.length > 0 ? prefixes.length : undefined,
    },
    { id: 'system', label: 'Sistema', icon: Settings },
  ];

  // Coincidencias por bloque para búsqueda global instantánea.
  const showThemes = (isSearching || activeTab === 'preferences') &&
    matchesQuery('tema', 'theme', 'sistema', 'claro', 'oscuro', 'antigravity', 'monokai', 'midnight', 'paleta', 'color');
  const showChatWidth = (isSearching || activeTab === 'preferences') &&
    matchesQuery('ancho', 'lectura', 'compacto', 'normal', 'amplio', 'chat', 'columna', 'width');
  const showSendShortcut = (isSearching || activeTab === 'preferences') &&
    matchesQuery('atajo', 'enviar', 'enter', 'ctrl+enter', 'mensaje', 'shortcut');
  const showSound = (isSearching || activeTab === 'preferences') &&
    matchesQuery('sonido', 'aviso', 'sonoro', 'audio', 'notificacion', 'tono');
  const showImageRes = (isSearching || activeTab === 'preferences') &&
    matchesQuery('imagen', 'resolucion', 'original', 'vision', '1280', 'tokens', 'multimedia');
  const showDictationLang = (isSearching || activeTab === 'preferences') &&
    matchesQuery('dictado', 'idioma', 'voz', 'microfono', 'whisper', 'español', 'ingles');
  const showWhisperModel = (isSearching || activeTab === 'preferences') &&
    matchesQuery('whisper', 'modelo', 'voz', 'small', 'medium', 'turbo', 'ram');
  const showRefineVoice = (isSearching || activeTab === 'preferences') &&
    matchesQuery('pulir', 'dictado', 'voz', 'muletillas', 'puntuacion', 'auto');
  const showEditorShortcuts = (isSearching || activeTab === 'preferences') &&
    matchesQuery('atajos', 'teclado', 'editor', 'guardar', 'buscar', 'reemplazar', 'quick open', 'wrap', 'ctrl+s', 'ctrl+f');
  const showPrefsSection =
    showThemes || showChatWidth || showSendShortcut || showSound ||
    showImageRes || showDictationLang || showWhisperModel || showRefineVoice || showEditorShortcuts;

  const showQuality = (isSearching || activeTab === 'agent') &&
    matchesQuery('calidad', 'perfil', 'maxima', 'estandar', 'auditoria', 'verificacion', 'tests');
  const showMode = (isSearching || activeTab === 'agent') &&
    matchesQuery('modo', 'ejecutar', 'orquestador', 'subagentes', 'plan', 'lectura');
  const showEffort = (isSearching || activeTab === 'agent') &&
    matchesQuery('pensamiento', 'razonamiento', 'effort', 'auto', 'high', 'xhigh', 'low', 'off', 'kv');
  const showDiffPolicy = (isSearching || activeTab === 'agent') &&
    matchesQuery('diff', 'politica', 'cambios', 'archivos', 'preguntar', 'editar', 'antigravity');
  const showCommandPolicy = (isSearching || activeTab === 'agent') &&
    matchesQuery('comandos', 'seguridad', 'terminal', 'powershell', 'aprobacion', 'estricto', 'inteligente', 'turbo');
  const showAutoYield = (isSearching || activeTab === 'agent') &&
    matchesQuery('gpu', 'yield', 'descargar', 'vram', 'comfyui', 'pytorch', 'auto-yield');
  const showAutoLearn = (isSearching || activeTab === 'agent') &&
    matchesQuery('memoria', 'skills', 'habilidades', 'aprender', 'aprendizaje', 'automatico', 'hermes', 'perfil', 'global', 'recuerdos');
  const showPrefixes = (isSearching || activeTab === 'agent') &&
    matchesQuery('prefijos', 'permitidos', 'comandos', 'permanente', 'seguridad', 'lista');
  const showAgentSection =
    showQuality || showMode || showEffort || showDiffPolicy ||
    showCommandPolicy || showAutoYield || showAutoLearn || showPrefixes;

  const showDiagnostics = (isSearching || activeTab === 'system') &&
    matchesQuery('diagnostico', 'zip', 'exportar', 'logs', 'soporte', 'telemetria', 'sanitizado');
  const showConfigPath = (isSearching || activeTab === 'system') &&
    matchesQuery('configuracion', 'archivo', 'json', 'ui_settings', 'ruta', 'copiar');
  const showGlobalShortcuts = (isSearching || activeTab === 'system') &&
    matchesQuery('atajos', 'globales', 'escape', 'f2', 'panel', 'servicios', 'consulta');
  const showSystemSection = showDiagnostics || showConfigPath || showGlobalShortcuts;

  const hasAnyMatch = showPrefsSection || showAgentSection || showSystemSection;

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Configuración general"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-card settings-modal-shell">
        <div className="settings-modal-header">
          <div className="settings-modal-title-group">
            <span className="settings-modal-icon">
              <Settings size={16} />
            </span>
            <div>
              <h2 className="settings-modal-title">Configuración general</h2>
              <p className="settings-modal-subtitle">
                Preferencias persistentes del agente, interfaz local y diagnóstico
              </p>
            </div>
          </div>
          <div className="settings-modal-header-right">
            <span className={`settings-saved-pill ${savedNotice ? 'is-visible' : ''}`}>
              <Check size={12} />
              <span>Guardado</span>
            </span>
            <button
              type="button"
              className="btn-icon-subtle settings-close-btn"
              onClick={onClose}
              aria-label="Cerrar configuración"
              title="Cerrar (Esc)"
            >
              <X size={16} />
            </button>
          </div>
        </div>

        <div className="settings-modal-body">
          <nav className="settings-sidebar" aria-label="Secciones de configuración">
            <div className="settings-search-wrap">
              <Search size={12} className="settings-search-icon" />
              <input
                type="text"
                className="settings-search-input"
                value={settingsQuery}
                onChange={(e) => setSettingsQuery(e.target.value)}
                placeholder="Buscar ajuste..."
                aria-label="Buscar ajuste"
              />
              {settingsQuery && (
                <button
                  type="button"
                  className="btn-icon-subtle"
                  onClick={() => setSettingsQuery('')}
                  aria-label="Limpiar búsqueda"
                >
                  <X size={11} />
                </button>
              )}
            </div>
            {navItems.map((item) => {
              const Icon = item.icon;
              const isActive = !isSearching && activeTab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  className={`settings-nav-item ${isActive ? 'active' : ''}`}
                  onClick={() => {
                    setSettingsQuery('');
                    setActiveTab(item.id);
                  }}
                >
                  <Icon size={14} className="settings-nav-icon" />
                  <span className="settings-nav-label">{item.label}</span>
                  {item.badge !== undefined && (
                    <span className="settings-nav-badge">{item.badge}</span>
                  )}
                </button>
              );
            })}
          </nav>

          <div className="settings-content">
            {!hasAnyMatch && (
              <div className="settings-search-empty">
                Sin ajustes coincidentes para «{settingsQuery.trim()}».
              </div>
            )}

            {showPrefsSection && (
              <div className="settings-panel">
                <div className="settings-panel-head">
                  <h3>Preferencias</h3>
                  <p>Tema visual, fluidez del chat, dictado local por voz y atajos del editor.</p>
                </div>

                {showThemes && (
                  <div className="theme-grid">
                    {THEMES.map((t) => {
                      const active = settings.theme === t.id;
                      return (
                        <button
                          key={t.id}
                          type="button"
                          className={`theme-card ${active ? 'active' : ''}`}
                          onClick={() => void applyUpdate({ theme: t.id })}
                        >
                          <div className="theme-swatches">
                            {t.swatches.map((hex, i) => (
                              <span key={i} className="theme-swatch" style={{ background: hex }} />
                            ))}
                          </div>
                          <div className="theme-card-meta">
                            <div className="theme-card-name">
                              <span>{t.name}</span>
                              {active && <Check size={13} className="theme-card-check" />}
                            </div>
                            <div className="theme-card-desc">{t.desc}</div>
                          </div>
                        </button>
                      );
                    })}
                  </div>
                )}

                {(showChatWidth || showSendShortcut || showSound || showImageRes || showDictationLang || showWhisperModel || showRefineVoice) && (
                  <div className="settings-rows">
                    {showChatWidth && (
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Ancho de lectura del chat</div>
                          <div className="settings-row-desc">
                            Ajusta el ancho máximo de la columna de mensajes para lectura cómoda.
                          </div>
                        </div>
                        <select
                          className="select-compact settings-select"
                          value={settings.chat_content_width ?? 'normal'}
                          onChange={(e) =>
                            void applyUpdate({
                              chat_content_width: e.target.value as ChatContentWidth,
                            })
                          }
                        >
                          <option value="compact">Compacto (680 px)</option>
                          <option value="normal">Normal (880 px)</option>
                          <option value="wide">Amplio (1160 px)</option>
                        </select>
                      </div>
                    )}

                    {showSendShortcut && (
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Atajo para enviar mensaje</div>
                          <div className="settings-row-desc">
                            Elige si <code>Enter</code> envía directo o si prefieres{' '}
                            <code>Ctrl+Enter</code> para evitar envíos accidentales.
                          </div>
                        </div>
                        <select
                          className="select-compact settings-select"
                          value={settings.send_shortcut ?? 'enter'}
                          onChange={(e) =>
                            void applyUpdate({
                              send_shortcut: e.target.value as SendShortcut,
                            })
                          }
                        >
                          <option value="enter">Enter (Shift+Enter nueva línea)</option>
                          <option value="ctrl_enter">Ctrl+Enter (Enter nueva línea)</option>
                        </select>
                      </div>
                    )}

                    {showSound && (
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label settings-label-with-icon">
                            <Volume2 size={13} />
                            <span>Avisos sonoros</span>
                          </div>
                          <div className="settings-row-desc">
                            Reproduce un tono sutil cuando el agente termina un turno o requiere tu
                            aprobación.
                          </div>
                        </div>
                        <SettingSwitch
                          checked={settings.sound_enabled}
                          label="Activar avisos sonoros"
                          onChange={(next) => void applyUpdate({ sound_enabled: next })}
                        />
                      </div>
                    )}

                    {showImageRes && (
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Resolución original en imágenes</div>
                          <div className="settings-row-desc">
                            Desactiva el redimensionado automático a 1280 px (mayor nitidez, pero
                            consume más tokens de visión).
                          </div>
                        </div>
                        <SettingSwitch
                          checked={settings.keep_original_image}
                          label="Mantener resolución original en imágenes"
                          onChange={(next) => void applyUpdate({ keep_original_image: next })}
                        />
                      </div>
                    )}

                    {showDictationLang && (
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Idioma principal de dictado</div>
                          <div className="settings-row-desc">
                            Usado por faster-whisper en local al transcribir tu micrófono.
                          </div>
                        </div>
                        <select
                          className="select-compact settings-select"
                          value={settings.dictation_language}
                          onChange={(e) =>
                            void applyUpdate({
                              dictation_language: e.target.value as DictationLanguage,
                            })
                          }
                        >
                          <option value="es">Español (es)</option>
                          <option value="en">Inglés (en)</option>
                          <option value="auto">Detección automática</option>
                        </select>
                      </div>
                    )}

                    {showWhisperModel && (
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Modelo local de voz (Whisper)</div>
                          <div className="settings-row-desc">
                            Mayor tamaño mejora precisión literal en español y términos técnicos a
                            costa de más RAM.
                          </div>
                        </div>
                        <select
                          className="select-compact settings-select"
                          value={settings.whisper_model}
                          onChange={(e) =>
                            void applyUpdate({
                              whisper_model: e.target.value as WhisperModelName,
                            })
                          }
                        >
                          <option value="small">small (rápido, ~400 MB)</option>
                          <option value="medium">medium (preciso, ~1 GB)</option>
                          <option value="large-v3-turbo">large-v3-turbo (máxima calidad, ~1.6 GB)</option>
                        </select>
                      </div>
                    )}

                    {showRefineVoice && (
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Pulir dictado con {modelName}</div>
                          <div className="settings-row-desc">
                            Al detener el micrófono, {modelName} corrige puntuación, muletillas y
                            nombres técnicos automáticamente.
                          </div>
                        </div>
                        <SettingSwitch
                          checked={settings.auto_refine_voice}
                          label={`Pulir dictado con ${modelName}`}
                          onChange={(next) => void applyUpdate({ auto_refine_voice: next })}
                        />
                      </div>
                    )}
                  </div>
                )}

                {showEditorShortcuts && (
                  <>
                    <div
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        gap: '8px',
                        margin: '14px 0 8px',
                      }}
                    >
                      <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--text-secondary)' }}>
                        Atajos del editor (personalizables)
                      </span>
                      <button
                        type="button"
                        className="btn-secondary"
                        style={{
                          padding: '3px 8px',
                          fontSize: '11px',
                          display: 'inline-flex',
                          alignItems: 'center',
                          gap: '4px',
                        }}
                        onClick={() => {
                          setRecordingAction(null);
                          setShortcutConflict(null);
                          void applyUpdate({ editor_shortcuts: { ...DEFAULT_EDITOR_SHORTCUTS } });
                        }}
                      >
                        <RefreshCw size={11} />
                        <span>Restablecer</span>
                      </button>
                    </div>
                    <div className="settings-rows">
                      {EDITOR_ACTIONS.map((a) => {
                        const combo =
                          { ...DEFAULT_EDITOR_SHORTCUTS, ...(settings.editor_shortcuts ?? {}) }[a.id] ?? '';
                        const recording = recordingAction === a.id;
                        return (
                          <div className="settings-row" key={a.id}>
                            <div className="settings-row-info">
                              <div className="settings-row-label">{a.label}</div>
                              <div className="settings-row-desc">{a.desc}</div>
                            </div>
                            <button
                              type="button"
                              className="btn-secondary"
                              style={{
                                padding: '4px 10px',
                                fontSize: '11.5px',
                                fontFamily: 'var(--font-mono, monospace)',
                                minWidth: '118px',
                                borderColor: recording ? 'var(--amber)' : undefined,
                                color: recording ? 'var(--amber)' : undefined,
                              }}
                              onClick={() => {
                                setShortcutConflict(null);
                                setRecordingAction(recording ? null : a.id);
                              }}
                            >
                              {recording ? 'Pulsa la combinación…' : formatShortcut(combo)}
                            </button>
                          </div>
                        );
                      })}
                    </div>
                    {shortcutConflict && (
                      <p style={{ margin: '6px 0 0', fontSize: '11.5px', color: 'var(--rose, #f43f5e)' }}>
                        {shortcutConflict}
                      </p>
                    )}
                  </>
                )}
              </div>
            )}

            {showAgentSection && (
              <div className="settings-panel">
                <div className="settings-panel-head">
                  <h3>Agente y seguridad</h3>
                  <p>
                    Controla el rigor de {modelName}, la política de diffs y los permisos de
                    PowerShell.
                  </p>
                </div>

                {showQuality && (
                  <div className="settings-quality-grid" role="radiogroup" aria-label="Perfil de calidad">
                    <button
                      type="button"
                      role="radio"
                      aria-checked={activeQuality === 'max_quality'}
                      className={`settings-quality-card is-max-card ${
                        activeQuality === 'max_quality' ? 'active' : ''
                      }`}
                      onClick={() => void applyUpdate({ quality_profile: 'max_quality' })}
                    >
                      <div className="settings-quality-card-top">
                        <span className="settings-quality-title">
                          <ShieldCheck size={15} />
                          <span>Máxima calidad</span>
                        </span>
                        <span className="settings-quality-badge recommended">Recomendado</span>
                      </div>
                      <p className="settings-quality-desc">
                        Ideal con Basalt (~300 tok/s). Prioriza resultados sin bugs aunque sume
                        ~5–10 s al editar código.
                      </p>
                      <ul className="settings-quality-list">
                        <li>Razonamiento High automático en modo Auto</li>
                        <li>Compuerta de verificación (tests / build) antes de cerrar</li>
                        <li>Auditoría adversarial automática de diffs en contexto limpio</li>
                      </ul>
                    </button>

                    <button
                      type="button"
                      role="radio"
                      aria-checked={activeQuality === 'standard'}
                      className={`settings-quality-card ${
                        activeQuality === 'standard' ? 'active' : ''
                      }`}
                      onClick={() => void applyUpdate({ quality_profile: 'standard' })}
                    >
                      <div className="settings-quality-card-top">
                        <span className="settings-quality-title">
                          <Zap size={15} />
                          <span>Estándar</span>
                        </span>
                        <span className="settings-quality-badge">Más ágil</span>
                      </div>
                      <p className="settings-quality-desc">
                        Recomendado para micro-ajustes rápidos o cuando usas llama-server a menor
                        velocidad.
                      </p>
                      <ul className="settings-quality-list">
                        <li>Auto alterna entre Low (rápido) y High (complejo)</li>
                        <li>Mantiene validación sintáctica y compuerta de tests</li>
                        <li>Auditoría adversarial solo cuando se invoque manualmente</li>
                      </ul>
                    </button>
                  </div>
                )}

                {(showMode || showEffort || showDiffPolicy || showCommandPolicy || showAutoYield || showAutoLearn || showPrefixes) && (
                  <div className="settings-rows">
                    {showMode && (
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Modo de trabajo predeterminado</div>
                          <div className="settings-row-desc">
                            Define si nuevas sesiones inician en Ejecución directa, Orquestador con
                            subagentes o Planificación solo lectura.
                          </div>
                        </div>
                        <select
                          className="select-compact settings-select"
                          value={settings.mode}
                          onChange={(e) => void applyUpdate({ mode: e.target.value as AgentMode })}
                        >
                          <option value="execute">Ejecutar (directo)</option>
                          <option value="orchestrator">Orquestador (subagentes)</option>
                          <option value="plan">Plan (solo lectura)</option>
                        </select>
                      </div>
                    )}

                    {showEffort && (
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Nivel de pensamiento por defecto</div>
                          <div className="settings-row-desc">
                            En Auto el sistema mantiene afinidad KV-cache; con Máxima calidad
                            activo, Auto eleva a High automáticamente.
                          </div>
                        </div>
                        <select
                          className="select-compact settings-select"
                          value={settings.reasoning_effort}
                          onChange={(e) =>
                            void applyUpdate({ reasoning_effort: e.target.value as ReasoningEffort })
                          }
                        >
                          <option value="auto">Auto (inteligente)</option>
                          <option value="high">High (profundo)</option>
                          <option value="xhigh">XHigh (máximo)</option>
                          <option value="low">Low (ligero)</option>
                          <option value="off">Off (sin razonamiento)</option>
                        </select>
                      </div>
                    )}

                    {showDiffPolicy && (
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Política de cambios en archivos</div>
                          <div className="settings-row-desc">
                            Estilo Antigravity aplica ediciones directo y permite Aceptar/Rechazar
                            todo después con respaldo reversible.
                          </div>
                        </div>
                        <select
                          className="select-compact settings-select"
                          value={settings.diff_policy}
                          onChange={(e) =>
                            void applyUpdate({ diff_policy: e.target.value as 'ask' | 'auto' })
                          }
                        >
                          <option value="auto">Aplicar y revisar todo (Antigravity)</option>
                          <option value="ask">Preguntar antes de editar</option>
                        </select>
                      </div>
                    )}

                    {showCommandPolicy && (
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Política de aprobación de comandos</div>
                          <div className="settings-row-desc">
                            Elige entre pedir revisión, decisión inteligente dentro del proyecto
                            (Auto) o ejecutar todos los comandos sin pausas (Turbo).
                          </div>
                        </div>
                        <select
                          className="select-compact settings-select"
                          value={settings.command_policy ?? 'smart'}
                          onChange={(e) => {
                            const next = e.target.value as CommandPolicy;
                            void applyUpdate({
                              command_policy: next,
                              auto_approve_readonly_cmds: true,
                            });
                          }}
                        >
                          <option value="smart">Auto — Inteligente (estilo Antigravity)</option>
                          <option value="strict">Pedir revisión — Estricto (solo lectura básica)</option>
                          <option value="workspace_auto">Turbo — Ejecutar todos los comandos sin confirmación</option>
                        </select>
                      </div>
                    )}

                    {showAutoYield && (
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Auto-Yield automático de GPU (0% falsos positivos)</div>
                          <div className="settings-row-desc">
                            Solo libera la GPU si un comando falla por falta real de VRAM (y lo
                            reintenta automáticamente) o si ComfyUI tiene trabajos activos en cola.
                            Usa restauración perezosa (recarga solo al volver a chatear) y conserva
                            el KV cache en disco SSD.
                          </div>
                        </div>
                        <SettingSwitch
                          checked={Boolean(settings.auto_yield_gpu)}
                          onChange={(next) => void applyUpdate({ auto_yield_gpu: next })}
                          label="Auto-Yield automático de GPU (0% falsos positivos)"
                        />
                      </div>
                    )}

                    {showAutoLearn && (
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Aprendizaje automático (Memoria y Skills)</div>
                          <div className="settings-row-desc">
                            Al terminar turnos relevantes o cuando expresas una preferencia, guarda
                            recuerdos verificados (perfil global o del proyecto) y mejora skills
                            reutilizables en segundo plano sin romper el KV cache, con aviso + botón Deshacer.
                          </div>
                        </div>
                        <SettingSwitch
                          checked={settings.auto_learn_memory !== false}
                          onChange={(next) => void applyUpdate({ auto_learn_memory: next })}
                          label="Aprendizaje automático de memoria"
                        />
                      </div>
                    )}

                    {showPrefixes && (
                      <div className="settings-row settings-row-col">
                        <div className="settings-row-col-head">
                          <div>
                            <div className="settings-row-label">
                              Prefijos de comandos permitidos siempre ({prefixes.length})
                            </div>
                            <div className="settings-row-desc">
                              Comandos aprobados permanentemente desde las tarjetas de autorización.
                            </div>
                          </div>
                          {prefixes.length > 1 && (
                            <button
                              type="button"
                              className="settings-clear-btn"
                              onClick={() => void applyUpdate({ allowed_command_prefixes: [] })}
                              title="Revocar todos los prefijos guardados"
                            >
                              <Trash2 size={12} />
                              <span>Limpiar todos</span>
                            </button>
                          )}
                        </div>
                        {prefixes.length === 0 ? (
                          <div className="settings-empty-inline">
                            No hay prefijos personalizados guardados todavía.
                          </div>
                        ) : (
                          <div className="allowed-prefixes-list">
                            {prefixes.map((pref) => (
                              <span key={pref} className="allowed-prefix-chip">
                                <code>{pref}</code>
                                <button
                                  type="button"
                                  className="btn-icon-subtle"
                                  title={`Revocar permiso para "${pref}"`}
                                  onClick={() =>
                                    void applyUpdate({
                                      allowed_command_prefixes: prefixes.filter(
                                        (item) => item !== pref,
                                      ),
                                    })
                                  }
                                >
                                  <X size={11} />
                                </button>
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}

            {showSystemSection && (
              <div className="settings-panel">
                <div className="settings-panel-head">
                  <h3>Sistema y diagnóstico</h3>
                  <p>Exporta reportes sanitizados sin claves privadas y consulta atajos globales.</p>
                </div>

                <div className="settings-rows">
                  {showDiagnostics && (
                    <div className="settings-row settings-diag-card">
                      <div className="settings-row-info">
                        <div className="settings-row-label">Exportar diagnóstico sanitizado (.zip)</div>
                        <div className="settings-row-desc">
                          Empaqueta info del sistema, telemetría, ajustes UI y últimos logs
                          redactando automáticamente API keys, tokens y rutas de usuario.
                        </div>
                      </div>
                      <button
                        type="button"
                        className="btn-secondary settings-diag-btn"
                        disabled={diagState === 'loading'}
                        onClick={() => void handleDownloadDiagnostics()}
                      >
                        {diagState === 'loading' ? (
                          <>
                            <Loader2 size={13} className="spin" />
                            <span>Generando...</span>
                          </>
                        ) : diagState === 'done' ? (
                          <>
                            <Check size={13} />
                            <span>Descargado</span>
                          </>
                        ) : diagState === 'error' ? (
                          <span>Error al exportar</span>
                        ) : (
                          <>
                            <Download size={13} />
                            <span>Exportar .zip</span>
                          </>
                        )}
                      </button>
                    </div>
                  )}

                  {showConfigPath && (
                    <div className="settings-row">
                      <div className="settings-row-info">
                        <div className="settings-row-label">Archivo de configuración</div>
                        <div className="settings-row-desc">
                          <code>{settingsPath || 'config/ui_settings.json'}</code>
                        </div>
                      </div>
                      <button
                        type="button"
                        className="btn-secondary settings-diag-btn"
                        onClick={async () => {
                          const ok = await copyTextToClipboard(settingsPath || 'config/ui_settings.json');
                          if (ok) {
                            setCopiedPath(true);
                            window.setTimeout(() => setCopiedPath(false), 1500);
                          }
                        }}
                      >
                        {copiedPath ? <Check size={13} /> : <Copy size={13} />}
                        <span>{copiedPath ? 'Copiado' : 'Copiar ruta'}</span>
                      </button>
                    </div>
                  )}

                  {showGlobalShortcuts && (
                    <>
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Chat</div>
                          <div className="settings-row-desc">
                            Ctrl+F busca dentro del chat · / abre comandos rápidos · @ menciona archivos.
                          </div>
                        </div>
                      </div>
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Modales y paneles</div>
                          <div className="settings-row-desc">
                            Escape cierra configuración, gestor de modelos, inspector de contexto y Quick Open.
                          </div>
                        </div>
                      </div>
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Árbol de archivos</div>
                          <div className="settings-row-desc">
                            F2 renombra la entrada seleccionada · Supr la elimina.
                          </div>
                        </div>
                      </div>
                      <div className="settings-row">
                        <div className="settings-row-info">
                          <div className="settings-row-label">Panel de Servicios (PowerShell)</div>
                          <div className="settings-row-desc">
                            Tecla E alterna entre motores · V cambia visión · D activa/desactiva DFlash.
                          </div>
                        </div>
                      </div>
                    </>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>

        <div className="settings-modal-footer">
          <div className="settings-footer-path">
            <FileJson size={13} style={{ color: 'var(--emerald)', flexShrink: 0 }} />
            <code title={settingsPath || 'config/ui_settings.json'}>
              {settingsPath || 'config/ui_settings.json'}
            </code>
            <button
              type="button"
              className="btn-icon-subtle"
              title="Copiar ruta del archivo de configuración"
              onClick={async () => {
                const ok = await copyTextToClipboard(settingsPath || 'config/ui_settings.json');
                if (ok) {
                  setCopiedPath(true);
                  window.setTimeout(() => setCopiedPath(false), 1500);
                }
              }}
            >
              {copiedPath ? <Check size={12} style={{ color: 'var(--emerald)' }} /> : <Copy size={12} />}
            </button>
          </div>
          <button type="button" className="btn-secondary settings-done-btn" onClick={onClose}>
            Listo
          </button>
        </div>
      </div>
    </div>
  );
}
