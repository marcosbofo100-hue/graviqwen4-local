import { useCallback, useEffect, useState } from 'react';
import { ArrowUp, Eye, EyeOff, Folder, FolderOpen, HardDrive, Navigation, X } from 'lucide-react';
import { api } from '../api';
import type { Project } from '../types';

interface OpenProjectModalProps {
  open: boolean;
  projects: Project[];
  onClose: () => void;
  onOpenPath: (rootPath: string) => Promise<void>;
}

export function OpenProjectModal({
  open,
  projects,
  onClose,
  onOpenPath,
}: OpenProjectModalProps) {
  const [pathInput, setPathInput] = useState('');
  const [currentDir, setCurrentDir] = useState<string>('');
  const [parentDir, setParentDir] = useState<string | null>(null);
  const [drives, setDrives] = useState<string[]>([]);
  const [quickPaths, setQuickPaths] = useState<Array<{ label: string; path: string }>>([]);
  const [directories, setDirectories] = useState<Array<{ name: string; path: string; hidden: boolean }>>([]);
  const [breadcrumbs, setBreadcrumbs] = useState<Array<{ name: string; path: string }>>([]);
  const [showHidden, setShowHidden] = useState(false);
  const [loadingDir, setLoadingDir] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const navigateTo = useCallback(async (targetPath?: string, hidden = showHidden) => {
    setLoadingDir(true);
    setError(null);
    try {
      const res = await api.browseDirectory(targetPath, hidden);
      setCurrentDir(res.current_path);
      setParentDir(res.parent_path);
      setDrives(res.drives);
      setQuickPaths(res.quick_paths);
      setDirectories(res.directories);
      setBreadcrumbs(res.breadcrumbs ?? []);
      setPathInput(res.current_path);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'No se pudo listar la carpeta');
    } finally {
      setLoadingDir(false);
    }
  }, [showHidden]);

  useEffect(() => {
    if (open) {
      void navigateTo(pathInput.trim() || undefined);
    }
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!open) return null;

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!pathInput.trim()) return;
    setError(null);
    setBusy(true);
    try {
      await onOpenPath(pathInput.trim());
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Error abriendo el proyecto');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Abrir proyecto local">
      <div className="modal-card" style={{ maxWidth: '620px' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
          <h2 style={{ margin: 0, fontSize: '16px', display: 'flex', alignItems: 'center', gap: '8px' }}>
            <FolderOpen size={17} style={{ color: 'var(--accent)' }} />
            <span>Abrir carpeta de proyecto local</span>
          </h2>
          <button type="button" className="btn-secondary" onClick={onClose} aria-label="Cerrar">
            <X size={14} />
          </button>
        </div>

        <p style={{ margin: 0, fontSize: '12.5px', color: 'var(--text-secondary)' }}>
          Navega por tus carpetas locales o pega una ruta y pulsa <strong>Abrir esta carpeta</strong>.
        </p>

        <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
          <div style={{ display: 'flex', gap: '8px' }}>
            <input
              className="text-input"
              value={pathInput}
              onChange={(e) => setPathInput(e.target.value)}
              placeholder="Ej. C:\proyectos\mi_proyecto"
              aria-label="Ruta local del proyecto"
            />
            <button
              type="button"
              className="btn-secondary"
              onClick={() => void navigateTo(pathInput)}
              disabled={loadingDir || busy}
              title="Explorar la ruta escrita"
            >
              <Navigation size={13} />
              <span>Ir</span>
            </button>
          </div>

          <div className="quick-pills">
            {parentDir && (
              <button
                type="button"
                className="btn-secondary"
                onClick={() => void navigateTo(parentDir)}
                disabled={loadingDir}
                style={{ padding: '4px 8px', fontSize: '12px' }}
              >
                <ArrowUp size={13} />
                <span>Subir</span>
              </button>
            )}
            {quickPaths.map((q) => (
              <button
                key={q.path}
                type="button"
                className="btn-secondary"
                onClick={() => void navigateTo(q.path)}
                disabled={loadingDir}
                style={{ padding: '4px 8px', fontSize: '12px' }}
              >
                <FolderOpen size={12} style={{ color: 'var(--amber)' }} />
                <span>{q.label}</span>
              </button>
            ))}
            {drives.map((d) => (
              <button
                key={d}
                type="button"
                className="btn-secondary"
                onClick={() => void navigateTo(d)}
                disabled={loadingDir}
                style={{ padding: '4px 8px', fontSize: '12px', fontFamily: 'var(--font-mono)' }}
              >
                <HardDrive size={12} style={{ color: 'var(--accent)' }} />
                <span>{d}</span>
              </button>
            ))}
          </div>

          {breadcrumbs.length > 0 && (
            <div
              className="quick-pills"
              aria-label="Ruta actual"
              style={{ alignItems: 'center', gap: '2px', flexWrap: 'wrap' }}
            >
              {breadcrumbs.map((crumb, idx) => (
                <span key={crumb.path} style={{ display: 'inline-flex', alignItems: 'center', gap: '2px' }}>
                  {idx > 0 && (
                    <span style={{ color: 'var(--text-muted)', fontSize: '11px' }}>/</span>
                  )}
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => void navigateTo(crumb.path)}
                    disabled={loadingDir}
                    title={crumb.path}
                    style={{
                      padding: '2px 6px',
                      fontSize: '11.5px',
                      maxWidth: '140px',
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                      fontWeight: idx === breadcrumbs.length - 1 ? 700 : 400,
                    }}
                  >
                    {crumb.name}
                  </button>
                </span>
              ))}
              <button
                type="button"
                className="btn-secondary"
                onClick={() => {
                  const next = !showHidden;
                  setShowHidden(next);
                  void navigateTo(currentDir || undefined, next);
                }}
                disabled={loadingDir}
                title={showHidden ? 'Ocultar carpetas ocultas' : 'Mostrar carpetas ocultas'}
                style={{ padding: '2px 6px', fontSize: '11.5px', marginLeft: 'auto' }}
              >
                {showHidden ? <EyeOff size={12} /> : <Eye size={12} />}
                <span>{showHidden ? 'Ocultas: sí' : 'Ocultas: no'}</span>
              </button>
            </div>
          )}

          <div className="folder-browser-list" aria-label="Subcarpetas disponibles">
            {loadingDir ? (
              <div style={{ padding: '12px', color: 'var(--text-muted)', fontSize: '12.5px' }}>
                Cargando carpetas...
              </div>
            ) : directories.length === 0 ? (
              <div style={{ padding: '12px', color: 'var(--text-muted)', fontSize: '12.5px' }}>
                No hay subcarpetas en {currentDir || 'esta ubicacion'}.
              </div>
            ) : (
              directories.map((dir) => (
                <button
                  key={dir.path}
                  type="button"
                  className="tree-item"
                  onClick={() => void navigateTo(dir.path)}
                >
                  <Folder size={13} style={{ color: dir.hidden ? 'var(--text-muted)' : 'var(--amber)', flexShrink: 0 }} />
                  <span style={dir.hidden ? { color: 'var(--text-muted)', fontStyle: 'italic' } : undefined}>{dir.name}</span>
                  {dir.hidden && (
                    <span style={{ marginLeft: 'auto', fontSize: '10.5px', color: 'var(--text-muted)' }}>oculta</span>
                  )}
                </button>
              ))
            )}
          </div>

          {error && <div className="error-banner">{error}</div>}

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
            <span
              style={{
                fontSize: '11.5px',
                color: 'var(--text-muted)',
                fontFamily: 'var(--font-mono)',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
              }}
              title={pathInput}
            >
              Seleccionada: {pathInput}
            </span>
            <div style={{ display: 'flex', gap: '8px', flexShrink: 0 }}>
              <button type="button" className="btn-secondary" onClick={onClose}>
                Cancelar
              </button>
              <button type="submit" className="btn-primary" disabled={busy || !pathInput.trim()}>
                {busy ? 'Abriendo...' : 'Abrir esta carpeta'}
              </button>
            </div>
          </div>
        </form>

        {projects.length > 0 && (
          <div style={{ borderTop: '1px solid var(--border)', paddingTop: '10px' }}>
            <div style={{ fontSize: '11.5px', color: 'var(--text-muted)', marginBottom: '6px' }}>
              PROYECTOS RECIENTES
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', maxHeight: '120px', overflowY: 'auto' }}>
              {projects.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  className="tree-item"
                  onClick={async () => {
                    setBusy(true);
                    try {
                      await onOpenPath(p.root_path);
                      onClose();
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  <FolderOpen size={13} style={{ color: 'var(--amber)', flexShrink: 0 }} />
                  <span style={{ fontWeight: 600, color: 'var(--text-primary)' }}>{p.name}</span>
                  <span style={{ color: 'var(--text-muted)', fontSize: '11.5px', marginLeft: 'auto' }}>
                    {p.root_path}
                  </span>
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
