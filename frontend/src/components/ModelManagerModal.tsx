import { useEffect, useState } from 'react';
import {
  Check,
  Cpu,
  Download,
  ExternalLink,
  Eye,
  HardDrive,
  Loader2,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  X,
  Zap,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { api } from '../api';
import type {
  BasaltPackInfo,
  BasaltUpdateJob,
  HfCatalogItem,
  HfInspectResult,
  HfSearchResult,
  LocalModelInfo,
  ModelInstallJob,
  UpdatesRadarPayload,
} from '../types';

interface ModelManagerModalProps {
  isOpen: boolean;
  modelsDir: string;
  localModels: LocalModelInfo[];
  basaltPacks?: BasaltPackInfo[];
  activeEngine?: string;
  activeEngineModel?: string | null;
  llmBaseUrl?: string;
  catalog: HfCatalogItem[];
  activatingPath: string | null;
  onClose: () => void;
  onActivateModel: (modelPath: string, opts?: { enableVision?: boolean }) => Promise<void>;
  onRefreshModels: () => Promise<void>;
  onReportError: (msg: string) => void;
}

export function ModelManagerModal({
  isOpen,
  modelsDir,
  localModels,
  basaltPacks = [],
  activeEngine = 'llama.cpp',
  activeEngineModel = null,
  llmBaseUrl = 'http://127.0.0.1:8080',
  catalog,
  activatingPath,
  onClose,
  onActivateModel,
  onRefreshModels,
  onReportError,
}: ModelManagerModalProps) {
  const isBasaltActive = activeEngine === 'basalt';
  const [repoInput, setRepoInput] = useState('');
  const [inspecting, setInspecting] = useState(false);
  const [inspected, setInspected] = useState<HfInspectResult | null>(null);
  const [includeMmproj, setIncludeMmproj] = useState(true);
  const [enableVisionOnLoad, setEnableVisionOnLoad] = useState(true);
  const [installJob, setInstallJob] = useState<ModelInstallJob | null>(null);
  const [deletingPath, setDeletingPath] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState<HfSearchResult[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [radar, setRadar] = useState<UpdatesRadarPayload | null>(null);
  const [radarLoading, setRadarLoading] = useState(false);
  const [radarOnlyCompatible, setRadarOnlyCompatible] = useState(true);
  const [basaltUpdateJob, setBasaltUpdateJob] = useState<BasaltUpdateJob | null>(null);
  const [basaltUpdateStarting, setBasaltUpdateStarting] = useState(false);

  const basaltUpdateActive =
    !!basaltUpdateJob && ['queued', 'downloading', 'extracting'].includes(basaltUpdateJob.status);

  type ManagerTab = 'motor' | 'actualizaciones' | 'gguf' | 'buscar';
  const [tab, setTab] = useState<ManagerTab>('motor');
  const tabs: { id: ManagerTab; label: string; icon: LucideIcon; badge?: string | number }[] = [
    { id: 'motor', label: 'Motor activo', icon: Zap, badge: isBasaltActive ? 'Activo' : undefined },
    { id: 'actualizaciones', label: 'Actualizaciones', icon: Sparkles, badge: radar?.summary.has_alert ? '!' : undefined },
    { id: 'gguf', label: 'Modelos GGUF', icon: HardDrive, badge: localModels.length || undefined },
    { id: 'buscar', label: 'Buscar en HF', icon: Search },
  ];

  // Cierra con Escape, igual que el modal de configuracion.
  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isOpen, onClose]);

  // Recupera un job de actualizacion de Basalt ya en curso al abrir el modal.
  useEffect(() => {
    if (!isOpen) return;
    void api
      .getBasaltUpdateStatus()
      .then((res) => setBasaltUpdateJob(res.job))
      .catch(() => undefined);
  }, [isOpen]);

  // Sondeo del progreso mientras el job este activo.
  useEffect(() => {
    if (!basaltUpdateActive || !basaltUpdateJob) return;
    const timer = setInterval(() => {
      void api
        .getBasaltUpdateStatus()
        .then((res) => {
          if (res.job) setBasaltUpdateJob(res.job);
        })
        .catch(() => undefined);
    }, 1000);
    return () => clearInterval(timer);
  }, [basaltUpdateActive, basaltUpdateJob?.job_id]);

  const [basaltPrevDeleting, setBasaltPrevDeleting] = useState(false);

  async function deleteBasaltPrevious() {
    if (!basaltUpdateJob) return;
    setBasaltPrevDeleting(true);
    try {
      await api.deleteBasaltPrevious(basaltUpdateJob.job_id);
      setBasaltUpdateJob((prev) => (prev ? { ...prev, previous_dir: null } : prev));
    } catch (err) {
      onReportError(err instanceof Error ? err.message : 'No se pudo borrar la version anterior de Basalt.');
    } finally {
      setBasaltPrevDeleting(false);
    }
  }

  async function cancelBasaltUpdate() {
    if (!basaltUpdateJob) return;
    try {
      await api.cancelBasaltUpdate(basaltUpdateJob.job_id);
      setBasaltUpdateJob((prev) => (prev ? { ...prev, status: 'cancelled' } : prev));
    } catch (err) {
      onReportError(err instanceof Error ? err.message : 'No se pudo cancelar la actualizacion de Basalt.');
    }
  }

  async function startBasaltUpdate() {
    setBasaltUpdateStarting(true);
    try {
      const res = await api.startBasaltUpdate();
      setBasaltUpdateJob(res.job);
    } catch (err) {
      onReportError(err instanceof Error ? err.message : 'No se pudo iniciar la actualizacion de Basalt.');
    } finally {
      setBasaltUpdateStarting(false);
    }
  }

  async function loadRadar(force = false) {
    setRadarLoading(true);
    try {
      const data = await api.getSystemUpdates(force);
      setRadar(data);
    } catch {
      // Silenciar si no hay conexion
    } finally {
      setRadarLoading(false);
    }
  }

  useEffect(() => {
    if (isOpen && !radar && !radarLoading) {
      void loadRadar(false);
    }
  }, [isOpen]);

  // Busqueda con debounce sobre Hugging Face (300 ms).
  useEffect(() => {
    const q = searchQuery.trim();
    if (q.length < 2) {
      setSearchResults(null);
      setSearchError(null);
      setSearching(false);
      return;
    }
    setSearching(true);
    const timer = window.setTimeout(() => {
      api
        .searchHfModels(q)
        .then((res) => {
          setSearchResults(res.results);
          setSearchError(null);
        })
        .catch((err) => {
          setSearchResults(null);
          setSearchError(err instanceof Error ? err.message : 'No se pudo buscar en Hugging Face');
        })
        .finally(() => setSearching(false));
    }, 300);
    return () => window.clearTimeout(timer);
  }, [searchQuery]);

  useEffect(() => {
    if (!installJob || (installJob.status !== 'downloading' && installJob.status !== 'queued')) {
      return;
    }
    const timer = window.setInterval(() => {
      void api
        .getInstallStatus(installJob.job_id)
        .then((next) => {
          setInstallJob(next);
          if (next.status === 'completed') {
            void onRefreshModels();
          } else if (next.status === 'failed' && next.error) {
            onReportError(next.error);
          }
        })
        .catch(() => {
          // Ignorar error puntual de polling
        });
    }, 600);
    return () => window.clearInterval(timer);
  }, [installJob, onRefreshModels, onReportError]);

  if (!isOpen) return null;

  async function handleInspect(targetRepo: string) {
    const clean = targetRepo.trim();
    if (!clean) return;
    setRepoInput(clean);
    setInspecting(true);
    try {
      const res = await api.inspectHfRepo(clean);
      setInspected(res);
      setIncludeMmproj(res.mmproj_files.length > 0);
    } catch (err) {
      onReportError(err instanceof Error ? err.message : 'No se pudo consultar Hugging Face');
    } finally {
      setInspecting(false);
    }
  }

  async function handleStartInstall(variantIdx: number) {
    if (!inspected) return;
    const variant = inspected.variants[variantIdx];
    if (!variant) return;
    try {
      const mmproj =
        includeMmproj && inspected.mmproj_files.length > 0 ? inspected.mmproj_files[0] : null;
      const res = await api.installModel({
        repo: inspected.repo,
        variant_name: variant.name,
        files: variant.files,
        mmproj_file: mmproj,
      });
      setInstallJob(res.job);
    } catch (err) {
      onReportError(err instanceof Error ? err.message : 'No se pudo iniciar la descarga');
    }
  }

  async function handleDelete(modelPath: string) {
    setDeletingPath(modelPath);
    try {
      await api.deleteModel(modelPath);
      await onRefreshModels();
    } catch (err) {
      onReportError(err instanceof Error ? err.message : 'No se pudo eliminar el modelo');
    } finally {
      setDeletingPath(null);
    }
  }

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Gestor de modelos locales">
      <div className="modal-card settings-modal-shell">
        <div className="settings-modal-header">
          <div className="settings-modal-title-group">
            <span className="settings-modal-icon">
              <Cpu size={16} />
            </span>
            <div>
              <h3 className="settings-modal-title">Motores y modelos locales</h3>
              <p className="settings-modal-subtitle">Basalt · llama-server · Hugging Face</p>
            </div>
          </div>
          <div className="settings-modal-header-right">
            <button type="button" className="btn-icon-subtle settings-close-btn" onClick={onClose} aria-label="Cerrar">
              <X size={16} />
            </button>
          </div>
        </div>

        <div className="settings-modal-body">
          <aside className="settings-sidebar">
            {tabs.map((t) => (
              <button
                key={t.id}
                type="button"
                className={`settings-nav-item ${tab === t.id ? 'active' : ''}`}
                onClick={() => setTab(t.id)}
              >
                <t.icon size={14} className="settings-nav-icon" />
                <span className="settings-nav-label">{t.label}</span>
                {t.badge != null && <span className="settings-nav-badge">{t.badge}</span>}
              </button>
            ))}
          </aside>

          <main className="settings-content">
            {tab === 'motor' && (
              <div className="settings-panel">
                <div className="settings-panel-head">
                  <h3>Motor activo</h3>
                  <p>Motor LLM en ejecucion y paquetes nativos Basalt (.basalt) detectados en disco.</p>
                </div>
          <div className="settings-json-banner" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', minWidth: 0 }}>
              {isBasaltActive ? (
                <Zap size={15} style={{ color: 'var(--emerald)', flexShrink: 0 }} />
              ) : (
                <HardDrive size={14} style={{ color: 'var(--accent)', flexShrink: 0 }} />
              )}
              <div style={{ minWidth: 0 }}>
                <div style={{ fontSize: '12px', fontWeight: 600 }}>
                  {isBasaltActive
                    ? `Motor activo: Basalt (${activeEngineModel || 'modelo activo'})`
                    : 'Motor activo: llama-server (GGUF)'}
                </div>
                <div className="mono-inline" style={{ fontSize: '11px', color: 'var(--text-muted)' }}>
                  {isBasaltActive
                    ? 'NVIDIA Blackwell · NVFP4/STQ + DFlash 2 + Visión dinámica · Pulsa E en el Panel para cambiar de motor'
                    : `${modelsDir} · Pulsa E en el Panel de Servicios para cambiar a Basalt`}
                </div>
              </div>
            </div>
            {isBasaltActive && (
              <a
                href={llmBaseUrl}
                target="_blank"
                rel="noreferrer"
                className="btn-secondary"
                style={{ padding: '4px 10px', fontSize: '11.5px', textDecoration: 'none', display: 'inline-flex', alignItems: 'center', gap: '5px' }}
              >
                <ExternalLink size={12} />
                <span>Monitor Basalt</span>
              </a>
            )}
          </div>

          {(basaltPacks.length > 0 || isBasaltActive) && (
            <div className="settings-section">
              <div className="settings-section-title">
                Paquetes Basalt (.basalt — recomendado en RTX 50 / Blackwell) ({basaltPacks.length})
              </div>
              {basaltPacks.length === 0 ? (
                <p style={{ margin: 0, fontSize: '12px', color: 'var(--text-muted)' }}>
                  No se detectaron archivos .basalt en {modelsDir}\basalt.
                </p>
              ) : (
                <div className="model-list-grid">
                  {basaltPacks.map((pack) => (
                    <div key={pack.id} className={`model-item-card ${pack.is_active ? 'active' : ''}`}>
                      <div className="model-item-main">
                        <div className="model-item-title-row">
                          <span className="model-item-name">{pack.name}</span>
                          <span className="pill" style={{ padding: '1px 6px', fontSize: '10.5px' }}>
                            {pack.quant}
                          </span>
                          <span className="pill" style={{ padding: '1px 6px', fontSize: '10.5px' }}>
                            {pack.size_gb} GB
                          </span>
                          <span
                            className="pill online"
                            style={{ padding: '1px 6px', fontSize: '10.5px', display: 'inline-flex', alignItems: 'center', gap: '3px' }}
                          >
                            <Eye size={10} />
                            Visión dinámica
                          </span>
                        </div>
                        <div className="model-item-sub">
                          Basalt nativo (Blackwell) · DFlash 2 integrado · {pack.folder || 'raiz'}
                        </div>
                      </div>
                      <div className="model-item-actions">
                        {pack.is_active ? (
                          <span className="pill online" style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
                            <Check size={12} />
                            Activo
                          </span>
                        ) : (
                          <span className="pill" style={{ fontSize: '11px', color: 'var(--text-muted)' }}>
                            Motor Basalt (tecla E)
                          </span>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

              </div>
            )}

            {tab === 'actualizaciones' && (
              <div className="settings-panel">
                <div className="settings-panel-head">
                  <h3>Radar de actualizaciones</h3>
                  <p>Ultimo release de Basalt en GitHub y nuevos modelos compatibles con tu hardware.</p>
                </div>
                <div style={{ display: 'flex', justifyContent: 'flex-end', alignItems: 'center', gap: '8px' }}>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', fontSize: '11px', color: 'var(--text-muted)', cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={radarOnlyCompatible}
                    onChange={(e) => setRadarOnlyCompatible(e.target.checked)}
                  />
                  <span>Solo compatibles</span>
                </label>
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={radarLoading}
                  onClick={() => void loadRadar(true)}
                  style={{ padding: '2px 8px', fontSize: '11px', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                >
                  {radarLoading ? <Loader2 size={11} className="spin" /> : <RefreshCw size={11} />}
                  <span>Buscar ahora</span>
                </button>
                </div>

            {!radar && radarLoading && (
              <p style={{ margin: 0, fontSize: '11.5px', color: 'var(--text-muted)' }}>
                Consultando GitHub y Hugging Face...
              </p>
            )}

            {radar && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                <div className="model-item-card" style={{ padding: '8px 10px' }}>
                  <div className="model-item-main">
                    <div className="model-item-title-row">
                      <span className="model-item-name">Motor Basalt</span>
                      <span className="pill" style={{ padding: '1px 6px', fontSize: '10.5px' }}>
                        Instalado: {radar.basalt.version || 'no detectado'}
                      </span>
                      {radar.basalt.latest_version && (
                        <span
                          className={`pill ${radar.basalt.update_available ? '' : 'online'}`}
                          style={{
                            padding: '1px 6px',
                            fontSize: '10.5px',
                            ...(radar.basalt.update_available
                              ? { borderColor: 'var(--amber)', color: 'var(--amber)', background: 'rgba(245, 158, 11, 0.12)' }
                              : {}),
                          }}
                        >
                          {radar.basalt.update_available
                            ? `Nueva versión: ${radar.basalt.latest_version}`
                            : `Al día (${radar.basalt.latest_version})`}
                        </span>
                      )}
                    </div>
                    <div className="model-item-sub">
                      Hardware: {radar.hardware.vram_total_gb} GB VRAM · {radar.hardware.ram_total_gb} GB RAM
                      {radar.from_cache ? ' · caché 24 h' : ' · actualizado ahora'}
                    </div>
                  </div>
                  <div className="model-item-actions">
                    {radar.basalt.update_available && !basaltUpdateJob && (
                      <button
                        type="button"
                        className="btn-primary"
                        disabled={basaltUpdateStarting}
                        onClick={() => void startBasaltUpdate()}
                        style={{ padding: '3px 8px', fontSize: '11px', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                      >
                        {basaltUpdateStarting ? <Loader2 size={11} className="spin" /> : <Download size={11} />}
                        <span>Descargar e instalar</span>
                      </button>
                    )}
                    <a
                      href={radar.basalt.release_url}
                      target="_blank"
                      rel="noreferrer"
                      className="btn-secondary"
                      style={{ padding: '3px 8px', fontSize: '11px', textDecoration: 'none', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                    >
                      <ExternalLink size={11} />
                      <span>{radar.basalt.update_available ? 'Ver release' : 'Releases'}</span>
                    </a>
                  </div>
                </div>

                {basaltUpdateJob && (
                  <div
                    className="model-item-card"
                    style={{
                      padding: '8px 10px',
                      borderColor:
                        basaltUpdateJob.status === 'failed'
                          ? 'var(--red, #ef4444)'
                          : basaltUpdateJob.status === 'completed'
                            ? 'var(--green, #22c55e)'
                            : 'var(--amber)',
                    }}
                  >
                    <div className="model-item-main">
                      <div className="model-item-title-row">
                        <span className="model-item-name" style={{ fontSize: '12px' }}>
                          {basaltUpdateJob.status === 'completed'
                            ? `Basalt ${basaltUpdateJob.version} instalado en ${basaltUpdateJob.dest_dir}`
                            : basaltUpdateJob.status === 'failed'
                              ? 'La actualizacion de Basalt ha fallado'
                              : `Actualizando Basalt a ${basaltUpdateJob.version || '...'}...`}
                        </span>
                        {basaltUpdateActive && (
                          <button
                            type="button"
                            className="btn-secondary"
                            onClick={() => void cancelBasaltUpdate()}
                            style={{ padding: '2px 6px', fontSize: '10.5px', display: 'inline-flex', alignItems: 'center', gap: '3px' }}
                          >
                            <X size={10} />
                            <span>Cancelar</span>
                          </button>
                        )}
                        {!basaltUpdateActive && (
                          <button
                            type="button"
                            className="btn-secondary"
                            onClick={() => setBasaltUpdateJob(null)}
                            style={{ padding: '2px 6px', fontSize: '10.5px', display: 'inline-flex', alignItems: 'center', gap: '3px' }}
                          >
                            <X size={10} />
                            <span>Cerrar</span>
                          </button>
                        )}
                      </div>
                      {basaltUpdateActive && (
                        <>
                          <div className="model-item-sub">
                            {basaltUpdateJob.status === 'extracting'
                              ? 'Extrayendo archivos...'
                              : `${basaltUpdateJob.percent.toFixed(1)}% · ${basaltUpdateJob.speed_mbps.toFixed(1)} MB/s · ${basaltUpdateJob.asset_name}`}
                          </div>
                          <div style={{ height: '4px', background: 'rgba(255,255,255,0.08)', borderRadius: '2px', marginTop: '4px', overflow: 'hidden' }}>
                            <div
                              style={{
                                height: '100%',
                                width: basaltUpdateJob.status === 'extracting' ? '100%' : `${basaltUpdateJob.percent}%`,
                                background: 'var(--amber)',
                                transition: 'width 0.3s ease',
                              }}
                            />
                          </div>
                        </>
                      )}
                      {basaltUpdateJob.status === 'completed' && (
                        <div className="model-item-sub" style={{ color: 'var(--green, #22c55e)' }}>
                          Reinicia el motor LLM (tecla E en el Panel de Servicios) para usar la nueva version.
                        </div>
                      )}
                      {basaltUpdateJob.status === 'completed' && basaltUpdateJob.previous_dir && (
                        <div className="model-item-sub" style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap', marginTop: '4px' }}>
                          <span>
                            ¿Borrar la version anterior ({basaltUpdateJob.previous_dir.split(/[\\/]/).filter(Boolean).pop() || basaltUpdateJob.previous_dir})?
                          </span>
                          <button
                            type="button"
                            className="btn-secondary"
                            disabled={basaltPrevDeleting}
                            onClick={() => void deleteBasaltPrevious()}
                            style={{ padding: '2px 6px', fontSize: '10.5px', display: 'inline-flex', alignItems: 'center', gap: '3px', borderColor: 'var(--red, #ef4444)', color: 'var(--red, #ef4444)' }}
                          >
                            {basaltPrevDeleting ? <Loader2 size={10} className="spin" /> : <Trash2 size={10} />}
                            <span>Borrar</span>
                          </button>
                          <button
                            type="button"
                            className="btn-secondary"
                            disabled={basaltPrevDeleting}
                            onClick={() => setBasaltUpdateJob((prev) => (prev ? { ...prev, previous_dir: null } : prev))}
                            style={{ padding: '2px 6px', fontSize: '10.5px', display: 'inline-flex', alignItems: 'center', gap: '3px' }}
                          >
                            <span>Conservar</span>
                          </button>
                        </div>
                      )}
                      {basaltUpdateJob.status === 'failed' && (
                        <div className="model-item-sub" style={{ color: 'var(--red, #ef4444)' }}>
                          {basaltUpdateJob.error || 'Error desconocido'}
                        </div>
                      )}
                    </div>
                  </div>
                )}

                {radar.qwen_upstream.length > 0 && (
                  <div
                    className="model-item-card"
                    style={{ padding: '8px 10px', borderColor: 'var(--amber)', background: 'rgba(245, 158, 11, 0.08)' }}
                  >
                    <div className="model-item-main">
                      <div className="model-item-name" style={{ color: 'var(--amber)', fontSize: '12px' }}>
                        Nueva generación detectada en Qwen (Hugging Face)
                      </div>
                      <div className="model-item-sub" style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', marginTop: '3px' }}>
                        {radar.qwen_upstream.map((q) => (
                          <a
                            key={q.repo}
                            href={q.url}
                            target="_blank"
                            rel="noreferrer"
                            className="pill"
                            style={{ fontSize: '10.5px', textDecoration: 'none', borderColor: 'var(--amber)', color: 'var(--amber)' }}
                          >
                            {q.repo}
                          </a>
                        ))}
                      </div>
                    </div>
                  </div>
                )}

                {radar.models.length > 0 && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', maxHeight: '170px', overflowY: 'auto' }}>
                    {radar.models
                      .filter((m) => !radarOnlyCompatible || m.fit === 'compatible' || m.fit === 'tight' || m.installed)
                      .map((m) => (
                        <div
                          key={m.repo}
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'space-between',
                            gap: '8px',
                            padding: '5px 8px',
                            borderRadius: '6px',
                            background: 'rgba(255,255,255,0.03)',
                            border: '1px solid var(--border-subtle)',
                            fontSize: '11.5px',
                          }}
                        >
                          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', minWidth: 0, flexWrap: 'wrap' }}>
                            <span style={{ fontWeight: 600 }}>{m.name}</span>
                            {m.min_size_gb != null && (
                              <span style={{ color: 'var(--text-muted)', fontSize: '10.5px' }}>
                                desde {m.min_size_gb} GB
                              </span>
                            )}
                            <span
                              className={`pill ${m.fit === 'compatible' ? 'online' : ''}`}
                              style={{
                                padding: '0 5px',
                                fontSize: '10px',
                                ...(m.fit === 'tight'
                                  ? { borderColor: 'var(--amber)', color: 'var(--amber)' }
                                  : m.fit === 'too_large'
                                    ? { opacity: 0.65 }
                                    : {}),
                              }}
                            >
                              {m.fit_label}
                            </span>
                            {m.installed && (
                              <span className="pill online" style={{ padding: '0 5px', fontSize: '10px' }}>
                                Instalado
                              </span>
                            )}
                          </div>
                          <a
                            href={m.url}
                            target="_blank"
                            rel="noreferrer"
                            style={{ color: 'var(--accent)', fontSize: '11px', textDecoration: 'none', flexShrink: 0, display: 'inline-flex', alignItems: 'center', gap: '3px' }}
                          >
                            <span>HF</span>
                            <ExternalLink size={10} />
                          </a>
                        </div>
                      ))}
                  </div>
                )}

                {radar.errors.length > 0 && (
                  <p style={{ margin: 0, fontSize: '10.5px', color: 'var(--text-muted)' }}>
                    Aviso de red: {radar.errors.join(' · ')}
                  </p>
                )}
              </div>
            )}
              </div>
            )}

            {tab === 'gguf' && (
              <div className="settings-panel">
                <div className="settings-panel-head">
                  <h3>Modelos GGUF — llama-server ({localModels.length})</h3>
                  <p>Modelos .gguf locales para llama-server: activalos o eliminalos del disco.</p>
                </div>
                <div style={{ display: 'flex', justifyContent: 'flex-end', alignItems: 'center', gap: '8px' }}>
              {!isBasaltActive && (
                <label
                  style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '11.5px', color: 'var(--text-muted)', cursor: 'pointer' }}
                  title="Desactivar el proyector de vision (mmproj) libera ~900 MiB VRAM, habilita --cache-reuse y sube los tok/s en sesiones de solo codigo"
                >
                  <input
                    type="checkbox"
                    checked={!enableVisionOnLoad}
                    onChange={(e) => setEnableVisionOnLoad(!e.target.checked)}
                  />
                  <span>Modo Solo Codigo (sin mmproj: +VRAM / +tok/s)</span>
                </label>
              )}
            </div>
            {isBasaltActive && (
              <p style={{ margin: '0 0 8px', fontSize: '11.5px', color: 'var(--text-muted)' }}>
                Basalt está activo actualmente. Para cargar cualquiera de estos modelos GGUF, cambia el motor a llama-server con la tecla <strong>E</strong> en el Panel de Servicios.
              </p>
            )}
            {localModels.length === 0 ? (
              <p style={{ margin: 0, fontSize: '12px', color: 'var(--text-muted)' }}>
                No se detectaron archivos .gguf en {modelsDir}. Instala uno abajo desde Hugging Face.
              </p>
            ) : (
              <div className="model-list-grid">
                {localModels.map((m) => {
                  const isActivating = activatingPath === m.path;
                  return (
                    <div key={m.id} className={`model-item-card ${m.is_active ? 'active' : ''}`}>
                      <div className="model-item-main">
                        <div className="model-item-title-row">
                          <span className="model-item-name">{m.name}</span>
                          <span className="pill" style={{ padding: '1px 6px', fontSize: '10.5px' }}>
                            {m.quant}
                          </span>
                          <span className="pill" style={{ padding: '1px 6px', fontSize: '10.5px' }}>
                            {m.size_gb} GB
                          </span>
                          {m.supports_vision && (
                            <span
                              className="pill online"
                              style={{ padding: '1px 6px', fontSize: '10.5px', display: 'inline-flex', alignItems: 'center', gap: '3px' }}
                            >
                              <Eye size={10} />
                              Vision
                            </span>
                          )}
                        </div>
                        <div className="model-item-sub">
                          {m.shards > 1 ? `${m.shards} shards · ` : ''}
                          {m.recommended_n_cpu_moe > 0
                            ? `Hibrido GPU+CPU (ncmoe=${m.recommended_n_cpu_moe})`
                            : '100 % GPU VRAM'}
                        </div>
                      </div>

                      <div className="model-item-actions">
                        {m.is_active ? (
                          <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
                            <span className="pill online" style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
                              <Check size={12} />
                              Activo
                            </span>
                            {m.supports_vision && (
                              <button
                                type="button"
                                className="btn-secondary"
                                style={{ padding: '3px 8px', fontSize: '11px' }}
                                disabled={Boolean(activatingPath)}
                                onClick={() => void onActivateModel(m.path, { enableVision: enableVisionOnLoad })}
                                title="Reaplicar modelo activo con o sin proyector de vision"
                              >
                                {isActivating ? <Loader2 size={11} className="spin" /> : null}
                                <span>{enableVisionOnLoad ? 'Con Vision' : 'Solo Codigo'}</span>
                              </button>
                            )}
                          </div>
                        ) : (
                          <>
                            <button
                              type="button"
                              className="btn-primary"
                              style={{ padding: '4px 10px', fontSize: '12px' }}
                              disabled={Boolean(activatingPath) || isBasaltActive}
                              title={
                                isBasaltActive
                                  ? 'Cambia a llama-server (tecla E en el Panel de Servicios) para activar modelos GGUF'
                                  : 'Activar este modelo GGUF en llama-server'
                              }
                              onClick={() => void onActivateModel(m.path, { enableVision: enableVisionOnLoad })}
                            >
                              {isActivating ? <Loader2 size={12} className="spin" /> : <Check size={12} />}
                              <span>{isActivating ? 'Cargando...' : 'Activar'}</span>
                            </button>
                            <button
                              type="button"
                              className="btn-icon-subtle"
                              disabled={deletingPath === m.path || Boolean(activatingPath)}
                              onClick={() => void handleDelete(m.path)}
                              title="Eliminar archivos GGUF del disco"
                            >
                              <Trash2 size={13} />
                            </button>
                          </>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

          {installJob && (
            <div className="model-progress-card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', fontSize: '12px' }}>
                <span style={{ fontWeight: 600 }}>
                  {installJob.status === 'completed'
                    ? `Instalado: ${installJob.variant_name}`
                    : installJob.status === 'failed'
                      ? `Error instalando ${installJob.variant_name}`
                      : installJob.status === 'cancelled'
                        ? `Descarga cancelada`
                        : `Descargando ${installJob.variant_name}...`}
                </span>
                <span className="mono-inline" style={{ fontSize: '11.5px', color: 'var(--text-secondary)' }}>
                  {installJob.percent}% {installJob.speed_mbps > 0 ? `· ${installJob.speed_mbps} MB/s` : ''}
                </span>
              </div>
              <div className="model-progress-track">
                <div className="model-progress-fill" style={{ width: `${installJob.percent}%` }} />
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '11px', color: 'var(--text-muted)' }}>
                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {installJob.error || installJob.current_file}
                </span>
                {installJob.status === 'downloading' && (
                  <button
                    type="button"
                    className="btn-secondary"
                    style={{ padding: '2px 8px', fontSize: '11px' }}
                    onClick={() => void api.cancelInstall(installJob.job_id)}
                  >
                    Cancelar
                  </button>
                )}
              </div>
            </div>
          )}
              </div>
            )}

            {tab === 'buscar' && (
              <div className="settings-panel">
                <div className="settings-panel-head">
                  <h3>Buscar e instalar desde Hugging Face</h3>
                  <p>Busca repositorios GGUF o elige uno del catalogo recomendado.</p>
                </div>

          <div className="settings-section">
            <div className="settings-section-title">Buscar en Hugging Face (GGUF)</div>

            <div style={{ position: 'relative' }}>
              <input
                type="text"
                className="sidebar-search-input"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Buscar modelos GGUF (ej. Qwen3, Llama, codificador...)"
                style={{ width: '100%' }}
              />
              {searching && (
                <Loader2
                  size={14}
                  className="spin"
                  style={{ position: 'absolute', right: '10px', top: '50%', transform: 'translateY(-50%)' }}
                />
              )}
            </div>

            {searchError && (
              <p style={{ margin: '6px 0 0', fontSize: '12px', color: 'var(--danger, #e5534b)' }}>{searchError}</p>
            )}

            {searchResults !== null && (
              <div className="model-variants-list" style={{ marginTop: '8px', maxHeight: '260px', overflowY: 'auto' }}>
                {searchResults.length === 0 ? (
                  <p style={{ margin: 0, fontSize: '12px', color: 'var(--text-muted)' }}>
                    Sin resultados GGUF para "{searchQuery.trim()}".
                  </p>
                ) : (
                  searchResults.map((r) => (
                    <div key={r.repo} className="model-variant-row">
                      <div style={{ minWidth: 0, flex: 1 }}>
                        <div
                          style={{
                            fontSize: '12px',
                            fontWeight: 500,
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                            whiteSpace: 'nowrap',
                          }}
                          title={r.repo}
                        >
                          {r.name}
                        </div>
                        <div style={{ fontSize: '11px', color: 'var(--text-muted)' }}>
                          {r.author} · {r.downloads.toLocaleString()} descargas · {r.likes} likes
                          {r.updated_at ? ` · ${r.updated_at.slice(0, 10)}` : ''}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="btn-secondary"
                        style={{ padding: '4px 10px', fontSize: '11px', flexShrink: 0 }}
                        onClick={() => void handleInspect(r.repo)}
                      >
                        Ver GGUFs
                      </button>
                    </div>
                  ))
                )}
              </div>
            )}
          </div>

          <div className="settings-section">
            <div className="settings-section-title">Instalar desde Hugging Face (GGUF)</div>

            <form
              style={{ display: 'flex', gap: '6px' }}
              onSubmit={(e) => {
                e.preventDefault();
                void handleInspect(repoInput);
              }}
            >
              <input
                type="text"
                className="sidebar-search-input"
                value={repoInput}
                onChange={(e) => setRepoInput(e.target.value)}
                placeholder="autor/repositorio-GGUF (ej. unsloth/Qwen3-8B-GGUF)"
              />
              <button
                type="submit"
                className="btn-secondary"
                disabled={!repoInput.trim() || inspecting}
                style={{ padding: '5px 12px', fontSize: '12px', flexShrink: 0 }}
              >
                {inspecting ? <Loader2 size={13} className="spin" /> : <Search size={13} />}
                <span>Buscar GGUFs</span>
              </button>
            </form>

            <div className="model-catalog-grid">
              {catalog.map((c) =>
                c.kind === 'basalt' ? (
                  <a
                    key={c.repo}
                    className="model-catalog-card"
                    href={`https://huggingface.co/${c.repo}`}
                    target="_blank"
                    rel="noreferrer"
                    style={{ textDecoration: 'none', display: 'block' }}
                    title={`Abrir ${c.repo} en Hugging Face`}
                  >
                    <div style={{ fontWeight: 600, fontSize: '12px', color: 'var(--text-primary)', display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
                      {c.name}
                      <ExternalLink size={11} />
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--text-secondary)' }}>{c.description}</div>
                    <div style={{ fontSize: '10.5px', color: 'var(--accent)' }}>{c.recommended_note}</div>
                    <div style={{ fontSize: '10px', color: 'var(--text-muted)', marginTop: '3px' }}>
                      Descarga el pack .basalt y colocalo en {modelsDir} (pestana Motor Basalt lo detectara)
                    </div>
                  </a>
                ) : (
                  <button
                    key={c.repo}
                    type="button"
                    className="model-catalog-card"
                    onClick={() => void handleInspect(c.repo)}
                  >
                    <div style={{ fontWeight: 600, fontSize: '12px', color: 'var(--text-primary)' }}>
                      {c.name}
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--text-secondary)' }}>{c.description}</div>
                    <div style={{ fontSize: '10.5px', color: 'var(--accent)' }}>{c.recommended_note}</div>
                  </button>
                ),
              )}
            </div>

            {inspected && (
              <div className="model-variants-box">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px' }}>
                  <span style={{ fontSize: '12px', fontWeight: 600 }}>{inspected.repo}</span>
                  {inspected.mmproj_files.length > 0 && (
                    <label style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', fontSize: '11px', cursor: 'pointer' }}>
                      <input
                        type="checkbox"
                        checked={includeMmproj}
                        onChange={(e) => setIncludeMmproj(e.target.checked)}
                      />
                      <span>Incluir mmproj ({inspected.mmproj_files[0].filename})</span>
                    </label>
                  )}
                </div>

                {inspected.variants.length === 0 ? (
                  <p style={{ margin: 0, fontSize: '12px', color: 'var(--text-muted)' }}>
                    No se encontraron archivos .gguf en la rama principal de este repositorio.
                  </p>
                ) : (
                  <div className="model-variants-list">
                    {inspected.variants.map((v, idx) => (
                      <div key={v.id} className="model-variant-row">
                        <div style={{ minWidth: 0 }}>
                          <div style={{ fontSize: '12px', fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                            {v.name}
                          </div>
                          <div style={{ fontSize: '11px', color: 'var(--text-muted)' }}>
                            {v.quant} · {v.size_gb} GB {v.shards > 1 ? `(${v.shards} shards)` : ''}
                          </div>
                        </div>
                        <button
                          type="button"
                          className="btn-primary"
                          style={{ padding: '4px 10px', fontSize: '11.5px', flexShrink: 0 }}
                          disabled={installJob?.status === 'downloading'}
                          onClick={() => void handleStartInstall(idx)}
                        >
                          <Download size={12} />
                          <span>Instalar</span>
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
              </div>
            )}
          </main>
        </div>
      </div>
    </div>
  );
}
