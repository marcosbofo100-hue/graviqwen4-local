import { memo, useEffect, useRef, useState } from 'react';
import { Maximize2, RotateCw, ZoomIn, ZoomOut } from 'lucide-react';

interface ImageZoomViewerProps {
  src: string;
  alt: string;
}

const MIN_SCALE = 0.25;
const MAX_SCALE = 4.0;
const STEP_SCALE = 0.25;

function clampScale(next: number): number {
  return Math.min(MAX_SCALE, Math.max(MIN_SCALE, Number(next.toFixed(2))));
}

export const ImageZoomViewer = memo(function ImageZoomViewer({ src, alt }: ImageZoomViewerProps) {
  const [mode, setMode] = useState<'fit' | 'custom'>('fit');
  const [scale, setScale] = useState(1);
  const [rotation, setRotation] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [naturalSize, setNaturalSize] = useState<{ w: number; h: number } | null>(null);

  const stageRef = useRef<HTMLDivElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const dragStartRef = useRef<{ x: number; y: number; scrollLeft: number; scrollTop: number } | null>(
    null,
  );

  function measureImage(img: HTMLImageElement | null) {
    if (!img) return;
    const w = img.naturalWidth || img.clientWidth;
    const h = img.naturalHeight || img.clientHeight;
    if (w > 0 && h > 0) {
      setNaturalSize({ w, h });
    }
  }

  useEffect(() => {
    setMode('fit');
    setScale(1);
    setRotation(0);
    setDragging(false);
    setNaturalSize(null);
    window.requestAnimationFrame(() => {
      if (imgRef.current?.complete) {
        measureImage(imgRef.current);
      }
    });
  }, [src]);

  // Listener no pasivo para bloquear el zoom global del navegador con Ctrl+rueda.
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    const onWheel = (ev: WheelEvent) => {
      if (!ev.ctrlKey && !ev.metaKey) return;
      ev.preventDefault();
      const delta = ev.deltaY < 0 ? 0.15 : -0.15;
      setMode('custom');
      setScale((prev) => clampScale(prev + delta));
    };
    stage.addEventListener('wheel', onWheel, { passive: false });
    return () => stage.removeEventListener('wheel', onWheel);
  }, []);

  function zoomIn() {
    setMode('custom');
    setScale((prev) => clampScale(prev + STEP_SCALE));
  }

  function zoomOut() {
    setMode('custom');
    setScale((prev) => clampScale(prev - STEP_SCALE));
  }

  function setActualSize() {
    setMode('custom');
    setScale(1);
  }

  function setFit() {
    setMode('fit');
    setScale(1);
  }

  function rotateRight() {
    setRotation((prev) => (prev + 90) % 360);
  }

  function handleMouseDown(e: React.MouseEvent<HTMLDivElement>) {
    if (mode !== 'custom' || e.button !== 0) return;
    const stage = stageRef.current;
    if (!stage) return;
    dragStartRef.current = {
      x: e.clientX,
      y: e.clientY,
      scrollLeft: stage.scrollLeft,
      scrollTop: stage.scrollTop,
    };
    setDragging(true);
  }

  function handleMouseMove(e: React.MouseEvent<HTMLDivElement>) {
    if (!dragStartRef.current || !stageRef.current) return;
    const dx = e.clientX - dragStartRef.current.x;
    const dy = e.clientY - dragStartRef.current.y;
    stageRef.current.scrollLeft = dragStartRef.current.scrollLeft - dx;
    stageRef.current.scrollTop = dragStartRef.current.scrollTop - dy;
  }

  function stopDrag() {
    dragStartRef.current = null;
    setDragging(false);
  }

  const pctLabel = mode === 'fit' ? 'Ajustar' : `${Math.round(scale * 100)}%`;
  const rotatedQuarter = rotation % 180 === 90;
  const scaledW = naturalSize ? Math.max(1, Math.round(naturalSize.w * scale)) : null;
  const scaledH = naturalSize ? Math.max(1, Math.round(naturalSize.h * scale)) : null;
  const canvasW = scaledW && scaledH ? (rotatedQuarter ? scaledH : scaledW) : null;
  const canvasH = scaledW && scaledH ? (rotatedQuarter ? scaledW : scaledH) : null;

  return (
    <div className="image-zoom-shell">
      <div className="image-zoom-toolbar" role="toolbar" aria-label="Controles de zoom de imagen">
        <button
          type="button"
          className="btn-icon-subtle"
          onClick={zoomOut}
          disabled={mode === 'custom' && scale <= MIN_SCALE}
          title="Alejar (Ctrl+Rueda)"
          aria-label="Alejar imagen"
        >
          <ZoomOut size={13} />
        </button>
        <span className="image-zoom-pct">{pctLabel}</span>
        <button
          type="button"
          className="btn-icon-subtle"
          onClick={zoomIn}
          disabled={mode === 'custom' && scale >= MAX_SCALE}
          title="Acercar (Ctrl+Rueda)"
          aria-label="Acercar imagen"
        >
          <ZoomIn size={13} />
        </button>
        <span className="image-zoom-sep" aria-hidden="true" />
        <button
          type="button"
          className={`image-zoom-btn ${mode === 'custom' && scale === 1 ? 'active' : ''}`}
          onClick={setActualSize}
          title="Tamaño real (100%)"
        >
          100%
        </button>
        <button
          type="button"
          className={`image-zoom-btn ${mode === 'fit' ? 'active' : ''}`}
          onClick={setFit}
          title="Ajustar al panel"
        >
          <Maximize2 size={11} />
          <span>Ajustar</span>
        </button>
        <button
          type="button"
          className="btn-icon-subtle"
          onClick={rotateRight}
          title="Rotar 90°"
          aria-label="Rotar imagen 90 grados"
        >
          <RotateCw size={13} />
        </button>
      </div>

      <div
        ref={stageRef}
        className={`image-zoom-stage ${mode === 'custom' ? 'is-zoomed' : ''}${
          dragging ? ' is-dragging' : ''
        }`}
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMove}
        onMouseUp={stopDrag}
        onMouseLeave={stopDrag}
      >
        {mode === 'custom' && scaledW && scaledH && canvasW && canvasH ? (
          <div
            className="image-zoom-canvas"
            style={{ width: `${canvasW}px`, height: `${canvasH}px` }}
          >
            <img
              ref={imgRef}
              src={src}
              alt={alt}
              draggable={false}
              onLoad={(e) => measureImage(e.currentTarget)}
              onDoubleClick={setFit}
              className="image-zoom-img"
              style={{
                width: `${scaledW}px`,
                height: `${scaledH}px`,
                maxWidth: 'none',
                maxHeight: 'none',
                transform: rotation ? `rotate(${rotation}deg)` : undefined,
                transformOrigin: 'center center',
              }}
            />
          </div>
        ) : (
          <img
            ref={imgRef}
            src={src}
            alt={alt}
            draggable={false}
            onLoad={(e) => measureImage(e.currentTarget)}
            onDoubleClick={() => (mode === 'fit' ? setActualSize() : setFit())}
            className="image-zoom-img"
            style={{
              maxWidth: '100%',
              maxHeight: '100%',
              objectFit: 'contain',
              transform:
                `${mode === 'custom' ? `scale(${scale}) ` : ''}${rotation ? `rotate(${rotation}deg)` : ''}`.trim() ||
                undefined,
              transformOrigin: 'center center',
            }}
          />
        )}
      </div>
    </div>
  );
});
