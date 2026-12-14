import { memo, useEffect, useMemo, useRef, useState } from 'react';
import {
  Check,
  Copy,
  Eye,
  FileDiff,
  RotateCcw,
  Terminal,
  X,
} from 'lucide-react';
import { copyTextToClipboard, MarkdownView } from './MarkdownView';
import { UnifiedDiffView } from './UnifiedDiffView';
import type {
  CommandApproval,
  DecisionType,
  DiffProposal,
  ViewerTarget,
} from '../types';

export type RightPanelTab = 'actions' | 'viewer';

interface ContextPanelProps {
  activeTab: RightPanelTab;
  onChangeTab: (tab: RightPanelTab) => void;
  diffs: DiffProposal[];
  commands: CommandApproval[];
  viewer: ViewerTarget;
  onOpenFile: (path: string, line?: number) => void;
  onDecideDiff: (diffId: string, decision: DecisionType) => Promise<void>;
  onRevertDiff: (diffId: string) => Promise<void>;
  onDecideCommand: (approvalId: string, decision: DecisionType, alwaysAllowPrefix?: string) => Promise<void>;
}

const CopyMiniButton = memo(function CopyMiniButton({ text, label = 'Copiar' }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="btn-secondary"
      style={{ padding: '2px 7px', fontSize: '11px', flexShrink: 0 }}
      onClick={async () => {
        const ok = await copyTextToClipboard(text);
        if (ok) {
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1600);
        }
      }}
      title="Copiar al portapapeles"
    >
      {copied ? <Check size={11} style={{ color: 'var(--emerald)' }} /> : <Copy size={11} />}
      <span>{copied ? 'Copiado' : label}</span>
    </button>
  );
});

const FileCodeViewer = memo(function FileCodeViewer({
  path,
  content,
  line,
}: {
  path: string;
  content: string;
  line?: number;
}) {
  const highlightRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (line && highlightRef.current) {
      highlightRef.current.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }
  }, [path, line, content]);

  const lines = content.split('\n');
  return (
    <div className="code-viewer-lines">
      {lines.map((ln, idx) => {
        const lineNum = idx + 1;
        const isTarget = line === lineNum;
        return (
          <div
            key={lineNum}
            ref={isTarget ? highlightRef : undefined}
            className={`code-viewer-line ${isTarget ? 'highlight' : ''}`}
          >
            <span className="code-line-no">{lineNum}</span>
            <span className="code-line-text">{ln || ' '}</span>
          </div>
        );
      })}
    </div>
  );
});

export const ContextPanel = memo(function ContextPanel({
  activeTab,
  onChangeTab,
  diffs,
  commands,
  viewer,
  onOpenFile,
  onDecideDiff,
  onRevertDiff,
  onDecideCommand,
}: ContextPanelProps) {
  const [busyIds, setBusyIds] = useState<Record<string, boolean>>({});

  async function runBusy(id: string, fn: () => Promise<void>) {
    setBusyIds((prev) => ({ ...prev, [id]: true }));
    try {
      await fn();
    } finally {
      setBusyIds((prev) => {
        const copy = { ...prev };
        delete copy[id];
        return copy;
      });
    }
  }

  const pendingCommands = useMemo(() => commands.filter((c) => c.status === 'pending'), [commands]);
  const historyCommands = useMemo(() => commands.filter((c) => c.status !== 'pending'), [commands]);
  const pendingDiffs = useMemo(() => diffs.filter((d) => d.status === 'pending'), [diffs]);
  const historyDiffs = useMemo(() => diffs.filter((d) => d.status !== 'pending'), [diffs]);
  const pendingTotal = pendingCommands.length + pendingDiffs.length;

  return (
    <aside className="context-panel" aria-label="Panel contextual de aprobaciones y visor">
      <div className="tab-strip" role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'actions'}
          className={activeTab === 'actions' ? 'active' : ''}
          onClick={() => onChangeTab('actions')}
        >
          <FileDiff size={13} />
          <span>Aprobaciones y Diffs</span>
          {pendingTotal > 0 && <span className="badge-count">{pendingTotal}</span>}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'viewer'}
          className={activeTab === 'viewer' ? 'active' : ''}
          onClick={() => onChangeTab('viewer')}
        >
          <Eye size={13} />
          <span>Visor</span>
        </button>
      </div>

      {activeTab === 'actions' && (
        <div className="panel-scroll">
          {pendingCommands.length === 0 &&
            pendingDiffs.length === 0 &&
            historyDiffs.length === 0 &&
            historyCommands.length === 0 && (
              <p style={{ color: 'var(--text-muted)', fontSize: '12.5px', padding: '8px' }}>
                Aqui apareceran los diffs propuestos, comandos PowerShell pendientes de aprobacion y
                su historial de ejecucion.
              </p>
            )}

          {pendingCommands.map((cmd) => (
            <div key={cmd.id} className="action-card pending">
              <div className="action-card-header">
                <span className="action-card-title" style={{ color: '#fcd34d' }}>
                  <Terminal size={14} style={{ flexShrink: 0 }} />
                  <span className="action-card-title-text">Aprobar comando PowerShell</span>
                </span>
                <div className="action-card-actions">
                  <span className="pill" title={cmd.cwd_rel}>
                    {cmd.cwd_rel}
                  </span>
                  <CopyMiniButton text={cmd.command} label="" />
                </div>
              </div>
              <div className="mono-block">{cmd.command}</div>
              <div style={{ display: 'flex', gap: '8px', justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  className="btn-danger"
                  disabled={Boolean(busyIds[cmd.id])}
                  onClick={() => void runBusy(cmd.id, () => onDecideCommand(cmd.id, 'reject'))}
                >
                  <X size={13} />
                  <span>Rechazar</span>
                </button>
                <button
                  type="button"
                  className="btn-success"
                  disabled={Boolean(busyIds[cmd.id])}
                  onClick={() => void runBusy(cmd.id, () => onDecideCommand(cmd.id, 'approve'))}
                >
                  <Check size={13} />
                  <span>{busyIds[cmd.id] ? 'Ejecutando...' : 'Ejecutar'}</span>
                </button>
              </div>
            </div>
          ))}

          {pendingDiffs.map((diff) => (
            <div key={diff.id} className="action-card pending">
              <div className="action-card-header">
                <span className="action-card-title" style={{ color: '#fcd34d' }} title={diff.rel_path}>
                  <FileDiff size={14} style={{ flexShrink: 0 }} />
                  <span className="action-card-title-text">{diff.rel_path}</span>
                </span>
                <div className="action-card-actions">
                  <span className="pill">pendiente</span>
                </div>
              </div>
              <UnifiedDiffView diffText={diff.diff_text} />
              <div style={{ display: 'flex', gap: '8px', justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  className="btn-danger"
                  disabled={Boolean(busyIds[diff.id])}
                  onClick={() => void runBusy(diff.id, () => onDecideDiff(diff.id, 'reject'))}
                >
                  <X size={13} />
                  <span>Descartar</span>
                </button>
                <button
                  type="button"
                  className="btn-success"
                  disabled={Boolean(busyIds[diff.id])}
                  onClick={() => void runBusy(diff.id, () => onDecideDiff(diff.id, 'approve'))}
                >
                  <Check size={13} />
                  <span>{busyIds[diff.id] ? 'Aplicando...' : 'Aplicar diff'}</span>
                </button>
              </div>
            </div>
          ))}

          {historyDiffs.map((diff) => (
            <div key={diff.id} className="action-card">
              <div className="action-card-header">
                <span className="action-card-title" title={diff.rel_path}>
                  <FileDiff size={14} style={{ color: 'var(--accent)', flexShrink: 0 }} />
                  <span className="action-card-title-text">{diff.rel_path}</span>
                </span>
                <div className="action-card-actions">
                  <span
                    className={`pill ${
                      diff.status === 'approved'
                        ? 'online'
                        : diff.status === 'rejected'
                          ? 'offline'
                          : ''
                    }`}
                  >
                    {diff.status}
                  </span>
                  {diff.status === 'approved' && (
                    <button
                      type="button"
                      className="btn-secondary"
                      style={{ padding: '3px 7px', fontSize: '11.5px', flexShrink: 0 }}
                      onClick={() => onRevertDiff(diff.id)}
                    >
                      <RotateCcw size={12} />
                      <span>Revertir</span>
                    </button>
                  )}
                </div>
              </div>
              <UnifiedDiffView diffText={diff.diff_text} />
            </div>
          ))}

          {historyCommands.map((cmd) => (
            <div key={cmd.id} className="action-card">
              <div className="action-card-header">
                <span className="action-card-title" title={cmd.command}>
                  <Terminal size={13} style={{ color: 'var(--text-secondary)', flexShrink: 0 }} />
                  <span
                    className="action-card-title-text"
                    style={{ fontFamily: 'var(--font-mono)', fontSize: '12px' }}
                  >
                    {cmd.command}
                  </span>
                </span>
                <div className="action-card-actions">
                  <CopyMiniButton text={cmd.command} label="" />
                  <span
                    className={`pill ${
                      cmd.exit_code === 0 ? 'online' : cmd.status === 'rejected' || (cmd.exit_code ?? 0) !== 0 ? 'offline' : ''
                    }`}
                  >
                    {cmd.status === 'executed'
                      ? `exit ${cmd.exit_code}`
                      : cmd.status === 'approved'
                        ? 'ejecutando...'
                        : cmd.status}
                  </span>
                </div>
              </div>
              {(cmd.stdout || cmd.stderr) && (
                <div className="mono-block">
                  {cmd.stdout}
                  {cmd.stderr ? `\n[stderr]\n${cmd.stderr}` : ''}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {activeTab === 'viewer' && (
        <div className="panel-scroll">
          {!viewer ? (
            <p style={{ color: 'var(--text-muted)', fontSize: '12.5px', padding: '8px' }}>
              Haz clic en cualquier archivo del explorador, en una referencia del chat o en un plan
              guardado para visualizarlo aqui.
            </p>
          ) : viewer.kind === 'file' ? (
            <>
              <div className="action-card-header" style={{ padding: '4px 2px' }}>
                <span
                  className="action-card-title"
                  title={viewer.path}
                  style={{ fontFamily: 'var(--font-mono)', fontSize: '12px' }}
                >
                  <span className="action-card-title-text">{viewer.path}</span>
                  {viewer.line ? <span className="pill">L{viewer.line}</span> : null}
                </span>
                <div className="action-card-actions">
                  <CopyMiniButton text={viewer.content} />
                </div>
              </div>
              <FileCodeViewer path={viewer.path} content={viewer.content} line={viewer.line} />
            </>
          ) : (
            <>
              <div className="action-card-header" style={{ padding: '4px 2px' }}>
                <span className="action-card-title" title={viewer.artifact.title}>
                  <span className="action-card-title-text">{viewer.artifact.title}</span>
                </span>
                <div className="action-card-actions">
                  <span className="pill">{viewer.artifact.filename}</span>
                </div>
              </div>
              <div className="action-card markdown-body">
                <MarkdownView content={viewer.artifact.content} onOpenFile={onOpenFile} />
              </div>
            </>
          )}
        </div>
      )}
    </aside>
  );
});

export default ContextPanel;
