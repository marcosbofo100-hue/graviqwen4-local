import { memo, useCallback, useEffect, useMemo, useState } from 'react';
import {
  CheckCircle2,
  Code2,
  ExternalLink,
  Monitor,
  RefreshCw,
  Smartphone,
  Sparkles,
  Tablet,
} from 'lucide-react';
import type { PreviewGalleryItem } from '../types';

export type PreviewViewport = 'desktop' | 'tablet' | 'mobile';

export function isWebPreviewablePath(path: string): boolean {
  const lower = path.toLowerCase();
  return lower.endsWith('.html') || lower.endsWith('.htm') || lower.endsWith('.svg');
}

export function getWebPreviewKind(path: string): 'html' | 'svg' {
  return path.toLowerCase().endsWith('.svg') ? 'svg' : 'html';
}

/** Shim de almacenamiento para documentos srcDoc: el iframe sandbox sin allow-same-origin
 *  tiene origen opaco y localStorage/sessionStorage lanzan SecurityError, lo que puede
 *  romper scripts de la pagina. Solo se activa si el acceso real falla. */
export const PREVIEW_STORAGE_SHIM =
  "<script>(function(){function shim(name){try{var s=window[name];s.setItem('__probe__','1');s.removeItem('__probe__');return;}catch(e){}" +
  "var mem={};var api={getItem:function(k){return Object.prototype.hasOwnProperty.call(mem,k)?mem[k]:null}," +
  "setItem:function(k,v){mem[k]=String(v)},removeItem:function(k){delete mem[k]}," +
  "clear:function(){mem={}},key:function(i){var ks=Object.keys(mem);return i<ks.length?ks[i]:null}};" +
  "try{Object.defineProperty(api,'length',{get:function(){return Object.keys(mem).length}});}catch(e){}" +
  "try{Object.defineProperty(window,name,{value:api,configurable:true});}catch(e){try{window[name]=api;}catch(e2){}}}" +
  "shim('localStorage');shim('sessionStorage');})();</script>";

/** Inyecta el shim (y opcionalmente <base href>) justo despues de <head> o <html>. */
function injectPreviewHead(html: string, baseUrl?: string | null): string {
  const baseTag = baseUrl ? `<base href="${baseUrl}">` : '';
  const injection = PREVIEW_STORAGE_SHIM + baseTag;
  const headMatch = html.match(/<head[^>]*>/i);
  if (headMatch && headMatch.index !== undefined) {
    const pos = headMatch.index + headMatch[0].length;
    return html.slice(0, pos) + injection + html.slice(pos);
  }
  const htmlMatch = html.match(/<html[^>]*>/i);
  if (htmlMatch && htmlMatch.index !== undefined) {
    const pos = htmlMatch.index + htmlMatch[0].length;
    return html.slice(0, pos) + injection + html.slice(pos);
  }
  return injection + html;
}

export function buildRenderableSrcDoc(content: string, kind: 'html' | 'svg', baseUrl?: string | null): string {
  if (kind === 'svg') {
    return `<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <style>
    html, body {
      margin: 0;
      padding: 24px;
      min-height: 100%;
      box-sizing: border-box;
      display: flex;
      align-items: center;
      justify-content: center;
      background-color: #f8fafc;
      background-image:
        linear-gradient(45deg, #e2e8f0 25%, transparent 25%),
        linear-gradient(-45deg, #e2e8f0 25%, transparent 25%),
        linear-gradient(45deg, transparent 75%, #e2e8f0 75%),
        linear-gradient(-45deg, transparent 75%, #e2e8f0 75%);
      background-size: 20px 20px;
      background-position: 0 0, 0 10px, 10px -10px, -10px 0;
    }
    svg {
      max-width: 100%;
      height: auto;
      display: block;
    }
  </style>
</head>
<body>${content}</body>
</html>`;
  }

  const trimmed = content.trim();
  if (/<!doctype\s+html|<html[\s>]/i.test(trimmed)) {
    return injectPreviewHead(content, baseUrl);
  }
  return `<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  ${baseUrl ? `<base href="${baseUrl}">` : ''}
  ${PREVIEW_STORAGE_SHIM}
</head>
<body>${content}</body>
</html>`;
}

export const ViewportSwitcher = memo(function ViewportSwitcher({
  viewport,
  onChange,
}: {
  viewport: PreviewViewport;
  onChange: (next: PreviewViewport) => void;
}) {
  return (
    <div className="preview-viewport-group" role="group" aria-label="Tamano de pantalla">
      <button
        type="button"
        className={`preview-vp-btn ${viewport === 'desktop' ? 'active' : ''}`}
        onClick={() => onChange('desktop')}
        title="Escritorio (100%)"
        aria-label="Escritorio"
      >
        <Monitor size={13} />
      </button>
      <button
        type="button"
        className={`preview-vp-btn ${viewport === 'tablet' ? 'active' : ''}`}
        onClick={() => onChange('tablet')}
        title="Tablet (768 px)"
        aria-label="Tablet"
      >
        <Tablet size={13} />
      </button>
      <button
        type="button"
        className={`preview-vp-btn ${viewport === 'mobile' ? 'active' : ''}`}
        onClick={() => onChange('mobile')}
        title="Movil (390 px)"
        aria-label="Movil"
      >
        <Smartphone size={13} />
      </button>
    </div>
  );
});

export const HtmlPreviewFrame = memo(function HtmlPreviewFrame({
  content,
  kind,
  title,
  viewport = 'desktop',
  reloadKey = 0,
  srcUrl = null,
  srcDocBaseUrl = null,
}: {
  content: string;
  kind: 'html' | 'svg';
  title: string;
  viewport?: PreviewViewport;
  reloadKey?: number;
  /** URL del backend (/api/projects/{id}/preview/...) para renderizar como página real
   *  con CSS/JS externos y rutas relativas. Si es null, se usa srcDoc (contenido inline). */
  srcUrl?: string | null;
  /** Directorio base (con / final) para el <base href> del srcDoc: permite que css/js
   *  relativos carguen desde el backend cuando hay cambios sin guardar. */
  srcDocBaseUrl?: string | null;
}) {
  const srcDoc = useMemo(
    () => buildRenderableSrcDoc(content, kind, srcDocBaseUrl),
    [content, kind, srcDocBaseUrl],
  );

  return (
    <div className={`html-preview-stage vp-${viewport}`}>
      <div className={`html-preview-device vp-${viewport}`}>
        {viewport !== 'desktop' && (
          <div className="html-preview-device-badge">
            {viewport === 'tablet' ? 'Tablet · 768 px' : 'Móvil · 390 px'}
          </div>
        )}
        <iframe
          key={`${kind}:${reloadKey}`}
          title={title}
          {...(srcUrl
            ? { src: srcUrl }
            : { srcDoc })}
          sandbox="allow-scripts allow-forms allow-popups allow-modals"
          referrerPolicy="no-referrer"
          className="html-preview-iframe"
        />
      </div>
    </div>
  );
});

interface PreviewGalleryViewProps {
  title: string;
  items: PreviewGalleryItem[];
  activeIndex: number;
  reloadSignal?: number;
  onSelectIndex: (idx: number) => void;
  onLoadFileContent: (path: string) => Promise<string>;
  onBuildExternalUrl?: (path: string) => string | null;
  onOpenCodeFile: (path: string) => void;
  onChooseDesign?: (item: PreviewGalleryItem, galleryTitle: string) => void;
}

export const PreviewGalleryView = memo(function PreviewGalleryView({
  title,
  items,
  activeIndex,
  reloadSignal = 0,
  onSelectIndex,
  onLoadFileContent,
  onBuildExternalUrl,
  onOpenCodeFile,
  onChooseDesign,
}: PreviewGalleryViewProps) {
  const safeIndex = Math.max(0, Math.min(items.length - 1, activeIndex));
  const activeItem = items[safeIndex] ?? null;
  const [viewport, setViewport] = useState<PreviewViewport>('desktop');
  const [content, setContent] = useState<string>('');
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [manualReload, setManualReload] = useState<number>(0);
  const [chosenPath, setChosenPath] = useState<string | null>(null);

  const loadActive = useCallback(async () => {
    if (!activeItem) return;
    setLoading(true);
    setError(null);
    try {
      const text = await onLoadFileContent(activeItem.path);
      setContent(text);
    } catch (err) {
      setError(err instanceof Error ? err.message : `No se pudo cargar ${activeItem.path}`);
    } finally {
      setLoading(false);
    }
  }, [activeItem, onLoadFileContent]);

  useEffect(() => {
    void loadActive();
  }, [loadActive, reloadSignal, manualReload]);

  if (!activeItem) {
    return (
      <div className="editor-empty">
        <Sparkles size={28} style={{ color: 'var(--accent)', opacity: 0.7 }} />
        <div style={{ fontWeight: 600 }}>Sin diseños para mostrar</div>
      </div>
    );
  }

  const kind: 'html' | 'svg' = activeItem.kind ?? getWebPreviewKind(activeItem.path);
  const externalUrl = onBuildExternalUrl ? onBuildExternalUrl(activeItem.path) : null;

  return (
    <div className="editor-body-wrap preview-gallery-wrap">
      <div className="editor-breadcrumb-bar preview-gallery-topbar">
        <div className="preview-gallery-heading">
          <Sparkles size={13} style={{ color: 'var(--accent)', flexShrink: 0 }} />
          <span className="preview-gallery-title" title={title}>
            {title}
          </span>
          <span className="pill">
            {items.length === 1 ? '1 diseño' : `${safeIndex + 1} / ${items.length} diseños`}
          </span>
        </div>

        <div className="preview-gallery-actions">
          <ViewportSwitcher viewport={viewport} onChange={setViewport} />
          <button
            type="button"
            className="btn-secondary"
            style={{ padding: '3px 8px', fontSize: '11.5px' }}
            onClick={() => setManualReload((n) => n + 1)}
            title="Recargar vista interactiva"
          >
            <RefreshCw size={12} />
            <span>Recargar</span>
          </button>
          <button
            type="button"
            className="btn-secondary"
            style={{ padding: '3px 8px', fontSize: '11.5px' }}
            onClick={() => onOpenCodeFile(activeItem.path)}
            title={`Abrir código fuente (${activeItem.path})`}
          >
            <Code2 size={12} />
            <span>Código</span>
          </button>
          {externalUrl && (
            <a
              href={externalUrl}
              target="_blank"
              rel="noreferrer"
              className="btn-secondary"
              style={{ padding: '3px 8px', fontSize: '11.5px', textDecoration: 'none' }}
              title="Abrir en una pestaña nueva del navegador"
            >
              <ExternalLink size={12} />
              <span>Externo</span>
            </a>
          )}
          {onChooseDesign && (
            <button
              type="button"
              className="btn-primary"
              style={{ padding: '3px 10px', fontSize: '11.5px' }}
              onClick={() => {
                setChosenPath(activeItem.path);
                onChooseDesign(activeItem, title);
              }}
              title="Indicar al asistente que elegiste esta alternativa para continuar"
            >
              <CheckCircle2 size={12} />
              <span>{chosenPath === activeItem.path ? 'Elegido' : 'Elegir este diseño'}</span>
            </button>
          )}
        </div>
      </div>

      {items.length > 1 && (
        <div className="preview-variant-bar" role="tablist" aria-label="Alternativas de diseño">
          {items.map((item, idx) => {
            const isSelected = idx === safeIndex;
            return (
              <button
                key={`${item.path}:${idx}`}
                type="button"
                role="tab"
                aria-selected={isSelected}
                className={`preview-variant-pill ${isSelected ? 'active' : ''}`}
                onClick={() => onSelectIndex(idx)}
                title={item.description ? `${item.title} — ${item.description}` : item.path}
              >
                <span className="preview-variant-num">{idx + 1}</span>
                <span className="preview-variant-name">{item.title}</span>
              </button>
            );
          })}
        </div>
      )}

      {(activeItem.description || activeItem.path) && (
        <div className="preview-variant-meta">
          <span className="preview-variant-path" title={activeItem.path}>
            {activeItem.path}
          </span>
          {activeItem.description && (
            <span className="preview-variant-desc">{activeItem.description}</span>
          )}
        </div>
      )}

      {error ? (
        <div className="editor-empty">
          <div style={{ color: 'var(--rose)', fontWeight: 600, fontSize: '13px' }}>
            Error al cargar la vista previa
          </div>
          <div style={{ color: 'var(--text-muted)', fontSize: '12px' }}>{error}</div>
          <button
            type="button"
            className="btn-secondary"
            onClick={() => setManualReload((n) => n + 1)}
          >
            Reintentar
          </button>
        </div>
      ) : loading && !content ? (
        <div className="editor-empty">
          <div style={{ color: 'var(--text-muted)', fontSize: '12.5px' }}>
            Cargando vista interactiva...
          </div>
        </div>
      ) : (
        <HtmlPreviewFrame
          content={content}
          kind={kind}
          title={activeItem.title}
          viewport={viewport}
          reloadKey={manualReload + reloadSignal * 1000}
          srcUrl={kind === 'html' ? externalUrl : null}
        />
      )}
    </div>
  );
});
