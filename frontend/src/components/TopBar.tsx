import { memo } from 'react';
import { Cpu, FolderOpen, GitBranch, Settings } from 'lucide-react';
import type { Project, Telemetry } from '../types';

interface TopBarProps {
  projects: Project[];
  activeProject: Project | null;
  onSelectProject: (projectId: string) => void;
  onOpenProjectModal: () => void;
  sidebarOpen: boolean;
  onToggleSidebar: () => void;
  terminalOpen: boolean;
  onToggleTerminal: () => void;
  chatOpen: boolean;
  onToggleChat: () => void;
  pendingCount: number;
  onOpenApprovals: () => void;
  onOpenSettings: () => void;
  telemetry: Telemetry | null;
}

function PanelLayoutIcon({
  side,
  active,
}: {
  side: 'left' | 'bottom' | 'right';
  active: boolean;
}) {
  return (
    <svg width="20" height="20" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <rect
        x="1.5"
        y="2.5"
        width="13"
        height="11"
        rx="1.8"
        stroke="currentColor"
        strokeWidth="1.2"
      />
      {side === 'left' &&
        (active ? (
          <rect x="2" y="3" width="5" height="10" rx="1" fill="currentColor" />
        ) : (
          <line x1="6.2" y1="2.8" x2="6.2" y2="13.2" stroke="currentColor" strokeWidth="1.2" />
        ))}
      {side === 'bottom' &&
        (active ? (
          <rect x="2" y="9" width="12" height="4" rx="0.8" fill="currentColor" />
        ) : (
          <line x1="1.8" y1="9.5" x2="14.2" y2="9.5" stroke="currentColor" strokeWidth="1.2" />
        ))}
      {side === 'right' &&
        (active ? (
          <rect x="9" y="3" width="5" height="10" rx="1" fill="currentColor" />
        ) : (
          <line x1="9.8" y1="2.8" x2="9.8" y2="13.2" stroke="currentColor" strokeWidth="1.2" />
        ))}
    </svg>
  );
}

export const TopBar = memo(function TopBar({
  projects,
  activeProject,
  onSelectProject,
  onOpenProjectModal,
  sidebarOpen,
  onToggleSidebar,
  terminalOpen,
  onToggleTerminal,
  chatOpen,
  onToggleChat,
  pendingCount,
  onOpenApprovals,
  onOpenSettings,
  telemetry,
}: TopBarProps) {
  const llamaOnline = telemetry?.llama_server_online ?? false;
  const isBasalt = telemetry?.llm_engine === 'basalt';
  const engineLabel = telemetry?.llm_engine_label || 'llama-server';
  const engineUrl = telemetry?.llama_base_url ?? 'http://127.0.0.1:8080';

  return (
    <header className="top-bar">
      <div className="top-bar-group">
        <div className="brand-badge">
          <Cpu size={16} className="brand-icon" />
          <span>GraviQwen 4</span>
        </div>

        <select
          aria-label="Proyecto activo"
          className="select-compact"
          value={activeProject?.is_scratch ? '__scratch__' : (activeProject?.id ?? '__scratch__')}
          onChange={(e) => onSelectProject(e.target.value)}
        >
          <option value="__scratch__">Sin proyecto</option>
          {projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>

        <button type="button" className="btn-secondary" onClick={onOpenProjectModal}>
          <FolderOpen size={14} />
          <span>Abrir carpeta</span>
        </button>

        {activeProject && !activeProject.is_scratch && activeProject.git?.is_git_repo && (
          <span className="pill" title={`Rama Git actual (${activeProject.git.dirty_count ?? 0} cambios)`}>
            <GitBranch size={12} />
            <span>{activeProject.git.branch || 'HEAD'}</span>
            {(activeProject.git.dirty_count ?? 0) > 0 && (
              <span style={{ color: 'var(--amber)' }}>*{activeProject.git.dirty_count}</span>
            )}
          </span>
        )}
      </div>

      <div className="top-bar-group">
        {pendingCount > 0 && (
          <button
            type="button"
            className="btn-pending-alert"
            onClick={onOpenApprovals}
            title="Ver aprobaciones de diffs o comandos pendientes"
          >
            <span>Pendientes</span>
            <span className="badge-count">{pendingCount}</span>
          </button>
        )}

        {isBasalt && llamaOnline ? (
          <a
            href={engineUrl}
            target="_blank"
            rel="noreferrer"
            className="pill online"
            style={{ textDecoration: 'none', cursor: 'pointer' }}
            title={`Motor Basalt activo en ${engineUrl} — Clic para abrir el monitor en vivo`}
          >
            <span>Basalt ON</span>
          </a>
        ) : (
          <span
            className={`pill ${llamaOnline ? 'online' : 'offline'}`}
            title={engineUrl}
          >
            <span>{llamaOnline ? `${engineLabel} ON` : `${engineLabel} OFF`}</span>
          </span>
        )}

        <div className="top-panel-controls" role="group" aria-label="Paneles de espacio de trabajo">
          <button
            type="button"
            className={`top-icon-btn ${sidebarOpen ? 'active' : ''}`}
            onClick={onToggleSidebar}
            title={sidebarOpen ? 'Ocultar explorador izquierdo' : 'Mostrar explorador izquierdo'}
            aria-label="Alternar explorador izquierdo"
          >
            <PanelLayoutIcon side="left" active={sidebarOpen} />
          </button>

          <button
            type="button"
            className={`top-icon-btn ${terminalOpen ? 'active' : ''}`}
            onClick={onToggleTerminal}
            title={terminalOpen ? 'Ocultar panel inferior' : 'Mostrar panel inferior'}
            aria-label="Alternar panel inferior"
          >
            <PanelLayoutIcon side="bottom" active={terminalOpen} />
          </button>

          <button
            type="button"
            className={`top-icon-btn ${chatOpen ? 'active' : ''}`}
            onClick={onToggleChat}
            title={chatOpen ? 'Ocultar chat lateral' : 'Mostrar chat lateral'}
            aria-label="Alternar chat lateral"
          >
            <PanelLayoutIcon side="right" active={chatOpen} />
          </button>

          <span className="top-divider" aria-hidden="true" />

          <button
            type="button"
            className="top-icon-btn"
            onClick={onOpenSettings}
            title="Configuracion y temas (config/ui_settings.json)"
            aria-label="Abrir configuracion"
          >
            <Settings size={15} />
          </button>
        </div>
      </div>
    </header>
  );
});
