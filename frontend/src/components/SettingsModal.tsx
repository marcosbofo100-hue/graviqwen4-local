import { FileJson, Palette, Settings, X } from 'lucide-react';
import type { CommandPolicy, DictationLanguage, ThemeName, UiSettings, WhisperModelName } from '../types';

interface SettingsModalProps {
  open: boolean;
  settings: UiSettings;
  settingsPath: string;
  onUpdateSettings: (updates: Partial<UiSettings>) => Promise<void>;
  onClose: () => void;
}

const THEMES: Array<{ id: ThemeName; name: string; desc: string; swatches: [string, string, string] }> = [
  {
    id: 'antigravity',
    name: 'Antigravity',
    desc: 'Grafito oscuro neutro predeterminado',
    swatches: ['#181818', '#1f1f1f', '#3b82f6'],
  },
  {
    id: 'midnight',
    name: 'Azul Noche',
    desc: 'Azul marino profundo',
    swatches: ['#0b1120', '#0f172a', '#60a5fa'],
  },
  {
    id: 'monokai',
    name: 'Monokai Carbon',
    desc: 'Carbono calido de alto contraste',
    swatches: ['#19181a', '#221f22', '#ffd866'],
  },
  {
    id: 'light',
    name: 'Claro',
    desc: 'Superficie luminosa para dia',
    swatches: ['#f1f5f9', '#ffffff', '#2563eb'],
  },
];

export function SettingsModal({
  open,
  settings,
  settingsPath,
  onUpdateSettings,
  onClose,
}: SettingsModalProps) {
  if (!open) return null;

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Configuracion">
      <div className="modal-card" style={{ maxWidth: '600px', maxHeight: '88vh', overflowY: 'auto' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
          <h2 style={{ margin: 0, fontSize: '16px', display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Settings size={17} style={{ color: 'var(--accent)' }} />
            <span>Configuracion de GraviQwen 4</span>
          </h2>
          <button type="button" className="btn-secondary" onClick={onClose} aria-label="Cerrar">
            <X size={14} />
          </button>
        </div>

        <div className="settings-json-banner">
          <FileJson size={14} style={{ color: 'var(--emerald)', flexShrink: 0 }} />
          <div style={{ minWidth: 0 }}>
            <div style={{ fontSize: '11.5px', color: 'var(--text-secondary)' }}>
              Guardado automaticamente en JSON:
            </div>
            <div
              style={{
                fontFamily: 'var(--font-mono)',
                fontSize: '11.5px',
                color: 'var(--text-primary)',
                wordBreak: 'break-all',
              }}
            >
              {settingsPath || 'config/ui_settings.json'}
            </div>
          </div>
        </div>

        <div className="settings-section">
          <div className="settings-section-title">
            <Palette size={13} />
            <span>Tema visual</span>
          </div>
          <div className="theme-grid">
            {THEMES.map((t) => {
              const active = settings.theme === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  className={`theme-card ${active ? 'active' : ''}`}
                  onClick={() => void onUpdateSettings({ theme: t.id })}
                >
                  <div className="theme-swatches">
                    {t.swatches.map((hex, i) => (
                      <span key={i} className="theme-swatch" style={{ background: hex }} />
                    ))}
                  </div>
                  <div style={{ textAlign: 'left', minWidth: 0 }}>
                    <div style={{ fontWeight: 600, fontSize: '12.5px', color: 'var(--text-primary)' }}>
                      {t.name}
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--text-muted)' }}>{t.desc}</div>
                  </div>
                </button>
              );
            })}
          </div>
        </div>

        <div className="settings-section">
          <div className="settings-section-title">Comportamiento del Agente</div>
          <div className="settings-rows">
            <label className="settings-row">
              <div>
                <div className="settings-row-label">Politica de cambios en archivos</div>
                <div className="settings-row-desc">
                  Estilo Antigravity aplica ediciones directo y permite Aceptar/Rechazar todo despues; solo los comandos piden confirmacion previa.
                </div>
              </div>
              <select
                className="select-compact"
                value={settings.diff_policy}
                onChange={(e) =>
                  void onUpdateSettings({ diff_policy: e.target.value as 'ask' | 'auto' })
                }
              >
                <option value="auto">Aplicar y revisar todo (Antigravity)</option>
                <option value="ask">Preguntar antes de editar</option>
              </select>
            </label>

            <label className="settings-row">
              <div>
                <div className="settings-row-label">Politica de aprobacion de comandos</div>
                <div className="settings-row-desc">
                  Todo lo de dentro del proyecto se auto-ejecuta; solo pregunta para destructivos no versionados con git, cambios globales del sistema (servicios, registro) o rutas externas.
                </div>
              </div>
              <select
                className="select-compact"
                value={settings.command_policy ?? 'smart'}
                onChange={(e) => {
                  const next = e.target.value as CommandPolicy;
                  void onUpdateSettings({
                    command_policy: next,
                    auto_approve_readonly_cmds: true,
                  });
                }}
              >
                <option value="smart">Inteligente (Estilo Antigravity)</option>
                <option value="strict">Estricto (solo lectura basica)</option>
                <option value="workspace_auto">Auto en proyecto (solo destructivos/externos)</option>
              </select>
            </label>

            {(settings.allowed_command_prefixes?.length ?? 0) > 0 && (
              <div className="settings-row" style={{ flexDirection: 'column', alignItems: 'stretch', gap: '6px' }}>
                <div className="settings-row-label">Prefijos de comandos permitidos siempre</div>
                <div className="allowed-prefixes-list">
                  {settings.allowed_command_prefixes.map((pref) => (
                    <span key={pref} className="allowed-prefix-chip">
                      <code>{pref}</code>
                      <button
                        type="button"
                        className="btn-icon-subtle"
                        title={`Revocar permiso para "${pref}"`}
                        onClick={() =>
                          void onUpdateSettings({
                            allowed_command_prefixes: settings.allowed_command_prefixes.filter(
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
              </div>
            )}

            <label className="settings-row">
              <div>
                <div className="settings-row-label">Avisos sonoros</div>
                <div className="settings-row-desc">
                  Reproduce un tono sutil cuando el agente termina o requiere aprobacion.
                </div>
              </div>
              <input
                type="checkbox"
                checked={settings.sound_enabled}
                onChange={(e) => void onUpdateSettings({ sound_enabled: e.target.checked })}
              />
            </label>
          </div>
        </div>

        <div className="settings-section">
          <div className="settings-section-title">Multimedia y Dictado de Voz</div>
          <div className="settings-rows">
            <label className="settings-row">
              <div>
                <div className="settings-row-label">Resolucion original en imagenes</div>
                <div className="settings-row-desc">
                  Desactiva el redimensionado automatico a 1280 px (consume mas tokens de vision).
                </div>
              </div>
              <input
                type="checkbox"
                checked={settings.keep_original_image}
                onChange={(e) =>
                  void onUpdateSettings({ keep_original_image: e.target.checked })
                }
              />
            </label>

            <label className="settings-row">
              <div>
                <div className="settings-row-label">Idioma principal de dictado</div>
                <div className="settings-row-desc">
                  Usado por faster-whisper en local al transcribir tu microfono.
                </div>
              </div>
              <select
                className="select-compact"
                value={settings.dictation_language}
                onChange={(e) =>
                  void onUpdateSettings({
                    dictation_language: e.target.value as DictationLanguage,
                  })
                }
              >
                <option value="es">Espanol (es)</option>
                <option value="en">Ingles (en)</option>
                <option value="auto">Deteccion automatica</option>
              </select>
            </label>

            <label className="settings-row">
              <div>
                <div className="settings-row-label">Modelo local de voz (Whisper)</div>
                <div className="settings-row-desc">
                  Mayor tamano mejora precision literal en espanol/codigo a costa de mas RAM y tiempo.
                </div>
              </div>
              <select
                className="select-compact"
                value={settings.whisper_model}
                onChange={(e) =>
                  void onUpdateSettings({
                    whisper_model: e.target.value as WhisperModelName,
                  })
                }
              >
                <option value="small">small (rapido, ~400 MB)</option>
                <option value="medium">medium (preciso, ~1 GB)</option>
                <option value="large-v3-turbo">large-v3-turbo (maxima calidad, ~1.6 GB)</option>
              </select>
            </label>

            <label className="settings-row">
              <div>
                <div className="settings-row-label">Pulir dictado con Qwen4</div>
                <div className="settings-row-desc">
                  Al detener el microfono, Qwen4 corrige puntuacion, muletillas y nombres tecnicos.
                </div>
              </div>
              <input
                type="checkbox"
                checked={settings.auto_refine_voice}
                onChange={(e) => void onUpdateSettings({ auto_refine_voice: e.target.checked })}
              />
            </label>
          </div>
        </div>
      </div>
    </div>
  );
}
