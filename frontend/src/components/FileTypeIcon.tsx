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
    return (
      <svg
        width={size}
        height={size}
        viewBox="0 0 24 24"
        fill="none"
        aria-hidden="true"
        style={{ flexShrink: 0, color: '#2dd4bf' }}
      >
        <path
          d="M11.9 3C8.5 3 8.8 4.5 8.8 4.5V6.6H12.1V7.3H7.4C7.4 7.3 5 7 5 10.6C5 14.2 7 14 7 14H8.3V12.2C8.3 12.2 8.2 10.2 10.3 10.2H13.7C13.7 10.2 15.6 10.2 15.6 8.4V5.1C15.6 5.1 15.9 3 11.9 3ZM10.2 4.3C10.6 4.3 10.9 4.6 10.9 5C10.9 5.4 10.6 5.7 10.2 5.7C9.8 5.7 9.5 5.4 9.5 5C9.5 4.6 9.8 4.3 10.2 4.3Z"
          fill="currentColor"
        />
        <path
          d="M12.1 21C15.5 21 15.2 19.5 15.2 19.5V17.4H11.9V16.7H16.6C16.6 16.7 19 17 19 13.4C19 9.8 17 10 17 10H15.7V11.8C15.7 11.8 15.8 13.8 13.7 13.8H10.3C10.3 13.8 8.4 13.8 8.4 15.6V18.9C8.4 18.9 8.1 21 12.1 21ZM13.8 19.7C13.4 19.7 13.1 19.4 13.1 19C13.1 18.6 13.4 18.3 13.8 18.3C14.2 18.3 14.5 18.6 14.5 19C14.5 19.4 14.2 19.7 13.8 19.7Z"
          fill="currentColor"
          opacity="0.82"
        />
      </svg>
    );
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
  if (lower.endsWith('.ps1') || lower.endsWith('.bat') || lower.endsWith('.cmd') || lower.endsWith('.sh')) {
    return <Terminal size={size} style={{ color: '#38bdf8', flexShrink: 0 }} />;
  }
  if (lower.endsWith('.php')) {
    return <FileCode2 size={size} style={{ color: '#a78bfa', flexShrink: 0 }} />;
  }
  if (lower.endsWith('.lua')) {
    return <FileCode2 size={size} style={{ color: '#60a5fa', flexShrink: 0 }} />;
  }
  if (lower.endsWith('.java')) {
    return <FileCode2 size={size} style={{ color: '#fb923c', flexShrink: 0 }} />;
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
