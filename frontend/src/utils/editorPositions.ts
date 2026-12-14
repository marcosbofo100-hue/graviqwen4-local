// Persistencia de posición del cursor y scroll del editor en localStorage.
// Clave única por archivo: `graviqwen4.editorPos:<rutaAbsolutaDelArchivo>`.
// Se persiste entre sesiones del navegador.

const STORAGE_PREFIX = 'graviqwen4.editorPos:';
const MAX_ENTRIES = 200; // Evitar crecimiento ilimitado del localStorage.

export interface EditorPosition {
  cursorOffset: number;
  scrollTop: number;
  savedAt: number;
}

function storageKey(path: string): string {
  return `${STORAGE_PREFIX}${path}`;
}

export function loadEditorPosition(path: string): EditorPosition | null {
  try {
    const raw = window.localStorage.getItem(storageKey(path));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<EditorPosition>;
    if (
      typeof parsed.cursorOffset !== 'number' ||
      typeof parsed.scrollTop !== 'number'
    ) {
      return null;
    }
    return {
      cursorOffset: parsed.cursorOffset,
      scrollTop: parsed.scrollTop,
      savedAt: typeof parsed.savedAt === 'number' ? parsed.savedAt : 0,
    };
  } catch {
    return null;
  }
}

export function saveEditorPosition(
  path: string,
  cursorOffset: number,
  scrollTop: number,
): void {
  try {
    const entry: EditorPosition = {
      cursorOffset,
      scrollTop,
      savedAt: Date.now(),
    };
    window.localStorage.setItem(storageKey(path), JSON.stringify(entry));
    pruneOldEntries();
  } catch {
    // localStorage lleno o no disponible: ignorar silenciosamente.
  }
}

export function clearEditorPosition(path: string): void {
  try {
    window.localStorage.removeItem(storageKey(path));
  } catch {
    // ignorar
  }
}

// Elimina las entradas más antiguas cuando se supera MAX_ENTRIES.
function pruneOldEntries(): void {
  try {
    const keys: string[] = [];
    for (let i = 0; i < window.localStorage.length; i += 1) {
      const key = window.localStorage.key(i);
      if (key && key.startsWith(STORAGE_PREFIX)) keys.push(key);
    }
    if (keys.length <= MAX_ENTRIES) return;
    const entries = keys
      .map((key) => ({ key, savedAt: readSavedAt(key) }))
      .sort((a, b) => a.savedAt - b.savedAt);
    const toRemove = entries.slice(0, keys.length - MAX_ENTRIES);
    for (const { key } of toRemove) {
      window.localStorage.removeItem(key);
    }
  } catch {
    // ignorar
  }
}

function readSavedAt(key: string): number {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return 0;
    const parsed = JSON.parse(raw) as Partial<EditorPosition>;
    return typeof parsed.savedAt === 'number' ? parsed.savedAt : 0;
  } catch {
    return 0;
  }
}