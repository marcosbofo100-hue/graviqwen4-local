import { memo, useMemo, useState } from 'react';
import { Check, ChevronDown, ChevronUp, FileDiff, Search, X } from 'lucide-react';
import type { DiffProposal } from '../types';

interface PendingFilesDockProps {
  diffs: DiffProposal[];
  projectRootPath?: string | null;
  latestTurnStartedAt?: string | null;
  onReviewFiles: (decision: 'accept' | 'reject', relPath?: string) => Promise<void>;
  onOpenFile?: (relPath: string, diffText?: string) => void;
  onOpenConsolidatedDiff?: (diffText: string, fileCount: number) => void;
}

interface GroupedPendingFile {
  relPath: string;
  added: number;
  removed: number;
  existedBefore: boolean;
  diffTexts: string[];
  latestCreatedAt: string;
}

function countDiffLines(diffText: string): { added: number; removed: number } {
  let added = 0;
  let removed = 0;
  for (const line of diffText.replace(/\r\n/g, '\n').split('\n')) {
    if (line.startsWith('+') && !line.startsWith('+++')) added += 1;
    else if (line.startsWith('-') && !line.startsWith('---')) removed += 1;
  }
  return { added, removed };
}

function getBasename(relPath: string): string {
  const parts = relPath.split(/[\\/]/);
  return parts[parts.length - 1] ?? relPath;
}

// Fase 1: memoizado para evitar re-renders del dock de archivos pendientes.
export const PendingFilesDock = memo(function PendingFilesDock({
  diffs,
  projectRootPath,
  latestTurnStartedAt = null,
  onReviewFiles,
  onOpenFile,
  onOpenConsolidatedDiff,
}: PendingFilesDockProps) {
  const [expanded, setExpanded] = useState(true);
  const [busyTarget, setBusyTarget] = useState<string | null>(null);
  const [scope, setScope] = useState<'all' | 'turn'>('all');
  const [pathFilter, setPathFilter] = useState('');

  const { allGroups, hasMultiTurn } = useMemo(() => {
    const unreviewed = diffs
      .filter((d) => d.status !== 'rejected' && d.status !== 'reverted' && (d.review_status === 'unreviewed' || d.status === 'pending'))
      .slice()
      .reverse();

    const byPath = new Map<string, GroupedPendingFile>();
    let anyBeforeTurn = false;
    let anyInTurn = false;
    for (const d of unreviewed) {
      const ts = String(d.created_at || '');
      if (latestTurnStartedAt) {
        if (ts >= latestTurnStartedAt) anyInTurn = true;
        else anyBeforeTurn = true;
      }
      const counts = countDiffLines(d.diff_text);
      const existing = byPath.get(d.rel_path);
      if (!existing) {
        byPath.set(d.rel_path, {
          relPath: d.rel_path,
          added: counts.added,
          removed: counts.removed,
          existedBefore: d.existed_before,
          diffTexts: [d.diff_text],
          latestCreatedAt: ts,
        });
      } else {
        existing.added += counts.added;
        existing.removed += counts.removed;
        existing.diffTexts.push(d.diff_text);
        if (ts > existing.latestCreatedAt) existing.latestCreatedAt = ts;
      }
    }
    return {
      allGroups: Array.from(byPath.values()),
      hasMultiTurn: Boolean(latestTurnStartedAt && anyBeforeTurn && anyInTurn),
    };
  }, [diffs, latestTurnStartedAt]);

  const groups = useMemo(() => {
    const scoped =
      scope === 'turn' && latestTurnStartedAt && hasMultiTurn
        ? allGroups.filter((g) => g.latestCreatedAt >= latestTurnStartedAt)
        : allGroups;
    const rawQ = pathFilter.trim().toLowerCase();
    if (!rawQ) return scoped;
    const q = rawQ.startsWith('f:') ? rawQ.slice(2).trim() : rawQ;
    if (!q) return scoped;
    return scoped.filter((g) => g.relPath.toLowerCase().includes(q));
  }, [allGroups, scope, latestTurnStartedAt, hasMultiTurn, pathFilter]);

  if (allGroups.length === 0) return null;

  const isFiltered = groups.length < allGroups.length;

  async function triggerReview(decision: 'accept' | 'reject', relPath?: string) {
    const key = relPath ?? '__all__';
    setBusyTarget(key);
    try {
      if (!relPath && isFiltered) {
        for (const g of groups) {
          await onReviewFiles(decision, g.relPath);
        }
      } else {
        await onReviewFiles(decision, relPath);
      }
    } finally {
      setBusyTarget(null);
    }
  }

  function openConsolidated() {
    if (!onOpenConsolidatedDiff || groups.length === 0) return;
    const sections = groups.map((g) => {
      const joined = g.diffTexts.join('\n').trim();
      if (joined.startsWith('diff --git ')) return joined;
      return `diff --git a/${g.relPath} b/${g.relPath}\n${joined}`;
    });
    onOpenConsolidatedDiff(sections.join('\n\n'), groups.length);
  }

  return (
    <div className="pending-files-dock" role="region" aria-label="Archivos con cambios pendientes de revision">
      <div className="pending-files-card">
        <div className={`ag-collapse ${expanded ? 'is-open' : ''}`}>
          <div className="ag-collapse-inner">
            {(hasMultiTurn || allGroups.length >= 2) && (
              <div className="pending-files-toolbar">
                {hasMultiTurn && (
                  <div className="pending-scope-pills" role="group" aria-label="Ámbito de diffs">
                    <button
                      type="button"
                      className={`pending-scope-btn ${scope === 'all' ? 'active' : ''}`}
                      onClick={() => setScope('all')}
                    >
                      Todos ({allGroups.length})
                    </button>
                    <button
                      type="button"
                      className={`pending-scope-btn ${scope === 'turn' ? 'active' : ''}`}
                      onClick={() => setScope('turn')}
                    >
                      Último turno
                    </button>
                  </div>
                )}
                {allGroups.length >= 2 && (
                  <div className="pending-filter-wrap">
                    <Search size={11} style={{ color: 'var(--text-muted)', flexShrink: 0 }} />
                    <input
                      type="text"
                      className="pending-filter-input"
                      value={pathFilter}
                      onChange={(e) => setPathFilter(e.target.value)}
                      placeholder="f:ruta..."
                      aria-label="Filtrar archivos modificados"
                    />
                    {pathFilter && (
                      <button
                        type="button"
                        className="btn-icon-subtle"
                        onClick={() => setPathFilter('')}
                        aria-label="Limpiar filtro"
                      >
                        <X size={10} />
                      </button>
                    )}
                  </div>
                )}
              </div>
            )}
            <div className="pending-files-list">
              {groups.map((g) => {
                const filename = getBasename(g.relPath);
                const fullPath = projectRootPath
                  ? `${projectRootPath.replace(/[\\/]+$/, '')}\\${g.relPath.replace(/\//g, '\\')}`
                  : g.relPath;
                const isRowBusy = busyTarget === '__all__' || busyTarget === g.relPath;

                return (
                  <div key={g.relPath} className="pending-file-row">
                    <button
                      type="button"
                      className="pending-file-main"
                      onClick={() => onOpenFile?.(g.relPath, g.diffTexts.join('\n\n'))}
                      title={`Ver modificaciones en ${g.relPath}`}
                    >
                      <span
                        className={`pending-file-indicator ${g.existedBefore ? 'modified' : 'added'}`}
                        aria-hidden="true"
                      />
                      <span className="pending-file-stats">
                        <span className="diff-stat-add">+{g.added}</span>{' '}
                        <span className="diff-stat-del">-{g.removed}</span>
                      </span>
                      <span className="pending-file-name">{filename}</span>
                      <span className="pending-file-path">{fullPath}</span>
                    </button>

                    <div className="pending-file-row-actions">
                      <button
                        type="button"
                        className="btn-icon-subtle"
                        disabled={isRowBusy}
                        onClick={() => void triggerReview('reject', g.relPath)}
                        title={`Rechazar y revertir ${filename}`}
                        aria-label={`Rechazar ${filename}`}
                      >
                        <X size={12} />
                      </button>
                      <button
                        type="button"
                        className="btn-icon-subtle"
                        disabled={isRowBusy}
                        onClick={() => void triggerReview('accept', g.relPath)}
                        title={`Aceptar cambios en ${filename}`}
                        aria-label={`Aceptar ${filename}`}
                      >
                        <Check size={12} />
                      </button>
                    </div>
                  </div>
                );
              })}
              {groups.length === 0 && (
                <div className="pending-files-empty">Ningún archivo coincide con "{pathFilter}".</div>
              )}
            </div>
          </div>
        </div>

        <div className="pending-files-bar">
          <button
            type="button"
            className="pending-files-toggle"
            onClick={() => setExpanded((prev) => !prev)}
            aria-expanded={expanded}
          >
            <FileDiff size={13} style={{ color: 'var(--text-secondary)', flexShrink: 0 }} />
            <span>
              {allGroups.length} {allGroups.length === 1 ? 'Archivo con cambios' : 'Archivos con cambios'}
            </span>
            {expanded ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
          </button>

          <div className="pending-files-actions">
            {groups.length >= 2 && onOpenConsolidatedDiff && (
              <button
                type="button"
                className="pending-files-reject-btn"
                onClick={openConsolidated}
                title="Abrir todos los diffs en una sola vista filtrable"
              >
                Ver todos
              </button>
            )}
            <button
              type="button"
              className="pending-files-reject-btn"
              disabled={busyTarget !== null || (isFiltered && groups.length === 0)}
              onClick={() => void triggerReview('reject')}
            >
              {busyTarget === '__all__'
                ? 'Procesando...'
                : isFiltered
                  ? `Rechazar (${groups.length})`
                  : 'Rechazar todo'}
            </button>
            <button
              type="button"
              className="pending-files-accept-btn"
              disabled={busyTarget !== null || (isFiltered && groups.length === 0)}
              onClick={() => void triggerReview('accept')}
            >
              {isFiltered ? `Aceptar (${groups.length})` : 'Aceptar todo'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
});
