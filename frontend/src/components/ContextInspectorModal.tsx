import { useEffect, useState } from 'react';
import {
  FileCode2,
  Gauge,
  Loader2,
  Lock,
  RefreshCw,
  Scissors,
  X,
} from 'lucide-react';
import type { SessionContextBreakdown } from '../types';

interface ContextInspectorModalProps {
  open: boolean;
  data: SessionContextBreakdown | null;
  loading: boolean;
  compacting: boolean;
  isRunning: boolean;
  errorMsg: string | null;
  onRefresh: () => Promise<void> | void;
  onCompact: (focus: string) => Promise<void> | void;
  onOpenFile: (path: string) => void;
  onClose: () => void;
}

function fmtTok(n: number): string {
  if (n >= 1000) return `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k`;
  return String(n);
}

export function ContextInspectorModal({
  open,
  data,
  loading,
  compacting,
  isRunning,
  errorMsg,
  onRefresh,
  onCompact,
  onOpenFile,
  onClose,
}: ContextInspectorModalProps) {
  const [focus, setFocus] = useState('');

  useEffect(() => {
    if (!open) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

  const ctxMax = Math.max(1, data?.effective_ctx_size ?? 1);
  const thresholdPct = data
    ? Math.min(100, Math.round((data.compaction_threshold / ctxMax) * 100))
    : 75;
  const rows = data
    ? [
        { label: 'Sistema y reglas', tokens: data.system_tokens, color: '#60a5fa' },
        { label: 'Resumen compactado', tokens: data.compacted_summary_tokens, color: '#c4b5fd' },
        { label: 'Conversación', tokens: data.conversation_tokens, color: '#34d399' },
        {
          label:
            data.prunable_tool_count > 0
              ? `Salidas de herramientas (${data.prunable_tool_count} podables ≈ ${fmtTok(data.prunable_tool_tokens)})`
              : 'Salidas de herramientas',
          tokens: data.tool_outputs_tokens,
          color: '#fbbf24',
        },
        { label: 'Imágenes / PDFs', tokens: data.media_tokens, color: '#f472b6' },
        { label: 'Esquemas de tools', tokens: data.tool_schemas_tokens, color: '#94a3b8' },
      ]
    : [];

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Inspector de contexto"
      onMouseDown={(ev) => {
        if (ev.target === ev.currentTarget) onClose();
      }}
    >
      <div className="modal-card ctx-inspector-card">
        <div className="modal-header">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <Gauge size={16} style={{ color: 'var(--accent)' }} />
            <h3 style={{ margin: 0, fontSize: 14 }}>Contexto de la sesión (/context)</h3>
            {data?.kv_prefix_frozen && (
              <span className="ctx-kv-badge" title="El system prefix está congelado para maximizar el reuso del KV Cache en Basalt">
                <Lock size={10} />
                <span>KV Prefix congelado</span>
              </span>
            )}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <button
              type="button"
              className="btn-icon-subtle"
              onClick={() => void onRefresh()}
              disabled={loading}
              title="Actualizar desglose"
              aria-label="Actualizar desglose"
            >
              <RefreshCw size={14} className={loading ? 'spin' : ''} />
            </button>
            <button
              type="button"
              className="btn-icon-subtle"
              onClick={onClose}
              aria-label="Cerrar"
            >
              <X size={15} />
            </button>
          </div>
        </div>

        <div className="ctx-inspector-body">
          {errorMsg && <div className="error-banner">{errorMsg}</div>}

          {loading && !data ? (
            <div className="ctx-inspector-loading">
              <Loader2 size={16} className="spin" />
              <span>Calculando desglose real de tokens...</span>
            </div>
          ) : data ? (
            <>
              <div className="ctx-meter-summary">
                <div>
                  <strong>{data.total_tokens.toLocaleString()}</strong>{' '}
                  <span style={{ color: 'var(--text-muted)' }}>
                    / {data.effective_ctx_size.toLocaleString()} tokens
                  </span>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 }}>
                  <span style={{ color: 'var(--text-muted)' }}>
                    Auto-compacta: {fmtTok(data.compaction_threshold)}
                  </span>
                  <span
                    className={`ctx-pct-pill ${
                      data.usage_pct >= 80
                        ? 'is-high'
                        : data.usage_pct >= 55
                          ? 'is-mid'
                          : 'is-low'
                    }`}
                  >
                    {data.usage_pct.toFixed(1)}%
                  </span>
                </div>
              </div>

              <div className="ctx-meter-track">
                <div
                  className="ctx-meter-fill"
                  style={{ width: `${Math.min(100, Math.max(1, data.usage_pct))}%` }}
                />
                <div
                  className="ctx-meter-marker"
                  style={{ left: `${thresholdPct}%` }}
                  title={`Umbral de compactación automática: ${data.compaction_threshold.toLocaleString()} tokens`}
                />
              </div>

              <div className="ctx-breakdown-list">
                {rows.map((r) => {
                  const pct = Math.min(100, (r.tokens / ctxMax) * 100);
                  return (
                    <div key={r.label} className="ctx-breakdown-row">
                      <div className="ctx-breakdown-label">
                        <span className="ctx-dot" style={{ background: r.color }} />
                        <span>{r.label}</span>
                      </div>
                      <div className="ctx-breakdown-bar">
                        <div
                          className="ctx-breakdown-bar-fill"
                          style={{ width: `${r.tokens > 0 ? Math.max(1, pct) : 0}%`, background: r.color }}
                        />
                      </div>
                      <span className="ctx-breakdown-val">{fmtTok(r.tokens)}</span>
                    </div>
                  );
                })}
              </div>

              {data.active_files.length > 0 && (
                <div className="ctx-files-section">
                  <div className="ctx-section-title">
                    Archivos recientes en foco ({data.active_files.length})
                  </div>
                  <div className="ctx-files-grid">
                    {data.active_files.map((fp) => (
                      <button
                        key={fp}
                        type="button"
                        className="ctx-file-chip"
                        onClick={() => {
                          onOpenFile(fp);
                          onClose();
                        }}
                        title={fp}
                      >
                        <FileCode2 size={12} />
                        <span>{fp}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}

              <form
                className="ctx-compact-form"
                onSubmit={(ev) => {
                  ev.preventDefault();
                  void Promise.resolve(onCompact(focus.trim())).then(() => setFocus(''));
                }}
              >
                <div className="ctx-section-title">Compactación manual dirigida (/compact)</div>
                <div className="ctx-compact-row">
                  <input
                    type="text"
                    className="ctx-compact-input"
                    value={focus}
                    onChange={(ev) => setFocus(ev.target.value)}
                    placeholder="Opcional: qué conservar (ej. esquema API y errores de pytest)"
                    disabled={compacting || isRunning}
                  />
                  <button
                    type="submit"
                    className="btn-primary ctx-compact-btn"
                    disabled={compacting || isRunning || data.message_count <= 2}
                    title={isRunning ? 'Detén la ejecución actual antes de compactar' : 'Compactar historial'}
                  >
                    {compacting ? <Loader2 size={13} className="spin" /> : <Scissors size={13} />}
                    <span>{compacting ? 'Compactando...' : 'Compactar'}</span>
                  </button>
                </div>
              </form>
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}
