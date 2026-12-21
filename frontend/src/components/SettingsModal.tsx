import { useEffect, useState } from 'react';
import {
  Check,
  Copy,
  FileJson,
  Keyboard,
  Mic,
  Palette,
  RefreshCw,
  Settings,
  Shield,
  ShieldCheck,
  Sparkles,
  Terminal,
  Trash2,
  Volume2,
  X,
  Zap,
} from 'lucide-react';
import { copyTextToClipboard } from './MarkdownView';
import { DEFAULT_EDITOR_SHORTCUTS, formatShortcut } from './EditorPane';
import type {
  AgentMode,
  CommandPolicy,
  DictationLanguage,
  QualityProfile,
  ReasoningEffort,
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

type SettingsTabId = 'agent' | 'security' | 'appearance' | 'media' | 'atajos';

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
  const [activeTab, setActiveTab] = useState<SettingsTabId>('agent');
  const [savedNotice, setSavedNotice] = useState(false);
  const [copiedPath, setCopiedPath] = useState(false);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const activeQuality: QualityProfile = settings.quality_profile ?? 'max_quality';
  const prefixes = settings.allowed_command_prefixes ?? [];

  async function applyUpdate(updates: Partial<UiSettings>) {
    await onUpdateSettings(updates);
    setSavedNotice(true);
    window.setTimeout(() => setSavedNotice(false), 1600);
  }

  const [recordingAction, setRecordingAction] = useState<string | null>(null);
  const [shortcutConflict, setShortcutConflict] = useState<string | null>(null);

  // Grabación de combinaciones de teclas para la pestaña de atajos.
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

  const navItems: Array<{
    id: SettingsTabId;
    label: string;
    icon: typeof Shield;
    badge?: string | number;
  }> = [
    {
      id: 'agent',
      label: 'Agente y Calidad',
      icon: Sparkles,
      badge: activeQuality === 'max_quality' ? 'Máx' : undefined,
    },
    {
      id: 'security',
      label: 'Seguridad y Comandos',
      icon: Terminal,
      badge: prefixes.length > 0 ? prefixes.length : undefined,
    },
    { id: 'appearance', label: 'Apariencia y Sonido', icon: Palette },
    { id: 'media', label: 'Multimedia y Voz', icon: Mic },
    { id: 'atajos', label: 'Atajos de teclado', icon: Keyboard },
  ];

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
                Preferencias persistentes del agente, calidad de resolución e interfaz local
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
            {navItems.map((item) => {
              const Icon = item.icon;
              const isActive = activeTab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  className={`settings-nav-item ${isActive ? 'active' : ''}`}
                  onClick={() => setActiveTab(item.id)}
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
            {activeTab === 'agent' && (
              <div className="settings-panel">
                <div className="settings-panel-head">
                  <h3>Perfil de calidad y razonamiento</h3>
                  <p>
                    Controla el rigor con el que {modelName} resuelve, verifica y audita tus cambios de
                    código.
                  </p>
                </div>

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
                      Ideal con Basalt (~300 tok/s). Prioriza resultados sin bugs aunque sume ~5–10 s
                      al editar código.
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

                <div className="settings-rows">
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

                  <div className="settings-row">
                    <div className="settings-row-info">
                      <div className="settings-row-label">Nivel de pensamiento por defecto</div>
                      <div className="settings-row-desc">
                        En Auto el sistema mantiene afinidad KV-cache; con Máxima calidad activo,
                        Auto eleva a High automáticamente.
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
                </div>
              </div>
            )}

            {activeTab === 'security' && (
              <div className="settings-panel">
                <div className="settings-panel-head">
                  <h3>Seguridad, archivos y terminal</h3>
                  <p>
                    Configura cuándo el agente puede aplicar diffs o ejecutar comandos en PowerShell
                    sin confirmación manual.
                  </p>
                </div>

                <div className="settings-rows">
                  <div className="settings-row">
                    <div className="settings-row-info">
                      <div className="settings-row-label">Política de cambios en archivos</div>
                      <div className="settings-row-desc">
                        Estilo Antigravity aplica ediciones directo y permite Aceptar/Rechazar todo
                        después con respaldo reversible.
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

                  <div className="settings-row">
                    <div className="settings-row-info">
                      <div className="settings-row-label">Política de aprobación de comandos</div>
                      <div className="settings-row-desc">
                        Auto-ejecuta inspección y tests dentro del proyecto; pide confirmación en
                        acciones destructivas, externas o cambios del sistema.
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
                      <option value="smart">Inteligente (Estilo Antigravity)</option>
                      <option value="strict">Estricto (solo lectura básica)</option>
                      <option value="workspace_auto">Auto en proyecto (solo destructivos/externos)</option>
                    </select>
                  </div>

                  <div className="settings-row">
                    <div className="settings-row-info">
                      <div className="settings-row-label">Auto-Yield automático de GPU en comandos</div>
                      <div className="settings-row-desc">
                        Descarga y recarga el LLM automáticamente si un comando del agente usa IA
                        local (ComfyUI, PyTorch, vídeo). Desactivado por defecto para evitar falsos
                        positivos y conservar tu KV cache; el botón manual «Liberar GPU» y el Broker
                        siguen activos siempre.
                      </div>
                    </div>
                    <SettingSwitch
                      checked={Boolean(settings.auto_yield_gpu)}
                      onChange={(next) => void applyUpdate({ auto_yield_gpu: next })}
                      label="Auto-Yield automático de GPU en comandos"
                    />
                  </div>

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
                </div>
              </div>
            )}

            {activeTab === 'appearance' && (
              <div className="settings-panel">
                <div className="settings-panel-head">
                  <h3>Tema visual y retroalimentación</h3>
                  <p>Personaliza la paleta del IDE y los avisos discretos al completar turnos.</p>
                </div>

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

                <div className="settings-rows">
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
                </div>
              </div>
            )}

            {activeTab === 'media' && (
              <div className="settings-panel">
                <div className="settings-panel-head">
                  <h3>Visión, imágenes y dictado local</h3>
                  <p>
                    Ajusta la resolución enviada al modelo multimodal y el motor Whisper en CPU para
                    dictado por voz.
                  </p>
                </div>

                <div className="settings-rows">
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

                  <div className="settings-row">
                    <div className="settings-row-info">
                      <div className="settings-row-label">Modelo local de voz (Whisper)</div>
                      <div className="settings-row-desc">
                        Mayor tamaño mejora precisión literal en español y términos técnicos a costa
                        de más RAM.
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

                  <div className="settings-row">
                    <div className="settings-row-info">
                      <div className="settings-row-label">Pulir dictado con {modelName}</div>
                      <div className="settings-row-desc">
                        Al detener el micrófono, {modelName} corrige puntuación, muletillas y nombres
                        técnicos automáticamente.
                      </div>
                    </div>
                    <SettingSwitch
                      checked={settings.auto_refine_voice}
                      label={`Pulir dictado con ${modelName}`}
                      onChange={(next) => void applyUpdate({ auto_refine_voice: next })}
                    />
                  </div>
                </div>
              </div>
            )}

            {activeTab === 'atajos' && (
              <div className="settings-panel">
                <div className="settings-panel-head">
                  <h3>Atajos de teclado</h3>
                  <p>
                    Personaliza las combinaciones del editor y consulta el resto de atajos
                    disponibles en la aplicación.
                  </p>
                </div>

                <div
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    gap: '8px',
                    margin: '4px 0 8px',
                  }}
                >
                  <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--text-secondary)' }}>
                    Editor (personalizables)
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

                <div style={{ fontSize: '12px', fontWeight: 600, color: 'var(--text-secondary)', margin: '14px 0 8px' }}>
                  Otros atajos (solo consulta)
                </div>
                <div className="settings-rows">
                  <div className="settings-row">
                    <div className="settings-row-info">
                      <div className="settings-row-label">Chat</div>
                      <div className="settings-row-desc">
                        Enter envía el mensaje · Shift+Enter inserta un salto de línea.
                      </div>
                    </div>
                  </div>
                  <div className="settings-row">
                    <div className="settings-row-info">
                      <div className="settings-row-label">Modales y paneles</div>
                      <div className="settings-row-desc">
                        Escape cierra el modal de configuraciones, el gestor de modelos y la apertura
                        rápida.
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
                        Tecla E alterna entre los motores Basalt y llama-server.
                      </div>
                    </div>
                  </div>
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
