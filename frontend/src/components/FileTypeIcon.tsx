import { memo } from 'react';
import { FileCode2, FileJson, FileText, Film, Image as ImageIcon, Music, Terminal } from 'lucide-react';

interface FileTypeIconProps {
  name: string;
  size?: number;
}

/**
 * Icono compacto por extension de archivo (React/TS/JS/Python/CSS/JSON/Multimedia)
 * reutilizado en explorador, pestanas del editor y detalle de pasos del agente.
 */
export const FileTypeIcon = memo(function FileTypeIcon({ name, size = 13 }: FileTypeIconProps) {
  const lower = name.trim().toLowerCase();

  if (lower.endsWith('.tsx') || lower.endsWith('.jsx')) {
    return (
      <svg
        width={size}
        height={size}
        viewBox="0 0 24 24"
        fill="none"
        aria-hidden="true"
        style={{ flexShrink: 0, color: '#38bdf8' }}
      >
        <circle cx="12" cy="12" r="2.1" fill="currentColor" />
        <ellipse cx="12" cy="12" rx="10" ry="4.1" stroke="currentColor" strokeWidth="1.5" />
        <ellipse
          cx="12"
          cy="12"
          rx="10"
          ry="4.1"
          stroke="currentColor"
          strokeWidth="1.5"
          transform="rotate(60 12 12)"
        />
        <ellipse
          cx="12"
          cy="12"
          rx="10"
          ry="4.1"
          stroke="currentColor"
          strokeWidth="1.5"
          transform="rotate(120 12 12)"
        />
      </svg>
    );
  }

  if (lower.endsWith('.ts') || lower.endsWith('.mts') || lower.endsWith('.cts')) {
    return (
      <span
        className="file-badge-icon file-badge-ts"
        style={{ width: size + 2, height: size + 1 }}
        aria-hidden="true"
      >
        TS
      </span>
    );
  }

  if (lower.endsWith('.js') || lower.endsWith('.mjs') || lower.endsWith('.cjs')) {
    return (
      <span
        className="file-badge-icon file-badge-js"
        style={{ width: size + 2, height: size + 1 }}
        aria-hidden="true"
      >
        JS
      </span>
    );
  }

  if (lower.endsWith('.py') || lower.endsWith('.pyi')) {
    return <FileCode2 size={size} style={{ color: '#60a5fa', flexShrink: 0 }} />;
  }
  if (lower.endsWith('.json') || lower.endsWith('.toml') || lower.endsWith('.yaml') || lower.endsWith('.yml')) {
    return <FileJson size={size} style={{ color: '#fbbf24', flexShrink: 0 }} />;
  }
  if (lower.endsWith('.md') || lower.endsWith('.txt')) {
    return <FileText size={size} style={{ color: '#93c5fd', flexShrink: 0 }} />;
  }
  if (lower.endsWith('.pdf')) {
    return <FileText size={size} style={{ color: '#fb7185', flexShrink: 0 }} />;
  }
  if (lower.endsWith('.css') || lower.endsWith('.scss') || lower.endsWith('.html')) {
    return <FileCode2 size={size} style={{ color: '#c084fc', flexShrink: 0 }} />;
  }
  if (lower.endsWith('.ps1') || lower.endsWith('.bat') || lower.endsWith('.sh')) {
    return <Terminal size={size} style={{ color: '#34d399', flexShrink: 0 }} />;
  }
  if (/\.(png|jpe?g|webp|gif|svg|bmp)$/.test(lower)) {
    return <ImageIcon size={size} style={{ color: '#34d399', flexShrink: 0 }} />;
  }
  if (/\.(mp4|webm|mov|mkv|avi)$/.test(lower)) {
    return <Film size={size} style={{ color: '#818cf8', flexShrink: 0 }} />;
  }
  if (/\.(mp3|wav|ogg|flac|m4a)$/.test(lower)) {
    return <Music size={size} style={{ color: '#fb923c', flexShrink: 0 }} />;
  }
  return <FileCode2 size={size} style={{ color: 'var(--text-secondary)', flexShrink: 0 }} />;
});
