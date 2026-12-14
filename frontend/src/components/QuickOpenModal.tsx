import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  FileText,
  FileCode,
  FileJson,
  FileImage,
  FileSpreadsheet,
  File as FileGeneric,
  Search,
  X,
} from 'lucide-react';
import { api } from '../api';

interface QuickOpenModalProps {
  visible: boolean;
  projectId: string | null;
  sessionId?: string | null;
  onClose: () => void;
  onOpenFile: (path: string) => void;
}

const MAX_RESULTS = 80;

/** Devuelve la extensión en minúsculas de una ruta (sin punto inicial). */
function extOf(path: string): string {
  const base = path.split('/').pop() ?? path;
  const dot = base.lastIndexOf('.');
  if (dot <= 0) return '';
  return base.slice(dot + 1).toLowerCase();
}

/** Icono según extensión, estilo VS Code. */
function iconFor(path: string) {
  const ext = extOf(path);
  const cls = 'quick-open-item-icon';
  switch (ext) {
    case 'ts':
    case 'tsx':
    case 'js':
    case 'jsx':
    case 'mjs':
    case 'cjs':
      return <FileCode size={14} className={`${cls} ext-ts`} />;
    case 'json':
    case 'jsonc':
      return <FileJson size={14} className={`${cls} ext-json`} />;
    case 'png':
    case 'jpg':
    case 'jpeg':
    case 'gif':
    case 'webp':
    case 'svg':
    case 'ico':
      return <FileImage size={14} className={`${cls} ext-img`} />;
    case 'csv':
    case 'xls':
    case 'xlsx':
      return <FileSpreadsheet size={14} className={`${cls} ext-sheet`} />;
    case 'md':
    case 'txt':
    case 'rst':
      return <FileText size={14} className={`${cls} ext-text`} />;
    case '':
      return <FileGeneric size={14} className={`${cls} ext-generic`} />;
    default:
      return <FileText size={14} className={`${cls} ext-code`} />;
  }
}

/**
 * Divide la ruta en nombre base y directorio padre para resaltar el match.
 */
function splitPath(path: string): { name: string; dir: string } {
  const idx = path.lastIndexOf('/');
  if (idx === -1) return { name: path, dir: '' };
  return { name: path.slice(idx + 1), dir: path.slice(0, idx + 1) };
}

/**
 * Resalta las coincidencias del query dentro del nombre del archivo.
 * Devuelve fragmentos [texto, esMatch?].
 */
function highlightMatches(text: string, query: string): React.ReactNode[] {
  if (!query) return [text];
  const q = query.trim().toLowerCase();
  if (!q) return [text];
  const lower = text.toLowerCase();
  const parts: React.ReactNode[] = [];
  let i = 0;
  let key = 0;
  while (i < text.length) {
    const found = lower.indexOf(q, i);
    if (found === -1) {
      parts.push(text.slice(i));
      break;
    }
    if (found > i) parts.push(text.slice(i, found));
    parts.push(
      <mark key={key++} className="quick-open-match">
        {text.slice(found, found + q.length)}
      </mark>,
    );
    i = found + q.length;
  }
  return parts;
}

/**
 * Quick Open (Ctrl+Shift+O): paleta flotante estilo VS Code / Antigravity
 * que lista los archivos del proyecto activo y permite filtrarlos por nombre.
 */
export const QuickOpenModal = memo(function QuickOpenModal({
  visible,
  projectId,
  sessionId,
  onClose,
  onOpenFile,
}: QuickOpenModalProps) {
  const [files, setFiles] = useState<string[]>([]);
  const [query, setQuery] = useState('');
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [loading, setLoading] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);

  // Cargar la lista de archivos al abrir el modal.
  useEffect(() => {
    if (!visible || !projectId) return;
    let cancelled = false;
    setLoading(true);
    setQuery('');
    setSelectedIdx(0);
    api
      .listProjectFiles(projectId, sessionId)
      .then((res) => {
        if (!cancelled) setFiles(res.files ?? []);
      })
      .catch(() => {
        if (!cancelled) setFiles([]);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [visible, projectId, sessionId]);

  // Enfocar el input al abrir.
  useEffect(() => {
    if (visible) {
      window.requestAnimationFrame(() => inputRef.current?.focus());
    }
  }, [visible]);

  // Fuzzy-ish filter: subsecuencia case-insensitive sobre la ruta.
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return files.slice(0, MAX_RESULTS);
    const terms = q.split(/\s+/);
    const out: string[] = [];
    for (const f of files) {
      const lower = f.toLowerCase();
      let ok = true;
      for (const t of terms) {
        if (!lower.includes(t)) {
          ok = false;
          break;
        }
      }
      if (ok) {
        out.push(f);
        if (out.length >= MAX_RESULTS) break;
      }
    }
    return out;
  }, [files, query]);

  // Mantener la selección visible en la lista.
  useEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const item = list.children[selectedIdx] as HTMLElement | undefined;
    item?.scrollIntoView({ block: 'nearest' });
  }, [selectedIdx, filtered]);

  const handleAccept = useCallback(
    (idx: number) => {
      const path = filtered[idx];
      if (!path) return;
      onOpenFile(path);
      onClose();
    },
    [filtered, onOpenFile, onClose],
  );

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
        return;
      }
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setSelectedIdx((i) => Math.min(i + 1, filtered.length - 1));
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        setSelectedIdx((i) => Math.max(i - 1, 0));
        return;
      }
      if (e.key === 'Enter') {
        e.preventDefault();
        handleAccept(selectedIdx);
      }
    },
    [filtered.length, selectedIdx, handleAccept, onClose],
  );

  if (!visible) return null;

  const q = query.trim();

  return (
    <div
      className="quick-open-overlay"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="quick-open-modal" role="dialog" aria-label="Ir a archivo">
        <div className="quick-open-input-row">
          <Search size={15} className="quick-open-icon" />
          <input
            ref={inputRef}
            type="text"
            className="quick-open-input"
            value={query}
            placeholder="Buscar archivo por nombre…"
            aria-label="Filtrar archivos"
            onChange={(e) => {
              setQuery(e.target.value);
              setSelectedIdx(0);
            }}
            onKeyDown={handleKeyDown}
          />
          {query && (
            <button
              type="button"
              className="quick-open-clear"
              onClick={() => {
                setQuery('');
                setSelectedIdx(0);
                inputRef.current?.focus();
              }}
              title="Limpiar búsqueda"
              aria-label="Limpiar búsqueda"
            >
              <X size={13} />
            </button>
          )}
        </div>
        <div className="quick-open-list" ref={listRef}>
          {loading ? (
            <div className="quick-open-empty">Cargando archivos…</div>
          ) : filtered.length === 0 ? (
            <div className="quick-open-empty">
              {query ? 'Sin coincidencias' : 'No hay archivos en el proyecto'}
            </div>
          ) : (
            filtered.map((f, idx) => {
              const { name, dir } = splitPath(f);
              return (
                <button
                  key={f}
                  type="button"
                  className={`quick-open-item ${idx === selectedIdx ? 'selected' : ''}`}
                  onMouseEnter={() => setSelectedIdx(idx)}
                  onClick={() => handleAccept(idx)}
                >
                  {iconFor(f)}
                  <span className="quick-open-item-path">
                    {dir && (
                      <span className="quick-open-item-dir">{dir}</span>
                    )}
                    <span className="quick-open-item-name">
                      {highlightMatches(name, q)}
                    </span>
                  </span>
                </button>
              );
            })
          )}
        </div>
        <div className="quick-open-footer">
          <span className="quick-open-kbd">↑↓</span>
          <span>navegar</span>
          <span className="quick-open-kbd">Enter</span>
          <span>abrir</span>
          <span className="quick-open-kbd">Esc</span>
          <span>cerrar</span>
        </div>
      </div>
    </div>
  );
});

export default QuickOpenModal;