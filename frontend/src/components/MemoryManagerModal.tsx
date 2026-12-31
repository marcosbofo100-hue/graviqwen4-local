import { useEffect, useState } from 'react';
import {
  ArchiveRestore,
  BookOpen,
  Brain,
  ChevronDown,
  ChevronRight,
  FolderGit2,
  Globe,
  Loader2,
  Lock,
  Plus,
  Search,
  Sparkles,
  Trash2,
  Unlock,
  Wand2,
  X,
} from 'lucide-react';
import { api } from '../api';
import type { MemoryItem, MemoryModalTab, SkillItem, SkillScope } from '../types';

interface MemoryManagerModalProps {
  open: boolean;
  projectId: string | null;
  projectName: string | null;
  initialTab?: MemoryModalTab;
  onClose: () => void;
}

const CATEGORIES: Array<{ value: string; label: string }> = [
  { value: 'preference', label: 'Preferencia' },
  { value: 'convention', label: 'Convención' },
  { value: 'command', label: 'Comando' },
  { value: 'pitfall', label: 'Trampa / Error' },
  { value: 'architecture', label: 'Arquitectura' },
];

export function MemoryManagerModal({
  open,
  projectId,
  projectName,
  initialTab = 'user',
  onClose,
}: MemoryManagerModalProps) {
  const hasProject = Boolean(projectId);
  const resolveInitTab = (t: MemoryModalTab): MemoryModalTab =>
    t === 'project' && !hasProject ? 'user' : t;

  const [tab, setTab] = useState<MemoryModalTab>(resolveInitTab(initialTab));
  const [query, setQuery] = useState('');
  const [userMemories, setUserMemories] = useState<MemoryItem[]>([]);
  const [projectMemories, setProjectMemories] = useState<MemoryItem[]>([]);
  const [skills, setSkills] = useState<SkillItem[]>([]);
  const [expandedSkillIds, setExpandedSkillIds] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(false);
  const [curating, setCurating] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [adding, setAdding] = useState(false);
  const [newTitle, setNewTitle] = useState('');
  const [newContent, setNewContent] = useState('');
  const [newCategory, setNewCategory] = useState('preference');
  const [newSkillScope, setNewSkillScope] = useState<SkillScope>('global');
  const [newSkillDesc, setNewSkillDesc] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    setTab(resolveInitTab(initialTab));
    setAdding(false);
    setErrorMsg(null);
    setStatusMsg(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initialTab, hasProject]);

  async function refreshAll(searchText = query) {
    setLoading(true);
    setErrorMsg(null);
    try {
      const [uRes, pRes, sRes] = await Promise.all([
        api.listUserMemories(searchText),
        projectId ? api.listProjectMemories(projectId, searchText) : Promise.resolve({ memories: [] }),
        api.listSkills(projectId, true),
      ]);
      setUserMemories(uRes.memories ?? []);
      setProjectMemories(pRes.memories ?? []);
      setSkills(sRes.skills ?? []);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo cargar la memoria.');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (!open) return;
    void refreshAll('');
    setQuery('');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, projectId]);

  useEffect(() => {
    if (!open) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

  const activeList = tab === 'user' ? userMemories : projectMemories;
  const qLower = query.trim().toLowerCase();
  const filteredSkills = qLower
    ? skills.filter(
        (s) =>
          s.slug.toLowerCase().includes(qLower) ||
          s.description.toLowerCase().includes(qLower) ||
          (s.body ?? '').toLowerCase().includes(qLower),
      )
    : skills;

  async function handleAdd(ev: React.FormEvent) {
    ev.preventDefault();
    if (!newTitle.trim() || !newContent.trim()) return;
    setSaving(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      if (tab === 'skills') {
        const slug = newTitle
          .trim()
          .toLowerCase()
          .replace(/[^a-z0-9._-]+/g, '-')
          .replace(/^-+|-+$/g, '');
        await api.upsertSkill({
          scope: newSkillScope === 'project' && hasProject ? 'project' : 'global',
          project_id: newSkillScope === 'project' ? projectId : null,
          name: slug,
          description: newSkillDesc.trim() || `Procedimiento para ${slug}.`,
          body: newContent.trim(),
        });
        setNewSkillDesc('');
      } else if (tab === 'user') {
        await api.upsertUserMemory({
          title: newTitle.trim(),
          content: newContent.trim(),
          category: newCategory,
        });
      } else if (projectId) {
        await api.upsertProjectMemory(projectId, {
          title: newTitle.trim(),
          content: newContent.trim(),
          category: newCategory,
        });
      }
      setNewTitle('');
      setNewContent('');
      setAdding(false);
      await refreshAll(query);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo guardar.');
    } finally {
      setSaving(false);
    }
  }

  async function handleDeleteMemory(item: MemoryItem) {
    setErrorMsg(null);
    try {
      if (item.scope === 'user') {
        await api.deleteUserMemory(item.id);
        setUserMemories((prev) => prev.filter((m) => m.id !== item.id));
      } else if (projectId) {
        await api.deleteProjectMemory(projectId, item.id);
        setProjectMemories((prev) => prev.filter((m) => m.id !== item.id));
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo eliminar la entrada.');
    }
  }

  async function handleToggleSkillLock(sk: SkillItem) {
    setErrorMsg(null);
    try {
      await api.lockSkill(sk.scope, sk.slug, !sk.locked, sk.scope === 'project' ? projectId : null);
      setSkills((prev) =>
        prev.map((item) => (item.id === sk.id ? { ...item, locked: !sk.locked } : item)),
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo cambiar el bloqueo del skill.');
    }
  }

  async function handleRestoreSkill(sk: SkillItem) {
    setErrorMsg(null);
    try {
      await api.restoreSkill(sk.scope, sk.slug, sk.scope === 'project' ? projectId : null);
      await refreshAll(query);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo restaurar el skill.');
    }
  }

  async function handleDeleteSkill(sk: SkillItem) {
    setErrorMsg(null);
    try {
      await api.deleteSkill(sk.scope, sk.slug, sk.scope === 'project' ? projectId : null);
      setSkills((prev) => prev.filter((item) => item.id !== sk.id));
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo eliminar el skill.');
    }
  }

  async function handleCurateSkills() {
    setCurating(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await api.curateSkills(projectId);
      const staleCount = res.marked_stale?.length ?? 0;
      const archCount = res.archived?.length ?? 0;
      setStatusMsg(
        staleCount === 0 && archCount === 0
          ? 'Curador ejecutado: todos los skills activos están al día.'
          : `Curador completado: ${staleCount} marcados inactivos, ${archCount} archivados (recuperables).`,
      );
      await refreshAll(query);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'No se pudo ejecutar el curador.');
    } finally {
      setCurating(false);
    }
  }

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Memoria persistente y skills del agente"
      onMouseDown={(ev) => {
        if (ev.target === ev.currentTarget) onClose();
      }}
    >
      <div className="modal-card memory-modal-card">
        <div className="modal-header">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <Brain size={16} style={{ color: 'var(--accent)' }} />
            <h3 style={{ margin: 0, fontSize: 14 }}>Memoria y Skills auto-evolutivos</h3>
          </div>
          <button
            type="button"
            className="btn-icon-subtle"
            onClick={onClose}
            aria-label="Cerrar"
          >
            <X size={15} />
          </button>
        </div>

        <div className="memory-modal-tabs">
          <button
            type="button"
            className={`memory-tab-btn ${tab === 'user' ? 'active' : ''}`}
            onClick={() => {
              setTab('user');
              setNewCategory('preference');
              setAdding(false);
            }}
          >
            <Globe size={13} />
            <span>Perfil global ({userMemories.length})</span>
          </button>
          <button
            type="button"
            className={`memory-tab-btn ${tab === 'project' ? 'active' : ''}`}
            disabled={!hasProject}
            title={!hasProject ? 'Abre una carpeta de proyecto para ver su memoria' : undefined}
            onClick={() => {
              setTab('project');
              setNewCategory('convention');
              setAdding(false);
            }}
          >
            <FolderGit2 size={13} />
            <span>
              {projectName ? `Proyecto: ${projectName}` : 'Proyecto'} ({projectMemories.length})
            </span>
          </button>
          <button
            type="button"
            className={`memory-tab-btn ${tab === 'skills' ? 'active' : ''}`}
            onClick={() => {
              setTab('skills');
              setAdding(false);
            }}
          >
            <BookOpen size={13} />
            <span>Skills ({skills.filter((s) => !s.archived).length})</span>
          </button>
        </div>

        <div className="memory-modal-toolbar">
          <div className="memory-search-box">
            <Search size={13} style={{ color: 'var(--text-muted)', flexShrink: 0 }} />
            <input
              type="text"
              value={query}
              placeholder={
                tab === 'skills'
                  ? 'Buscar skills por nombre o descripción...'
                  : 'Buscar recuerdos por título o contenido...'
              }
              onChange={(e) => {
                const v = e.target.value;
                setQuery(v);
                if (tab !== 'skills') void refreshAll(v);
              }}
            />
          </div>
          {tab === 'skills' && (
            <button
              type="button"
              className="btn-secondary"
              disabled={curating}
              onClick={() => void handleCurateSkills()}
              title="Ejecutar curador determinista (archiva skills sin uso >= 30 días, nunca borra ni toca bloqueados)"
              style={{ height: 30, fontSize: 12, gap: 5 }}
            >
              <Wand2 size={13} />
              <span>{curating ? 'Curando...' : 'Curar'}</span>
            </button>
          )}
          <button
            type="button"
            className="btn-secondary"
            onClick={() => setAdding((v) => !v)}
            style={{ height: 30, fontSize: 12, gap: 5 }}
          >
            <Plus size={13} />
            <span>{adding ? 'Cancelar' : 'Añadir'}</span>
          </button>
        </div>

        <div className="memory-modal-hint">
          {tab === 'user'
            ? 'Se recuerda en TODOS tus proyectos (estilo, stack preferido, reglas personales). Los secretos y tokens se filtran automáticamente.'
            : tab === 'project'
              ? 'Hechos técnicos verificados exclusivos de este repositorio (comandos de build/test, arquitectura y trampas resueltas).'
              : 'Procedimientos reutilizables (SKILL.md) que el agente lee bajo demanda y mejora tras tareas complejas. Fija un skill con el candado para evitar cambios automáticos.'}
        </div>

        {errorMsg && <div className="error-banner" style={{ margin: '0 16px 8px' }}>{errorMsg}</div>}
        {statusMsg && <div className="memory-status-banner">{statusMsg}</div>}

        {adding && (
          <form className="memory-add-form" onSubmit={(e) => void handleAdd(e)}>
            {tab === 'skills' ? (
              <>
                <div className="memory-add-row">
                  <input
                    type="text"
                    placeholder="Slug del skill (ej. comfyui-shorts o csharp-api)"
                    value={newTitle}
                    onChange={(e) => setNewTitle(e.target.value)}
                    maxLength={64}
                    required
                  />
                  <select
                    className="select-compact"
                    value={newSkillScope}
                    onChange={(e) => setNewSkillScope(e.target.value as SkillScope)}
                  >
                    <option value="global">Global (todos los repos)</option>
                    {hasProject && <option value="project">Este proyecto (.agents/skills)</option>}
                  </select>
                </div>
                <input
                  type="text"
                  placeholder="Descripción breve (1 frase de cuándo aplicar este skill)"
                  value={newSkillDesc}
                  onChange={(e) => setNewSkillDesc(e.target.value)}
                  maxLength={240}
                  required
                />
                <textarea
                  rows={4}
                  placeholder="Pasos concretos, comandos verificados y trampas a evitar en Markdown..."
                  value={newContent}
                  onChange={(e) => setNewContent(e.target.value)}
                  maxLength={32000}
                  required
                />
              </>
            ) : (
              <>
                <div className="memory-add-row">
                  <input
                    type="text"
                    placeholder="Título corto (ej. Estilo de respuestas)"
                    value={newTitle}
                    onChange={(e) => setNewTitle(e.target.value)}
                    maxLength={120}
                    required
                  />
                  <select
                    className="select-compact"
                    value={newCategory}
                    onChange={(e) => setNewCategory(e.target.value)}
                  >
                    {CATEGORIES.map((c) => (
                      <option key={c.value} value={c.value}>
                        {c.label}
                      </option>
                    ))}
                  </select>
                </div>
                <textarea
                  rows={2}
                  placeholder="Detalle conciso y verificado que el agente debe recordar..."
                  value={newContent}
                  onChange={(e) => setNewContent(e.target.value)}
                  maxLength={1200}
                  required
                />
              </>
            )}
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button
                type="submit"
                className="btn-primary"
                disabled={saving || !newTitle.trim() || !newContent.trim()}
                style={{ height: 28, fontSize: 12 }}
              >
                {saving ? 'Guardando...' : tab === 'skills' ? 'Guardar skill' : 'Guardar en memoria'}
              </button>
            </div>
          </form>
        )}

        <div className="memory-modal-list">
          {loading && activeList.length === 0 && skills.length === 0 ? (
            <div className="memory-empty-state">
              <Loader2 size={15} className="spin" />
              <span>Cargando...</span>
            </div>
          ) : tab === 'skills' ? (
            filteredSkills.length === 0 ? (
              <div className="memory-empty-state">
                <BookOpen size={18} style={{ opacity: 0.45 }} />
                <span>
                  {query.trim()
                    ? 'No hay skills que coincidan con esa búsqueda.'
                    : 'Aún no hay skills guardados. El agente creará o mejorará habilidades reutilizables automáticamente tras tareas complejas.'}
                </span>
              </div>
            ) : (
              filteredSkills.map((sk) => {
                const isOpen = Boolean(expandedSkillIds[sk.id]);
                return (
                  <div
                    key={sk.id}
                    className={`memory-entry-card ${sk.archived ? 'is-archived-skill' : ''}`}
                  >
                    <div className="memory-entry-head">
                      <button
                        type="button"
                        className="skill-expand-btn"
                        onClick={() =>
                          setExpandedSkillIds((prev) => ({ ...prev, [sk.id]: !prev[sk.id] }))
                        }
                      >
                        {isOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                        <span className={`autolearn-scope-badge ${sk.scope === 'global' ? 'is-skill' : 'is-project'}`}>
                          {sk.scope === 'global' ? 'Global' : 'Proyecto'}
                        </span>
                        {sk.auto_learned && (
                          <span className="memory-auto-pill" title="Creado o mejorado automáticamente">
                            <Sparkles size={10} />
                            <span>Auto</span>
                          </span>
                        )}
                        {sk.state !== 'active' && (
                          <span className={`skill-state-pill is-${sk.state}`}>
                            {sk.state === 'archived' ? 'Archivado' : 'Inactivo'}
                          </span>
                        )}
                        <strong className="memory-entry-title">{sk.slug}</strong>
                        <span className="skill-uses-meta">{sk.uses} usos</span>
                      </button>

                      <div style={{ display: 'flex', alignItems: 'center', gap: 2, flexShrink: 0 }}>
                        {sk.archived ? (
                          <button
                            type="button"
                            className="btn-icon-subtle"
                            title="Restaurar skill archivado"
                            onClick={() => void handleRestoreSkill(sk)}
                          >
                            <ArchiveRestore size={13} />
                          </button>
                        ) : (
                          <button
                            type="button"
                            className="btn-icon-subtle"
                            title={
                              sk.locked
                                ? 'Desbloquear skill (permitir mejoras automáticas)'
                                : 'Bloquear skill (proteger de cambios automáticos y del curador)'
                            }
                            style={sk.locked ? { color: 'var(--amber)' } : undefined}
                            onClick={() => void handleToggleSkillLock(sk)}
                          >
                            {sk.locked ? <Lock size={13} /> : <Unlock size={13} />}
                          </button>
                        )}
                        <button
                          type="button"
                          className="btn-icon-subtle"
                          title="Eliminar skill permanentemente"
                          onClick={() => void handleDeleteSkill(sk)}
                        >
                          <Trash2 size={13} />
                        </button>
                      </div>
                    </div>

                    <div className="memory-entry-content">{sk.description}</div>
                    {isOpen && sk.body && <pre className="skill-body-preview">{sk.body}</pre>}
                  </div>
                );
              })
            )
          ) : activeList.length === 0 ? (
            <div className="memory-empty-state">
              <Brain size={18} style={{ opacity: 0.45 }} />
              <span>
                {query.trim()
                  ? 'No hay coincidencias para esa búsqueda.'
                  : tab === 'user'
                    ? 'Aún no hay recuerdos globales. El agente aprenderá tus preferencias automáticamente al chatear.'
                    : 'Aún no hay hechos guardados para este proyecto.'}
              </span>
            </div>
          ) : (
            activeList.map((m) => (
              <div key={m.id} className="memory-entry-card">
                <div className="memory-entry-head">
                  <div className="memory-entry-title-wrap">
                    <span className="memory-cat-pill">{m.category}</span>
                    {m.auto_learned && (
                      <span
                        className="memory-auto-pill"
                        title="Aprendido automáticamente en segundo plano"
                      >
                        <Sparkles size={10} />
                        <span>Auto</span>
                      </span>
                    )}
                    <strong className="memory-entry-title">{m.title}</strong>
                  </div>
                  <button
                    type="button"
                    className="btn-icon-subtle"
                    title="Eliminar este recuerdo"
                    aria-label={`Eliminar ${m.title}`}
                    onClick={() => void handleDeleteMemory(m)}
                  >
                    <Trash2 size={13} />
                  </button>
                </div>
                <div className="memory-entry-content">{m.content}</div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
