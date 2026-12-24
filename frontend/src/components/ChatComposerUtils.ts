export interface SlashCommandItem {
  command: string;
  description: string;
}

export interface ComposerTrigger {
  kind: 'file' | 'slash';
  query: string;
  start: number;
  end: number;
}

export const SLASH_COMMANDS: SlashCommandItem[] = [
  { command: '/btw', description: 'Pregunta rápida al margen (no ensucia el historial ni el KV cache)' },
  { command: '/context', description: 'Abrir inspector de uso de contexto y archivos en foco' },
  { command: '/compact', description: 'Compactar historial con foco opcional (/compact <qué conservar>)' },
  { command: '/grill-me', description: 'Entrevista 1 pregunta a la vez para definir requisitos antes de editar' },
  { command: '/learn', description: 'Guardar hallazgos verificados de esta sesión en .agents/rules/ o memoria' },
  { command: '/ejecutar', description: 'Cambiar a modo Ejecutar (edición directa)' },
  { command: '/orquestador', description: 'Cambiar a modo Orquestador (subagentes)' },
  { command: '/plan', description: 'Cambiar a modo Plan (solo lectura)' },
  { command: '/revisar', description: 'Auditar cambios recientes y detectar errores' },
  { command: '/pruebas', description: 'Ejecutar tests y verificación del proyecto' },
  { command: '/modelos', description: 'Abrir gestor de motores y modelos locales' },
  { command: '/nuevo', description: 'Iniciar nueva conversación' },
  { command: '/limpiar', description: 'Limpiar el borrador actual' },
];

export function detectComposerTrigger(text: string, caret: number): ComposerTrigger | null {
  const before = text.slice(0, caret);
  const slashMatch = /(?:^|\s)\/([^\s]*)$/.exec(before);
  if (slashMatch) {
    const query = slashMatch[1];
    return {
      kind: 'slash',
      query,
      start: caret - query.length - 1,
      end: caret,
    };
  }
  const atMatch = /(?:^|\s)@([^\s]*)$/.exec(before);
  if (atMatch) {
    const query = atMatch[1];
    return {
      kind: 'file',
      query,
      start: caret - query.length - 1,
      end: caret,
    };
  }
  return null;
}

export function splitRelFile(relPath: string): { name: string; dir: string } {
  const idx = Math.max(relPath.lastIndexOf('/'), relPath.lastIndexOf('\\'));
  if (idx < 0) return { name: relPath, dir: '' };
  return { name: relPath.slice(idx + 1), dir: relPath.slice(0, idx) };
}

export function joinDraftText(prefix: string, spoken: string): string {
  const cleanSpoken = spoken.trim();
  if (!cleanSpoken) return prefix;
  if (!prefix.trim()) return cleanSpoken;
  if (prefix.endsWith('\n') || prefix.endsWith(' ')) return `${prefix}${cleanSpoken}`;
  return `${prefix} ${cleanSpoken}`;
}

export function isSupportedChatFile(f: File): boolean {
  const t = (f.type || '').toLowerCase();
  const n = f.name.toLowerCase();
  if (t.startsWith('image/') || t.startsWith('video/') || t === 'application/pdf') return true;
  return /\.(png|jpe?g|webp|gif|bmp|svg|mp4|mov|mkv|webm|avi|pdf)$/i.test(n);
}