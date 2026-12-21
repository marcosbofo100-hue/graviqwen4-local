import { memo, useMemo, useState } from 'react';
import {
  ChevronDown,
  ChevronRight,
  ExternalLink,
  FileDiff,
  FileMinus2,
  FilePenLine,
  FilePlus2,
} from 'lucide-react';
import type { DiffProposal } from '../types';
import { UnifiedDiffView } from './UnifiedDiffView';

/**
 * Resumen de archivos modificados durante una tarea (bloque entre mensajes user).
 * Agrupa por archivo con icono de estado (M/A/D), contadores +X -Y,
 * expansion inline del diff y boton para abrir en el visor derecho.
 */

interface TaskSummaryCardProps {
  files: DiffProposal[];
  onFileClick?: (diff: DiffProposal) => void;
  onReviewAll?: () => void;
}

interface DiffStats {
  added: number;
  removed: number;
}

interface GroupedFileDiff {
  relPath: string;
  latest: DiffProposal;
  items: DiffProposal[];
  added: number;
  removed: number;
}

function computeStats(diffText: string): DiffStats {
  let added = 0;
  let removed = 0;
  for (const line of diffText.split('\n')) {
    if (line.startsWith('+') && !line.startsWith('+++')) added += 1;
    else if (line.startsWith('-') && !line.startsWith('---')) removed += 1;
  }
  return { added, removed };
}

type FileKind = 'modified' | 'added' | 'deleted';

function fileKind(group: GroupedFileDiff): FileKind {
  if (!group.items[0]?.existed_before) return 'added';
  return group.added === 0 && group.removed > 0 ? 'deleted' : 'modified';
}

function KindIcon({ kind }: { kind: FileKind }) {
  if (kind === 'added') {
    return <FilePlus2 size={13} style={{ color: 'var(--emerald)', flexShrink: 0 }} />;
  }
  if (kind === 'deleted') {
    return <FileMinus2 size={13} style={{ color: 'var(--rose)', flexShrink: 0 }} />;
  }
  return <FilePenLine size={13} style={{ color: 'var(--amber)', flexShrink: 0 }} />;
}

function basename(relPath: string): string {
  const parts = relPath.split(/[\\/]/);
  return parts[parts.length - 1] ?? relPath;
}

function dirname(relPath: string): string {
  const idx = Math.max(relPath.lastIndexOf('/'), relPath.lastIndexOf('\\'));
  return idx >= 0 ? relPath.slice(0, idx) : '';
}

// Fase 1: memoizado para evitar re-renders de la tarjeta de resumen de tarea.
export const TaskSummaryCard = memo(function TaskSummaryCard({
  files,
  onFileClick,
  onReviewAll,
}: TaskSummaryCardProps) {
  const [cardOpen, setCardOpen] = useState(false);
  const [expandedPath, setExpandedPath] = useState<string | null>(null);

  const hasUnreviewed = useMemo(
    () => files.some((d) => d.status === 'approved' && d.review_status === 'unreviewed'),
    [files],
  );

  const groups = useMemo(() => {
    // Estilo Antigravity: muestra inmediatamente el resumen de archivos modificados del turno
    // con boton Revisar directo a la derecha.
    const accepted = files.filter((d) => d.status === 'approved');
    const byPath = new Map<string, GroupedFileDiff>();
    for (const d of accepted) {
      const stats = computeStats(d.diff_text);
      const existing = byPath.get(d.rel_path);
      if (!existing) {
        byPath.set(d.rel_path, {
          relPath: d.rel_path,
          latest: d,
          items: [d],
          added: stats.added,
          removed: stats.removed,
        });
      } else {
        existing.items.push(d);
        existing.latest = d;
        existing.added += stats.added;
        existing.removed += stats.removed;
      }
    }
    return Array.from(byPath.values());
  }, [files]);

  const totals = useMemo(() => {
    let added = 0;
    let removed = 0;
    for (const g of groups) {
      added += g.added;
      removed += g.removed;
    }
    return { added, removed };
  }, [groups]);

  if (groups.length === 0) return null;

  return (
    <div className="task-summary-card">
      <div className={`task-summary-header ${cardOpen ? 'open' : ''}`}>
        <button
          type="button"
          className="task-summary-toggle"
          onClick={() => setCardOpen((prev) => !prev)}
          aria-expanded={cardOpen}
          title={cardOpen ? 'Contraer archivos modificados' : 'Expandir archivos modificados'}
        >
          <span className="task-summary-count">
            {groups.length} {groups.length === 1 ? 'archivo modificado' : 'archivos modificados'}
          </span>
          <span className="task-summary-stats">
            <span style={{ color: 'var(--emerald)' }}>+{totals.added}</span>{' '}
            <span style={{ color: 'var(--rose)' }}>-{totals.removed}</span>
          </span>
          {cardOpen ? (
            <ChevronDown size={13} style={{ color: 'var(--text-muted)', flexShrink: 0 }} />
          ) : (
            <ChevronRight size={13} style={{ color: 'var(--text-muted)', flexShrink: 0 }} />
          )}
        </button>

        <button
          type="button"
          className={`task-summary-review-btn ${hasUnreviewed ? 'has-pending' : ''}`}
          onClick={() => {
            if (onReviewAll && hasUnreviewed) {
              onReviewAll();
            } else if (onFileClick && groups[0]) {
              onFileClick(groups[0].latest);
            } else {
              setCardOpen((prev) => !prev);
            }
          }}
          title={hasUnreviewed ? 'Revisar cambios del turno' : 'Abrir diff en el visor'}
        >
          <FileDiff size={12} />
          <span>Revisar</span>
        </button>
      </div>

      <div className={`ag-collapse ${cardOpen ? 'is-open' : ''}`}>
        <div className="ag-collapse-inner">
          <div className="task-file-list">
            {groups.map((group) => {
              const kind = fileKind(group);
              const isOpen = expandedPath === group.relPath;
              const dir = dirname(group.relPath);

              return (
                <div key={group.relPath} className="task-file-entry">
                  <div className="task-file-row-wrap">
                    <button
                      type="button"
                      className="task-file-row"
                      onClick={() => setExpandedPath(isOpen ? null : group.relPath)}
                      title={`Ver cambios en ${group.relPath}`}
                    >
                      <span className="task-file-row-left">
                        <KindIcon kind={kind} />
                        <span className="task-file-name">{basename(group.relPath)}</span>
                        {dir && <span className="task-file-dir">{dir}</span>}
                        {group.items.length > 1 && (
                          <span className="task-file-count">×{group.items.length}</span>
                        )}
                      </span>
                      <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', flexShrink: 0 }}>
                        <span style={{ color: 'var(--emerald)' }}>+{group.added}</span>{' '}
                        <span style={{ color: 'var(--rose)' }}>-{group.removed}</span>
                      </span>
                    </button>
                    {onFileClick && (
                      <button
                        type="button"
                        className="task-file-open-btn"
                        onClick={() => onFileClick(group.latest)}
                        title={`Ver modificaciones de ${group.relPath} en el visor`}
                        aria-label={`Ver modificaciones de ${group.relPath}`}
                      >
                        <ExternalLink size={12} />
                      </button>
                    )}
                  </div>
                  <div className={`ag-collapse ${isOpen ? 'is-open' : ''}`}>
                    <div className="ag-collapse-inner">
                      {isOpen && (
                        <div className="task-diff-inline">
                          {group.items.map((item) => (
                            <UnifiedDiffView key={item.id} diffText={item.diff_text} />
                          ))}
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
});
