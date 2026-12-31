import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  Check,
  Code2,
  Columns2,
  Copy,
  Cpu,
  ExternalLink,
  Eye,
  FileDiff,
  FileText,
  Film,
  Image as ImageIcon,
  Music,
  RefreshCw,
  Rows3,
  Save,
  Search,
  Sparkles,
  X,
  XCircle,
  XSquare,
  FolderOpen,
  Copy as CopyIcon,
} from 'lucide-react';
import { copyTextToClipboard, MarkdownView } from './MarkdownView';
import { computeDiffStats, UnifiedDiffView, type DiffViewMode } from './UnifiedDiffView';
import { ImageZoomViewer } from './ImageZoomViewer';
import { EditorFindBar } from './EditorFindBar';
import { FileTypeIcon } from './FileTypeIcon';
import {
  HtmlPreviewFrame,
  PreviewGalleryView,
  ViewportSwitcher,
  getWebPreviewKind,
  isWebPreviewablePath,
  type PreviewViewport,
} from './HtmlPreviewFrame';
import { loadEditorPosition, saveEditorPosition } from '../utils/editorPositions';
import type { EditorTab, PreviewGalleryItem, Project } from '../types';

export const DEFAULT_EDITOR_SHORTCUTS: Record<string, string> = {
  save: 'ctrl+s',
  find: 'ctrl+f',
  replace: 'ctrl+h',
  goto_line: 'ctrl+g',
  quick_open: 'ctrl+shift+o',
  find_in_project: 'ctrl+shift+f',
  toggle_wrap: 'alt+z',
};

export function formatShortcut(combo: string): string {
  return combo
    .split('+')
    .map((part) => (part.length === 1 ? part.toUpperCase() : part[0].toUpperCase() + part.slice(1)))
    .join('+');
}

export function shortcutMatches(
  e: { ctrlKey: boolean; metaKey: boolean; shiftKey: boolean; altKey: boolean; key: string },
  combo: string,
): boolean {
  const parts = combo.toLowerCase().split('+').filter(Boolean);
  if (parts.length === 0) return false;
  const key = parts[parts.length - 1];
  const needCtrl = parts.includes('ctrl');
  const needShift = parts.includes('shift');
  const needAlt = parts.includes('alt');
  const hasCtrl = e.ctrlKey || e.metaKey;
  return hasCtrl === needCtrl && e.shiftKey === needShift && e.altKey === needAlt && e.key.toLowerCase() === key;
}

interface EditorPaneProps {
  editorShortcuts?: Record<string, string>;
  tabs: EditorTab[];
  activeTabId: string | null;
  onSelectTab: (tabId: string) => void;
  onCloseTab: (tabId: string) => void;
  onCloseOtherTabs?: (tabId: string) => void;
  onCloseTabsToRight?: (tabId: string) => void;
  onCloseAllTabs?: () => void;
  onCloseSavedTabs?: () => void;
  onChangeFileContent: (tabId: string, content: string) => void;
  onSaveFileTab: (tabId: string) => Promise<void>;
  onOpenFile: (path: string, line?: number) => void;
  onFindInProject?: () => void;
  onUpdateTabCursor?: (tabId: string, cursorOffset: number, selectionLen?: number) => void;
  onUpdateTabScroll?: (tabId: string, scrollTop: number) => void;
  onQuickOpen?: () => void;
  projects?: Project[];
  hasFolderOpen?: boolean;
  onOpenProjectModal?: () => void;
  onSelectProject?: (projectId: string) => void;
  onDeleteProject?: (project: Project) => void;
  previewReloadSignal?: number;
  onUpdatePreviewTabIndex?: (tabId: string, activeIndex: number) => void;
  onLoadPreviewFileContent?: (path: string) => Promise<string>;
  onBuildExternalPreviewUrl?: (path: string) => string | null;
  onChoosePreviewDesign?: (item: PreviewGalleryItem, galleryTitle: string) => void;
  /** True cuando explorador y chat están ambos visibles: el diff va unificado. */
  bothPanelsOpen?: boolean;
}

function basename(path: string): string {
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] ?? path;
}

/** URL del endpoint /preview/ para renderizar el HTML como página real (CSS/JS externos).
 *  Solo cuando el archivo está guardado; si hay cambios sin guardar se usa srcDoc. */
function resolvePreviewSrcUrl(
  tab: Extract<EditorTab, { kind: 'file' }>,
  buildUrl?: ((path: string) => string | null) | null,
): string | null {
  if (getWebPreviewKind(tab.path) !== 'html') return null;
  if (tab.content !== tab.savedContent) return null;
  return tab.previewUrl ?? (buildUrl ? buildUrl(tab.path) : null);
}

/** Directorio base (con / final) de la URL de preview, para el <base href> del srcDoc
 *  cuando hay cambios sin guardar: css/js relativos cargan desde el backend. */
function resolvePreviewBaseUrl(
  tab: Extract<EditorTab, { kind: 'file' }>,
  buildUrl?: ((path: string) => string | null) | null,
): string | null {
  if (getWebPreviewKind(tab.path) !== 'html') return null;
  const url = tab.previewUrl ?? (buildUrl ? buildUrl(tab.path) : null);
  if (!url) return null;
  return url.replace(/[^/]*$/, '');
}

const TOKEN_RE =
  /(\/\/.*$|#.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b\d+(?:\.\d+)?\b|\b(?:import|from|export|default|const|let|var|function|async|await|return|if|else|elif|for|while|break|continue|try|except|finally|raise|class|def|pass|with|as|in|not|and|or|is|True|False|None|true|false|null|undefined|interface|type|extends|implements|new|throw|catch|switch|case|break|yield|lambda|self|cls)\b)/gm;

/** Símbolo que envuelve la primera línea visible (selector CSS, def/class, función...).
 *  Se busca hacia arriba desde esa línea: si la primera visible es 2492 y la
 *  clase/función empieza en 2490, se muestra esa clase/función. */
function findEnclosingSymbol(lines: string[], firstVisibleLine: number, ext: string): string | null {
  const idx = Math.max(0, Math.min(firstVisibleLine - 1, lines.length - 1));
  if (ext === 'css' || ext === 'scss' || ext === 'less') {
    for (let i = idx; i >= 0; i -= 1) {
      const t = lines[i].trim();
      if (!t || t.startsWith('/*')) continue;
      if (t.includes('{')) return t.replace(/\s*\{\s*$/, '').trim() || null;
      if (t === '}') continue;
      if (/^[a-z-]+\s*:/.test(t)) continue;
      return null;
    }
    return null;
  }
  for (let i = idx; i >= 0; i -= 1) {
    const t = lines[i].trim();
    const m =
      /^(?:async\s+)?def\s+([A-Za-z_]\w*)/.exec(t) ||
      /^class\s+([A-Za-z_]\w*)/.exec(t) ||
      /^(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)/.exec(t) ||
      /^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=/.exec(t) ||
      /^(?:export\s+)?(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)/.exec(t);
    if (m) return m[1];
    if (/^\S/.test(lines[i]) && i < idx && !t.startsWith('#') && !t.startsWith('//')) {
      // Línea de nivel superior sin símbolo: no seguir hacia arriba.
      if (!/^(?:import|from|export|return|if|for|while|try|except|with)\b/.test(t)) return null;
    }
  }
  return null;
}

function highlightCssLine(line: string): ReactNode {
  const parts: ReactNode[] = [];
  let key = 0;
  const push = (text: string, cls?: string) => {
    if (!text) return;
    parts.push(cls ? <span key={key++} className={cls}>{text}</span> : text);
  };
  const trimmed = line.trim();
  if (trimmed.startsWith('/*')) return <span className="tok-com">{line}</span>;
  // At-rules: @keyframes name { / @media ...
  const atMatch = /^(\s*)(@[\w-]+)(\s*)([^\{]*?)(\s*\{)?/.exec(line);
  if (atMatch && line.includes('{')) {
    push(atMatch[1]);
    push(atMatch[2], 'tok-kw');
    push(atMatch[3]);
    push(atMatch[4] ?? '', 'tok-css-selector');
    push(atMatch[5] ?? '');
    return parts;
  }
  if (line.includes('{') && !line.includes(':') || line.includes('{') && /^[\s.#:*>+~\[\]]/.test(line)) {
    // Selector: todo hasta la llave.
    const brace = line.indexOf('{');
    push(line.slice(0, brace), 'tok-css-selector');
    push(line.slice(brace));
    return parts;
  }
  const propMatch = /^(\s*)([a-z-]+)(\s*:\s*)(.*)$/.exec(line);
  if (propMatch) {
    push(propMatch[1]);
    push(propMatch[2], 'tok-css-property');
    push(propMatch[3]);
    const rest = propMatch[4];
    const semi = rest.endsWith(';') ? ';' : '';
    const value = semi ? rest.slice(0, -1) : rest;
    // Colorear números/unidades dentro del valor.
    const numRe = /(\b\d+(?:\.\d+)?(?:px|rem|em|%|vh|vw|s|ms|fr|deg)?\b|var\([^)]+\)|#[0-9a-fA-F]{3,8}|rgba?\([^)]+\)|"[^"]*"|'[^']*')/g;
    let last = 0;
    let m: RegExpExecArray | null;
    while ((m = numRe.exec(value)) !== null) {
      push(value.slice(last, m.index));
      push(m[0], m[0].startsWith('#') || m[0].startsWith('var') ? 'tok-css-value' : 'tok-num');
      last = m.index + m[0].length;
    }
    push(value.slice(last));
    if (semi) push(semi);
    return parts;
  }
  return line;
}

function highlightLine(line: string, ext: string): ReactNode {
  if (!line) return ' ';
  if (ext === 'css' || ext === 'scss' || ext === 'less') return highlightCssLine(line);
  if (ext === 'txt' || ext === 'log') return line;
  const parts: ReactNode[] = [];
  let lastIndex = 0;
  TOKEN_RE.lastIndex = 0;
  let match: RegExpExecArray | null;
  let keyIdx = 0;

  while ((match = TOKEN_RE.exec(line)) !== null) {
    if (match.index > lastIndex) {
      parts.push(line.slice(lastIndex, match.index));
    }
    const tok = match[0];
    let cls = 'tok-kw';
    if (tok.startsWith('//') || tok.startsWith('#')) {
      cls = 'tok-com';
    } else if (tok.startsWith('"') || tok.startsWith("'") || tok.startsWith('`')) {
      cls = 'tok-str';
    } else if (/^\d/.test(tok)) {
      cls = 'tok-num';
    }
    parts.push(
      <span key={keyIdx++} className={cls}>
        {tok}
      </span>,
    );
    lastIndex = match.index + tok.length;
  }
  if (lastIndex < line.length) {
    parts.push(line.slice(lastIndex));
  }
  return parts.length > 0 ? parts : ' ';
}

interface HighlightedCodeLineProps {
  line: string;
  ext: string;
  isTarget: boolean;
  lineMatches?: MatchHighlight[];
  activeMatchCol: number | null;
}

const HighlightedCodeLine = memo(function HighlightedCodeLine({
  line,
  ext,
  isTarget,
  lineMatches,
  activeMatchCol,
}: HighlightedCodeLineProps) {
  const hasMatches = Boolean(lineMatches && lineMatches.length > 0);
  return (
    <div className={`code-editor-hl-line ${isTarget ? 'highlight' : ''} ${hasMatches ? 'has-match' : ''}`}>
      {hasMatches && lineMatches ? (
        <span className="match-highlight-container">
          {(() => {
            const parts: ReactNode[] = [];
            let lastIdx = 0;
            const sorted = [...lineMatches].sort((a, b) => a.col - b.col);
            for (let i = 0; i < sorted.length; i++) {
              const m = sorted[i];
              if (m.col > lastIdx) {
                parts.push(<span key={`t${i}`}>{line.slice(lastIdx, m.col)}</span>);
              }
              const isActive = activeMatchCol !== null && activeMatchCol === m.col;
              parts.push(
                <span key={`m${i}`} className={`match-highlight ${isActive ? 'active' : ''}`}>
                  {line.slice(m.col, m.col + m.length)}
                </span>,
              );
              lastIdx = m.col + m.length;
            }
            if (lastIdx < line.length) {
              parts.push(<span key="tail">{line.slice(lastIdx)}</span>);
            }
            return parts;
          })()}
        </span>
      ) : (
        highlightLine(line, ext)
      )}
    </div>
  );
});

const TabIcon = memo(function TabIcon({ tab }: { tab: EditorTab }) {
  if (tab.kind === 'artifact') {
    return <FileText size={13} style={{ color: 'var(--violet)', flexShrink: 0 }} />;
  }
  if (tab.kind === 'diff') {
    return <FileDiff size={13} style={{ color: 'var(--amber)', flexShrink: 0 }} />;
  }
  if (tab.kind === 'preview') {
    return <Sparkles size={13} style={{ color: 'var(--accent)', flexShrink: 0 }} />;
  }
  if (tab.fileKind === 'image') {
    return <ImageIcon size={13} style={{ color: 'var(--emerald)', flexShrink: 0 }} />;
  }
  if (tab.fileKind === 'video') {
    return <Film size={13} style={{ color: 'var(--accent)', flexShrink: 0 }} />;
  }
  if (tab.fileKind === 'audio') {
    return <Music size={13} style={{ color: 'var(--amber)', flexShrink: 0 }} />;
  }
  if (tab.fileKind === 'pdf') {
    return <FileText size={13} style={{ color: 'var(--rose)', flexShrink: 0 }} />;
  }
  return <FileTypeIcon name={tab.path} />;
});

interface MatchHighlight {
  line: number;
  col: number;
  length: number;
}

const EDITOR_LINE_HEIGHT = 20;
const EDITOR_PADDING_Y = 10;
const VIRTUAL_LINE_THRESHOLD = 300;
const VIRTUAL_CHUNK_LINES = 10;
const VIRTUAL_OVERSCAN_LINES = 40;

const CodeTextEditor = memo(function CodeTextEditor({
  tabId: _tabId,
  path,
  content,
  targetLine,
  scrollNonce,
  readOnly,
  onChange,
  matchHighlights,
  activeMatchIdx,
  initialCursorOffset,
  initialScrollTop,
  onCursorChange,
  onScrollChange,
  onSymbolChange,
  wordWrap,
}: {
  tabId: string;
  path: string;
  content: string;
  targetLine?: number;
  scrollNonce?: number;
  readOnly: boolean;
  onChange: (next: string) => void;
  matchHighlights?: MatchHighlight[];
  activeMatchIdx?: number;
  initialCursorOffset?: number;
  initialScrollTop?: number;
  onCursorChange?: (offset: number, selectionLen: number) => void;
  onScrollChange?: (top: number) => void;
  onSymbolChange?: (symbol: string | null, firstVisibleLine: number) => void;
  wordWrap?: boolean;
}) {
  const shellRef = useRef<HTMLDivElement | null>(null);
  const taRef = useRef<HTMLTextAreaElement | null>(null);
  const gutterRef = useRef<HTMLDivElement | null>(null);
  const highlightRef = useRef<HTMLPreElement | null>(null);

  const ext = useMemo(() => {
    const idx = path.lastIndexOf('.');
    return idx >= 0 ? path.slice(idx + 1).toLowerCase() : '';
  }, [path]);

  const lines = useMemo(() => content.split('\n'), [content]);
  const isVirtualized = !wordWrap && lines.length > VIRTUAL_LINE_THRESHOLD;
  const lineCountRef = useRef(lines.length);
  lineCountRef.current = lines.length;

  const maxLineCols = useMemo(() => {
    if (!isVirtualized) return 0;
    let max = 0;
    for (let i = 0; i < lines.length; i += 1) {
      if (lines[i].length > max) max = lines[i].length;
    }
    return max;
  }, [isVirtualized, lines]);

  const [visibleRange, setVisibleRange] = useState<{ start: number; end: number }>({
    start: 0,
    end: 120,
  });

  const syncVisibleRange = useCallback(() => {
    const total = lineCountRef.current;
    if (wordWrap || total <= VIRTUAL_LINE_THRESHOLD) return;
    const shell = shellRef.current;
    const st = shell ? shell.scrollTop : 0;
    const vh = shell && shell.clientHeight > 0 ? shell.clientHeight : 900;
    const rawStart = Math.max(
      0,
      Math.floor(Math.max(0, st - EDITOR_PADDING_Y) / EDITOR_LINE_HEIGHT) - VIRTUAL_OVERSCAN_LINES,
    );
    const start = Math.floor(rawStart / VIRTUAL_CHUNK_LINES) * VIRTUAL_CHUNK_LINES;
    const rawEnd = Math.min(
      total,
      Math.ceil(Math.max(0, st + vh - EDITOR_PADDING_Y) / EDITOR_LINE_HEIGHT) +
        VIRTUAL_OVERSCAN_LINES,
    );
    const end = Math.min(total, Math.ceil(rawEnd / VIRTUAL_CHUNK_LINES) * VIRTUAL_CHUNK_LINES);
    setVisibleRange((prev) => (prev.start === start && prev.end === end ? prev : { start, end }));
  }, [wordWrap]);

  // Build a map of line -> matches for quick lookup
  const matchesByLine = useMemo(() => {
    if (!matchHighlights || matchHighlights.length === 0) return new Map<number, MatchHighlight[]>();
    const map = new Map<number, MatchHighlight[]>();
    for (const m of matchHighlights) {
      const arr = map.get(m.line) || [];
      arr.push(m);
      map.set(m.line, arr);
    }
    return map;
  }, [matchHighlights]);

  // Determine which match is active (focused)
  const activeMatch = useMemo(() => {
    if (activeMatchIdx === undefined || !matchHighlights || matchHighlights.length === 0) return null;
    return matchHighlights[activeMatchIdx] || null;
  }, [matchHighlights, activeMatchIdx]);

  // Restaurar cursor y scroll al montar (solo si no hay targetLine).
  // Prioridad: props del tab (sesión actual) > localStorage (entre sesiones).
  useEffect(() => {
    const shell = shellRef.current;
    const ta = taRef.current;
    if (!shell || !ta) return;

    // Si hay targetLine, ese efecto se encarga; si no, restauramos posición guardada
    if (!targetLine) {
      const persisted = loadEditorPosition(path);
      const scroll = initialScrollTop ?? persisted?.scrollTop;
      const cursor = initialCursorOffset ?? persisted?.cursorOffset;
      if (scroll !== undefined) {
        shell.scrollTop = scroll;
      }
      if (cursor !== undefined && !readOnly) {
        const clamped = Math.min(cursor, content.length);
        ta.setSelectionRange(clamped, clamped);
        onCursorChange?.(clamped, 0);
      }
      syncVisibleRange();
    }
  }, []); // Solo al montar

  // Recalcular ventana visible al cambiar tamano del contenedor o numero de lineas
  useLayoutEffect(() => {
    syncVisibleRange();
  }, [syncVisibleRange, lines.length, scrollNonce]);

  useEffect(() => {
    const shell = shellRef.current;
    if (!shell || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => {
      syncVisibleRange();
    });
    ro.observe(shell);
    return () => ro.disconnect();
  }, [syncVisibleRange]);

  // Scroll a la linea objetivo solo cuando cambia scrollNonce.
  // Ademas, colocamos el caret del textarea en la linea objetivo para que el
  // usuario pueda editar de inmediato (focus real sobre la coincidencia).
  useEffect(() => {
    const shell = shellRef.current;
    if (!shell) return;

    if (targetLine && targetLine > 0) {
      const rafId = window.requestAnimationFrame(() => {
        const lineY = (targetLine - 1) * EDITOR_LINE_HEIGHT + EDITOR_PADDING_Y;
        const targetTop = Math.max(0, lineY - shell.clientHeight * 0.35);
        shell.scrollTop = targetTop;
        shell.scrollLeft = 0;
        syncVisibleRange();

        // Colocar el caret al inicio de la linea objetivo dentro del textarea.
        const ta = taRef.current;
        if (ta && !readOnly) {
          const linesArr = content.split('\n');
          const clampedLine = Math.min(Math.max(targetLine, 1), linesArr.length);
          let offset = 0;
          for (let i = 0; i < clampedLine - 1; i += 1) {
            offset += linesArr[i].length + 1; // +1 por el salto de linea
          }
          ta.focus({ preventScroll: true });
          ta.setSelectionRange(offset, offset);
          onCursorChange?.(offset, 0);
        }
      });
      return () => window.cancelAnimationFrame(rafId);
    }

    shell.scrollTop = 0;
    shell.scrollLeft = 0;
    syncVisibleRange();
  }, [scrollNonce]); // eslint-disable-line react-hooks/exhaustive-deps

  // Listen for custom navigation events from EditorFindBar
  useEffect(() => {
    function handleNavigateEvent(e: Event) {
      const detail = (e as CustomEvent).detail;
      if (!detail || detail.tabId !== _tabId) return;
      const shell = shellRef.current;
      if (!shell) return;
      const line = detail.line as number;
      const rafId = window.requestAnimationFrame(() => {
        const lineY = (line - 1) * EDITOR_LINE_HEIGHT + EDITOR_PADDING_Y;
        const targetTop = Math.max(0, lineY - shell.clientHeight * 0.35);
        shell.scrollTop = targetTop;
        shell.scrollLeft = 0;
        syncVisibleRange();

        const ta = taRef.current;
        if (ta && !readOnly) {
          const linesArr = content.split('\n');
          const clampedLine = Math.min(Math.max(line, 1), linesArr.length);
          let offset = 0;
          for (let i = 0; i < clampedLine - 1; i += 1) {
            offset += linesArr[i].length + 1;
          }
          const colOffset =
            typeof detail.colOffset === 'number' ? Math.max(0, detail.colOffset) : 0;
          const clampedCol = Math.min(colOffset, linesArr[clampedLine - 1]?.length ?? 0);
          const finalOffset = offset + clampedCol;
          ta.focus({ preventScroll: true });
          ta.setSelectionRange(finalOffset, finalOffset);
          onCursorChange?.(finalOffset, 0);
        }
      });
      return () => window.cancelAnimationFrame(rafId);
    }
    window.addEventListener('editor-navigate-to-line', handleNavigateEvent);
    return () => window.removeEventListener('editor-navigate-to-line', handleNavigateEvent);
  }, [_tabId, content, readOnly]);

  function handleKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Tab' && !readOnly) {
      e.preventDefault();
      const ta = e.currentTarget;
      const start = ta.selectionStart;
      const end = ta.selectionEnd;
      const next = content.slice(0, start) + '  ' + content.slice(end);
      onChange(next);
      window.requestAnimationFrame(() => {
        if (taRef.current) {
          taRef.current.selectionStart = start + 2;
          taRef.current.selectionEnd = start + 2;
          onCursorChange?.(start + 2, 0);
        }
      });
    }
  }

  // Word wrap: sincronizar la altura de cada número de línea del gutter con la
  // altura real de su línea en la capa de resaltado (que ya se envolvió).
  // CRITICO: leer TODOS los offsetHeight antes de escribir g.style.height para
  // evitar forced synchronous layout O(N^2) en archivos grandes (2000+ lineas).
  const syncWrapHeights = useCallback(() => {
    if (!wordWrap) return;
    const gutter = gutterRef.current;
    const highlight = highlightRef.current;
    if (!gutter || !highlight) return;
    const gutterLines = gutter.children;
    const hlLines = highlight.children;
    const count = Math.min(gutterLines.length, hlLines.length);
    if (count === 0) return;

    const heights = new Array<number>(count);
    for (let i = 0; i < count; i += 1) {
      heights[i] = (hlLines[i] as HTMLElement).offsetHeight;
    }
    for (let i = 0; i < count; i += 1) {
      const g = gutterLines[i] as HTMLElement;
      const next = `${heights[i]}px`;
      if (g.style.height !== next) g.style.height = next;
    }
  }, [wordWrap]);

  useEffect(() => {
    if (!wordWrap) return;
    const rafId = window.requestAnimationFrame(syncWrapHeights);
    return () => window.cancelAnimationFrame(rafId);
  }, [wordWrap, content, matchHighlights, syncWrapHeights]);

  useEffect(() => {
    if (!wordWrap || typeof ResizeObserver === 'undefined') return;
    const highlight = highlightRef.current;
    if (!highlight) return;
    let rafId = 0;
    const ro = new ResizeObserver(() => {
      if (rafId) window.cancelAnimationFrame(rafId);
      rafId = window.requestAnimationFrame(syncWrapHeights);
    });
    ro.observe(highlight);
    return () => {
      if (rafId) window.cancelAnimationFrame(rafId);
      ro.disconnect();
    };
  }, [wordWrap, syncWrapHeights]);

  // Al desactivar word wrap, limpiar alturas inline del gutter.
  useLayoutEffect(() => {
    if (wordWrap) return;
    const gutter = gutterRef.current;
    if (!gutter) return;
    for (let i = 0; i < gutter.children.length; i += 1) {
      const g = gutter.children[i] as HTMLElement;
      if (g.style.height) g.style.height = '';
    }
  }, [wordWrap]);

  const posSaveTimerRef = useRef<number | null>(null);
  const schedulePositionSave = useCallback(() => {
    if (posSaveTimerRef.current !== null) {
      window.clearTimeout(posSaveTimerRef.current);
    }
    posSaveTimerRef.current = window.setTimeout(() => {
      const ta = taRef.current;
      const shell = shellRef.current;
      if (ta && shell) {
        saveEditorPosition(path, ta.selectionStart, shell.scrollTop);
      }
    }, 600);
  }, [path]);

  // Notificar cambios de cursor y scroll al padre y persistir en localStorage cuando queda en reposo.
  const handleSelect = useCallback(() => {
    const ta = taRef.current;
    if (ta && onCursorChange) {
      onCursorChange(ta.selectionStart, Math.abs(ta.selectionEnd - ta.selectionStart));
    }
    schedulePositionSave();
  }, [onCursorChange, schedulePositionSave]);

  const handleScroll = useCallback(() => {
    syncVisibleRange();
    const shell = shellRef.current;
    if (shell && onScrollChange) {
      onScrollChange(shell.scrollTop);
    }
    schedulePositionSave();
  }, [syncVisibleRange, onScrollChange, schedulePositionSave]);

  // Guardar posicion al desmontar o cambiar de archivo, sin escribir en cada pulsacion.
  useEffect(() => {
    return () => {
      if (posSaveTimerRef.current !== null) {
        window.clearTimeout(posSaveTimerRef.current);
      }
      const ta = taRef.current;
      const shell = shellRef.current;
      if (ta && shell) {
        saveEditorPosition(path, ta.selectionStart, shell.scrollTop);
      }
    };
  }, [path]);

  const startIdx = isVirtualized ? Math.min(visibleRange.start, lines.length) : 0;
  const endIdx = isVirtualized
    ? Math.min(Math.max(visibleRange.end, startIdx), lines.length)
    : lines.length;
  const visibleLines = isVirtualized ? lines.slice(startIdx, endIdx) : lines;
  const topPadPx = startIdx * EDITOR_LINE_HEIGHT;
  const bottomPadPx = Math.max(0, lines.length - endIdx) * EDITOR_LINE_HEIGHT;

  const minimapCanvasRef = useRef<HTMLCanvasElement | null>(null);
  // Minimapa opcional: desactivado por defecto, se activa desde el editor.
  const [showMinimap, setShowMinimap] = useState<boolean>(() => {
    try {
      return localStorage.getItem('qwen4-editor-minimap') === '1';
    } catch {
      return false;
    }
  });
  const toggleMinimap = useCallback(() => {
    setShowMinimap((prev) => {
      const next = !prev;
      try {
        localStorage.setItem('qwen4-editor-minimap', next ? '1' : '0');
      } catch {
        // localStorage no disponible: se ignora.
      }
      return next;
    });
  }, []);
  // Primera línea visible en el visor (no la del cursor): define el símbolo.
  const [firstVisibleLine, setFirstVisibleLine] = useState<number>(() => {
    const st = initialScrollTop ?? 0;
    return Math.floor(Math.max(0, st - EDITOR_PADDING_Y) / EDITOR_LINE_HEIGHT) + 1;
  });
  const [minimapView, setMinimapView] = useState({ topPct: 0, heightPct: 100 });
  const currentSymbol = useMemo(
    () => findEnclosingSymbol(lines, firstVisibleLine, ext),
    [lines, firstVisibleLine, ext],
  );
  // El símbolo vive en el breadcrumb del EditorPane, no como popup sobre el código.
  useEffect(() => {
    onSymbolChange?.(currentSymbol, firstVisibleLine);
  }, [currentSymbol, firstVisibleLine, onSymbolChange]);

  useEffect(() => {
    const canvas = minimapCanvasRef.current;
    if (!showMinimap || !canvas || lines.length <= 30) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const W = canvas.width;
    const H = canvas.height;
    ctx.clearRect(0, 0, W, H);
    const rowH = H / lines.length;
    for (let i = 0; i < lines.length; i += 1) {
      const ln = lines[i];
      const t = ln.trim();
      if (!t) continue;
      const w = Math.min(W, Math.max(3, ln.length * 1.1));
      let color = '#6b7280';
      if (t.startsWith('//') || t.startsWith('#') || t.startsWith('/*')) color = '#6a9955';
      else if (t.startsWith('.') || t.startsWith('#') || t.startsWith('@') || /^[a-z][a-z0-9-]*\s*\{/.test(t)) color = '#569cd6';
      else if (/^(def |class |function |async )/.test(t)) color = '#c586c0';
      else if (t.includes(':')) color = '#9cdcfe';
      ctx.fillStyle = color;
      ctx.globalAlpha = 0.75;
      ctx.fillRect(0, i * rowH, w, Math.max(1, rowH * 0.7));
    }
    ctx.globalAlpha = 1;
  }, [lines, showMinimap]);

  const renderGutterLines = () =>
    visibleLines.map((_, idx) => {
      const lineNo = startIdx + idx + 1;
      return (
        <div
          key={lineNo}
          className={`code-editor-gutter-line ${targetLine === lineNo ? 'highlight' : ''} ${wordWrap ? 'wrap' : ''}`}
        >
          {lineNo}
        </div>
      );
    });

  const renderHighlightLines = () =>
    visibleLines.map((ln, idx) => {
      const lineNo = startIdx + idx + 1;
      const lineMatches = matchesByLine.get(lineNo);
      const activeMatchCol =
        activeMatch && activeMatch.line === lineNo ? activeMatch.col : null;
      return (
        <HighlightedCodeLine
          key={lineNo}
          line={ln}
          ext={ext}
          isTarget={targetLine === lineNo}
          lineMatches={lineMatches}
          activeMatchCol={activeMatchCol}
        />
      );
    });

  return (
    <div style={{ display: 'flex', flex: 1, minHeight: 0, position: 'relative' }}>
      <div
        ref={shellRef}
        className={`code-editor-shell${wordWrap ? ' word-wrap' : ''}`}
        onScroll={(e) => {
          handleScroll();
          const el = e.currentTarget;
          const first = Math.floor(Math.max(0, el.scrollTop - EDITOR_PADDING_Y) / EDITOR_LINE_HEIGHT) + 1;
          setFirstVisibleLine((prev) => (prev === first ? prev : first));
          if (showMinimap && el.scrollHeight > 0) {
            setMinimapView({
              topPct: (el.scrollTop / el.scrollHeight) * 100,
              heightPct: Math.max(4, (el.clientHeight / el.scrollHeight) * 100),
            });
          }
        }}
        style={{ flex: 1, minWidth: 0 }}
      >
      <div className="code-editor-gutter" ref={gutterRef} aria-hidden="true">
        {isVirtualized ? (
          <div style={{ paddingTop: `${topPadPx}px`, paddingBottom: `${bottomPadPx}px` }}>
            {renderGutterLines()}
          </div>
        ) : (
          renderGutterLines()
        )}
      </div>
      <div className="code-editor-surface">
        <pre
          className="code-editor-highlight"
          ref={highlightRef}
          aria-hidden="true"
          style={
            isVirtualized
              ? { minWidth: `max(100%, calc(${maxLineCols}ch + 28px))` }
              : undefined
          }
        >
          {isVirtualized ? (
            <div style={{ paddingTop: `${topPadPx}px`, paddingBottom: `${bottomPadPx}px` }}>
              {renderHighlightLines()}
            </div>
          ) : (
            renderHighlightLines()
          )}
        </pre>
        <textarea
          ref={taRef}
          className="code-editor-textarea"
          value={content}
          readOnly={readOnly}
          spellCheck={false}
          autoCapitalize="off"
          autoComplete="off"
          autoCorrect="off"
          wrap={wordWrap ? 'soft' : 'off'}
          onChange={(e) => {
            onChange(e.target.value);
            onCursorChange?.(
              e.target.selectionStart,
              Math.abs(e.target.selectionEnd - e.target.selectionStart),
            );
          }}
          onKeyDown={handleKeyDown}
          onSelect={() => {
            handleSelect();
          }}
          onBlur={() => {
            // Persistir al perder el foco
            const ta = taRef.current;
            const shell = shellRef.current;
            if (ta && shell) {
              saveEditorPosition(path, ta.selectionStart, shell.scrollTop);
            }
          }}
          aria-label={`Editor de ${path}`}
        />
      </div>
      </div>
      {lines.length > 30 && (
        <button
          type="button"
          onClick={toggleMinimap}
          aria-pressed={showMinimap}
          title={showMinimap ? 'Ocultar minimapa' : 'Mostrar minimapa'}
          style={{
            position: 'absolute',
            top: 6,
            right: 8,
            zIndex: 6,
            fontFamily: 'var(--font-mono)',
            fontSize: '11px',
            color: 'var(--text-muted)',
            background: 'var(--bg-surface)',
            border: '1px solid var(--border)',
            borderRadius: 4,
            padding: '2px 7px',
            cursor: 'pointer',
          }}
        >
          Minimapa: {showMinimap ? 'on' : 'off'}
        </button>
      )}
      {showMinimap && lines.length > 30 && (
        <div
          style={{
            width: 110,
            flexShrink: 0,
            position: 'relative',
            overflow: 'hidden',
            borderLeft: '1px solid var(--border)',
            background: 'var(--bg-canvas)',
            cursor: 'pointer',
          }}
          title="Minimapa: clic para saltar a la línea"
          onClick={(e) => {
            const rect = e.currentTarget.getBoundingClientRect();
            const ratio = (e.clientY - rect.top) / rect.height;
            const shell = shellRef.current;
            if (shell) shell.scrollTop = ratio * shell.scrollHeight;
          }}
        >
          <canvas ref={minimapCanvasRef} width={110} height={800} style={{ width: '100%', height: '100%', display: 'block' }} />
          <div
            style={{
              position: 'absolute',
              left: 0,
              right: 0,
              top: `${minimapView.topPct}%`,
              height: `${minimapView.heightPct}%`,
              border: '1px solid var(--accent, #38bdf8)',
              background: 'rgba(56, 189, 248, 0.08)',
              pointerEvents: 'none',
            }}
          />
        </div>
      )}
    </div>
  );
});

function filterDiffText(
  rawDiff: string,
  query: string,
  fallbackPath = '',
): { filtered: string; matchedFiles: number; totalFiles: number } {
  const norm = (rawDiff || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  const rawBlocks = norm.split(/\n(?=diff --git )/);
  const blocks = rawBlocks.filter((b) => b.trim().length > 0);
  const totalFiles = Math.max(1, blocks.length);
  const rawQ = query.trim().toLowerCase();
  if (!rawQ) {
    return { filtered: rawDiff, matchedFiles: totalFiles, totalFiles };
  }
  const pathOnly = rawQ.startsWith('f:');
  const term = pathOnly ? rawQ.slice(2).trim() : rawQ;
  if (!term) {
    return { filtered: rawDiff, matchedFiles: totalFiles, totalFiles };
  }
  const kept = blocks.filter((blk) => {
    if (pathOnly) {
      const header = blk.split('\n', 3).join('\n').toLowerCase();
      return header.includes(term) || (blocks.length === 1 && fallbackPath.toLowerCase().includes(term));
    }
    return blk.toLowerCase().includes(term);
  });
  return {
    filtered: kept.join('\n\n'),
    matchedFiles: kept.length,
    totalFiles,
  };
}

export const EditorPane = memo(function EditorPane({
  tabs,
  activeTabId,
  onSelectTab,
  onCloseTab,
  onCloseOtherTabs,
  onCloseTabsToRight,
  onCloseAllTabs,
  onCloseSavedTabs,
  onChangeFileContent,
  onSaveFileTab,
  onOpenFile,
  onFindInProject,
  onUpdateTabCursor,
  onUpdateTabScroll,
  onQuickOpen,
  editorShortcuts,
  projects = [],
  hasFolderOpen = true,
  onOpenProjectModal,
  onSelectProject,
  onDeleteProject,
  previewReloadSignal = 0,
  onUpdatePreviewTabIndex,
  onLoadPreviewFileContent,
  onBuildExternalPreviewUrl,
  onChoosePreviewDesign,
  bothPanelsOpen,
}: EditorPaneProps) {
  const [savingId, setSavingId] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [mdPreview, setMdPreview] = useState<Record<string, boolean>>({});
  const [webPreviewMode, setWebPreviewMode] = useState<Record<string, 'code' | 'preview' | 'split'>>({});
  const [filePreviewViewport, setFilePreviewViewport] = useState<PreviewViewport>('desktop');
  const [filePreviewReload, setFilePreviewReload] = useState<number>(0);
  const [showSearchIndicator, setShowSearchIndicator] = useState(false);
  const indicatorTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [findBarVisible, setFindBarVisible] = useState(false);
  const [findBarReplaceVisible, setFindBarReplaceVisible] = useState(false);
  const [goToLineVisible, setGoToLineVisible] = useState(false);
  const [goToLineInput, setGoToLineInput] = useState('');
  const goToLineInputRef = useRef<HTMLInputElement | null>(null);
  const findBarContentRef = useRef<string>('');
  const [matchHighlights, setMatchHighlights] = useState<MatchHighlight[]>([]);
  const [activeMatchIdx, setActiveMatchIdx] = useState<number>(0);
  const [tabContextMenu, setTabContextMenu] = useState<{ x: number; y: number; tabId: string } | null>(null);
  // Word wrap global (Alt+Z), persistido en localStorage.
  // Símbolo de la primera línea visible, reportado por CodeTextEditor para el breadcrumb.
  const [breadcrumbSymbol, setBreadcrumbSymbol] = useState<{
    tabId: string;
    symbol: string | null;
    firstVisibleLine: number;
  } | null>(null);
  const handleSymbolChange = useCallback(
    (tabId: string, symbol: string | null, firstVisibleLine: number) => {
      setBreadcrumbSymbol((prev) =>
        prev?.tabId === tabId && prev.symbol === symbol && prev.firstVisibleLine === firstVisibleLine
          ? prev
          : { tabId, symbol, firstVisibleLine },
      );
    },
    [],
  );
  const [wordWrap, setWordWrap] = useState<boolean>(() => {
    try {
      return localStorage.getItem('qwen4-editor-word-wrap') === '1';
    } catch {
      return false;
    }
  });
  const toggleWordWrap = useCallback(() => {
    setWordWrap((prev) => {
      const next = !prev;
      try {
        localStorage.setItem('qwen4-editor-word-wrap', next ? '1' : '0');
      } catch {
        // localStorage no disponible: se ignora.
      }
      return next;
    });
  }, []);

  const [diffFilterQuery, setDiffFilterQuery] = useState('');
  useEffect(() => {
    setDiffFilterQuery('');
  }, [activeTabId]);
  const [diffViewMode, setDiffViewMode] = useState<DiffViewMode>(() => {
    try {
      return localStorage.getItem('qwen4-diff-view-mode') === 'unified' ? 'unified' : 'side-by-side';
    } catch {
      return 'side-by-side';
    }
  });
  const handleChangeDiffMode = useCallback((nextMode: DiffViewMode) => {
    setDiffViewMode(nextMode);
    try {
      localStorage.setItem('qwen4-diff-view-mode', nextMode);
    } catch {
      // localStorage no disponible: se ignora.
    }
  }, []);

  // Como Antigravity: con explorador y chat abiertos el centro es estrecho y el
  // diff va unificado (una sola columna con + / -); al ocultar uno o ambos
  // paneles laterales hay ancho para el split antes / después.
  useEffect(() => {
    if (bothPanelsOpen === undefined) return;
    const autoMode: DiffViewMode = bothPanelsOpen ? 'unified' : 'side-by-side';
    setDiffViewMode(autoMode);
    try {
      localStorage.setItem('qwen4-diff-view-mode', autoMode);
    } catch {
      // localStorage no disponible: se ignora.
    }
  }, [bothPanelsOpen]);

  // Cerrar menú contextual al hacer clic fuera o presionar Esc
  useEffect(() => {
    if (!tabContextMenu) return;
    const close = () => setTabContextMenu(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setTabContextMenu(null);
    };
    window.addEventListener('click', close);
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('click', close);
      window.removeEventListener('keydown', onKey);
    };
  }, [tabContextMenu]);

  const activeTab = useMemo(() => tabs.find((t) => t.id === activeTabId) ?? tabs[tabs.length - 1] ?? null, [tabs, activeTabId]);
  const activeFilteredDiff = useMemo(
    () => (activeTab?.kind === 'diff' ? filterDiffText(activeTab.diffText, diffFilterQuery, activeTab.path) : null),
    [activeTab, diffFilterQuery],
  );
  const activeDiffStats = useMemo(
    () =>
      activeTab?.kind === 'diff'
        ? computeDiffStats(activeFilteredDiff ? activeFilteredDiff.filtered : activeTab.diffText)
        : null,
    [activeTab, activeFilteredDiff],
  );

  // Mostrar indicador visual brevemente cuando se abre un archivo desde búsqueda
  useEffect(() => {
    if (activeTab && activeTab.kind === 'file') {
      const isTextFile = activeTab.fileKind === 'text';
      const hasTargetLine = activeTab.line !== undefined;

      if (isTextFile && hasTargetLine) {
        setShowSearchIndicator(true);
        // Limpiar timer anterior si existe
        if (indicatorTimerRef.current) {
          clearTimeout(indicatorTimerRef.current);
        }
        // Ocultar el indicador después de 2 segundos
        indicatorTimerRef.current = setTimeout(() => {
          setShowSearchIndicator(false);
          indicatorTimerRef.current = null;
        }, 2000);
        return;
      }
    }
    
    setShowSearchIndicator(false);
    if (indicatorTimerRef.current) {
      clearTimeout(indicatorTimerRef.current);
      indicatorTimerRef.current = null;
    }
    return () => {
      if (indicatorTimerRef.current) {
        clearTimeout(indicatorTimerRef.current);
      }
    };
  }, [activeTab]);

  async function handleSave(tab: EditorTab) {
    if (tab.kind !== 'file' || tab.fileKind !== 'text') return;
    setSavingId(tab.id);
    try {
      await onSaveFileTab(tab.id);
    } finally {
      setSavingId(null);
    }
  }

  // Los hooks deben llamarse SIEMPRE en el nivel superior del componente,
  // nunca dentro de ramas condicionales del JSX (Rules of Hooks).
  const currentTabId = activeTab?.id ?? null;
  const handleChangeContent = useCallback(
    (next: string) => {
      if (currentTabId !== null) onChangeFileContent(currentTabId, next);
    },
    [currentTabId, onChangeFileContent],
  );
  const handleEditorSave = useCallback(() => {
    if (activeTab) void handleSave(activeTab);
  }, [activeTab]); // eslint-disable-line react-hooks/exhaustive-deps

  // Handlers para persistir cursor y scroll
  const handleCursorChange = useCallback((tabId: string, offset: number, selectionLen = 0) => {
    onUpdateTabCursor?.(tabId, offset, selectionLen);
  }, [onUpdateTabCursor]);

  const handleScrollChange = useCallback((tabId: string, top: number) => {
    onUpdateTabScroll?.(tabId, top);
  }, [onUpdateTabScroll]);

  // Atajos globales del editor (configurables en Ajustes > Atajos de teclado)
  const shortcutMap = useMemo(
    () => ({ ...DEFAULT_EDITOR_SHORTCUTS, ...(editorShortcuts ?? {}) }),
    [editorShortcuts],
  );
  useEffect(() => {
    function handleGlobalKeyDown(e: KeyboardEvent) {
      if (shortcutMatches(e, shortcutMap.toggle_wrap)) {
        e.preventDefault();
        toggleWordWrap();
        return;
      }
      if (shortcutMatches(e, shortcutMap.quick_open)) {
        e.preventDefault();
        onQuickOpen?.();
        return;
      }
      if (shortcutMatches(e, shortcutMap.find_in_project)) {
        e.preventDefault();
        onFindInProject?.();
        return;
      }
      if (shortcutMatches(e, shortcutMap.find)) {
        e.preventDefault();
        if (activeTab && activeTab.kind === 'file' && activeTab.fileKind === 'text') {
          findBarContentRef.current = activeTab.content;
          setGoToLineVisible(false);
          setFindBarVisible(true);
          setFindBarReplaceVisible(false);
        }
        return;
      }
      if (shortcutMatches(e, shortcutMap.replace)) {
        if (activeTab && activeTab.kind === 'file' && activeTab.fileKind === 'text') {
          e.preventDefault();
          findBarContentRef.current = activeTab.content;
          setGoToLineVisible(false);
          setFindBarVisible(true);
          setFindBarReplaceVisible(true);
        }
        return;
      }
      if (shortcutMatches(e, shortcutMap.goto_line)) {
        if (activeTab && activeTab.kind === 'file' && activeTab.fileKind === 'text') {
          e.preventDefault();
          setFindBarVisible(false);
          setGoToLineInput('');
          setGoToLineVisible(true);
          window.requestAnimationFrame(() => {
            goToLineInputRef.current?.focus();
          });
        }
        return;
      }
      if (shortcutMatches(e, shortcutMap.save)) {
        e.preventDefault();
        handleEditorSave();
      }
    }
    window.addEventListener('keydown', handleGlobalKeyDown);
    return () => window.removeEventListener('keydown', handleGlobalKeyDown);
  }, [activeTab, onFindInProject, onQuickOpen, toggleWordWrap, shortcutMap, handleEditorSave]);

  const handleFindNavigate = useCallback(
    (line: number, col: number) => {
      if (activeTab && activeTab.kind === 'file') {
        window.dispatchEvent(
          new CustomEvent('editor-navigate-to-line', {
            detail: { tabId: activeTab.id, line, colOffset: col },
          }),
        );
      }
    },
    [activeTab],
  );

  const handleGoToLineSubmit = useCallback(
    (rawValue: string) => {
      if (!activeTab || activeTab.kind !== 'file') return;
      const trimmed = rawValue.trim();
      const match = /^(\d+)(?::(\d+))?$/.exec(trimmed);
      if (!match) return;
      const totalLines = activeTab.content.split('\n').length;
      const line = Math.max(1, Math.min(Number.parseInt(match[1], 10), totalLines));
      const colNum = match[2] ? Math.max(1, Number.parseInt(match[2], 10)) : 1;
      window.dispatchEvent(
        new CustomEvent('editor-navigate-to-line', {
          detail: { tabId: activeTab.id, line, colOffset: colNum - 1 },
        }),
      );
      setGoToLineVisible(false);
    },
    [activeTab],
  );

  const handleMatchesChange = useCallback(
    (matches: MatchHighlight[], idx: number) => {
      setMatchHighlights(matches);
      setActiveMatchIdx(idx);
    },
    [],
  );

  return (
    <section className="editor-pane" aria-label="Editor y visor central">
      {tabs.length > 0 && (
        <div className="editor-tabs-bar" role="tablist">
          {tabs.map((tab) => {
            const isActive = activeTab?.id === tab.id;
            const isDirty =
              tab.kind === 'file' && tab.fileKind === 'text' && tab.content !== tab.savedContent;
            const label =
              tab.kind === 'artifact'
                ? tab.artifact.filename
                : tab.kind === 'diff'
                  ? `${basename(tab.path)} (Cambios)`
                  : tab.kind === 'preview'
                    ? tab.title
                    : basename(tab.path);
            const fullTitle =
              tab.kind === 'artifact'
                ? tab.artifact.title
                : tab.kind === 'diff'
                  ? `Diff: ${tab.path}`
                  : tab.kind === 'preview'
                    ? `${tab.title} (${tab.items.length} ${tab.items.length === 1 ? 'diseño' : 'diseños'})`
                    : tab.path;
            return (
              <div
                key={tab.id}
                className={`editor-tab ${isActive ? 'active' : ''}`}
                title={fullTitle}
                onContextMenu={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  setTabContextMenu({ x: e.clientX, y: e.clientY, tabId: tab.id });
                  // Ajustar posicion tras renderizar para que el menu
                  // quede completo en pantalla cerca de las orillas.
                  window.requestAnimationFrame(() => {
                    const el = document.querySelector<HTMLElement>('.context-menu');
                    if (!el) return;
                    const rect = el.getBoundingClientRect();
                    const margin = 8;
                    const x = Math.min(
                      e.clientX,
                      Math.max(margin, window.innerWidth - rect.width - margin),
                    );
                    const y = Math.min(
                      e.clientY,
                      Math.max(margin, window.innerHeight - rect.height - margin),
                    );
                    setTabContextMenu((prev) => (prev ? { ...prev, x, y } : prev));
                  });
                }}
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  className="editor-tab-btn"
                  onClick={() => onSelectTab(tab.id)}
                >
                  <TabIcon tab={tab} />
                  <span className="editor-tab-label">{label}</span>
                  {isDirty && <span className="editor-dirty-dot" title="Cambios sin guardar" />}
                </button>
                <button
                  type="button"
                  className="editor-tab-close"
                  onClick={(e) => {
                    e.stopPropagation();
                    onCloseTab(tab.id);
                  }}
                  aria-label={`Cerrar ${label}`}
                >
                  <X size={12} />
                </button>
              </div>
            );
          })}
        </div>
      )}

      {!activeTab ? (
        !hasFolderOpen ? (
          <div className="editor-welcome">
            <div className="editor-welcome-brand">
              <Cpu size={40} strokeWidth={1.6} className="editor-welcome-icon" />
              <h1 className="editor-welcome-title">GraviQwen 4 IDE</h1>
              <p className="editor-welcome-subtitle">
                Chatea libremente a la derecha sin abrir carpeta o selecciona un proyecto local.
              </p>
            </div>

            {onOpenProjectModal && (
              <div className="editor-welcome-actions">
                <button
                  type="button"
                  className="btn-primary editor-welcome-primary-btn"
                  onClick={onOpenProjectModal}
                >
                  <FolderOpen size={15} />
                  <span>Abrir carpeta</span>
                </button>
              </div>
            )}

            {projects.length > 0 && onSelectProject && (
              <div className="editor-welcome-recent">
                <div className="editor-welcome-recent-title">Proyectos recientes</div>
                <div className="editor-welcome-recent-list">
                  {projects.slice(0, 6).map((proj) => (
                    <div key={proj.id} className="editor-welcome-recent-row">
                      <button
                        type="button"
                        className="editor-welcome-recent-item"
                        onClick={() => onSelectProject(proj.id)}
                        title={proj.root_path}
                      >
                        <span className="editor-welcome-recent-name">{proj.name}</span>
                        <span className="editor-welcome-recent-path">{proj.root_path}</span>
                      </button>
                      {onDeleteProject && (
                        <button
                          type="button"
                          className="editor-welcome-recent-remove"
                          title="Quitar de la lista de recientes (no borra los archivos)"
                          aria-label={`Quitar ${proj.name} de recientes`}
                          onClick={() => onDeleteProject(proj)}
                        >
                          <X size={13} />
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        ) : (
          <div className="editor-empty">
            <Code2 size={32} style={{ color: 'var(--accent)', opacity: 0.7 }} />
            <div style={{ fontWeight: 600, fontSize: '14px', color: 'var(--text-primary)' }}>
              Editor y Visor Multimedia
            </div>
            <p style={{ margin: 0, fontSize: '12.5px', color: 'var(--text-muted)', maxWidth: '380px' }}>
              Abre cualquier archivo desde el explorador izquierdo (<kbd>Ctrl+Shift+O</kbd>) o haz clic en un enlace del chat para editar codigo (<kbd>Ctrl+S</kbd> para guardar), ver imagenes, PDFs o reproducir videos.
            </p>
          </div>
        )
      ) : activeTab.kind === 'artifact' ? (
        <div className="editor-body-wrap">
          <div className="editor-breadcrumb-bar">
            <span className="editor-breadcrumb-text">
              Planes &gt; {activeTab.artifact.filename}
            </span>
            <span className="pill">{activeTab.artifact.title}</span>
          </div>
          <div className="editor-markdown-scroll markdown-body">
            <MarkdownView content={activeTab.artifact.content} onOpenFile={onOpenFile} />
          </div>
        </div>
      ) : activeTab.kind === 'preview' ? (
        <PreviewGalleryView
          title={activeTab.title}
          items={activeTab.items}
          activeIndex={activeTab.activeIndex}
          reloadSignal={previewReloadSignal}
          onSelectIndex={(idx) => onUpdatePreviewTabIndex?.(activeTab.id, idx)}
          onLoadFileContent={
            onLoadPreviewFileContent ?? (async () => '')
          }
          onBuildExternalUrl={onBuildExternalPreviewUrl}
          onOpenCodeFile={(p) => onOpenFile(p)}
          onChooseDesign={onChoosePreviewDesign}
        />
      ) : activeTab.kind === 'diff' ? (
        <div className="editor-body-wrap">
          <div className="editor-breadcrumb-bar">
            <span className="editor-breadcrumb-text" title={activeTab.path}>
              Cambios › {activeTab.path}
            </span>
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', flexShrink: 0 }}>
              <div className="diff-filter-wrap">
                <Search size={11} style={{ color: 'var(--text-muted)', flexShrink: 0 }} />
                <input
                  type="text"
                  className="diff-filter-input"
                  value={diffFilterQuery}
                  onChange={(e) => setDiffFilterQuery(e.target.value)}
                  placeholder="Filtrar (f:ruta o texto)"
                  aria-label="Filtrar diff"
                />
                {diffFilterQuery && (
                  <button
                    type="button"
                    className="btn-icon-subtle"
                    onClick={() => setDiffFilterQuery('')}
                    aria-label="Limpiar filtro de diff"
                  >
                    <X size={10} />
                  </button>
                )}
              </div>
              {activeFilteredDiff && activeFilteredDiff.totalFiles > 1 && (
                <span className="diff-filter-meta">
                  {activeFilteredDiff.matchedFiles}/{activeFilteredDiff.totalFiles}
                </span>
              )}
              {activeDiffStats && (
                <span className="diff-tab-stats" title="Lineas agregadas y eliminadas">
                  <span style={{ color: 'var(--emerald)' }}>+{activeDiffStats.added}</span>{' '}
                  <span style={{ color: 'var(--rose)' }}>-{activeDiffStats.removed}</span>
                </span>
              )}
              <div className="diff-mode-switch" role="group" aria-label="Modo de vista del diff">
                <button
                  type="button"
                  className={`diff-mode-btn ${diffViewMode === 'side-by-side' ? 'active' : ''}`}
                  onClick={() => handleChangeDiffMode('side-by-side')}
                  aria-pressed={diffViewMode === 'side-by-side'}
                  title="Vista lado a lado"
                >
                  <Columns2 size={12} />
                  <span>Lado a lado</span>
                </button>
                <button
                  type="button"
                  className={`diff-mode-btn ${diffViewMode === 'unified' ? 'active' : ''}`}
                  onClick={() => handleChangeDiffMode('unified')}
                  aria-pressed={diffViewMode === 'unified'}
                  title="Vista unificada"
                >
                  <Rows3 size={12} />
                  <span>Unificado</span>
                </button>
              </div>
              <span className="pill">{activeTab.status}</span>
              {!activeTab.isConsolidated && (
                <button
                  type="button"
                  className="btn-secondary"
                  style={{ padding: '3px 8px', fontSize: '11.5px' }}
                  onClick={() => onOpenFile(activeTab.path)}
                >
                  <Code2 size={12} />
                  <span>Abrir archivo</span>
                </button>
              )}
            </div>
          </div>
          <div className="editor-diff-scroll">
            <UnifiedDiffView
              diffText={activeFilteredDiff ? activeFilteredDiff.filtered : activeTab.diffText}
              mode={diffViewMode}
              showLineNumbers
            />
          </div>
        </div>
      ) : (
        <div className="editor-body-wrap">
          <div className="editor-breadcrumb-bar">
            <span className="editor-breadcrumb-text" title={activeTab.path}>
              {activeTab.path.split('/').join(' › ')}
              {breadcrumbSymbol?.tabId === activeTab.id && breadcrumbSymbol.symbol && (
                <>
                  {' › '}
                  <span
                    style={{
                      fontWeight: 600,
                      color: 'var(--text-primary)',
                      fontFamily: 'var(--font-mono)',
                    }}
                    title={`Primera línea visible: ${breadcrumbSymbol.firstVisibleLine}`}
                  >
                    {breadcrumbSymbol.symbol}
                  </span>
                </>
              )}
              {activeTab.line ? ` (L${activeTab.line})` : ''}
            </span>
            {showSearchIndicator && (
              <span className="search-indicator-badge" title="Archivo abierto desde búsqueda — listo para editar">
                ✏️ Listo para editar
              </span>
            )}
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', flexShrink: 0 }}>
              {activeTab.fileKind === 'text' && activeTab.path.toLowerCase().endsWith('.md') && (
                <button
                  type="button"
                  className="btn-secondary"
                  style={{ padding: '3px 8px', fontSize: '11.5px' }}
                  onClick={() =>
                    setMdPreview((prev) => ({ ...prev, [activeTab.id]: !prev[activeTab.id] }))
                  }
                >
                  <Eye size={12} />
                  <span>{mdPreview[activeTab.id] ? 'Editar' : 'Vista previa'}</span>
                </button>
              )}
              {activeTab.fileKind === 'text' && isWebPreviewablePath(activeTab.path) && (() => {
                const defaultMode: 'code' | 'preview' | 'split' = activeTab.path.toLowerCase().endsWith('.svg')
                  ? 'preview'
                  : 'code';
                const currentMode = webPreviewMode[activeTab.id] ?? defaultMode;
                const filePreviewUrl =
                  activeTab.previewUrl ??
                  (onBuildExternalPreviewUrl ? onBuildExternalPreviewUrl(activeTab.path) : null);
                return (
                  <>
                    <div className="preview-mode-group" role="group" aria-label="Modo de vista web">
                      <button
                        type="button"
                        className={`preview-mode-btn ${currentMode === 'code' ? 'active' : ''}`}
                        onClick={() => setWebPreviewMode((prev) => ({ ...prev, [activeTab.id]: 'code' }))}
                        title="Solo código"
                      >
                        <Code2 size={12} />
                        <span>Código</span>
                      </button>
                      <button
                        type="button"
                        className={`preview-mode-btn ${currentMode === 'split' ? 'active' : ''}`}
                        onClick={() => setWebPreviewMode((prev) => ({ ...prev, [activeTab.id]: 'split' }))}
                        title="Código y vista previa en paralelo"
                      >
                        <Columns2 size={12} />
                        <span>Dividido</span>
                      </button>
                      <button
                        type="button"
                        className={`preview-mode-btn ${currentMode === 'preview' ? 'active' : ''}`}
                        onClick={() => setWebPreviewMode((prev) => ({ ...prev, [activeTab.id]: 'preview' }))}
                        title="Vista previa interactiva"
                      >
                        <Eye size={12} />
                        <span>Vista previa</span>
                      </button>
                    </div>
                    {currentMode !== 'code' && (
                      <>
                        <ViewportSwitcher
                          viewport={filePreviewViewport}
                          onChange={setFilePreviewViewport}
                        />
                        <button
                          type="button"
                          className="btn-secondary"
                          style={{ padding: '3px 7px', fontSize: '11.5px' }}
                          onClick={() => setFilePreviewReload((n) => n + 1)}
                          title="Recargar vista previa"
                        >
                          <RefreshCw size={12} />
                        </button>
                      </>
                    )}
                    {filePreviewUrl && (
                      <a
                        href={filePreviewUrl}
                        target="_blank"
                        rel="noreferrer"
                        className="btn-secondary"
                        style={{ padding: '3px 8px', fontSize: '11.5px', textDecoration: 'none' }}
                        title="Abrir en una pestaña nueva del navegador"
                      >
                        <ExternalLink size={12} />
                        <span>Externo</span>
                      </a>
                    )}
                  </>
                );
              })()}
              {activeTab.fileKind === 'pdf' && activeTab.rawUrl && (
                <a
                  href={activeTab.rawUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="btn-secondary"
                  style={{ padding: '3px 8px', fontSize: '11.5px', textDecoration: 'none' }}
                  title="Abrir PDF en una pestana nueva del navegador"
                >
                  <ExternalLink size={12} />
                  <span>Abrir externo</span>
                </a>
              )}
              {activeTab.fileKind === 'text' && (
                <>
                  <button
                    type="button"
                    className="btn-secondary"
                    style={{ padding: '3px 8px', fontSize: '11.5px' }}
                    onClick={async () => {
                      const ok = await copyTextToClipboard(activeTab.content);
                      if (ok) {
                        setCopiedId(activeTab.id);
                        window.setTimeout(() => setCopiedId(null), 1500);
                      }
                    }}
                  >
                    {copiedId === activeTab.id ? (
                      <Check size={12} style={{ color: 'var(--emerald)' }} />
                    ) : (
                      <Copy size={12} />
                    )}
                    <span>{copiedId === activeTab.id ? 'Copiado' : 'Copiar'}</span>
                  </button>
                  <button
                    type="button"
                    className={
                      activeTab.content !== activeTab.savedContent ? 'btn-primary' : 'btn-secondary'
                    }
                    style={{ padding: '3px 9px', fontSize: '11.5px' }}
                    disabled={
                      activeTab.content === activeTab.savedContent || savingId === activeTab.id
                    }
                    onClick={() => void handleSave(activeTab)}
                    title="Guardar cambios en disco (Ctrl+S)"
                  >
                    <Save size={12} />
                    <span>{savingId === activeTab.id ? 'Guardando...' : 'Guardar'}</span>
                  </button>
                </>
              )}
            </div>
          </div>

          {activeTab.fileKind === 'image' && activeTab.rawUrl ? (
            <ImageZoomViewer src={activeTab.rawUrl} alt={activeTab.path} />
          ) : activeTab.fileKind === 'video' && activeTab.rawUrl ? (
            <div className="media-stage">
              <video
                key={activeTab.rawUrl}
                src={activeTab.rawUrl}
                controls
                preload="metadata"
                className="media-video-player"
              />
            </div>
          ) : activeTab.fileKind === 'audio' && activeTab.rawUrl ? (
            <div className="media-stage">
              <div className="media-audio-card">
                <Music size={28} style={{ color: 'var(--amber)' }} />
                <div style={{ fontFamily: 'var(--font-mono)', fontSize: '13px' }}>
                  {basename(activeTab.path)}
                </div>
                <audio
                  key={activeTab.rawUrl}
                  src={activeTab.rawUrl}
                  controls
                  className="media-audio-player"
                />
              </div>
            </div>
          ) : activeTab.fileKind === 'pdf' && activeTab.rawUrl ? (
            <div className="media-pdf-stage">
              <iframe
                key={activeTab.rawUrl}
                src={activeTab.rawUrl}
                title={activeTab.path}
                className="media-pdf-frame"
              />
            </div>
          ) : activeTab.fileKind === 'text' && mdPreview[activeTab.id] ? (
            <div className="editor-markdown-scroll markdown-body">
              <MarkdownView content={activeTab.content} onOpenFile={onOpenFile} />
            </div>
          ) : activeTab.fileKind === 'text' &&
            isWebPreviewablePath(activeTab.path) &&
            (webPreviewMode[activeTab.id] ?? (activeTab.path.toLowerCase().endsWith('.svg') ? 'preview' : 'code')) === 'preview' ? (
            <HtmlPreviewFrame
              content={activeTab.content}
              kind={getWebPreviewKind(activeTab.path)}
              title={activeTab.path}
              viewport={filePreviewViewport}
              reloadKey={filePreviewReload}
              srcUrl={resolvePreviewSrcUrl(activeTab, onBuildExternalPreviewUrl)}
              srcDocBaseUrl={resolvePreviewBaseUrl(activeTab, onBuildExternalPreviewUrl)}
            />
          ) : activeTab.fileKind === 'text' &&
            isWebPreviewablePath(activeTab.path) &&
            webPreviewMode[activeTab.id] === 'split' ? (
            <div className="editor-web-split">
              <div className="editor-web-split-code">
                <CodeTextEditor
                  key={activeTab.id}
                  tabId={activeTab.id}
                  path={activeTab.path}
                  content={activeTab.content}
                  targetLine={activeTab.line}
                  scrollNonce={activeTab.scrollNonce}
                  readOnly={false}
                  onSymbolChange={(symbol, line) =>
                    handleSymbolChange(activeTab.id, symbol, line)
                  }
                  onChange={handleChangeContent}
                  matchHighlights={findBarVisible ? matchHighlights : undefined}
                  activeMatchIdx={findBarVisible ? activeMatchIdx : undefined}
                  initialCursorOffset={activeTab.cursorOffset}
                  initialScrollTop={activeTab.scrollTop}
                  onCursorChange={(offset, selectionLen) =>
                    handleCursorChange(activeTab.id, offset, selectionLen)
                  }
                  onScrollChange={(top) => handleScrollChange(activeTab.id, top)}
                  wordWrap={wordWrap}
                />
              </div>
              <div className="editor-web-split-preview">
                <HtmlPreviewFrame
                  content={activeTab.content}
                  kind={getWebPreviewKind(activeTab.path)}
                  title={activeTab.path}
                  viewport={filePreviewViewport}
                  reloadKey={filePreviewReload}
                  srcUrl={resolvePreviewSrcUrl(activeTab, onBuildExternalPreviewUrl)}
                  srcDocBaseUrl={resolvePreviewBaseUrl(activeTab, onBuildExternalPreviewUrl)}
                />
              </div>
            </div>
          ) : (
            <>
              <CodeTextEditor
                key={activeTab.id}
                tabId={activeTab.id}
                path={activeTab.path}
                content={activeTab.content}
                targetLine={activeTab.line}
                scrollNonce={activeTab.scrollNonce}
                readOnly={activeTab.fileKind !== 'text'}
                onSymbolChange={(symbol, line) =>
                  handleSymbolChange(activeTab.id, symbol, line)
                }
                onChange={handleChangeContent}
                matchHighlights={findBarVisible ? matchHighlights : undefined}
                activeMatchIdx={findBarVisible ? activeMatchIdx : undefined}
                initialCursorOffset={activeTab.cursorOffset}
                initialScrollTop={activeTab.scrollTop}
                onCursorChange={(offset, selectionLen) =>
                  handleCursorChange(activeTab.id, offset, selectionLen)
                }
                onScrollChange={(top) => handleScrollChange(activeTab.id, top)}
                wordWrap={wordWrap}
              />
              <EditorFindBar
                content={activeTab.content}
                visible={findBarVisible}
                showReplace={findBarReplaceVisible}
                readOnly={activeTab.fileKind !== 'text'}
                onToggleReplace={() => setFindBarReplaceVisible((v) => !v)}
                onReplaceContent={handleChangeContent}
                onClose={() => {
                  setFindBarVisible(false);
                  setFindBarReplaceVisible(false);
                  setMatchHighlights([]);
                  setActiveMatchIdx(0);
                }}
                onNavigate={handleFindNavigate}
                onMatchesChange={handleMatchesChange}
              />
              {goToLineVisible && (
                <div
                  className="editor-goto-bar"
                  onKeyDown={(e) => {
                    if (e.key === 'Escape') {
                      e.preventDefault();
                      setGoToLineVisible(false);
                    }
                  }}
                >
                  <input
                    ref={goToLineInputRef}
                    type="text"
                    className="editor-goto-input"
                    value={goToLineInput}
                    onChange={(e) => setGoToLineInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        handleGoToLineSubmit(goToLineInput);
                      }
                    }}
                    placeholder={`Ir a linea (1-${activeTab.content.split('\n').length}) o L:Col`}
                    aria-label="Ir a linea"
                  />
                  <button
                    type="button"
                    className="editor-find-close"
                    onClick={() => setGoToLineVisible(false)}
                    title="Cerrar (Esc)"
                    aria-label="Cerrar Ir a linea"
                  >
                    <X size={14} />
                  </button>
                </div>
              )}
            </>
          )}
        </div>
      )}

      {tabContextMenu && (
        <div
          className="context-menu"
          style={{ left: `${tabContextMenu.x}px`, top: `${tabContextMenu.y}px` }}
          onClick={(e) => e.stopPropagation()}
          role="menu"
        >
          {(() => {
            const tab = tabs.find((t) => t.id === tabContextMenu.tabId);
            if (!tab) return null;
            const isDirty =
              tab.kind === 'file' && tab.fileKind === 'text' && tab.content !== tab.savedContent;

            return (
              <>
                <button
                  type="button"
                  className="context-menu-item"
                  onClick={() => {
                    setTabContextMenu(null);
                    onCloseTab(tab.id);
                  }}
                >
                  <XCircle size={13} />
                  <span>Cerrar</span>
                  <span className="context-menu-kbd">Ctrl+F4</span>
                </button>
                <button
                  type="button"
                  className="context-menu-item"
                  onClick={() => {
                    setTabContextMenu(null);
                    onCloseOtherTabs?.(tab.id);
                  }}
                >
                  <XSquare size={13} />
                  <span>Cerrar otros</span>
                </button>
                <button
                  type="button"
                  className="context-menu-item"
                  onClick={() => {
                    setTabContextMenu(null);
                    onCloseTabsToRight?.(tab.id);
                  }}
                >
                  <XSquare size={13} />
                  <span>Cerrar a la derecha</span>
                </button>
                <button
                  type="button"
                  className="context-menu-item"
                  onClick={() => {
                    setTabContextMenu(null);
                    onCloseSavedTabs?.();
                  }}
                >
                  <XCircle size={13} />
                  <span>Cerrar guardados</span>
                  <span className="context-menu-kbd">Ctrl+K U</span>
                </button>
                <button
                  type="button"
                  className="context-menu-item"
                  onClick={() => {
                    setTabContextMenu(null);
                    onCloseAllTabs?.();
                  }}
                >
                  <XCircle size={13} />
                  <span>Cerrar todos</span>
                  <span className="context-menu-kbd">Ctrl+K W</span>
                </button>

                <div className="context-menu-sep" />

                <button
                  type="button"
                  className="context-menu-item"
                  onClick={() => {
                    setTabContextMenu(null);
                    if (tab.kind === 'file') {
                      void copyTextToClipboard(tab.path);
                    }
                  }}
                >
                  <CopyIcon size={13} />
                  <span>Copiar ruta</span>
                </button>
                <button
                  type="button"
                  className="context-menu-item"
                  onClick={() => {
                    setTabContextMenu(null);
                    if (tab.kind === 'file') {
                      onOpenFile(tab.path);
                    }
                  }}
                >
                  <FolderOpen size={13} />
                  <span>Revelar en explorador</span>
                </button>

                {isDirty && (
                  <>
                    <div className="context-menu-sep" />
                    <button
                      type="button"
                      className="context-menu-item"
                      onClick={() => {
                        setTabContextMenu(null);
                        void handleSave(tab);
                      }}
                    >
                      <Save size={13} />
                      <span>Guardar</span>
                      <span className="context-menu-kbd">Ctrl+S</span>
                    </button>
                  </>
                )}
              </>
            );
          })()}
        </div>
      )}
    </section>
  );
});

export default EditorPane;
