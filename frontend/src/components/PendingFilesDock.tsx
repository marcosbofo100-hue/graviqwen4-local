import { memo, useMemo, useState } from 'react';
import { Check, ChevronDown, ChevronUp, FileDiff, X } from 'lucide-react';
import type { DiffProposal } from '../types';

interface PendingFilesDockProps {
  diffs: DiffProposal[];
  projectRootPath?: string | null;
  onReviewFiles: (decision: 'accept' | 'reject', relPath?: string) => Promise<void>;
  onOpenFile?: (relPath: string, diffText?: string) => void;
}

interface GroupedPendingFile {
  relPath: string;
  added: number;
  removed: number;
  existedBefore: boolean;
  diffTexts: string[];
}

function countDiffLines(diffText: string): { added: number; removed: number } {
  let added = 0;
  let removed = 0;
  for (const line of diffText.split('\n')) {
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
  onReviewFiles,
  onOpenFile,
}: PendingFilesDockProps) {
  const [expanded, setExpanded] = useState(true);
  const [busyTarget, setBusyTarget] = useState<string | null>(null);

  const groups = useMemo(() => {
    const unreviewed = diffs
      .filter((d) => d.status !== 'rejected' && d.status !== 'reverted' && (d.review_status === 'unreviewed' || d.status === 'pending'))
      .slice()
      .reverse();

    const byPath = new Map<string, GroupedPendingFile>();
    for (const d of unreviewed) {
      const counts = countDiffLines(d.diff_text);
      const existing = byPath.get(d.rel_path);
      if (!existing) {
        byPath.set(d.rel_path, {
          relPath: d.rel_path,
          added: counts.added,
          removed: counts.removed,
          existedBefore: d.existed_before,
          diffTexts: [d.diff_text],
        });
      } else {
        existing.added += counts.added;
        existing.removed += counts.removed;
        existing.diffTexts.push(d.diff_text);
      }
    }
    return Array.from(byPath.values());
  }, [diffs]);

  if (groups.length === 0) return null;

  async function triggerReview(decision: 'accept' | 'reject', relPath?: string) {
    const key = relPath ?? '__all__';
    setBusyTarget(key);
    try {
      await onReviewFiles(decision, relPath);
    } finally {
      setBusyTarget(null);
    }
  }

  return (
    <div className="pending-files-dock" role="region" aria-label="Archivos con cambios pendientes de revision">
      <div className="pending-files-card">
        <div className={`ag-collapse ${expanded ? 'is-open' : ''}`}>
          <div className="ag-collapse-inner">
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
              {groups.length} {groups.length === 1 ? 'Archivo con cambios' : 'Archivos con cambios'}
            </span>
            {expanded ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
          </button>

          <div className="pending-files-actions">
            <button
              type="button"
              className="pending-files-reject-btn"
              disabled={busyTarget !== null}
              onClick={() => void triggerReview('reject')}
            >
              {busyTarget === '__all__' ? 'Procesando...' : 'Rechazar todo'}
            </button>
            <button
              type="button"
              className="pending-files-accept-btn"
              disabled={busyTarget !== null}
              onClick={() => void triggerReview('accept')}
            >
              Aceptar todo
            </button>
          </div>
        </div>
      </div>
    </div>
  );
});
