import { isValidElement, useEffect, useRef, useState } from 'react';
import type { ComponentPropsWithoutRef, ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import type { Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Check, Copy } from 'lucide-react';

interface CopyButtonProps {
  text: string;
  label?: string;
  copiedLabel?: string;
  title?: string;
  compact?: boolean;
}

async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fallback para contextos sin permiso clipboard API
    }
  }

  if (typeof document === 'undefined') return false;
  const textarea = document.createElement('textarea');
  textarea.value = text;
  textarea.setAttribute('readonly', '');
  textarea.style.position = 'fixed';
  textarea.style.left = '-9999px';
  textarea.style.top = '0';
  document.body.appendChild(textarea);
  textarea.select();
  try {
    return document.execCommand('copy');
  } catch {
    return false;
  } finally {
    document.body.removeChild(textarea);
  }
}

export function CopyButton({
  text,
  label = 'Copiar',
  copiedLabel = 'Copiado',
  title = 'Copiar al portapapeles',
  compact = false,
}: CopyButtonProps) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  async function handleCopy(e: React.MouseEvent<HTMLButtonElement>) {
    e.stopPropagation();
    const ok = await copyTextToClipboard(text);
    if (!ok) return;
    setCopied(true);
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    timerRef.current = window.setTimeout(() => {
      setCopied(false);
      timerRef.current = null;
    }, 1800);
  }

  const cls = [
    'copy-btn',
    compact ? 'compact' : '',
    copied ? 'copied' : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <button
      type="button"
      className={cls}
      onClick={(e) => void handleCopy(e)}
      title={copied ? copiedLabel : title}
      aria-label={copied ? copiedLabel : title}
    >
      {copied ? <Check size={12} /> : <Copy size={12} />}
      <span>{copied ? copiedLabel : label}</span>
    </button>
  );
}

function extractText(node: ReactNode): string {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(extractText).join('');
  if (isValidElement<{ children?: ReactNode }>(node)) {
    return extractText(node.props.children);
  }
  return '';
}

function detectLanguage(children: ReactNode): string {
  const nodes = Array.isArray(children) ? children : [children];
  for (const child of nodes) {
    if (isValidElement<{ className?: string }>(child)) {
      const cls = child.props.className ?? '';
      const match = /language-([a-zA-Z0-9_+-]+)/.exec(cls);
      if (match?.[1]) return match[1].toLowerCase();
    }
  }
  return 'código';
}

type MarkdownPreProps = ComponentPropsWithoutRef<'pre'> & {
  node?: unknown;
};

function CodeBlockPre({ children, ...rawProps }: MarkdownPreProps) {
  const preProps = { ...rawProps };
  delete preProps.node;

  const rawText = extractText(children);
  const codeText = rawText.endsWith('\n') ? rawText.slice(0, -1) : rawText;
  const lang = detectLanguage(children);

  return (
    <div className="code-block">
      <div className="code-block-header">
        <span className="code-block-lang">{lang}</span>
        <CopyButton text={codeText} title="Copiar bloque de código" />
      </div>
      <pre {...preProps}>{children}</pre>
    </div>
  );
}

const MARKDOWN_COMPONENTS: Components = {
  pre: CodeBlockPre,
};

export function MarkdownWithCopy({ content }: { content: string }) {
  return (
    <ReactMarkdown remarkPlugins={[remarkGfm]} components={MARKDOWN_COMPONENTS}>
      {content}
    </ReactMarkdown>
  );
}
