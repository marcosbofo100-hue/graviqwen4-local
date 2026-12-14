# Diario Episódico — `frontend` (Qwen4 Local Antigravity)

Descubrimientos técnicos verificados y trampas semánticas del ámbito `frontend`.

---

## [QW4-EP-004] Frontend ligero React+Vite estilo Antigravity y selector nativo de carpetas Windows
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-04`
- **Ámbito:** `frontend`
- **Entorno / Herramientas:** `Windows 11 Pro, Node v26.13.1, Vite 6.4.6, React 18.3.1, TypeScript 5.7.2, FastAPI backend 127.0.0.1:8000`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** TS2339: Property 'env' does not exist on type 'ImportMeta' durante tsc --noEmit y necesidad de selector nativo de carpetas Windows desde navegador local.
- **Trampa Semántica (Hipótesis Descartadas):** Omitir vite-env.d.ts cuando no se usa el scaffolding create-vite completo, o lanzar FolderBrowserDialog sin el flag -Sta en PowerShell.
- **Causa Raíz:** Sin src/vite-env.d.ts, TypeScript estricto no reconoce ImportMeta.env en api.ts; ademas FolderBrowserDialog de Windows Forms desde FastAPI requiere powershell -Sta para renderizar el dialogo nativo en primer plano.
- **Solución Determinista:** Frontend React 18 + Vite 6 + TypeScript 5.7 con proxy Vite /api -> 127.0.0.1:8000 y /ws -> ws://127.0.0.1:8000, archivo src/vite-env.d.ts para tipar import.meta.env, y endpoint backend POST /api/system/pick-folder ejecutando powershell -Sta con FolderBrowserDialog.
- **Evidencia de Verificación (Provenance):** Verificado tras ultima edicion: tsc --noEmit (0 errores), vite build en 986 ms generando frontend/dist/index.html (110.90 kB gzip JS), y pytest -v en backend (9 passed, 1 skipped).

---

## [QW4-EP-005] Reemplazo de FolderBrowserDialog por explorador web nativo (/api/system/browse)
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-04`
- **Ámbito:** `frontend`
- **Entorno / Herramientas:** `Windows 11 Pro, FastAPI + uvicorn --reload, React + Vite 6, Chrome local en http://127.0.0.1:5173`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** Al pulsar Examinar en el modal Abrir carpeta desde el navegador, el boton quedaba en 'Abriendo...' indefinidamente y el proceso powershell.exe con FolderBrowserDialog permanecia colgado.
- **Trampa Semántica (Hipótesis Descartadas):** Intentar abrir dialogos GUI WinForms (FolderBrowserDialog) desde un subproceso de servidor web detras del navegador; aunque se use -Sta y TopMost, sin ventana propietaria visible el dialogo puede quedar oculto esperando interaccion infinitamente.
- **Causa Raíz:** Lanzar System.Windows.Forms.FolderBrowserDialog desde powershell.exe ejecutado en segundo plano por FastAPI pasando un Form oculto ($top sin Show()) provoca que el dialogo quede invisible/colgado detras del navegador bloqueando la UI.
- **Solución Determinista:** Reemplazar el dialogo externo FolderBrowserDialog por un explorador integrado dentro del modal React conectado al endpoint GET /api/system/browse (unidades de disco, accesos rapidos y listado directo de subcarpetas en Python).
- **Evidencia de Verificación (Provenance):** Verificado en vivo contra el backend activo http://127.0.0.1:8000/api/system/browse (14 subcarpetas y unidades C:\, W:\ devueltas al instante), 10 passed + 1 skipped en pytest (1.43s) y tsc + vite build limpio en 962ms.

---

## [QW4-EP-012] Miniaturas de adjuntos en historial y TS18047 con opcional chaining
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-04`
- **Ámbito:** `frontend`
- **Entorno / Herramientas:** `Windows 11 Pro, React 18.3.1, TypeScript 5.7.2 (strict), Vite 6.4.6`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** TS18047: 'blk.userMsg' is possibly 'null' al renderizar chips de adjunto con miniaturas en el historial de ChatPane.tsx.
- **Trampa Semántica (Hipótesis Descartadas):** Envolver el bloque completo en un if (blk.userMsg && ...) que duplicaba la estructura JSX del bloque de mensaje, o usar non-null assertion (!) que oculta el caso null en tiempo de ejecucion.
- **Causa Raíz:** El narrowing de TypeScript no se propaga a traves de la expresion de acceso anidado blk.userMsg?.attachment_previews?.[aid] cuando el tipo de blk.userMsg es Message | null; el compilador estricto exige un guard explicito antes de cualquier acceso encadenado.
- **Solución Determinista:** Anadir attachment_previews?: Record<string, string> | null a la interfaz Message (types.ts) y usar opcional chaining completo (blk.userMsg?.attachment_previews?.[aid]) en el JSX de ChatPane.tsx, resolviendo el narrowing sin duplicar JSX ni usar !.
- **Evidencia de Verificación (Provenance):** Verificado con tsc --noEmit (0 errores) + vite build (1844 modulos, 1.17s) tras la edicion, y backend pytest (24 passed, 1 skipped) confirmando que attachment_previews llega poblado desde GET /api/sessions/{id}.
