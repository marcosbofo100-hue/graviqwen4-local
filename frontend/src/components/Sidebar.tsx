import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  Archive,
  ArchiveRestore,
  ChevronDown,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  Clipboard,
  Code2,
  Copy,
  Download,
  FileCode2,
  FilePlus,
  FileText,
  Folder,
  FolderOpen,
  FolderPlus,
  GitBranch,
  GitFork,
  ListX,
  MessageSquare,
  Minimize2,
  MoreHorizontal,
  Pencil,
  Pin,
  PinOff,
  Plus,
  RefreshCw,
  Replace,
  ReplaceAll,
  Scissors,
  Search,
  Sparkles,
  Terminal,
  Trash2,
  X,
} from 'lucide-react';
import { FileTypeIcon } from './FileTypeIcon';
import { api } from '../api';
import { copyTextToClipboard } from './MarkdownView';
import type {
  Artifact,
  FileTreeEntry,
  GitChangeItem,
  SearchMatch,
  Session,
  SessionSearchResult,
} from '../types';

interface SidebarProps {
  projectId: string | null;
  projectName: string | null;
  projectRootPath: string | null;
  treeByDir: Record<string, FileTreeEntry[]>;
  expandedDirs: Record<string, boolean>;
  loadingDirs: Record<string, boolean>;
  selectedFilePath: string | null;
  onSelectFile: (path: string, line?: number) => void;
  onToggleDir: (dirPath: string) => void;
  onCollapseAllDirs: () => void;
  onRefreshTree: () => void;
  gitBranch: string | null;
  gitChanges: GitChangeItem[];
  onRefreshGit: () => void;
  onOpenGitDiff: (path: string) => void;
  onCreateFsItem: (path: string, isDir: boolean) => Promise<void>;
  onRenameFsItem: (oldPath: string, newPath: string) => Promise<void>;
  onCopyFsItem: (srcPath: string, dstPath: string) => Promise<void>;
  onDeleteFsItem: (path: string) => Promise<void>;
  onOpenInTerminal: (cwdRel: string) => void;
  onAddToChat: (relPath: string) => void;
  onFilesReplaced?: (modifiedPaths: string[]) => void;
  sessions: Session[];
  activeSessionId: string | null;
  onSelectSession: (sessionId: string) => void;
  onCreateSession: () => void;
  onDeleteSession: (sessionId: string) => void;
  onRenameSession?: (sessionId: string, title: string) => Promise<void>;
  onExportSession?: (sessionId: string) => Promise<void>;
  onTogglePinSession?: (sessionId: string, pinned: boolean) => Promise<void>;
  onToggleArchiveSession?: (sessionId: string, archived: boolean) => Promise<void>;
  artifacts: Artifact[];
  onSelectArtifact: (artifact: Artifact) => void;
  hasProject: boolean;
  hasFolderOpen?: boolean;
  sessionId?: string | null;
  isTemporaryFolder?: boolean;
  onOpenProjectModal?: () => void;
  focusSearchNonce?: number;
}

type SidebarTab = 'files' | 'search' | 'git' | 'sessions' | 'artifacts';

function splitPathDisplay(relPath: string): { name: string; dir: string } {
  const norm = relPath.replace(/\\/g, '/');
  const idx = norm.lastIndexOf('/');
  if (idx < 0) return { name: norm, dir: '' };
  return { name: norm.slice(idx + 1), dir: norm.slice(0, idx) };
}

function renderHighlightedSnippet(text: string, highlights?: [number, number][]): ReactNode {
  if (!highlights || highlights.length === 0) return text;
  const parts: ReactNode[] = [];
  let cursor = 0;
  highlights.forEach(([s, e], idx) => {
    const start = Math.max(cursor, Math.min(s, text.length));
    const end = Math.max(start, Math.min(e, text.length));
    if (start > cursor) {
      parts.push(text.slice(cursor, start));
    }
    if (end > start) {
      parts.push(
        <mark key={idx} className="search-match-mark">
          {text.slice(start, end)}
        </mark>,
      );
    }
    cursor = end;
  });
  if (cursor < text.length) {
    parts.push(text.slice(cursor));
  }
  return parts;
}

function parentDirOf(relPath: string): string {
  const idx = relPath.lastIndexOf('/');
  return idx >= 0 ? relPath.slice(0, idx) : '.';
}

/**
 * Devuelve el id de DOM estable para la fila del arbol de un archivo.
 * Se usa para hacer scroll/focus sobre el archivo abierto desde busqueda.
 */
function treeItemId(relPath: string): string {
  return `tree-item-${relPath.replace(/\\/g, '/')}`;
}

function joinRel(dir: string, name: string): string {
  const cleanName = name.replace(/^[/\\]+/, '');
  return !dir || dir === '.' ? cleanName : `${dir}/${cleanName}`;
}

function gitStatusColor(status: string): string {
  if (status === 'U' || status === 'A') return 'var(--emerald)';
  if (status === 'D') return 'var(--rose)';
  return 'var(--amber)';
}

export const Sidebar = memo(function Sidebar({
  projectId,
  projectName,
  projectRootPath,
  treeByDir,
  expandedDirs,
  loadingDirs,
  selectedFilePath,
  onSelectFile,
  onToggleDir,
  onCollapseAllDirs,
  onRefreshTree,
  gitBranch,
  gitChanges,
  onRefreshGit,
  onOpenGitDiff,
  onCreateFsItem,
  onRenameFsItem,
  onCopyFsItem,
  onDeleteFsItem,
  onOpenInTerminal,
  onAddToChat,
  onFilesReplaced,
  sessions,
  activeSessionId,
  onSelectSession,
  onCreateSession,
  onDeleteSession,
  onRenameSession,
  onExportSession,
  onTogglePinSession,
  onToggleArchiveSession,
  artifacts,
  onSelectArtifact,
  hasProject,
  hasFolderOpen,
  sessionId,
  isTemporaryFolder = false,
  onOpenProjectModal,
  focusSearchNonce,
}: SidebarProps) {
  const folderReady = hasFolderOpen ?? hasProject;
  const [tab, setTab] = useState<SidebarTab>('files');
  const [sessionQuery, setSessionQuery] = useState('');
  const [sessionSearchResults, setSessionSearchResults] = useState<SessionSearchResult[]>([]);
  const [searchingSessions, setSearchingSessions] = useState(false);
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null);
  const [editingSessionTitle, setEditingSessionTitle] = useState('');

  const [sessionFilter, setSessionFilter] = useState<'active' | 'archived'>('active');
  const activeSessions = useMemo(() => sessions.filter((s) => !s.archived), [sessions]);
  const archivedSessions = useMemo(() => sessions.filter((s) => Boolean(s.archived)), [sessions]);
  const displayedSessions = sessionFilter === 'archived' ? archivedSessions : activeSessions;

  useEffect(() => {
    setSessionQuery('');
    setSessionSearchResults([]);
    setEditingSessionId(null);
    setSessionFilter('active');
  }, [projectId]);

  useEffect(() => {
    if (sessionFilter === 'archived' && archivedSessions.length === 0) {
      setSessionFilter('active');
    }
  }, [sessionFilter, archivedSessions.length]);

  const prevActiveSessionIdRef = useRef<string | null>(activeSessionId);
  useEffect(() => {
    if (prevActiveSessionIdRef.current === activeSessionId) return;
    if (!activeSessionId) {
      prevActiveSessionIdRef.current = null;
      return;
    }
    const activeObj = sessions.find((s) => s.id === activeSessionId);
    if (!activeObj) return;
    prevActiveSessionIdRef.current = activeSessionId;
    setSessionFilter(activeObj.archived ? 'archived' : 'active');
  }, [activeSessionId, sessions]);

  useEffect(() => {
    const q = sessionQuery.trim();
    if (tab !== 'sessions' || !projectId || !q) {
      setSessionSearchResults([]);
      setSearchingSessions(false);
      return;
    }
    let cancelled = false;
    setSearchingSessions(true);
    const timer = window.setTimeout(async () => {
      try {
        const res = await api.searchSessions(projectId, q, 40);
        if (!cancelled) {
          setSessionSearchResults(res.results);
        }
      } catch {
        if (!cancelled) {
          setSessionSearchResults([]);
        }
      } finally {
        if (!cancelled) {
          setSearchingSessions(false);
        }
      }
    }, 250);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [tab, projectId, sessionQuery]);

  // Reveal: cuando cambia el archivo seleccionado, hacer scroll/focus sobre su
  // fila en el explorador (se usa al abrir un archivo desde la busqueda).
  useEffect(() => {
    if (!selectedFilePath || tab !== 'files') return;
    const el = document.getElementById(treeItemId(selectedFilePath));
    if (!el) return;
    el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    el.focus({ preventScroll: true });
  }, [selectedFilePath, tab]);

  // Explorer context menu, clipboard & inline create/rename state
  const [ctxMenu, setCtxMenu] = useState<{
    x: number;
    y: number;
    entry: FileTreeEntry | null;
  } | null>(null);
  const [fsClipboard, setFsClipboard] = useState<{
    mode: 'copy' | 'cut';
    entry: FileTreeEntry;
  } | null>(null);
  const [creatingIn, setCreatingIn] = useState<{
    dir: string;
    isDir: boolean;
  } | null>(null);
  const [createName, setCreateName] = useState('');
  const [renamingPath, setRenamingPath] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState('');

  // Search & Replace view state (Antigravity Code Search)
  const [searchQuery, setSearchQuery] = useState('');
  const [replaceQuery, setReplaceQuery] = useState('');
  const [replaceOpen, setReplaceOpen] = useState(false);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [caseSensitive, setCaseSensitive] = useState(false);
  const [wholeWord, setWholeWord] = useState(false);
  const [useRegex, setUseRegex] = useState(false);
  const [preserveCase, setPreserveCase] = useState(false);
  const [includeGlob, setIncludeGlob] = useState('');
  const [excludeGlob, setExcludeGlob] = useState('');
  const [includeIgnored, setIncludeIgnored] = useState(false);
  const [searchScope, setSearchScope] = useState<string>('.');
  const [searchResults, setSearchResults] = useState<SearchMatch[]>([]);
  const [searchTruncated, setSearchTruncated] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [searching, setSearching] = useState(false);
  const [replacing, setReplacing] = useState(false);
  const [replaceFeedback, setReplaceFeedback] = useState<string | null>(null);
  const [collapsedSearchFiles, setCollapsedSearchFiles] = useState<Record<string, boolean>>({});
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const searchAbortRef = useRef<AbortController | null>(null);

  const inlineInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (creatingIn || renamingPath) {
      window.requestAnimationFrame(() => {
        inlineInputRef.current?.focus();
        inlineInputRef.current?.select();
      });
    }
  }, [creatingIn, renamingPath]);

  useEffect(() => {
    if (!ctxMenu) return;
    const close = () => setCtxMenu(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setCtxMenu(null);
    };
    window.addEventListener('click', close);
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('click', close);
      window.removeEventListener('keydown', onKey);
    };
  }, [ctxMenu]);

  // Reset search results when project or isolated session workspace changes
  useEffect(() => {
    searchAbortRef.current?.abort();
    setSearchResults([]);
    setSearchError(null);
    setReplaceFeedback(null);
    setCollapsedSearchFiles({});
    setSearchScope('.');
    setCtxMenu(null);
    setCreatingIn(null);
    setRenamingPath(null);
  }, [projectId, sessionId]);

  useEffect(() => {
    if (tab === 'search') {
      window.requestAnimationFrame(() => searchInputRef.current?.focus());
    }
  }, [tab]);

  // Focus search input when focusSearchNonce changes (Ctrl+Shift+F from editor)
  useEffect(() => {
    if (focusSearchNonce && focusSearchNonce > 0) {
      setTab('search');
      window.requestAnimationFrame(() => searchInputRef.current?.focus());
    }
  }, [focusSearchNonce]);

  const gitByPath = useMemo(() => {
    const fileMap = new Map<string, string>();
    const dirDotMap = new Map<string, string>();
    for (const ch of gitChanges) {
      fileMap.set(ch.path, ch.status);
      const parts = ch.path.split('/');
      let acc = '';
      for (let i = 0; i < parts.length - 1; i += 1) {
        acc = acc ? `${acc}/${parts[i]}` : parts[i];
        const prev = dirDotMap.get(acc);
        // Priorizar M sobre U si hay ambos en la carpeta
        if (!prev || prev === 'U') {
          dirDotMap.set(acc, ch.status);
        }
      }
    }
    return { fileMap, dirDotMap };
  }, [gitChanges]);

  const groupedSearch = useMemo(() => {
    const map = new Map<string, SearchMatch[]>();
    for (const m of searchResults) {
      const arr = map.get(m.path);
      if (arr) arr.push(m);
      else map.set(m.path, [m]);
    }
    return Array.from(map.entries());
  }, [searchResults]);

  async function runSearch(queryOverride?: string, scopeOverride?: string) {
    const rawQ = queryOverride ?? searchQuery;
    const q = useRegex ? rawQ : rawQ.trim();
    const scope = scopeOverride ?? searchScope;
    searchAbortRef.current?.abort();

    if (!projectId || !q || !q.trim()) {
      setSearchResults([]);
      setSearchTruncated(false);
      setSearchError(null);
      setSearching(false);
      return;
    }

    const ctrl = new AbortController();
    searchAbortRef.current = ctrl;
    setSearching(true);
    setSearchError(null);
    try {
      const res = await api.searchProject(projectId, q, {
        path: scope,
        caseSensitive,
        wholeWord,
        useRegex,
        includeGlob,
        excludeGlob,
        includeIgnored,
        sessionId,
        signal: ctrl.signal,
      });
      if (ctrl.signal.aborted) return;
      setSearchResults(res.matches);
      setSearchTruncated(res.truncated);
      setSearchError(res.error ?? null);
    } catch (err) {
      if ((err as { name?: string })?.name === 'AbortError') return;
      setSearchError(err instanceof Error ? err.message : 'Error ejecutando busqueda');
    } finally {
      if (searchAbortRef.current === ctrl) {
        setSearching(false);
      }
    }
  }

  // Busqueda en vivo (debounced) al cambiar texto u opciones en la pestaña Code Search
  useEffect(() => {
    if (tab !== 'search') return;
    if (!projectId || !searchQuery.trim()) {
      setSearchResults([]);
      setSearchTruncated(false);
      setSearchError(null);
      return;
    }
    const timer = window.setTimeout(() => {
      void runSearch();
    }, 200);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    tab,
    projectId,
    sessionId,
    searchQuery,
    searchScope,
    caseSensitive,
    wholeWord,
    useRegex,
    includeGlob,
    excludeGlob,
    includeIgnored,
  ]);

  async function runReplace(targetPath?: string, targetLine?: number) {
    const q = useRegex ? searchQuery : searchQuery.trim();
    if (!projectId || !q || !q.trim() || replacing) return;
    setReplacing(true);
    setSearchError(null);
    setReplaceFeedback(null);
    try {
      const res = await api.replaceInProject(projectId, {
        query: q,
        replacement: replaceQuery,
        path: searchScope,
        case_sensitive: caseSensitive,
        whole_word: wholeWord,
        use_regex: useRegex,
        preserve_case: preserveCase,
        include_glob: includeGlob,
        exclude_glob: excludeGlob,
        include_ignored: includeIgnored,
        ...(sessionId ? { session_id: sessionId } : {}),
        ...(targetPath ? { target_path: targetPath } : {}),
        ...(targetLine !== undefined ? { target_line: targetLine } : {}),
      });
      setReplaceFeedback(
        res.replacements > 0
          ? `${res.replacements} reemplazo${res.replacements === 1 ? '' : 's'} en ${res.files_modified} archivo${res.files_modified === 1 ? '' : 's'}`
          : 'Sin reemplazos aplicados',
      );
      if (res.modified_paths.length > 0) {
        onFilesReplaced?.(res.modified_paths);
      }
      await runSearch();
    } catch (err) {
      setSearchError(err instanceof Error ? err.message : 'No se pudo reemplazar');
    } finally {
      setReplacing(false);
    }
  }

  function clearSearchAll() {
    searchAbortRef.current?.abort();
    setSearchQuery('');
    setReplaceQuery('');
    setSearchResults([]);
    setSearchTruncated(false);
    setSearchError(null);
    setReplaceFeedback(null);
    setCollapsedSearchFiles({});
  }

  const allSearchCollapsed =
    groupedSearch.length > 0 && groupedSearch.every(([fp]) => collapsedSearchFiles[fp]);

  function toggleCollapseAllSearch() {
    if (allSearchCollapsed) {
      setCollapsedSearchFiles({});
    } else {
      const next: Record<string, boolean> = {};
      for (const [fp] of groupedSearch) next[fp] = true;
      setCollapsedSearchFiles(next);
    }
  }

  function startCreate(targetDir: string, isDir: boolean) {
    setRenamingPath(null);
    if (targetDir !== '.' && !expandedDirs[targetDir]) {
      onToggleDir(targetDir);
    }
    setCreatingIn({ dir: targetDir, isDir });
    setCreateName('');
  }

  async function submitCreate() {
    if (!creatingIn) return;
    const trimmed = createName.trim();
    const ctx = creatingIn;
    setCreatingIn(null);
    setCreateName('');
    if (!trimmed) return;
    await onCreateFsItem(joinRel(ctx.dir, trimmed), ctx.isDir);
  }

  function startRename(entry: FileTreeEntry) {
    setCreatingIn(null);
    setRenamingPath(entry.path);
    setRenameValue(entry.name);
  }

  async function submitRename(oldPath: string) {
    const trimmed = renameValue.trim();
    setRenamingPath(null);
    if (!trimmed) return;
    const parent = parentDirOf(oldPath);
    const newPath = joinRel(parent, trimmed);
    if (newPath !== oldPath) {
      await onRenameFsItem(oldPath, newPath);
    }
  }

  async function handlePasteInto(targetDir: string) {
    if (!fsClipboard) return;
    const src = fsClipboard.entry;
    const base = src.name;
    let dst = joinRel(targetDir, base);
    if (dst === src.path && fsClipboard.mode === 'copy') {
      const dot = base.lastIndexOf('.');
      const copyName = dot > 0 ? `${base.slice(0, dot)}_copy${base.slice(dot)}` : `${base}_copy`;
      dst = joinRel(targetDir, copyName);
    }
    if (fsClipboard.mode === 'cut') {
      await onRenameFsItem(src.path, dst);
      setFsClipboard(null);
    } else {
      await onCopyFsItem(src.path, dst);
    }
  }

  function openMenuAt(e: React.MouseEvent, entry: FileTreeEntry | null) {
    e.preventDefault();
    e.stopPropagation();
    // Medir el menu real tras renderizarlo y ajustarlo para que quede
    // completo en pantalla (evita que se corte cerca de una orilla).
    setCtxMenu({ x: e.clientX, y: e.clientY, entry });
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
      setCtxMenu((prev) => (prev ? { ...prev, x, y } : prev));
    });
  }

  function renderInlineCreateRow(dir: string, depth: number) {
    if (!creatingIn || creatingIn.dir !== dir) return null;
    return (
      <div className="tree-inline-row" style={{ paddingLeft: `${8 + depth * 14}px` }}>
        <span className="tree-chevron" />
        {creatingIn.isDir ? (
          <Folder size={13} style={{ color: 'var(--amber)', flexShrink: 0 }} />
        ) : (
          <FileCode2 size={13} style={{ color: 'var(--accent)', flexShrink: 0 }} />
        )}
        <input
          ref={inlineInputRef}
          className="tree-inline-input"
          value={createName}
          placeholder={creatingIn.isDir ? 'nombre_carpeta' : 'archivo.ext'}
          onChange={(e) => setCreateName(e.target.value)}
          onBlur={() => void submitCreate()}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              void submitCreate();
            } else if (e.key === 'Escape') {
              setCreatingIn(null);
            }
          }}
        />
      </div>
    );
  }

  function renderEntries(entries: FileTreeEntry[], depth: number): ReactNode {
    return entries.map((entry) => {
      const isExpanded = entry.is_dir && Boolean(expandedDirs[entry.path]);
      const isLoading = entry.is_dir && Boolean(loadingDirs[entry.path]);
      const children = entry.is_dir ? treeByDir[entry.path] ?? [] : [];
      const gitStatus = !entry.is_dir ? gitByPath.fileMap.get(entry.path) : undefined;
      const folderDotStatus = entry.is_dir ? gitByPath.dirDotMap.get(entry.path) : undefined;
      const isRenaming = renamingPath === entry.path;

      return (
        <div key={entry.path}>
          {isRenaming ? (
            <div className="tree-inline-row" style={{ paddingLeft: `${8 + depth * 14}px` }}>
              <span className="tree-chevron" />
              {entry.is_dir ? (
                <Folder size={13} style={{ color: 'var(--amber)', flexShrink: 0 }} />
              ) : (
                <FileTypeIcon name={entry.name} />
              )}
              <input
                ref={inlineInputRef}
                className="tree-inline-input"
                value={renameValue}
                onChange={(e) => setRenameValue(e.target.value)}
                onBlur={() => void submitRename(entry.path)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    void submitRename(entry.path);
                  } else if (e.key === 'Escape') {
                    setRenamingPath(null);
                  }
                }}
              />
            </div>
          ) : (
            <button
              type="button"
              id={entry.is_dir ? undefined : treeItemId(entry.path)}
              className={`tree-item ${selectedFilePath === entry.path ? 'active' : ''}`}
              style={{ paddingLeft: `${8 + depth * 14}px` }}
              onClick={() => {
                if (entry.is_dir) {
                  onToggleDir(entry.path);
                } else {
                  onSelectFile(entry.path);
                }
              }}
              onContextMenu={(e) => openMenuAt(e, entry)}
              onKeyDown={(e) => {
                if (e.key === 'F2') {
                  e.preventDefault();
                  startRename(entry);
                } else if (e.key === 'Delete') {
                  e.preventDefault();
                  if (window.confirm(`Eliminar "${entry.path}"?`)) {
                    void onDeleteFsItem(entry.path);
                  }
                }
              }}
              title={entry.path}
            >
              {entry.is_dir ? (
                <>
                  <span className="tree-chevron">
                    {isExpanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                  </span>
                  {isExpanded ? (
                    <FolderOpen size={13} style={{ color: 'var(--amber)', flexShrink: 0 }} />
                  ) : (
                    <Folder size={13} style={{ color: 'var(--amber)', flexShrink: 0 }} />
                  )}
                </>
              ) : (
                <>
                  <span className="tree-chevron" />
                  <FileTypeIcon name={entry.name} />
                </>
              )}
              <span
                className="tree-item-label"
                style={gitStatus ? { color: gitStatusColor(gitStatus) } : undefined}
              >
                {entry.name}
              </span>
              {gitStatus && (
                <span className="tree-git-badge" style={{ color: gitStatusColor(gitStatus) }}>
                  {gitStatus}
                </span>
              )}
              {!gitStatus && folderDotStatus && (
                <span
                  className="tree-git-dot"
                  style={{ background: gitStatusColor(folderDotStatus) }}
                  title="Contiene cambios en Git"
                />
              )}
            </button>
          )}

          {isExpanded && (
            <div>
              {renderInlineCreateRow(entry.path, depth + 1)}
              {isLoading && children.length === 0 ? (
                <div
                  className="tree-status-line"
                  style={{ paddingLeft: `${28 + (depth + 1) * 14}px` }}
                >
                  Cargando...
                </div>
              ) : children.length === 0 && (!creatingIn || creatingIn.dir !== entry.path) ? (
                <div
                  className="tree-status-line"
                  style={{ paddingLeft: `${28 + (depth + 1) * 14}px` }}
                >
                  (vacia)
                </div>
              ) : (
                renderEntries(children, depth + 1)
              )}
            </div>
          )}
        </div>
      );
    });
  }

  const rootEntries = treeByDir['.'] ?? [];
  const targetDirForToolbar =
    selectedFilePath && treeByDir[selectedFilePath]
      ? selectedFilePath
      : selectedFilePath
        ? parentDirOf(selectedFilePath)
        : '.';

  return (
    <aside className="sidebar-shell" aria-label="Explorador y herramientas">
      <nav className="activity-bar" aria-label="Vistas laterales">
        <button
          type="button"
          className={`activity-btn ${tab === 'files' ? 'active' : ''}`}
          onClick={() => setTab('files')}
          title="Explorador de archivos"
          aria-label="Explorador de archivos"
        >
          <FolderOpen size={18} />
        </button>

        <button
          type="button"
          className={`activity-btn ${tab === 'search' ? 'active' : ''}`}
          onClick={() => setTab('search')}
          title="Buscar en el proyecto"
          aria-label="Buscar en el proyecto"
        >
          <Search size={18} />
        </button>

        <button
          type="button"
          className={`activity-btn ${tab === 'git' ? 'active' : ''}`}
          onClick={() => {
            setTab('git');
            onRefreshGit();
          }}
          title="Control de codigo fuente (Git)"
          aria-label="Control de codigo fuente"
        >
          <GitBranch size={18} />
          {gitChanges.length > 0 && (
            <span className="activity-badge">{gitChanges.length > 99 ? '99+' : gitChanges.length}</span>
          )}
        </button>

        <button
          type="button"
          className={`activity-btn ${tab === 'sessions' ? 'active' : ''}`}
          onClick={() => setTab('sessions')}
          title="Sesiones de chat"
          aria-label="Sesiones de chat"
        >
          <MessageSquare size={18} />
        </button>

        <button
          type="button"
          className={`activity-btn ${tab === 'artifacts' ? 'active' : ''}`}
          onClick={() => setTab('artifacts')}
          title="Planes y artefactos"
          aria-label="Planes y artefactos"
        >
          <FileText size={18} />
        </button>
      </nav>

      <div className="sidebar">
        {tab === 'files' && (
          <>
            <div className="sidebar-toolbar">
              <span>EXPLORER</span>
              <div className="sidebar-toolbar-actions">
                <button
                  type="button"
                  className="btn-icon-subtle"
                  onClick={() => startCreate(targetDirForToolbar, false)}
                  disabled={!folderReady}
                  title="Nuevo archivo"
                  aria-label="Nuevo archivo"
                >
                  <FilePlus size={13} />
                </button>
                <button
                  type="button"
                  className="btn-icon-subtle"
                  onClick={() => startCreate(targetDirForToolbar, true)}
                  disabled={!folderReady}
                  title="Nueva carpeta"
                  aria-label="Nueva carpeta"
                >
                  <FolderPlus size={13} />
                </button>
                <button
                  type="button"
                  className="btn-icon-subtle"
                  onClick={onCollapseAllDirs}
                  disabled={!folderReady}
                  title="Colapsar carpetas"
                  aria-label="Colapsar carpetas"
                >
                  <Minimize2 size={13} />
                </button>
                <button
                  type="button"
                  className="btn-icon-subtle"
                  onClick={() => {
                    onRefreshTree();
                    onRefreshGit();
                  }}
                  disabled={!folderReady}
                  aria-label="Actualizar arbol de archivos"
                  title="Actualizar explorador"
                >
                  <RefreshCw size={13} />
                </button>
              </div>
            </div>

            {folderReady && (
              <div className="explorer-root-banner" title={projectRootPath ?? ''}>
                <ChevronDown size={12} style={{ color: 'var(--text-muted)', flexShrink: 0 }} />
                <span className="explorer-root-name">{projectName ?? 'Proyecto'}</span>
                {isTemporaryFolder && <span className="explorer-temp-badge">Temporal</span>}
              </div>
            )}

            <div
              className="sidebar-scroll"
              onContextMenu={(e) => {
                if (folderReady) openMenuAt(e, null);
              }}
            >
              {!folderReady ? (
                <div className="explorer-no-folder">
                  <div className="explorer-no-folder-title">Sin carpeta abierta</div>
                  <p className="explorer-no-folder-desc">
                    Aun no has abierto una carpeta. Puedes chatear libremente en el panel derecho o abrir un proyecto local; si la IA genera archivos en esta sesion, su carpeta temporal aparecera aqui automaticamente.
                  </p>
                  {onOpenProjectModal && (
                    <button
                      type="button"
                      className="btn-primary explorer-open-folder-btn"
                      onClick={onOpenProjectModal}
                    >
                      <FolderOpen size={14} />
                      <span>Abrir carpeta</span>
                    </button>
                  )}
                </div>
              ) : (
                <>
                  {renderInlineCreateRow('.', 0)}
                  {rootEntries.length === 0 && !creatingIn ? (
                    <p style={{ color: 'var(--text-muted)', padding: '8px', fontSize: '12px' }}>
                      Carpeta vacia.
                    </p>
                  ) : (
                    renderEntries(rootEntries, 0)
                  )}
                </>
              )}
            </div>
          </>
        )}

        {tab === 'search' && (
          <>
            <div className="sidebar-toolbar">
              <span>BUSCAR EN CÓDIGO</span>
              <div style={{ display: 'inline-flex', alignItems: 'center', gap: '2px' }}>
                <button
                  type="button"
                  className="btn-icon-subtle"
                  onClick={() => void runSearch()}
                  disabled={!folderReady || !searchQuery.trim() || searching}
                  title="Actualizar búsqueda"
                  aria-label="Actualizar búsqueda"
                >
                  <RefreshCw size={12} className={searching ? 'spin' : undefined} />
                </button>
                <button
                  type="button"
                  className="btn-icon-subtle"
                  onClick={clearSearchAll}
                  disabled={!searchQuery && searchResults.length === 0}
                  title="Limpiar búsqueda y resultados"
                  aria-label="Limpiar búsqueda"
                >
                  <ListX size={13} />
                </button>
                <button
                  type="button"
                  className="btn-icon-subtle"
                  onClick={toggleCollapseAllSearch}
                  disabled={groupedSearch.length === 0}
                  title={allSearchCollapsed ? 'Expandir todo' : 'Contraer todo'}
                  aria-label={allSearchCollapsed ? 'Expandir todo' : 'Contraer todo'}
                >
                  {allSearchCollapsed ? <ChevronsUpDown size={13} /> : <ChevronsDownUp size={13} />}
                </button>
              </div>
            </div>

            <div className="search-pane-head">
              <div className="search-matrix">
                <button
                  type="button"
                  className="search-replace-chevron"
                  onClick={() => setReplaceOpen((v) => !v)}
                  title={replaceOpen ? 'Ocultar reemplazar' : 'Mostrar reemplazar'}
                  aria-expanded={replaceOpen}
                >
                  {replaceOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                </button>

                <div className="search-inputs-col">
                  <form
                    className="search-input-box"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void runSearch();
                    }}
                  >
                    <input
                      ref={searchInputRef}
                      type="text"
                      className="search-field-input"
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      placeholder="Buscar..."
                      disabled={!folderReady}
                      aria-label="Buscar en archivos"
                    />
                    <div className="search-inline-toggles">
                      <button
                        type="button"
                        className={`search-toggle-btn ${caseSensitive ? 'active' : ''}`}
                        onClick={() => setCaseSensitive((v) => !v)}
                        title="Coincidir mayúsculas y minúsculas (Aa)"
                        aria-pressed={caseSensitive}
                      >
                        Aa
                      </button>
                      <button
                        type="button"
                        className={`search-toggle-btn word ${wholeWord ? 'active' : ''}`}
                        onClick={() => setWholeWord((v) => !v)}
                        title="Solo palabras completas"
                        aria-pressed={wholeWord}
                      >
                        ab
                      </button>
                      <button
                        type="button"
                        className={`search-toggle-btn ${useRegex ? 'active' : ''}`}
                        onClick={() => setUseRegex((v) => !v)}
                        title="Usar expresión regular"
                        aria-pressed={useRegex}
                      >
                        .*
                      </button>
                    </div>
                  </form>

                  {replaceOpen && (
                    <div className="search-replace-row">
                      <form
                        className="search-input-box"
                        style={{ flex: 1 }}
                        onSubmit={(e) => {
                          e.preventDefault();
                          void runReplace();
                        }}
                      >
                        <input
                          type="text"
                          className="search-field-input"
                          value={replaceQuery}
                          onChange={(e) => setReplaceQuery(e.target.value)}
                          placeholder="Reemplazar..."
                          disabled={!folderReady}
                          aria-label="Texto de reemplazo"
                        />
                        <div className="search-inline-toggles">
                          <button
                            type="button"
                            className={`search-toggle-btn ${preserveCase ? 'active' : ''}`}
                            onClick={() => setPreserveCase((v) => !v)}
                            title="Conservar mayúsculas/minúsculas (AB)"
                            aria-pressed={preserveCase}
                          >
                            AB
                          </button>
                        </div>
                      </form>
                      <button
                        type="button"
                        className="search-replace-all-btn"
                        disabled={!folderReady || !searchQuery.trim() || searchResults.length === 0 || replacing}
                        onClick={() => void runReplace()}
                        title="Reemplazar todo en archivos coincidentes"
                        aria-label="Reemplazar todo"
                      >
                        <ReplaceAll size={14} />
                      </button>
                    </div>
                  )}
                </div>

                <button
                  type="button"
                  className={`btn-icon-subtle search-details-btn ${detailsOpen || includeGlob || excludeGlob || includeIgnored ? 'active' : ''}`}
                  onClick={() => setDetailsOpen((v) => !v)}
                  title="Opciones de archivos a incluir / excluir"
                  aria-expanded={detailsOpen}
                >
                  <MoreHorizontal size={14} />
                </button>
              </div>

              {searchScope !== '.' && (
                <div className="search-scope-pill" title={`Ámbito: ${searchScope}`}>
                  <span>En: {searchScope}</span>
                  <button
                    type="button"
                    className="btn-icon-subtle"
                    onClick={() => setSearchScope('.')}
                    aria-label="Quitar filtro de carpeta"
                  >
                    <X size={11} />
                  </button>
                </div>
              )}

              {detailsOpen && (
                <div className="search-details-fields">
                  <label className="search-detail-field">
                    <span>Archivos a incluir</span>
                    <input
                      type="text"
                      className="sidebar-search-input"
                      value={includeGlob}
                      onChange={(e) => setIncludeGlob(e.target.value)}
                      placeholder="ej. src/**, *.tsx"
                      disabled={!folderReady}
                    />
                  </label>
                  <label className="search-detail-field">
                    <span>Archivos a excluir</span>
                    <input
                      type="text"
                      className="sidebar-search-input"
                      value={excludeGlob}
                      onChange={(e) => setExcludeGlob(e.target.value)}
                      placeholder="ej. *.lock, dist/**"
                      disabled={!folderReady}
                    />
                  </label>
                  <label className="search-include-ignored-row">
                    <input
                      type="checkbox"
                      checked={includeIgnored}
                      onChange={(e) => setIncludeIgnored(e.target.checked)}
                    />
                    <span>Incluir ignorados (.git, node_modules, .venv...)</span>
                  </label>
                </div>
              )}

              {searchError && <div className="search-error-line">{searchError}</div>}
              {replaceFeedback && <div className="search-feedback-line">{replaceFeedback}</div>}

              {!searchError && searchQuery.trim() && !searching && searchResults.length > 0 && (
                <div className="search-summary-line">
                  <span>
                    {searchResults.length} {searchResults.length === 1 ? 'resultado' : 'resultados'} en{' '}
                    {groupedSearch.length} {groupedSearch.length === 1 ? 'archivo' : 'archivos'}
                    {searchTruncated ? ' (límite 200)' : ''}
                  </span>
                </div>
              )}
            </div>

            <div className="sidebar-scroll">
              {searching && searchResults.length === 0 ? (
                <p style={{ color: 'var(--text-muted)', padding: '8px', fontSize: '12px' }}>
                  Buscando...
                </p>
              ) : groupedSearch.length === 0 ? (
                <p style={{ color: 'var(--text-muted)', padding: '8px', fontSize: '12px' }}>
                  {searchQuery.trim()
                    ? 'Sin coincidencias.'
                    : 'Escribe para buscar texto, símbolos o regex en el proyecto.'}
                </p>
              ) : (
                groupedSearch.map(([filePath, matches]) => {
                  const isCollapsed = Boolean(collapsedSearchFiles[filePath]);
                  const { name, dir } = splitPathDisplay(filePath);
                  const gitStatus = gitByPath.fileMap.get(filePath);

                  return (
                    <div key={filePath} className="search-file-group">
                      <div className="search-file-header-wrap">
                        <button
                          type="button"
                          className="search-file-header"
                          onClick={() =>
                            setCollapsedSearchFiles((prev) => ({
                              ...prev,
                              [filePath]: !prev[filePath],
                            }))
                          }
                          title={filePath}
                        >
                          {isCollapsed ? (
                            <ChevronRight size={13} style={{ flexShrink: 0, color: 'var(--text-muted)' }} />
                          ) : (
                            <ChevronDown size={13} style={{ flexShrink: 0, color: 'var(--text-muted)' }} />
                          )}
                          <FileTypeIcon name={name} />
                          <span className="search-file-name">{name}</span>
                          {dir && <span className="search-file-dir">{dir}</span>}
                          {gitStatus && (
                            <span className={`git-badge-char status-${gitStatus.toLowerCase()}`}>
                              {gitStatus}
                            </span>
                          )}
                          <span className="search-file-count">{matches.length}</span>
                        </button>
                        {replaceOpen && (
                          <button
                            type="button"
                            className="search-file-replace-btn"
                            disabled={replacing}
                            onClick={() => void runReplace(filePath)}
                            title={`Reemplazar en ${name}`}
                            aria-label={`Reemplazar en ${name}`}
                          >
                            <ReplaceAll size={12} />
                          </button>
                        )}
                      </div>

                      {!isCollapsed &&
                        matches.map((m, idx) => (
                          <div key={`${m.path}:${m.line}:${idx}`} className="search-match-row-wrap">
                            <button
                              type="button"
                              className="search-match-row"
                              onClick={() => onSelectFile(m.path, m.line)}
                              title={`${m.path}:${m.line}`}
                            >
                              <span className="search-match-line">{m.line}</span>
                              <span className="search-match-text">
                                {renderHighlightedSnippet(m.text, m.highlights)}
                              </span>
                            </button>
                            {replaceOpen && (
                              <button
                                type="button"
                                className="search-match-replace-btn"
                                disabled={replacing}
                                onClick={() => void runReplace(m.path, m.line)}
                                title="Reemplazar esta ocurrencia"
                                aria-label="Reemplazar ocurrencia"
                              >
                                <Replace size={11} />
                              </button>
                            )}
                          </div>
                        ))}
                    </div>
                  );
                })
              )}
            </div>
          </>
        )}

        {tab === 'git' && (
          <>
            <div className="sidebar-toolbar">
              <span>CONTROL DE CODIGO FUENTE</span>
              <button
                type="button"
                className="btn-icon-subtle"
                onClick={onRefreshGit}
                disabled={!folderReady}
                title="Actualizar estado Git"
                aria-label="Actualizar estado Git"
              >
                <RefreshCw size={13} />
              </button>
            </div>
            <div className="sidebar-scroll">
              {!folderReady ? (
                <p style={{ color: 'var(--text-muted)', padding: '8px', fontSize: '12px' }}>
                  Abre un proyecto para ver cambios Git.
                </p>
              ) : !gitBranch ? (
                <p style={{ color: 'var(--text-muted)', padding: '8px', fontSize: '12px' }}>
                  Esta carpeta no es un repositorio Git.
                </p>
              ) : gitChanges.length === 0 ? (
                <p style={{ color: 'var(--text-muted)', padding: '8px', fontSize: '12px' }}>
                  Rama {gitBranch}: sin cambios pendientes.
                </p>
              ) : (
                <>
                  <div className="tree-status-line" style={{ paddingBottom: '6px' }}>
                    Rama <strong style={{ color: 'var(--text-primary)' }}>{gitBranch}</strong> ·{' '}
                    {gitChanges.length} cambios
                  </div>
                  {gitChanges.map((ch) => (
                    <div key={ch.path} className="git-change-row">
                      <button
                        type="button"
                        className="git-change-btn"
                        onClick={() => onOpenGitDiff(ch.path)}
                        title={`Ver diff de ${ch.path}`}
                      >
                        <FileTypeIcon name={ch.path} />
                        <span
                          className="tree-item-label"
                          style={{ color: gitStatusColor(ch.status) }}
                        >
                          {ch.path}
                        </span>
                        <span
                          className="tree-git-badge"
                          style={{ color: gitStatusColor(ch.status) }}
                        >
                          {ch.status}
                        </span>
                      </button>
                      <button
                        type="button"
                        className="btn-icon-subtle"
                        onClick={() => onSelectFile(ch.path)}
                        title={`Abrir ${ch.path}`}
                        aria-label={`Abrir ${ch.path}`}
                      >
                        <Code2 size={12} />
                      </button>
                    </div>
                  ))}
                </>
              )}
            </div>
          </>
        )}

        {tab === 'sessions' && (
          <>
            <div className="sidebar-toolbar">
              <span>HISTORIAL ({sessions.length})</span>
              <button
                type="button"
                className="btn-primary"
                style={{ padding: '2px 8px', fontSize: '11px' }}
                onClick={onCreateSession}
                disabled={!hasProject}
              >
                <Plus size={12} />
                <span>Nueva</span>
              </button>
            </div>
            <div className="session-search-wrap">
              <Search size={12} className="session-search-icon" />
              <input
                type="text"
                className="session-search-input"
                value={sessionQuery}
                onChange={(e) => setSessionQuery(e.target.value)}
                placeholder="Buscar en mensajes..."
                disabled={!hasProject}
                aria-label="Buscar en conversaciones"
              />
              {sessionQuery && (
                <button
                  type="button"
                  className="session-search-clear"
                  onClick={() => setSessionQuery('')}
                  title="Limpiar busqueda"
                  aria-label="Limpiar busqueda"
                >
                  <X size={12} />
                </button>
              )}
            </div>
            {!sessionQuery.trim() && hasProject && archivedSessions.length > 0 && (
              <div className="session-filter-tabs" role="tablist" aria-label="Filtrar sesiones">
                <button
                  type="button"
                  role="tab"
                  aria-selected={sessionFilter === 'active'}
                  className={`session-filter-tab ${sessionFilter === 'active' ? 'active' : ''}`}
                  onClick={() => setSessionFilter('active')}
                >
                  <span>Activas</span>
                  <span className="session-filter-count">{activeSessions.length}</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={sessionFilter === 'archived'}
                  className={`session-filter-tab ${sessionFilter === 'archived' ? 'active' : ''}`}
                  onClick={() => setSessionFilter('archived')}
                >
                  <span>Archivadas</span>
                  <span className="session-filter-count">{archivedSessions.length}</span>
                </button>
              </div>
            )}
            <div className="sidebar-scroll">
              {sessionQuery.trim() ? (
                searchingSessions ? (
                  <p className="session-search-empty">Buscando...</p>
                ) : sessionSearchResults.length === 0 ? (
                  <p className="session-search-empty">Sin coincidencias en mensajes.</p>
                ) : (
                  sessionSearchResults.map((r) => (
                    <button
                      key={r.message_id}
                      type="button"
                      className={`session-search-result ${
                        r.session_id === activeSessionId ? 'active' : ''
                      }`}
                      onClick={() => onSelectSession(r.session_id)}
                    >
                      <span className="session-search-result-head">
                        <span className="session-search-result-title">{r.session_title}</span>
                        <span className="session-search-result-role">{r.role}</span>
                      </span>
                      <span className="session-search-result-snippet">{r.snippet}</span>
                    </button>
                  ))
                )
              ) : (
                displayedSessions.length === 0 ? (
                  <p className="session-search-empty">
                    {sessionFilter === 'archived'
                      ? 'No hay sesiones archivadas.'
                      : 'No hay sesiones activas.'}
                  </p>
                ) : (
                displayedSessions.map((s) => {
                  const isEditing = editingSessionId === s.id;
                  return (
                    <div
                      key={s.id}
                      className={`session-card ${s.id === activeSessionId ? 'active' : ''}${
                        s.pinned ? ' is-pinned' : ''
                      }${s.archived ? ' is-archived' : ''}`}
                    >
                      {isEditing ? (
                        <div className="session-card-main">
                          <input
                            type="text"
                            className="session-rename-input"
                            value={editingSessionTitle}
                            autoFocus
                            onChange={(e) => setEditingSessionTitle(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === 'Enter') {
                                e.preventDefault();
                                const trimmed = editingSessionTitle.trim();
                                setEditingSessionId(null);
                                if (trimmed && trimmed !== s.title && onRenameSession) {
                                  void onRenameSession(s.id, trimmed);
                                }
                              } else if (e.key === 'Escape') {
                                setEditingSessionId(null);
                              }
                            }}
                            onBlur={() => {
                              const trimmed = editingSessionTitle.trim();
                              setEditingSessionId(null);
                              if (trimmed && trimmed !== s.title && onRenameSession) {
                                void onRenameSession(s.id, trimmed);
                              }
                            }}
                            aria-label="Renombrar sesion"
                          />
                        </div>
                      ) : (
                        <button
                          type="button"
                          className="session-card-main"
                          onClick={() => onSelectSession(s.id)}
                          onDoubleClick={() => {
                            if (!onRenameSession) return;
                            setEditingSessionId(s.id);
                            setEditingSessionTitle(s.title);
                          }}
                        >
                          <span className="session-title-row">
                            {s.pinned && <Pin size={10} className="session-pin-badge" />}
                            {s.forked_from_session_id && (
                              <GitFork size={10} className="session-fork-badge" />
                            )}
                            <span className="session-title">{s.title}</span>
                          </span>
                          <span className="session-meta">
                            <span>
                              {s.mode.toUpperCase()} · {s.reasoning_effort}
                              {s.has_pending_question ? ' · Pregunta' : s.is_running ? ' · En curso' : ''}
                            </span>
                            <span>{s.total_prompt_tokens.toLocaleString()} tok</span>
                          </span>
                        </button>
                      )}
                      {!isEditing && (
                        <div className="session-card-actions">
                          {!s.archived && onTogglePinSession && (
                            <button
                              type="button"
                              className="session-action-btn"
                              title={s.pinned ? 'Desfijar sesión' : 'Fijar sesión arriba'}
                              aria-label={s.pinned ? 'Desfijar sesión' : 'Fijar sesión'}
                              onClick={(e) => {
                                e.stopPropagation();
                                void onTogglePinSession(s.id, !s.pinned);
                              }}
                            >
                              {s.pinned ? <PinOff size={12} /> : <Pin size={12} />}
                            </button>
                          )}
                          {onToggleArchiveSession && (
                            <button
                              type="button"
                              className="session-action-btn"
                              title={s.archived ? 'Restaurar sesión' : 'Archivar sesión'}
                              aria-label={s.archived ? 'Restaurar sesión' : 'Archivar sesión'}
                              onClick={(e) => {
                                e.stopPropagation();
                                void onToggleArchiveSession(s.id, !s.archived);
                              }}
                            >
                              {s.archived ? <ArchiveRestore size={12} /> : <Archive size={12} />}
                            </button>
                          )}
                          {onRenameSession && (
                            <button
                              type="button"
                              className="session-action-btn"
                              title="Renombrar sesion"
                              aria-label="Renombrar sesion"
                              onClick={(e) => {
                                e.stopPropagation();
                                setEditingSessionId(s.id);
                                setEditingSessionTitle(s.title);
                              }}
                            >
                              <Pencil size={12} />
                            </button>
                          )}
                          {onExportSession && (
                            <button
                              type="button"
                              className="session-action-btn"
                              title="Exportar a Markdown"
                              aria-label="Exportar sesion"
                              onClick={(e) => {
                                e.stopPropagation();
                                void onExportSession(s.id);
                              }}
                            >
                              <Download size={12} />
                            </button>
                          )}
                          <button
                            type="button"
                            className="session-delete-btn"
                            title="Eliminar sesion"
                            aria-label="Eliminar sesion"
                            onClick={(e) => {
                              e.stopPropagation();
                              onDeleteSession(s.id);
                            }}
                          >
                            <Trash2 size={12} />
                          </button>
                        </div>
                      )}
                    </div>
                  );
                })
                )
              )}
            </div>
          </>
        )}

        {tab === 'artifacts' && (
          <>
            <div className="sidebar-toolbar">
              <span>PLANES ({artifacts.length})</span>
            </div>
            <div className="sidebar-scroll">
              {artifacts.length === 0 ? (
                <p style={{ color: 'var(--text-muted)', padding: '8px', fontSize: '12px' }}>
                  Los planes o informes guardados con save_artifact apareceran aqui.
                </p>
              ) : (
                artifacts.map((art) => (
                  <div key={art.id} className="session-card">
                    <button
                      type="button"
                      className="session-card-main"
                      onClick={() => onSelectArtifact(art)}
                    >
                      <span className="session-title">{art.title}</span>
                      <span className="session-meta">
                        <span>{art.filename}</span>
                      </span>
                    </button>
                  </div>
                ))
              )}
            </div>
          </>
        )}
      </div>

      {ctxMenu && (
        <div
          className="context-menu"
          style={{ left: `${ctxMenu.x}px`, top: `${ctxMenu.y}px` }}
          onClick={(e) => e.stopPropagation()}
          role="menu"
        >
          {(() => {
            const entry = ctxMenu.entry;
            const targetDir = entry ? (entry.is_dir ? entry.path : parentDirOf(entry.path)) : '.';
            const absPath =
              projectRootPath && entry
                ? `${projectRootPath.replace(/[\\/]+$/, '')}\\${entry.path.replace(/\//g, '\\')}`
                : projectRootPath ?? '';

            return (
              <>
                <button
                  type="button"
                  className="context-menu-item"
                  onClick={() => {
                    setCtxMenu(null);
                    startCreate(targetDir, false);
                  }}
                >
                  <FilePlus size={13} />
                  <span>Nuevo archivo...</span>
                </button>
                <button
                  type="button"
                  className="context-menu-item"
                  onClick={() => {
                    setCtxMenu(null);
                    startCreate(targetDir, true);
                  }}
                >
                  <FolderPlus size={13} />
                  <span>Nueva carpeta...</span>
                </button>
                <button
                  type="button"
                  className="context-menu-item"
                  onClick={() => {
                    setCtxMenu(null);
                    onOpenInTerminal(targetDir);
                  }}
                >
                  <Terminal size={13} />
                  <span>Abrir en Terminal integrada</span>
                </button>
                <button
                  type="button"
                  className="context-menu-item"
                  onClick={() => {
                    setCtxMenu(null);
                    setSearchScope(targetDir);
                    setTab('search');
                  }}
                >
                  <Search size={13} />
                  <span>Buscar en carpeta...</span>
                </button>

                <div className="context-menu-sep" />

                {entry && (
                  <>
                    <button
                      type="button"
                      className="context-menu-item"
                      onClick={() => {
                        setFsClipboard({ mode: 'cut', entry });
                        setCtxMenu(null);
                      }}
                    >
                      <Scissors size={13} />
                      <span>Cortar</span>
                    </button>
                    <button
                      type="button"
                      className="context-menu-item"
                      onClick={() => {
                        setFsClipboard({ mode: 'copy', entry });
                        setCtxMenu(null);
                      }}
                    >
                      <Copy size={13} />
                      <span>Copiar</span>
                    </button>
                  </>
                )}

                <button
                  type="button"
                  className="context-menu-item"
                  disabled={!fsClipboard}
                  onClick={() => {
                    setCtxMenu(null);
                    void handlePasteInto(targetDir);
                  }}
                >
                  <Clipboard size={13} />
                  <span>Pegar</span>
                </button>

                {entry && (
                  <>
                    <div className="context-menu-sep" />
                    <button
                      type="button"
                      className="context-menu-item"
                      onClick={() => {
                        void copyTextToClipboard(absPath);
                        setCtxMenu(null);
                      }}
                    >
                      <Copy size={13} />
                      <span>Copiar ruta</span>
                    </button>
                    <button
                      type="button"
                      className="context-menu-item"
                      onClick={() => {
                        void copyTextToClipboard(entry.path);
                        setCtxMenu(null);
                      }}
                    >
                      <Copy size={13} />
                      <span>Copiar ruta relativa</span>
                    </button>

                    <div className="context-menu-sep" />
                    <button
                      type="button"
                      className="context-menu-item"
                      onClick={() => {
                        setCtxMenu(null);
                        if (projectId) {
                          void api.revealFsItem(projectId, entry.path, sessionId).catch(() => {});
                        }
                      }}
                    >
                      <FolderOpen size={13} />
                      <span>Abrir en Explorador</span>
                    </button>

                    <div className="context-menu-sep" />
                    <button
                      type="button"
                      className="context-menu-item"
                      onClick={() => {
                        setCtxMenu(null);
                        startRename(entry);
                      }}
                    >
                      <Pencil size={13} />
                      <span>Renombrar...</span>
                      <span className="context-menu-kbd">F2</span>
                    </button>
                    <button
                      type="button"
                      className="context-menu-item danger"
                      onClick={() => {
                        setCtxMenu(null);
                        if (window.confirm(`Eliminar "${entry.path}"?`)) {
                          void onDeleteFsItem(entry.path);
                        }
                      }}
                    >
                      <Trash2 size={13} />
                      <span>Eliminar</span>
                      <span className="context-menu-kbd">Del</span>
                    </button>

                    <div className="context-menu-sep" />
                    <button
                      type="button"
                      className="context-menu-item accent"
                      onClick={() => {
                        setCtxMenu(null);
                        onAddToChat(entry.path);
                      }}
                    >
                      <Sparkles size={13} />
                      <span>Anadir al chat de GraviQwen</span>
                    </button>
                  </>
                )}
              </>
            );
          })()}
        </div>
      )}
    </aside>
  );
});
