import { memo, useMemo, type ReactNode } from 'react';

/**
 * Vista de diff reutilizable con soporte para modo unificado (inline) y modo
 * Side-by-Side (lado a lado) con numeros de linea y resaltado intralinea.
 */

export type DiffViewMode = 'unified' | 'side-by-side';

interface UnifiedDiffViewProps {
  diffText: string;
  mode?: DiffViewMode;
  showLineNumbers?: boolean;
}

interface ParsedDiffLine {
  kind: 'meta' | 'hunk' | 'context' | 'add' | 'del';
  text: string;
  raw: string;
  oldNum: number | null;
  newNum: number | null;
}

interface InlineChangeSpan {
  prefix: number;
  oldEnd: number;
  newEnd: number;
}

type SideBySideRow =
  | { kind: 'file'; path: string }
  | { kind: 'hunk'; text: string }
  | {
      kind: 'pair';
      left: ParsedDiffLine | null;
      right: ParsedDiffLine | null;
      inlineDiff: InlineChangeSpan | null;
    };

const HUNK_RE = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/;

function normalizeDiffEol(text: string): string {
  return (text || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
}

/**
 * Detecta un diff de archivo completamente nuevo: cabecera `--- /dev/null`
 * (o `--- a/...` con `+++ b/...` y sin hunk de eliminaciones). En ese caso no
 * existe version anterior y el visor lado a lado muestra una sola columna.
 * Para diffs consolidados multi-archivo devuelve siempre false para no ocultar
 * la columna Anterior de los archivos modificados.
 */
export function isNewFileDiff(diffText: string): boolean {
  let sawNullOld = false;
  let sawNewHeader = false;
  let fileHeaders = 0;
  let plusHeaders = 0;
  for (const raw of normalizeDiffEol(diffText).split('\n')) {
    if (raw.startsWith('diff --git ')) {
      fileHeaders += 1;
      if (fileHeaders > 1) return false;
    } else if (raw.startsWith('--- /dev/null')) {
      sawNullOld = true;
    } else if (raw.startsWith('+++ ')) {
      plusHeaders += 1;
      if (plusHeaders > 1) return false;
      sawNewHeader = true;
    }
  }
  return sawNullOld && sawNewHeader;
}

export function computeDiffStats(diffText: string): { added: number; removed: number } {
  let added = 0;
  let removed = 0;
  for (const line of normalizeDiffEol(diffText).split('\n')) {
    if (line.startsWith('+') && !line.startsWith('+++')) added += 1;
    else if (line.startsWith('-') && !line.startsWith('---')) removed += 1;
  }
  return { added, removed };
}

function parseUnifiedDiff(diffText: string): ParsedDiffLine[] {
  const out: ParsedDiffLine[] = [];
  let inHunk = false;
  let oldLine = 0;
  let newLine = 0;

  for (const raw of normalizeDiffEol(diffText).split('\n')) {
    const hunkMatch = HUNK_RE.exec(raw);
    if (hunkMatch) {
      oldLine = Number.parseInt(hunkMatch[1], 10);
      newLine = Number.parseInt(hunkMatch[2], 10);
      inHunk = true;
      out.push({ kind: 'hunk', text: raw, raw, oldNum: null, newNum: null });
      continue;
    }

    if (
      raw.startsWith('diff --git ') ||
      raw.startsWith('index ') ||
      raw.startsWith('--- ') ||
      raw.startsWith('+++ ') ||
      raw.startsWith('\\ No newline')
    ) {
      if (raw.startsWith('--- ') || raw.startsWith('+++ ')) {
        inHunk = false;
      }
      out.push({ kind: 'meta', text: raw, raw, oldNum: null, newNum: null });
      continue;
    }

    if (!inHunk && raw === '') {
      continue;
    }

    if (raw.startsWith('+')) {
      out.push({ kind: 'add', text: raw.slice(1), raw, oldNum: null, newNum: newLine });
      newLine += 1;
    } else if (raw.startsWith('-')) {
      out.push({ kind: 'del', text: raw.slice(1), raw, oldNum: oldLine, newNum: null });
      oldLine += 1;
    } else {
      const text = raw.startsWith(' ') ? raw.slice(1) : raw;
      out.push({
        kind: 'context',
        text,
        raw,
        oldNum: inHunk ? oldLine : null,
        newNum: inHunk ? newLine : null,
      });
      if (inHunk) {
        oldLine += 1;
        newLine += 1;
      }
    }
  }
  return out;
}

function computeInlineSpan(oldStr: string, newStr: string): InlineChangeSpan | null {
  if (!oldStr || !newStr || oldStr === newStr) return null;
  if (oldStr.length > 500 || newStr.length > 500) return null;

  const minLen = Math.min(oldStr.length, newStr.length);
  let prefix = 0;
  while (prefix < minLen && oldStr.charCodeAt(prefix) === newStr.charCodeAt(prefix)) {
    prefix += 1;
  }

  let suffix = 0;
  while (
    suffix < minLen - prefix &&
    oldStr.charCodeAt(oldStr.length - 1 - suffix) ===
      newStr.charCodeAt(newStr.length - 1 - suffix)
  ) {
    suffix += 1;
  }

  if (prefix === 0 && suffix === 0) return null;
  return {
    prefix,
    oldEnd: oldStr.length - suffix,
    newEnd: newStr.length - suffix,
  };
}

function renderWithInlineSpan(
  text: string,
  start: number,
  end: number,
  markClass: string,
): ReactNode {
  if (!text) return ' ';
  if (end <= start) return text;
  return (
    <>
      {start > 0 && text.slice(0, start)}
      <mark className={markClass}>{text.slice(start, end)}</mark>
      {end < text.length && text.slice(end)}
    </>
  );
}

function buildSideBySideRows(parsed: ParsedDiffLine[]): SideBySideRow[] {
  const rows: SideBySideRow[] = [];
  let pendingDels: ParsedDiffLine[] = [];
  let pendingAdds: ParsedDiffLine[] = [];

  function flushPending() {
    const count = Math.max(pendingDels.length, pendingAdds.length);
    for (let i = 0; i < count; i += 1) {
      const left = pendingDels[i] ?? null;
      const right = pendingAdds[i] ?? null;
      const inlineDiff = left && right ? computeInlineSpan(left.text, right.text) : null;
      rows.push({ kind: 'pair', left, right, inlineDiff });
    }
    pendingDels = [];
    pendingAdds = [];
  }

  for (const item of parsed) {
    if (item.kind === 'meta') {
      if (item.raw.startsWith('diff --git ')) {
        flushPending();
        const m = /^diff --git a\/(.+?) b\/(.+)$/.exec(item.raw);
        rows.push({ kind: 'file', path: m ? m[2] : item.raw.slice('diff --git '.length).trim() });
      }
      continue;
    }
    if (item.kind === 'hunk') {
      flushPending();
      rows.push({ kind: 'hunk', text: item.text });
      continue;
    }
    if (item.kind === 'del') {
      pendingDels.push(item);
      continue;
    }
    if (item.kind === 'add') {
      pendingAdds.push(item);
      continue;
    }
    flushPending();
    rows.push({ kind: 'pair', left: item, right: item, inlineDiff: null });
  }
  flushPending();
  return rows;
}

export const UnifiedDiffView = memo(function UnifiedDiffView({
  diffText,
  mode = 'unified',
  showLineNumbers = false,
}: UnifiedDiffViewProps) {
  const parsed = useMemo(() => parseUnifiedDiff(diffText), [diffText]);
  const sbsRows = useMemo(
    () => (mode === 'side-by-side' ? buildSideBySideRows(parsed) : []),
    [mode, parsed],
  );

  if (mode === 'side-by-side') {
    const isNewFile = isNewFileDiff(diffText);
    return (
      <div className={`diff-sbs-wrap ${isNewFile ? 'is-new-file' : ''}`}>
        <div className="diff-sbs-head">
          {isNewFile ? (
            <div className="diff-sbs-head-col diff-sbs-head-single">Nuevo archivo</div>
          ) : (
            <>
              <div className="diff-sbs-head-col">Anterior</div>
              <div className="diff-sbs-head-col">Nuevo</div>
            </>
          )}
        </div>
        {sbsRows.length === 0 ? (
          <div className="diff-sbs-empty">Sin cambios visibles en este diff.</div>
        ) : (
          sbsRows.map((row, idx) => {
            if (row.kind === 'file') {
              return (
                <div key={idx} className="diff-sbs-file-header">
                  {row.path}
                </div>
              );
            }
            if (row.kind === 'hunk') {
              return (
                <div key={idx} className="diff-sbs-hunk">
                  {row.text}
                </div>
              );
            }

            const { left, right, inlineDiff } = row;
            return (
              <div key={idx} className="diff-sbs-row">
                {!isNewFile && (
                  <div
                    className={`diff-sbs-cell ${
                      !left ? 'is-empty' : left.kind === 'del' ? 'is-del' : 'is-ctx'
                    }`}
                  >
                    <span className="diff-sbs-num">{left?.oldNum ?? ''}</span>
                    <span className="diff-sbs-sign">{left?.kind === 'del' ? '-' : ''}</span>
                    <span className="diff-sbs-code">
                      {!left
                        ? ' '
                        : inlineDiff
                          ? renderWithInlineSpan(
                              left.text,
                              inlineDiff.prefix,
                              inlineDiff.oldEnd,
                              'diff-inline-del',
                            )
                          : left.text || ' '}
                    </span>
                  </div>
                )}

                <div
                  className={`diff-sbs-cell ${
                    !right ? 'is-empty' : right.kind === 'add' ? 'is-add' : 'is-ctx'
                  }`}
                >
                  <span className="diff-sbs-num">{right?.newNum ?? ''}</span>
                  <span className="diff-sbs-sign">{right?.kind === 'add' ? '+' : ''}</span>
                  <span className="diff-sbs-code">
                    {!right
                      ? ' '
                      : inlineDiff
                        ? renderWithInlineSpan(
                            right.text,
                            inlineDiff.prefix,
                            inlineDiff.newEnd,
                            'diff-inline-add',
                          )
                        : right.text || ' '}
                  </span>
                </div>
              </div>
            );
          })
        )}
      </div>
    );
  }

  if (showLineNumbers) {
    return (
      <div className="diff-view diff-view-lined">
        {parsed.map((item, idx) => {
          if (item.kind === 'hunk') {
            return (
              <div key={idx} className="diff-u-row diff-hunk">
                {item.text}
              </div>
            );
          }
          if (item.kind === 'meta') {
            return (
              <div key={idx} className="diff-u-row diff-meta">
                {item.raw}
              </div>
            );
          }
          const cls =
            item.kind === 'add' ? 'diff-add' : item.kind === 'del' ? 'diff-del' : '';
          const sign = item.kind === 'add' ? '+' : item.kind === 'del' ? '-' : ' ';
          return (
            <div key={idx} className={`diff-u-row ${cls}`}>
              <span className="diff-gutter-num">{item.oldNum ?? ''}</span>
              <span className="diff-gutter-num">{item.newNum ?? ''}</span>
              <span className="diff-sign">{sign}</span>
              <span className="diff-u-code">{item.text || ' '}</span>
            </div>
          );
        })}
      </div>
    );
  }

  const lines = normalizeDiffEol(diffText).split('\n');
  return (
    <div className="diff-view">
      {lines.map((line, idx) => {
        let cls = 'diff-line';
        if (line.startsWith('+') && !line.startsWith('+++')) cls += ' diff-add';
        else if (line.startsWith('-') && !line.startsWith('---')) cls += ' diff-del';
        else if (line.startsWith('@@')) cls += ' diff-hunk';
        return (
          <div key={idx} className={cls}>
            {line || ' '}
          </div>
        );
      })}
    </div>
  );
});
