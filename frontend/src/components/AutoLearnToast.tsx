import { useEffect, useState } from 'react';
import { Brain, Check, RotateCcw, X } from 'lucide-react';
import type { AutoLearnedMemoryItem, MemoryModalTab } from '../types';

export interface AutoLearnNotification {
  id: string;
  items: AutoLearnedMemoryItem[];
}

interface AutoLearnToastProps {
  notification: AutoLearnNotification | null;
  onUndoItem: (item: AutoLearnedMemoryItem) => Promise<void>;
  onOpenMemory: (tab: MemoryModalTab) => void;
  onDismiss: () => void;
}

export function AutoLearnToast({
  notification,
  onUndoItem,
  onOpenMemory,
  onDismiss,
}: AutoLearnToastProps) {
  const [hovered, setHovered] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [undoneIds, setUndoneIds] = useState<Record<string, boolean>>({});

  useEffect(() => {
    setUndoneIds({});
    setBusyId(null);
  }, [notification?.id]);

  useEffect(() => {
    if (!notification || hovered) return;
    const timer = window.setTimeout(() => {
      onDismiss();
    }, 18000);
    return () => window.clearTimeout(timer);
  }, [notification, hovered, onDismiss]);

  if (!notification || notification.items.length === 0) return null;

  const firstItem = notification.items[0];
  const hasSkills = notification.items.some((it) => it.kind === 'skill');
  const openTab: MemoryModalTab =
    firstItem?.kind === 'skill'
      ? 'skills'
      : firstItem?.scope === 'project'
        ? 'project'
        : 'user';

  async function handleUndo(item: AutoLearnedMemoryItem) {
    setBusyId(item.id);
    try {
      await onUndoItem(item);
      setUndoneIds((prev) => ({ ...prev, [item.id]: true }));
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div
      className="autolearn-toast"
      role="status"
      aria-live="polite"
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
    >
      <div className="autolearn-toast-head">
        <div className="autolearn-toast-title">
          <Brain size={14} style={{ color: 'var(--accent)', flexShrink: 0 }} />
          <span>
            {notification.items.length === 1
              ? firstItem?.kind === 'skill'
                ? firstItem.action === 'updated'
                  ? 'Skill mejorado automáticamente'
                  : 'Nuevo skill aprendido automáticamente'
                : 'Memoria aprendida automáticamente'
              : `${notification.items.length} aprendizajes guardados automáticamente`}
          </span>
        </div>
        <div className="autolearn-toast-head-actions">
          <button
            type="button"
            className="autolearn-link-btn"
            onClick={() => onOpenMemory(openTab)}
          >
            {hasSkills ? 'Ver skills' : 'Ver memoria'}
          </button>
          <button
            type="button"
            className="btn-icon-subtle"
            onClick={onDismiss}
            aria-label="Cerrar aviso"
          >
            <X size={13} />
          </button>
        </div>
      </div>

      <div className="autolearn-toast-items">
        {notification.items.map((item) => {
          const isUndone = Boolean(undoneIds[item.id]);
          const isBusy = busyId === item.id;
          const isSkill = item.kind === 'skill';
          const badgeClass = isSkill
            ? 'is-skill'
            : item.scope === 'user'
              ? 'is-user'
              : 'is-project';
          const badgeText = isSkill
            ? item.scope === 'project'
              ? 'Skill · Repo'
              : 'Skill · Global'
            : item.scope === 'user'
              ? 'Global'
              : 'Proyecto';
          return (
            <div key={item.id} className={`autolearn-toast-item ${isUndone ? 'is-undone' : ''}`}>
              <div className="autolearn-item-body">
                <div className="autolearn-item-meta">
                  <span className={`autolearn-scope-badge ${badgeClass}`}>{badgeText}</span>
                  <strong className="autolearn-item-title">{item.title}</strong>
                </div>
                <div className="autolearn-item-text">{item.content}</div>
              </div>
              {isUndone ? (
                <span className="autolearn-undone-badge">
                  <Check size={11} />
                  <span>Deshecho</span>
                </span>
              ) : (
                <button
                  type="button"
                  className="autolearn-undo-btn"
                  disabled={isBusy}
                  onClick={() => void handleUndo(item)}
                  title={
                    item.action === 'updated'
                      ? 'Restaurar la versión anterior'
                      : 'Eliminar este aprendizaje recién guardado'
                  }
                >
                  <RotateCcw size={11} />
                  <span>{isBusy ? '...' : 'Deshacer'}</span>
                </button>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
