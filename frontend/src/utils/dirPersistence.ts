// Persistencia de carpetas expandidas por proyecto en localStorage.
// Clave: `graviqwen4.expandedDirs:<projectId>`
// Solo persiste las rutas de carpetas que estaban expandidas (valor true).

const STORAGE_PREFIX = 'graviqwen4.expandedDirs:';
const MAX_DIRS = 200; // Límite de carpetas a persistir por proyecto.

export interface PersistedDirs {
  /** Rutas relativas de las carpetas expandidas. */
  expandedPaths: string[];
  /** Timestamp de la última escritura. */
  savedAt: number;
}

function storageKey(projectId: string): string {
  return `${STORAGE_PREFIX}${projectId}`;
}

/**
 * Lee las carpetas expandidas persistidas para un proyecto.
 * Devuelve null si no hay datos o el formato es inválido.
 */
export function loadPersistedDirs(projectId: string): string[] | null {
  try {
    const raw = window.localStorage.getItem(storageKey(projectId));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<PersistedDirs>;
    if (!Array.isArray(parsed.expandedPaths)) return null;
    // Sanear: filtrar strings vacíos, limitar cantidad.
    return parsed.expandedPaths
      .filter((p): p is string => typeof p === 'string' && p.length > 0)
      .slice(0, MAX_DIRS);
  } catch {
    return null;
  }
}

/**
 * Guarda las carpetas expandidas para un proyecto.
 * Solo persiste las que tienen valor true.
 */
export function savePersistedDirs(
  projectId: string,
  expandedDirs: Record<string, boolean>,
): void {
  try {
    const expandedPaths = Object.entries(expandedDirs)
      .filter(([, expanded]) => expanded)
      .map(([path]) => path)
      .slice(0, MAX_DIRS);
    const state: PersistedDirs = {
      expandedPaths,
      savedAt: Date.now(),
    };
    window.localStorage.setItem(storageKey(projectId), JSON.stringify(state));
  } catch {
    // localStorage lleno o no disponible: ignorar silenciosamente.
  }
}

/**
 * Elimina el estado persistido de carpetas expandidas para un proyecto.
 */
export function clearPersistedDirs(projectId: string): void {
  try {
    window.localStorage.removeItem(storageKey(projectId));
  } catch {
    // ignorar
  }
}