import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Replace,
  ReplaceAll,
  X,
} from 'lucide-react';

interface EditorFindBarProps {
  content: string;
  visible: boolean;
  showReplace?: boolean;
  readOnly?: boolean;
  onToggleReplace?: () => void;
  onReplaceContent?: (nextContent: string) => void;
  onClose: () => void;
  onNavigate: (line: number, col: number) => void;
  onMatchesChange?: (matches: MatchInfo[], activeIdx: number) => void;
}

export interface MatchInfo {
  line: number; // 1-based
  col: number; // 0-based
  length: number;
  offset: number; // 0-based char offset in content
}

function findAllMatches(content: string, query: string, caseSensitive: boolean): MatchInfo[] {
  if (!query) return [];
  const matches: MatchInfo[] = [];
  const lines = content.split('\n');
  const flags = caseSensitive ? 'g' : 'gi';
  const escaped = query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const re = new RegExp(escaped, flags);

  let lineOffset = 0;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    let m: RegExpExecArray | null;
    re.lastIndex = 0;
    while ((m = re.exec(line)) !== null) {
      matches.push({
        line: i + 1,
        col: m.index,
        length: m[0].length,
        offset: lineOffset + m.index,
      });
      if (m[0].length === 0) re.lastIndex++;
    }
    lineOffset += line.length + 1;
  }
  return matches;
}

export const EditorFindBar = memo(function EditorFindBar({
  content,
  visible,
  showReplace = false,
  readOnly = false,
  onToggleReplace,
  onReplaceContent,
  onClose,
  onNavigate,
  onMatchesChange,
}: EditorFindBarProps) {
  const [query, setQuery] = useState('');
  const [replaceText, setReplaceText] = useState('');
  const [caseSensitive, setCaseSensitive] = useState(false);
  const [currentIdx, setCurrentIdx] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const replaceInputRef = useRef<HTMLInputElement | null>(null);

  const matches = useMemo(
    () => findAllMatches(content, query, caseSensitive),
    [content, query, caseSensitive],
  );

  useEffect(() => {
    setCurrentIdx(0);
  }, [query, caseSensitive]);

  useEffect(() => {
    setCurrentIdx((prev) => (matches.length === 0 ? 0 : Math.min(prev, matches.length - 1)));
  }, [matches.length]);

  useEffect(() => {
    if (onMatchesChange) {
      const clampedIdx = matches.length === 0 ? 0 : Math.min(currentIdx, matches.length - 1);
      onMatchesChange(matches, clampedIdx);
    }
  }, [matches, currentIdx, onMatchesChange]);

  useEffect(() => {
    if (visible) {
      window.requestAnimationFrame(() => {
        inputRef.current?.focus();
        inputRef.current?.select();
      });
    }
  }, [visible]);

  const goToMatch = useCallback(
    (idx: number) => {
      if (matches.length === 0) return;
      const clamped = ((idx % matches.length) + matches.length) % matches.length;
      setCurrentIdx(clamped);
      const m = matches[clamped];
      onNavigate(m.line, m.col);
    },
    [matches, onNavigate],
  );

  const handleReplaceCurrent = useCallback(() => {
    if (readOnly || !onReplaceContent || matches.length === 0) return;
    const clamped = Math.min(currentIdx, matches.length - 1);
    const m = matches[clamped];
    if (!m) return;
    const nextContent =
      content.slice(0, m.offset) + replaceText + content.slice(m.offset + m.length);
    onReplaceContent(nextContent);
  }, [readOnly, onReplaceContent, matches, currentIdx, content, replaceText]);

  const handleReplaceAll = useCallback(() => {
    if (readOnly || !onReplaceContent || matches.length === 0) return;
    let cursor = 0;
    const parts: string[] = [];
    for (const m of matches) {
      parts.push(content.slice(cursor, m.offset), replaceText);
      cursor = m.offset + m.length;
    }
    parts.push(content.slice(cursor));
    onReplaceContent(parts.join(''));
    setCurrentIdx(0);
  }, [readOnly, onReplaceContent, matches, content, replaceText]);

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
        return;
      }
      if (e.key === 'Enter') {
        e.preventDefault();
        if (document.activeElement === replaceInputRef.current) {
          if (e.ctrlKey || e.metaKey || e.altKey) {
            handleReplaceAll();
          } else {
            handleReplaceCurrent();
          }
          return;
        }
        if (e.shiftKey) {
          goToMatch(currentIdx - 1);
        } else {
          goToMatch(currentIdx + 1);
        }
      }
    },
    [currentIdx, goToMatch, handleReplaceAll, handleReplaceCurrent, onClose],
  );

  if (!visible) return null;

  const total = matches.length;
  const displayIdx = total > 0 ? Math.min(currentIdx, total - 1) + 1 : 0;

  return (
    <div className="editor-find-bar" onKeyDown={handleKeyDown}>
      <div className="editor-find-rows">
        <div className="editor-find-bar-inner">
          {!readOnly && onToggleReplace && (
            <button
              type="button"
              className="editor-find-nav"
              onClick={onToggleReplace}
              title={showReplace ? 'Ocultar reemplazar' : 'Mostrar reemplazar (Ctrl+H)'}
              aria-label="Alternar reemplazar"
              aria-expanded={showReplace}
            >
              {showReplace ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
            </button>
          )}
          <input
            ref={inputRef}
            type="text"
            className="editor-find-input"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Buscar"
            aria-label="Buscar en archivo"
          />
          <button
            type="button"
            className={`editor-find-toggle ${caseSensitive ? 'active' : ''}`}
            onClick={() => setCaseSensitive((v) => !v)}
            title="Coincidir mayusculas (Aa)"
            aria-pressed={caseSensitive}
          >
            Aa
          </button>
          <span className="editor-find-count">
            {query ? `${displayIdx}/${total}` : ''}
          </span>
          <button
            type="button"
            className="editor-find-nav"
            onClick={() => goToMatch(currentIdx - 1)}
            disabled={total === 0}
            title="Coincidencia anterior (Shift+Enter)"
            aria-label="Coincidencia anterior"
          >
            <ChevronUp size={14} />
          </button>
          <button
            type="button"
            className="editor-find-nav"
            onClick={() => goToMatch(currentIdx + 1)}
            disabled={total === 0}
            title="Coincidencia siguiente (Enter)"
            aria-label="Coincidencia siguiente"
          >
            <ChevronDown size={14} />
          </button>
          <button
            type="button"
            className="editor-find-close"
            onClick={onClose}
            title="Cerrar (Esc)"
            aria-label="Cerrar busqueda"
          >
            <X size={14} />
          </button>
        </div>

        {showReplace && !readOnly && (
          <div className="editor-find-bar-inner editor-replace-row">
            <span className="editor-replace-spacer" aria-hidden="true" />
            <input
              ref={replaceInputRef}
              type="text"
              className="editor-find-input"
              value={replaceText}
              onChange={(e) => setReplaceText(e.target.value)}
              placeholder="Reemplazar por..."
              aria-label="Reemplazar texto"
            />
            <button
              type="button"
              className="editor-find-nav"
              onClick={handleReplaceCurrent}
              disabled={total === 0}
              title="Reemplazar coincidencia actual (Enter)"
              aria-label="Reemplazar actual"
            >
              <Replace size={13} />
            </button>
            <button
              type="button"
              className="editor-find-nav"
              onClick={handleReplaceAll}
              disabled={total === 0}
              title="Reemplazar todo (Ctrl+Enter)"
              aria-label="Reemplazar todo"
            >
              <ReplaceAll size={13} />
            </button>
          </div>
        )}
      </div>
    </div>
  );
});

export default EditorFindBar;
