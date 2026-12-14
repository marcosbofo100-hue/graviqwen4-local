import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Check,
  FileDiff,
  Maximize2,
  Minimize2,
  Plus,
  RotateCcw,
  ShieldCheck,
  Terminal,
  Trash2,
  X,
} from 'lucide-react';
import { copyTextToClipboard } from './MarkdownView';
import { UnifiedDiffView } from './UnifiedDiffView';
import { XtermTerminal, type TerminalShellType } from './XtermTerminal';
import type {
  CommandApproval,
  DecisionType,
  DiffProposal,
  TerminalEntry,
} from '../types';

export type BottomPanelTab = 'terminal' | 'approvals' | 'output';

interface TerminalInstance {
  id: string;
  shell: TerminalShellType;
  cwd: string;
  connected: boolean;
  clearNonce: number;
}

interface TerminalPanelProps {
  activeTab: BottomPanelTab;
  onChangeTab: (tab: BottomPanelTab) => void;
  onClosePanel: () => void;
  projectId: string | null;
  sessionId?: string | null;
  terminalCwd: string;
  openTerminalNonce?: number;
  terminalOpen?: boolean;
  terminalEntries: TerminalEntry[];
  outputLines: string[];
  onClearOutput: () => void;
  diffs: DiffProposal[];
  commands: CommandApproval[];
  onDecideDiff: (diffId: string, decision: DecisionType) => Promise<void>;
  onRevertDiff: (diffId: string) => Promise<void>;
  onDecideCommand: (approvalId: string, decision: DecisionType, alwaysAllowPrefix?: string) => Promise<void>;
}

function CopyMiniButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="btn-secondary"
      style={{ padding: '2px 6px', fontSize: '11px', flexShrink: 0 }}
      onClick={async () => {
        const ok = await copyTextToClipboard(text);
        if (ok) {
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1500);
        }
      }}
      title="Copiar al portapapeles"
    >
      {copied ? <Check size={11} style={{ color: 'var(--emerald)' }} /> : <CopyMiniIcon />}
    </button>
  );
}

function CopyMiniIcon() {
  return (
    <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
      <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
      <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
    </svg>
  );
}

export const TerminalPanel = memo(function TerminalPanel({
  activeTab,
  onChangeTab,
  onClosePanel,
  projectId,
  sessionId = null,
  terminalCwd,
  openTerminalNonce = 0,
  terminalOpen = true,
  terminalEntries,
  outputLines,
  onClearOutput,
  diffs,
  commands,
  onDecideDiff,
  onRevertDiff,
  onDecideCommand,
}: TerminalPanelProps) {
  const [busyIds, setBusyIds] = useState<Record<string, boolean>>({});
  const [maximized, setMaximized] = useState(false);
  const nextIdRef = useRef(2);
  const [terminals, setTerminals] = useState<TerminalInstance[]>([
    { id: 'term-1', shell: 'powershell', cwd: '.', connected: false, clearNonce: 0 },
  ]);
  const [activeTermId, setActiveTermId] = useState('term-1');

  // Reset terminal instances when switching project or scratch session
  useEffect(() => {
    nextIdRef.current = 2;
    setTerminals([
      { id: 'term-1', shell: 'powershell', cwd: '.', connected: false, clearNonce: 0 },
    ]);
    setActiveTermId('term-1');
  }, [projectId, sessionId]);

  // "Abrir en terminal" from Sidebar creates a dedicated terminal rooted at terminalCwd
  const lastOpenNonceRef = useRef(openTerminalNonce);
  useEffect(() => {
    if (openTerminalNonce === lastOpenNonceRef.current) return;
    lastOpenNonceRef.current = openTerminalNonce;
    const newId = `term-${nextIdRef.current++}`;
    setTerminals((prev) => [
      ...prev,
      {
        id: newId,
        shell: 'powershell',
        cwd: terminalCwd || '.',
        connected: false,
        clearNonce: 0,
      },
    ]);
    setActiveTermId(newId);
    onChangeTab('terminal');
  }, [openTerminalNonce, terminalCwd, onChangeTab]);

  const activeTerm = terminals.find((t) => t.id === activeTermId) ?? terminals[0] ?? null;

  const agentHistory = useMemo(() => {
    const out: string[] = [];
    for (const e of terminalEntries) {
      if (e.source === 'agent' && e.command) out.push(e.command);
    }
    for (const c of commands) {
      if (c.command) out.push(c.command);
    }
    return out;
  }, [terminalEntries, commands]);

  const handleStatusChange = useCallback((termId: string, connected: boolean) => {
    setTerminals((prev) =>
      prev.map((t) => (t.id === termId && t.connected !== connected ? { ...t, connected } : t)),
    );
  }, []);

  function addTerminal(shell: TerminalShellType = activeTerm?.shell ?? 'powershell') {
    const newId = `term-${nextIdRef.current++}`;
    setTerminals((prev) => [
      ...prev,
      { id: newId, shell, cwd: '.', connected: false, clearNonce: 0 },
    ]);
    setActiveTermId(newId);
    onChangeTab('terminal');
  }

  function closeTerminal(termId: string) {
    setTerminals((prev) => {
      if (prev.length <= 1) return prev;
      const idx = prev.findIndex((t) => t.id === termId);
      const next = prev.filter((t) => t.id !== termId);
      if (activeTermId === termId) {
        const fallback = next[Math.min(idx, next.length - 1)];
        if (fallback) setActiveTermId(fallback.id);
      }
      return next;
    });
  }

  function changeActiveShell(shell: TerminalShellType) {
    if (!activeTerm) return;
    setTerminals((prev) =>
      prev.map((t) => (t.id === activeTerm.id ? { ...t, shell, connected: false } : t)),
    );
  }

  function clearActiveTerminal() {
    if (!activeTerm) return;
    setTerminals((prev) =>
      prev.map((t) => (t.id === activeTerm.id ? { ...t, clearNonce: t.clearNonce + 1 } : t)),
    );
  }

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

  const pendingCommands = commands.filter((c) => c.status === 'pending');
  const historyCommands = commands.filter((c) => c.status !== 'pending');
  const pendingDiffs = diffs.filter((d) => d.status === 'pending');
  const historyDiffs = diffs.filter((d) => d.status !== 'pending');
  const pendingTotal = pendingCommands.length + pendingDiffs.length;

  return (
    <section
      className={`bottom-panel ${maximized ? 'maximized' : ''}`}
      style={{ display: terminalOpen ? 'flex' : 'none' }}
      aria-label="Terminal y aprobaciones"
    >
      <div className="bottom-panel-header">
        <div className="bottom-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'terminal'}
            className={activeTab === 'terminal' ? 'active' : ''}
            onClick={() => onChangeTab('terminal')}
          >
            <Terminal size={12} />
            <span>Terminal</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'approvals'}
            className={activeTab === 'approvals' ? 'active' : ''}
            onClick={() => onChangeTab('approvals')}
          >
            <FileDiff size={12} />
            <span>Aprobaciones</span>
            {pendingTotal > 0 && <span className="badge-count">{pendingTotal}</span>}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'output'}
            className={activeTab === 'output' ? 'active' : ''}
            onClick={() => onChangeTab('output')}
          >
            <span>Salida</span>
          </button>
        </div>

        <div className="bottom-panel-actions">
          {activeTab === 'terminal' && projectId && activeTerm && (
            <>
              <div className="terminal-instance-tabs">
                {terminals.map((t, idx) => (
                  <div
                    key={t.id}
                    className={`terminal-instance-tab ${t.id === activeTerm.id ? 'active' : ''}`}
                  >
                    <button
                      type="button"
                      className="terminal-instance-btn"
                      onClick={() => setActiveTermId(t.id)}
                      title={`${t.shell}${t.cwd && t.cwd !== '.' ? ` (${t.cwd})` : ''}`}
                    >
                      <span
                        className={`terminal-status-dot ${t.connected ? 'online' : ''}`}
                        aria-hidden="true"
                      />
                      <span>
                        {t.shell === 'cmd' ? 'cmd' : 'ps'}
                        {terminals.length > 1 ? ` ${idx + 1}` : ''}
                      </span>
                    </button>
                    {terminals.length > 1 && (
                      <button
                        type="button"
                        className="terminal-instance-close"
                        onClick={() => closeTerminal(t.id)}
                        aria-label="Cerrar instancia de terminal"
                      >
                        <X size={10} />
                      </button>
                    )}
                  </div>
                ))}
              </div>

              <select
                aria-label="Tipo de shell"
                className="terminal-shell-select"
                value={activeTerm.shell}
                onChange={(e) => changeActiveShell(e.target.value as TerminalShellType)}
                title="Cambiar shell de la terminal activa"
              >
                <option value="powershell">PowerShell</option>
                <option value="cmd">CMD</option>
              </select>

              <button
                type="button"
                className="btn-icon-subtle"
                onClick={() => addTerminal()}
                title="Nueva terminal"
                aria-label="Nueva terminal"
              >
                <Plus size={13} />
              </button>

              <button
                type="button"
                className="btn-icon-subtle"
                onClick={clearActiveTerminal}
                title="Limpiar terminal"
                aria-label="Limpiar terminal"
              >
                <Trash2 size={13} />
              </button>
            </>
          )}

          {activeTab === 'output' && outputLines.length > 0 && (
            <button
              type="button"
              className="btn-icon-subtle"
              onClick={onClearOutput}
              title="Limpiar salida"
              aria-label="Limpiar salida"
            >
              <Trash2 size={13} />
            </button>
          )}

          <button
            type="button"
            className="btn-icon-subtle"
            onClick={() => setMaximized((v) => !v)}
            title={maximized ? 'Restaurar altura del panel' : 'Maximizar panel'}
            aria-label={maximized ? 'Restaurar panel' : 'Maximizar panel'}
          >
            {maximized ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          </button>

          <button
            type="button"
            className="btn-icon-subtle"
            onClick={onClosePanel}
            title="Ocultar panel inferior"
            aria-label="Cerrar terminal"
          >
            <X size={14} />
          </button>
        </div>
      </div>

      <div
        className="terminal-body"
        style={{
          display: activeTab === 'terminal' ? 'flex' : 'none',
          padding: 0,
          overflow: 'hidden',
        }}
      >
        {projectId ? (
          terminals.map((termInst) => {
            const visible = terminalOpen && activeTab === 'terminal' && termInst.id === activeTerm?.id;
            return (
              <div
                key={termInst.id}
                style={{
                  display: termInst.id === activeTerm?.id ? 'flex' : 'none',
                  flex: 1,
                  minHeight: 0,
                  width: '100%',
                }}
              >
                <XtermTerminal
                  projectId={projectId}
                  sessionId={sessionId}
                  shell={termInst.shell}
                  cwd={termInst.cwd}
                  isVisible={visible}
                  clearNonce={termInst.clearNonce}
                  agentHistory={agentHistory}
                  onStatusChange={(ok) => handleStatusChange(termInst.id, ok)}
                />
              </div>
            );
          })
        ) : (
          <div style={{ color: 'var(--text-muted)', fontSize: '12px', padding: '12px' }}>
            Abre una carpeta de proyecto para usar la terminal nativa.
          </div>
        )}
      </div>

      {activeTab === 'approvals' && (
        <div className="panel-scroll">
          {pendingCommands.length === 0 &&
            pendingDiffs.length === 0 &&
            historyDiffs.length === 0 &&
            historyCommands.length === 0 && (
              <p style={{ color: 'var(--text-muted)', fontSize: '12px', padding: '4px 6px' }}>
                Aqui apareceran los diffs propuestos y comandos PowerShell pendientes de aprobacion.
              </p>
            )}

          {pendingCommands.map((cmd) => (
            <div key={cmd.id} className="action-card pending">
              <div className="action-card-header">
                <span className="action-card-title" style={{ color: 'var(--amber)' }}>
                  <Terminal size={13} style={{ flexShrink: 0 }} />
                  <span className="action-card-title-text">Aprobar comando PowerShell</span>
                </span>
                <div className="action-card-actions">
                  {cmd.risk_reason && (
                    <span
                      className={`approval-risk-badge ${
                        cmd.risk_level === 'destructive'
                          ? 'risk-destructive'
                          : cmd.risk_level === 'outside_project'
                            ? 'risk-outside'
                            : cmd.risk_level === 'system_global'
                              ? 'risk-system-global'
                              : 'risk-sensitive'
                      }`}
                    >
                      {cmd.risk_reason}
                    </span>
                  )}
                  <span className="pill" title={cmd.cwd_rel}>
                    {cmd.cwd_rel}
                  </span>
                  <CopyMiniButton text={cmd.command} />
                </div>
              </div>
              {cmd.summary ? (
                <div className="approval-summary-line" title={cmd.summary}>
                  {cmd.summary}
                </div>
              ) : null}
              <div className="mono-block">{cmd.command}</div>
              <div style={{ display: 'flex', gap: '8px', justifyContent: 'flex-end', flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="btn-danger"
                  disabled={Boolean(busyIds[cmd.id])}
                  onClick={() => void runBusy(cmd.id, () => onDecideCommand(cmd.id, 'reject'))}
                >
                  <X size={13} />
                  <span>Rechazar</span>
                </button>
                {cmd.suggested_prefix &&
                  cmd.risk_level !== 'destructive' &&
                  cmd.risk_level !== 'outside_project' &&
                  cmd.risk_level !== 'system_global' && (
                    <button
                      type="button"
                      className="btn-allow-prefix"
                      disabled={Boolean(busyIds[cmd.id])}
                      onClick={() =>
                        void runBusy(cmd.id, () =>
                          onDecideCommand(cmd.id, 'approve', cmd.suggested_prefix ?? undefined),
                        )
                      }
                    >
                      <ShieldCheck size={13} />
                      <span>Siempre: {cmd.suggested_prefix}</span>
                    </button>
                  )}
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
                <span className="action-card-title" style={{ color: 'var(--amber)' }} title={diff.rel_path}>
                  <FileDiff size={13} style={{ flexShrink: 0 }} />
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
                  <FileDiff size={13} style={{ color: 'var(--accent)', flexShrink: 0 }} />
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
                  <CopyMiniButton text={cmd.command} />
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

      {activeTab === 'output' && (
        <div className="terminal-scroll">
          {outputLines.length === 0 ? (
            <div style={{ color: 'var(--text-muted)', fontSize: '12px' }}>
              Sin mensajes de salida registrados en esta sesion.
            </div>
          ) : (
            outputLines.map((line, idx) => (
              <div key={idx} className="output-log-line">
                {line}
              </div>
            ))
          )}
        </div>
      )}
    </section>
  );
});
