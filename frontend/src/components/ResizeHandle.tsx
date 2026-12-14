import { useCallback, useRef } from 'react';

interface ResizeHandleProps {
  direction: 'left' | 'right' | 'up' | 'down';
  onResize: (delta: number) => void;
  onResizeStart?: () => void;
  onResizeEnd?: () => void;
}

export function ResizeHandle({ direction, onResize, onResizeStart, onResizeEnd }: ResizeHandleProps) {
  const isVertical = direction === 'up' || direction === 'down';
  const lastPosRef = useRef(0);

  const handleMouseDown = useCallback(
    (e: React.MouseEvent) => {
      e.preventDefault();
      lastPosRef.current = isVertical ? e.clientY : e.clientX;
      onResizeStart?.();

      const handleMouseMove = (moveEvent: MouseEvent) => {
        const current = isVertical ? moveEvent.clientY : moveEvent.clientX;
        const delta = current - lastPosRef.current;
        lastPosRef.current = current;
        onResize(delta);
      };

      const handleMouseUp = () => {
        document.removeEventListener('mousemove', handleMouseMove);
        document.removeEventListener('mouseup', handleMouseUp);
        document.body.style.cursor = '';
        document.body.style.userSelect = '';
        onResizeEnd?.();
      };

      document.body.style.cursor = isVertical ? 'row-resize' : 'col-resize';
      document.body.style.userSelect = 'none';
      document.addEventListener('mousemove', handleMouseMove);
      document.addEventListener('mouseup', handleMouseUp);
    },
    [isVertical, onResize, onResizeStart, onResizeEnd],
  );

  return (
    <div
      className={`resize-handle ${isVertical ? 'resize-handle-horizontal' : 'resize-handle-vertical'} resize-handle-${direction}`}
      onMouseDown={handleMouseDown}
      role="separator"
      aria-orientation={isVertical ? 'horizontal' : 'vertical'}
      tabIndex={0}
    />
  );
}
