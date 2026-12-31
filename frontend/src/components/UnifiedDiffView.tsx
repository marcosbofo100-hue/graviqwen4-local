import { memo, useMemo, type ReactNode } from 'react';
import {
  highlightLineForExt,
  scanTripleState,
  type TripleQuoteState,
} from '../utils/syntaxHighlight';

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
  fileExt: string;
}

interface DiffSeg {
  text: string;
  changed: boolean;
}

type SideBySideRow =
  | { kind: 'file'; path: string }
  | { kind: 'hunk'; text: string }
  | {
      kind: 'pair';
      left: ParsedDiffLine | null;
      right: ParsedDiffLine | null;
      oldSegs: DiffSeg[] | null;
      newSegs: DiffSeg[] | null;
    };

type UnifiedRow =
  | { kind: 'meta' | 'hunk'; item: ParsedDiffLine }
  | { kind: 'line'; item: ParsedDiffLine; segs: DiffSeg[] | null };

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

function extOfPath(path: string): string {
  const m = /\.([A-Za-z0-9]+)$/.exec(path.trim());
  return m ? m[1].toLowerCase() : '';
}

function parseUnifiedDiff(diffText: string): ParsedDiffLine[] {
  const out: ParsedDiffLine[] = [];
  let inHunk = false;
  let oldLine = 0;
  let newLine = 0;
  let currentExt = '';

  for (const raw of normalizeDiffEol(diffText).split('\n')) {
    const hunkMatch = HUNK_RE.exec(raw);
    if (hunkMatch) {
      oldLine = Number.parseInt(hunkMatch[1], 10);
      newLine = Number.parseInt(hunkMatch[2], 10);
      inHunk = true;
      out.push({ kind: 'hunk', text: raw, raw, oldNum: null, newNum: null, fileExt: currentExt });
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
      const gitMatch = /^diff --git a\/(.+?) b\/(.+)$/.exec(raw);
      if (gitMatch) currentExt = extOfPath(gitMatch[2]);
      const plusMatch = /^\+\+\+ b\/(.+)$/.exec(raw);
      if (plusMatch) currentExt = extOfPath(plusMatch[1]);
      out.push({ kind: 'meta', text: raw, raw, oldNum: null, newNum: null, fileExt: currentExt });
      continue;
    }

    if (!inHunk && raw === '') {
      continue;
    }

    if (raw.startsWith('+')) {
      out.push({ kind: 'add', text: raw.slice(1), raw, oldNum: null, newNum: newLine, fileExt: currentExt });
      newLine += 1;
    } else if (raw.startsWith('-')) {
      out.push({ kind: 'del', text: raw.slice(1), raw, oldNum: oldLine, newNum: null, fileExt: currentExt });
      oldLine += 1;
    } else {
      const text = raw.startsWith(' ') ? raw.slice(1) : raw;
      out.push({
        kind: 'context',
        text,
        raw,
        oldNum: inHunk ? oldLine : null,
        newNum: inHunk ? newLine : null,
        fileExt: currentExt,
      });
      if (inHunk) {
        oldLine += 1;
        newLine += 1;
      }
    }
  }
  return out;
}

function tokenizeWords(text: string): string[] {
  return text.match(/\s+|[A-Za-z_][A-Za-z0-9_]*|\d+(?:\.\d+)?|./g) ?? [];
}

/** Diff por palabras (LCS) para resaltar varios tramos cambiados por linea. */
function computeWordDiff(
  oldStr: string,
  newStr: string,
): { oldSegs: DiffSeg[]; newSegs: DiffSeg[] } | null {
  if (!oldStr || !newStr || oldStr === newStr) return null;
  if (oldStr.length > 800 || newStr.length > 800) return null;
  const a = tokenizeWords(oldStr);
  const b = tokenizeWords(newStr);
  if (a.length > 250 || b.length > 250) return null;
  const dp: number[][] = Array.from({ length: a.length + 1 }, () =>
    new Array<number>(b.length + 1).fill(0),
  );
  for (let i = a.length - 1; i >= 0; i -= 1) {
    for (let j = b.length - 1; j >= 0; j -= 1) {
      dp[i][j] =
        a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const oldSegs: DiffSeg[] = [];
  const newSegs: DiffSeg[] = [];
  const push = (arr: DiffSeg[], text: string, changed: boolean) => {
    const last = arr[arr.length - 1];
    if (last && last.changed === changed) last.text += text;
    else arr.push({ text, changed });
  };
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) {
      push(oldSegs, a[i], false);
      push(newSegs, b[j], false);
      i += 1;
      j += 1;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      push(oldSegs, a[i], true);
      i += 1;
    } else {
      push(newSegs, b[j], true);
      j += 1;
    }
  }
  while (i < a.length) push(oldSegs, a[i++], true);
  while (j < b.length) push(newSegs, b[j++], true);
  if (!oldSegs.some((s) => s.changed) || !newSegs.some((s) => s.changed)) return null;
  return { oldSegs, newSegs };
}

// Resaltado por lenguaje: ../utils/syntaxHighlight (highlightLineForExt).

function renderSegs(
  segs: DiffSeg[] | null,
  text: string,
  ext: string,
  markClass: string,
  inTriple: TripleQuoteState = null,
): ReactNode {
  if (!segs) return highlightLineForExt(text, ext, inTriple);
  return segs.map((seg, idx) =>
    seg.changed ? (
      <mark key={idx} className={markClass}>
        {seg.text}
      </mark>
    ) : (
      <span key={idx}>{highlightLineForExt(seg.text, ext, inTriple)}</span>
    ),
  );
}

/**
 * Estado de triple-comilla por línea parseada, con secuencias antigua y
 * nueva independientes y reinicio en cada cabecera de archivo
 * (`diff --git` / `+++`). Las líneas de contexto alimentan ambas.
 */
function computeDiffTripleStates(parsed: ParsedDiffLine[]): {
  oldByItem: Map<ParsedDiffLine, TripleQuoteState>;
  newByItem: Map<ParsedDiffLine, TripleQuoteState>;
} {
  const oldByItem = new Map<ParsedDiffLine, TripleQuoteState>();
  const newByItem = new Map<ParsedDiffLine, TripleQuoteState>();
  let oldState: TripleQuoteState = null;
  let newState: TripleQuoteState = null;
  for (const item of parsed) {
    if (item.kind === 'meta') {
      if (item.text.startsWith('diff --git') || item.text.startsWith('+++ ')) {
        oldState = null;
        newState = null;
      }
      continue;
    }
    if (item.kind === 'hunk') continue;
    if (item.kind === 'context') {
      oldByItem.set(item, oldState);
      newByItem.set(item, newState);
      oldState = scanTripleState(item.text, oldState);
      newState = scanTripleState(item.text, newState);
    } else if (item.kind === 'del') {
      oldByItem.set(item, oldState);
      oldState = scanTripleState(item.text, oldState);
    } else {
      newByItem.set(item, newState);
      newState = scanTripleState(item.text, newState);
    }
  }
  return { oldByItem, newByItem };
}

function buildUnifiedRows(parsed: ParsedDiffLine[]): UnifiedRow[] {
  const rows: UnifiedRow[] = [];
  let i = 0;
  while (i < parsed.length) {
    const item = parsed[i];
    if (item.kind === 'del') {
      const dels: ParsedDiffLine[] = [];
      while (i < parsed.length && parsed[i].kind === 'del') dels.push(parsed[i++]);
      const adds: ParsedDiffLine[] = [];
      while (i < parsed.length && parsed[i].kind === 'add') adds.push(parsed[i++]);
      const count = Math.max(dels.length, adds.length);
      for (let k = 0; k < count; k += 1) {
        const wd = dels[k] && adds[k] ? computeWordDiff(dels[k].text, adds[k].text) : null;
        if (dels[k]) rows.push({ kind: 'line', item: dels[k], segs: wd?.oldSegs ?? null });
        if (adds[k]) rows.push({ kind: 'line', item: adds[k], segs: wd?.newSegs ?? null });
      }
      continue;
    }
    if (item.kind === 'add') {
      rows.push({ kind: 'line', item, segs: null });
      i += 1;
      continue;
    }
    if (item.kind === 'hunk' || item.kind === 'meta') {
      rows.push({ kind: item.kind, item });
      i += 1;
      continue;
    }
    rows.push({ kind: 'line', item, segs: null });
    i += 1;
  }
  return rows;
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
      const wd = left && right ? computeWordDiff(left.text, right.text) : null;
      rows.push({ kind: 'pair', left, right, oldSegs: wd?.oldSegs ?? null, newSegs: wd?.newSegs ?? null });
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
    rows.push({ kind: 'pair', left: item, right: item, oldSegs: null, newSegs: null });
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
  // Todos los hooks van antes de cualquier return condicional: si el modo
  // cambia (p. ej. al ocultar un panel lateral) el orden de hooks no debe variar.
  const unifiedRows = useMemo(() => buildUnifiedRows(parsed), [parsed]);
  // Estado de triple-comilla por línea parseada (docstrings Python en diff),
  // con secuencias antigua/nueva separadas y reinicio por archivo.
  const { oldByItem: oldTripleByItem, newByItem: newTripleByItem } = useMemo(
    () => computeDiffTripleStates(parsed),
    [parsed],
  );
  const tripleStateFor = (item: ParsedDiffLine): TripleQuoteState =>
    (item.kind === 'del' ? oldTripleByItem.get(item) : newTripleByItem.get(item)) ?? null;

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

            const { left, right, oldSegs, newSegs } = row;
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
                        : renderSegs(oldSegs, left.text, left.fileExt, 'diff-inline-del', oldTripleByItem.get(left) ?? null)}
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
                      : renderSegs(newSegs, right.text, right.fileExt, 'diff-inline-add', newTripleByItem.get(right) ?? null)}
                  </span>
                </div>
              </div>
            );
          })
        )}
      </div>
    );
  }

  void showLineNumbers;
  return (
    <div className="diff-view diff-view-lined">
      {unifiedRows.map((row, idx) => {
        if (row.kind === 'hunk') {
          return (
            <div key={idx} className="diff-u-row diff-hunk">
              {row.item.text}
            </div>
          );
        }
        if (row.kind === 'meta') {
          return (
            <div key={idx} className="diff-u-row diff-meta">
              {row.item.raw}
            </div>
          );
        }
        if (row.kind !== 'line') return null;
        const item = row.item;
        const cls = item.kind === 'add' ? 'diff-add' : item.kind === 'del' ? 'diff-del' : '';
        const sign = item.kind === 'add' ? '+' : item.kind === 'del' ? '-' : ' ';
        const markClass = item.kind === 'del' ? 'diff-inline-del' : 'diff-inline-add';
        return (
          <div key={idx} className={`diff-u-row ${cls}`}>
            <span className="diff-gutter-num">{item.oldNum ?? ''}</span>
            <span className="diff-gutter-num">{item.newNum ?? ''}</span>
            <span className="diff-sign">{sign}</span>
            <span className="diff-u-code">
              {renderSegs(row.segs, item.text, item.fileExt, markClass, tripleStateFor(item))}
            </span>
          </div>
        );
      })}
    </div>
  );
});
