import { memo, useMemo, useState, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Check, Copy } from 'lucide-react';
import { FileTypeIcon } from './FileTypeIcon';

const KNOWN_FILE_EXTS = new Set([
  'py',
  'pyi',
  'ts',
  'tsx',
  'js',
  'jsx',
  'mjs',
  'cjs',
  'json',
  'jsonc',
  'md',
  'mdx',
  'yml',
  'yaml',
  'toml',
  'css',
  'scss',
  'html',
  'htm',
  'ps1',
  'sh',
  'bash',
  'bat',
  'cmd',
  'sql',
  'txt',
  'env',
  'ini',
  'cfg',
  'conf',
  'lock',
  'rs',
  'go',
  'java',
  'c',
  'h',
  'cpp',
  'hpp',
  'cs',
  'rb',
  'php',
  'vue',
  'svelte',
  'xml',
  'csv',
  'log',
  'gitignore',
]);

const EXACT_FILENAMES = new Set(['dockerfile', 'makefile', 'license', 'readme', '.gitignore', '.env']);

export function copyTextToClipboard(text: string): Promise<boolean> {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard
      .writeText(text)
      .then(() => true)
      .catch(() => fallbackCopy(text));
  }
  return Promise.resolve(fallbackCopy(text));
}

function fallbackCopy(text: string): boolean {
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

function extractText(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') {
    return String(node);
  }
  if (Array.isArray(node)) {
    return node.map(extractText).join('');
  }
  if (node && typeof node === 'object' && 'props' in node) {
    const el = node as { props?: { children?: ReactNode } };
    return extractText(el.props?.children);
  }
  return '';
}

export function parseFileReference(rawText: string): { path: string; line?: number } | null {
  const trimmed = rawText.trim().replace(/^['"`]|['"`]$/g, '');
  if (!trimmed || trimmed.length > 260) return null;
  if (/[\s;|&><`\r\n]/.test(trimmed)) return null;
  if (/^(https?:|mailto:|file:|ws:|wss:)/i.test(trimmed)) return null;
  if (trimmed.startsWith('-')) return null;

  let pathPart = trimmed;
  let line: number | undefined;

  const hashMatch = pathPart.match(/^(.+?)#L(\d+)(?:-L?\d+)?$/i);
  if (hashMatch) {
    pathPart = hashMatch[1];
    line = Number(hashMatch[2]);
  } else {
    const colonMatch = pathPart.match(/^(.+?):(\d+)(?::\d+)?$/);
    if (colonMatch && !/^[a-zA-Z]:$/.test(colonMatch[1])) {
      pathPart = colonMatch[1];
      line = Number(colonMatch[2]);
    }
  }

  const normalized = pathPart.replace(/\\/g, '/').replace(/^\.\//, '');
  if (!normalized || normalized.endsWith('/')) return null;

  const baseName = normalized.split('/').pop() ?? '';
  const lowerBase = baseName.toLowerCase();
  if (EXACT_FILENAMES.has(lowerBase)) {
    return { path: normalized, line };
  }

  const dotIdx = lowerBase.lastIndexOf('.');
  if (dotIdx <= 0 || dotIdx === lowerBase.length - 1) {
    return null;
  }
  const ext = lowerBase.slice(dotIdx + 1);
  if (!KNOWN_FILE_EXTS.has(ext)) {
    return null;
  }

  // Evitar falsos positivos de rutas URL tipo /api/projects
  if (normalized.startsWith('/')) {
    return null;
  }

  return { path: normalized, line };
}

function extractCodeLanguage(children: ReactNode): string | null {
  if (children && typeof children === 'object' && 'props' in children) {
    const className = (children as { props?: { className?: string } }).props?.className;
    if (typeof className === 'string') {
      const match = /language-([a-z0-9_+-]+)/i.exec(className);
      if (match) return match[1].toLowerCase();
    }
  }
  return null;
}

const CodeBlockPre = memo(function CodeBlockPre({ children }: { children?: ReactNode }) {
  const [copied, setCopied] = useState(false);
  const rawCode = extractText(children).replace(/\n$/, '');
  const lang = extractCodeLanguage(children);

  async function handleCopy() {
    const ok = await copyTextToClipboard(rawCode);
    if (ok) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    }
  }

  return (
    <div className="code-block-wrap">
      <div className="code-block-header">
        <span className="code-block-lang">{lang ?? 'code'}</span>
        <button
          type="button"
          className={`code-copy-btn ${copied ? 'copied' : ''}`}
          onClick={() => void handleCopy()}
          title="Copiar bloque al portapapeles"
        >
          {copied ? <Check size={12} /> : <Copy size={12} />}
          <span>{copied ? 'Copiado' : 'Copiar'}</span>
        </button>
      </div>
      <pre>{children}</pre>
    </div>
  );
});

interface MarkdownViewProps {
  content: string;
  onOpenFile?: (path: string, line?: number) => void;
}

function formatFileChipLabel(path: string, line?: number): string {
  const parts = path.split(/[\\/]/);
  const base = parts[parts.length - 1] || path;
  return line ? `${base}:${line}` : base;
}

// Fase 1: memoizado para evitar re-renders costosos de ReactMarkdown.
export const MarkdownView = memo(function MarkdownView({ content, onOpenFile }: MarkdownViewProps) {
  const components = useMemo(
    () => ({
      pre: ({ children }: { children?: ReactNode }) => <CodeBlockPre>{children}</CodeBlockPre>,
      table: ({ children }: { children?: ReactNode }) => (
        <div className="md-table-scroll">
          <table>{children}</table>
        </div>
      ),
      code: ({ className, children, ...rest }: { className?: string; children?: ReactNode }) => {
        const isBlock = Boolean(className && className.includes('language-'));
        const text = extractText(children);
        if (!isBlock && !text.includes('\n') && onOpenFile) {
          const ref = parseFileReference(text);
          if (ref) {
            const chipLabel = formatFileChipLabel(ref.path, ref.line);
            return (
              <button
                type="button"
                className="file-ref-btn"
                onClick={() => onOpenFile(ref.path, ref.line)}
                title={`Abrir ${ref.path}${ref.line ? ` (L${ref.line})` : ''}`}
              >
                <FileTypeIcon name={ref.path} size={13} />
                <span>{chipLabel}</span>
              </button>
            );
          }
        }
        return (
          <code className={className} {...rest}>
            {children}
          </code>
        );
      },
      a: ({ href, children, ...rest }: { href?: string; children?: ReactNode }) => {
        const rawHref = href ?? '';
        const isExternal = /^(https?:|mailto:)/i.test(rawHref);
        if (!isExternal && rawHref && onOpenFile) {
          let cleanHref = rawHref
            .replace(/^file:\/\/\/([a-zA-Z]:)/i, '$1')
            .replace(/^file:\/\//i, '');
          try {
            cleanHref = decodeURIComponent(cleanHref);
          } catch {
            // Mantener cadena original si contiene % suelto
          }
          const ref = parseFileReference(cleanHref) ?? { path: cleanHref };
          const rawLabel = extractText(children).trim();
          const showBase =
            !rawLabel ||
            rawLabel.includes('/') ||
            rawLabel.includes('\\');
          const displayLabel = showBase ? formatFileChipLabel(ref.path, ref.line) : children;
          return (
            <button
              type="button"
              className="file-ref-btn"
              onClick={() => onOpenFile(ref.path, ref.line)}
              title={`Abrir ${ref.path}${ref.line ? ` (L${ref.line})` : ''}`}
            >
              <FileTypeIcon name={ref.path} size={13} />
              <span>{displayLabel}</span>
            </button>
          );
        }
        return (
          <a
            href={href}
            target="_blank"
            rel="noopener noreferrer"
            className="md-external-link"
            {...rest}
          >
            {children}
          </a>
        );
      },
    }),
    [onOpenFile],
  );

  return (
    <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
      {content}
    </ReactMarkdown>
  );
});
