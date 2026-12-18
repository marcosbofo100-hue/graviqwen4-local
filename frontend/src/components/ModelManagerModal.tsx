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
import { api } from '../api';
import type {
  BasaltPackInfo,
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
      <div className="modal-card" style={{ maxWidth: '680px', maxHeight: '86vh', display: 'flex', flexDirection: 'column' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '12px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Cpu size={17} style={{ color: 'var(--accent)' }} />
            <h3 style={{ margin: 0, fontSize: '15px' }}>Motores y modelos locales</h3>
          </div>
          <button type="button" className="btn-icon-subtle" onClick={onClose} aria-label="Cerrar">
            <X size={16} />
          </button>
        </div>

        <div style={{ overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '14px', paddingRight: '2px' }}>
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
                    ? `Motor activo: Basalt (${activeEngineModel || 'Qwen4-35B-A3B'})`
                    : 'Motor activo: llama-server (GGUF)'}
                </div>
                <div className="mono-inline" style={{ fontSize: '11px', color: 'var(--text-muted)' }}>
                  {isBasaltActive
                    ? 'NVIDIA Blackwell · NVFP4 + DFlash 2 + Visión dinámica · Pulsa E en el Panel para cambiar a llama.cpp'
                    : `${modelsDir} · Pulsa E en el Panel de Servicios para cambiar a Basalt (RTX 50)`}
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

          <div className="settings-section">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', flexWrap: 'wrap', marginBottom: '6px' }}>
              <div className="settings-section-title" style={{ marginBottom: 0, display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
                <Sparkles size={13} style={{ color: 'var(--amber)' }} />
                <span>Radar de actualizaciones (Basalt y nuevos modelos)</span>
              </div>
              <div style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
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

          <div className="settings-section">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', flexWrap: 'wrap', marginBottom: '6px' }}>
              <div className="settings-section-title" style={{ marginBottom: 0 }}>
                Modelos GGUF — llama-server ({localModels.length})
              </div>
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
          </div>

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
              {catalog.map((c) => (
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
              ))}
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
      </div>
    </div>
  );
}
