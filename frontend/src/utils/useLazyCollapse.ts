import { useEffect, useRef, useState } from 'react';

// Montaje perezoso para cuerpos de acordeones (.ag-collapse).
//
// El patron CSS de colapso (grid-template-rows 0fr -> 1fr) mantiene el
// contenido SIEMPRE montado en el DOM, solo oculto visualmente. En sesiones
// largas de chat (600+ mensajes, cientos de ToolCallCard con salidas de
// decenas de KB) eso infla el DOM y encarece cada reflow.
//
// Este hook desmonta el cuerpo cuando el acordeon esta cerrado:
//   - Al abrir: monta de inmediato (el contenido existe para animar).
//   - Al cerrar: espera a que termine la transicion CSS (240ms) y entonces
//     desmonta, liberando los nodos del DOM.
//
// Uso:
//   const bodyMounted = useLazyCollapse(open);
//   ...
//   <div className={`ag-collapse ${open ? 'is-open' : ''}`}>
//     <div className="ag-collapse-inner">
//       {bodyMounted && <div className="...">contenido pesado</div>}
//     </div>
//   </div>
export function useLazyCollapse(open: boolean, initialOpen?: boolean): boolean {
  const [bodyMounted, setBodyMounted] = useState(initialOpen ?? open);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    if (open) {
      setBodyMounted(true);
      return;
    }
    // Dejar que termine la animacion de cierre antes de desmontar.
    timerRef.current = window.setTimeout(() => {
      setBodyMounted(false);
      timerRef.current = null;
    }, 280);
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [open]);

  return bodyMounted;
}