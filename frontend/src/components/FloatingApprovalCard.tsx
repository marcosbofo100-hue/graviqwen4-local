import { memo, useState } from 'react';
import {
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  FileDiff,
  ShieldCheck,
  Terminal,
  X,
} from 'lucide-react';
import { UnifiedDiffView } from './UnifiedDiffView';
import type { CommandApproval, DecisionType, DiffProposal } from '../types';

interface FloatingApprovalCardProps {
  pendingCommands: CommandApproval[];
  pendingDiffs: DiffProposal[];
  onDecideCommand: (approvalId: string, decision: DecisionType, alwaysAllowPrefix?: string) => Promise<void>;
  onDecideDiff: (diffId: string, decision: DecisionType) => Promise<void>;
}

type PendingItem =
  | { kind: 'command'; item: CommandApproval }
  | { kind: 'diff'; item: DiffProposal };

// Fase 1: memoizado para evitar re-renders del dock de aprobaciones flotante.
export const FloatingApprovalCard = memo(function FloatingApprovalCard({
  pendingCommands,
  pendingDiffs,
  onDecideCommand,
  onDecideDiff,
}: FloatingApprovalCardProps) {
  const [cursor, setCursor] = useState(0);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [showDiff, setShowDiff] = useState(true);

  const items: PendingItem[] = [
    ...pendingCommands.map((item) => ({ kind: 'command' as const, item })),
    ...pendingDiffs.map((item) => ({ kind: 'diff' as const, item })),
  ];

  if (items.length === 0) return null;

  const safeIdx = Math.min(cursor, items.length - 1);
  const current = items[safeIdx];

  async function runAction(id: string, fn: () => Promise<void>) {
    setBusyId(id);
    try {
      await fn();
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="floating-approval-dock" role="region" aria-label="Aprobacion pendiente">
      <div className="floating-approval-card">
        {current.kind === 'command' ? (
          <>
            <div className="floating-approval-header">
              <span className="floating-approval-title">
                <Terminal size={14} style={{ color: 'var(--amber)', flexShrink: 0 }} />
                <span>Ejecutar comando?</span>
                <span className="pill" style={{ padding: '1px 6px', fontSize: '10.5px' }}>
                  {current.item.cwd_rel}
                </span>
                {current.item.risk_reason && (
                  <span
                    className={`approval-risk-badge ${
                      current.item.risk_level === 'destructive'
                        ? 'risk-destructive'
                        : current.item.risk_level === 'outside_project'
                          ? 'risk-outside'
                          : current.item.risk_level === 'system_global'
                            ? 'risk-system-global'
                            : 'risk-sensitive'
                    }`}
                    title={current.item.risk_level ?? undefined}
                  >
                    {current.item.risk_reason}
                  </span>
                )}
              </span>

              <div className="floating-approval-nav">
                {items.length > 1 && (
                  <div className="floating-approval-pager">
                    <button
                      type="button"
                      className="btn-icon-subtle"
                      onClick={() => setCursor((safeIdx - 1 + items.length) % items.length)}
                      aria-label="Anterior pendiente"
                    >
                      <ChevronLeft size={13} />
                    </button>
                    <span>
                      {safeIdx + 1}/{items.length}
                    </span>
                    <button
                      type="button"
                      className="btn-icon-subtle"
                      onClick={() => setCursor((safeIdx + 1) % items.length)}
                      aria-label="Siguiente pendiente"
                    >
                      <ChevronRight size={13} />
                    </button>
                  </div>
                )}
              </div>
            </div>

            {current.item.summary ? (
              <div className="floating-approval-summary" title={current.item.summary}>
                {current.item.summary}
              </div>
            ) : null}
            <div className="floating-approval-cmd">{current.item.command}</div>

            <div className="floating-approval-actions">
              <button
                type="button"
                className="btn-danger"
                style={{ padding: '4px 10px', fontSize: '12px' }}
                disabled={busyId === current.item.id}
                onClick={() =>
                  void runAction(current.item.id, () => onDecideCommand(current.item.id, 'reject'))
                }
              >
                <X size={13} />
                <span>Rechazar</span>
              </button>
              {current.item.suggested_prefix &&
                current.item.risk_level !== 'destructive' &&
                current.item.risk_level !== 'outside_project' &&
                current.item.risk_level !== 'system_global' && (
                  <button
                    type="button"
                    className="btn-allow-prefix"
                    style={{ padding: '4px 10px', fontSize: '12px' }}
                    disabled={busyId === current.item.id}
                    title={`Recordar y auto-aprobar comandos que inicien con "${current.item.suggested_prefix}"`}
                    onClick={() =>
                      void runAction(current.item.id, () =>
                        onDecideCommand(
                          current.item.id,
                          'approve',
                          current.item.suggested_prefix ?? undefined,
                        ),
                      )
                    }
                  >
                    <ShieldCheck size={13} />
                    <span>Siempre: {current.item.suggested_prefix}</span>
                  </button>
                )}
              <button
                type="button"
                className="btn-success"
                style={{ padding: '4px 11px', fontSize: '12px' }}
                disabled={busyId === current.item.id}
                onClick={() =>
                  void runAction(current.item.id, () => onDecideCommand(current.item.id, 'approve'))
                }
              >
                <Check size={13} />
                <span>{busyId === current.item.id ? 'Ejecutando...' : 'Ejecutar'}</span>
              </button>
            </div>
          </>
        ) : (
          <>
            <div className="floating-approval-header">
              <span className="floating-approval-title" title={current.item.rel_path}>
                <FileDiff size={14} style={{ color: 'var(--amber)', flexShrink: 0 }} />
                <span className="action-card-title-text">
                  Cambio en {current.item.rel_path}
                </span>
              </span>

              <div className="floating-approval-nav">
                <button
                  type="button"
                  className="btn-icon-subtle"
                  onClick={() => setShowDiff((v) => !v)}
                  title={showDiff ? 'Ocultar diff' : 'Mostrar diff'}
                >
                  {showDiff ? <ChevronDown size={14} /> : <ChevronUp size={14} />}
                </button>
                {items.length > 1 && (
                  <div className="floating-approval-pager">
                    <button
                      type="button"
                      className="btn-icon-subtle"
                      onClick={() => setCursor((safeIdx - 1 + items.length) % items.length)}
                      aria-label="Anterior pendiente"
                    >
                      <ChevronLeft size={13} />
                    </button>
                    <span>
                      {safeIdx + 1}/{items.length}
                    </span>
                    <button
                      type="button"
                      className="btn-icon-subtle"
                      onClick={() => setCursor((safeIdx + 1) % items.length)}
                      aria-label="Siguiente pendiente"
                    >
                      <ChevronRight size={13} />
                    </button>
                  </div>
                )}
              </div>
            </div>

            {showDiff && (
              <div className="floating-approval-diff">
                <UnifiedDiffView diffText={current.item.diff_text} />
              </div>
            )}

            <div className="floating-approval-actions">
              <button
                type="button"
                className="btn-danger"
                style={{ padding: '4px 10px', fontSize: '12px' }}
                disabled={busyId === current.item.id}
                onClick={() =>
                  void runAction(current.item.id, () => onDecideDiff(current.item.id, 'reject'))
                }
              >
                <X size={13} />
                <span>Descartar</span>
              </button>
              <button
                type="button"
                className="btn-success"
                style={{ padding: '4px 11px', fontSize: '12px' }}
                disabled={busyId === current.item.id}
                onClick={() =>
                  void runAction(current.item.id, () => onDecideDiff(current.item.id, 'approve'))
                }
              >
                <Check size={13} />
                <span>{busyId === current.item.id ? 'Aplicando...' : 'Aplicar diff'}</span>
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
});
