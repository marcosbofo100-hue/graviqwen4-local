// Persistencia de tabs abiertos por proyecto en localStorage.
// Clave: `graviqwen4.openTabs:<projectId>`
// Solo persiste tabs de tipo 'file' (los 'artifact' y 'diff' son efímeros).
// El contenido NO se persiste: se re-carga desde el backend al restaurar.

const STORAGE_PREFIX = 'graviqwen4.openTabs:';
const MAX_TABS = 30; // Límite de tabs a persistir por proyecto.

export interface PersistedTab {
  path: string;
}

export interface PersistedState {
  /** Rutas de los tabs de archivo que estaban abiertos. */
  filePaths: string[];
  /** id del tab que estaba activo (formato `file:<path>`). */
  activeTabId: string | null;
  /** Timestamp de la última escritura. */
  savedAt: number;
}

function storageKey(projectId: string): string {
  return `${STORAGE_PREFIX}${projectId}`;
}

/**
 * Lee el estado persistido de tabs para un proyecto.
 * Devuelve null si no hay datos o el formato es inválido.
 */
export function loadPersistedTabs(projectId: string): PersistedState | null {
  try {
    const raw = window.localStorage.getItem(storageKey(projectId));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<PersistedState>;
    if (!Array.isArray(parsed.filePaths)) return null;
    // Sanear: filtrar strings vacíos, limitar cantidad.
    const filePaths = parsed.filePaths
      .filter((p): p is string => typeof p === 'string' && p.length > 0)
      .slice(0, MAX_TABS);
    return {
      filePaths,
      activeTabId:
        typeof parsed.activeTabId === 'string' ? parsed.activeTabId : null,
      savedAt: typeof parsed.savedAt === 'number' ? parsed.savedAt : 0,
    };
  } catch {
    return null;
  }
}

/**
 * Guarda el estado actual de tabs para un proyecto.
 * Solo extrae las rutas de los tabs de tipo 'file'.
 */
export function savePersistedTabs(
  projectId: string,
  filePaths: string[],
  activeTabId: string | null,
): void {
  try {
    const state: PersistedState = {
      filePaths: filePaths.slice(0, MAX_TABS),
      activeTabId,
      savedAt: Date.now(),
    };
    window.localStorage.setItem(storageKey(projectId), JSON.stringify(state));
  } catch {
    // localStorage lleno o no disponible: ignorar silenciosamente.
  }
}

/**
 * Elimina el estado persistido de tabs para un proyecto.
 */
export function clearPersistedTabs(projectId: string): void {
  try {
    window.localStorage.removeItem(storageKey(projectId));
  } catch {
    // ignorar
  }
}