# Informe de mejoras — GraviQwen4 Local (análisis del 2026)

Análisis verificado leyendo el código real del proyecto. Todos los hallazgos incluyen evidencia (archivo:línea).

## Resumen ejecutivo

El proyecto está **sólido**: 87 tests en verde, sin `any`/`@ts-ignore` en el frontend, sin TODOs/FIX/HACK en el backend, buen uso de `asyncio.to_thread` para I/O pesado y SQLite con locks. Las mejoras identificadas son de **mantenibilidad y robustez**, no de fallos activos.

---

## Prioridad ALTA

### A1. Dividir `agent_loop.py` (2.114 líneas) y `tools.py` (1.785 líneas)
- `backend/app/agent_loop.py`: 2.114 líneas / 104 KB — el bucle del agente, prompts, parsing de tool-calls y orquestación de subagentes en un solo módulo.
- `backend/app/tools.py`: 1.785 líneas / 77 KB — todas las herramientas (fs, grep, run_command, artefactos) en un módulo.
- Propuesta: extraer `prompts.py` (plantillas de sistema), `tool_dispatch.py` (registro/despacho) y dividir `tools.py` en `tools_fs.py`, `tools_search.py`, `tools_exec.py`. Sin cambiar comportamiento, solo reorganización.

### A2. Dividir `main.py` (1.518 líneas) en routers FastAPI
- `backend/app/main.py` concentra ~28 endpoints async + WebSocket + lifespan.
- Propuesta: `routers/models.py`, `routers/sessions.py`, `routers/workspace.py`, `routers/terminal.py` usando `APIRouter`. FastAPI lo soporta nativamente; mejora testabilidad y navegación.

### A3. Cobertura de tests de módulos grandes
- `backend/tests/` solo tiene: `test_agent_loop_mock.py` (160 KB), `test_workspace_and_tools.py` (34 KB), `test_multimodal.py`, `test_e2e_live_qwen4.py`.
- Sin tests dedicados: `storage.py` (954 líneas, SQLite), `model_manager.py` (887 líneas, descargas HF/reanudación), `command_guard.py` (928 líneas, seguridad de comandos), `llm_client.py` (397 líneas).
- Propuesta: `test_storage.py` (CRUD + concurrencia), `test_command_guard.py` (casos de evasión de comandos peligrosos — el de mayor valor por ser seguridad), `test_model_manager.py` (con HF mockeado).

## Prioridad MEDIA

### B1. `App.tsx` monolítico: 2.527 líneas, 61 `useState`, 16 `useEffect`
- El estado de chat/streaming (wsRef, streamContent, streamThinking, liveTools, draftingTools…) debería extraerse a un hook `useChatSession()`; el estado de proyectos/pestañas a `useProjects()`.
- Ya existe buena base: `utils/useLazyCollapse.ts` y componentes extraídos (`ChatComposer`, `ChatComposerUtils`). Extender ese patrón.

### B2. `styles.css` de 117 KB en un solo archivo
- Dividir en `styles/` por dominio (layout, chat, terminal, modales, temas) importados desde `main.tsx`, o migrar a CSS Modules por componente. Reduce el archivo crítico de renderizado y facilita el tree-shaking conceptual.

### B3. `Sidebar.tsx` (1.682 líneas) y `ChatPane.tsx` (1.677 líneas)
- Candidatos a subdivisión en subcomponentes (lista de sesiones, lista de archivos, cabecera de chat, etc.).

### B4. Sin ESLint en el frontend
- `frontend/` solo tiene `tsconfig.json` + `vite.config.ts`. No hay `eslint.config.*` ni script `lint`.
- Propuesta: añadir ESLint flat config con `typescript-eslint` + `react-hooks` (detecta dependencias faltantes en `useEffect`/`useCallback`, clase de bugs que con 16+16 hooks es difícil de vigilar a mano).

### B5. `storage.py`: conexión SQLite compartida entre hilos
- `storage.py:_ensure_conn` usa `sqlite3.connect(..., check_same_thread=False)` con un `threading.Lock` propio. Funciona, pero un patrón más robusto es `WAL` mode (`PRAGMA journal_mode=WAL`) + conexiones por hilo (`threading.local`) para permitir lecturas concurrentes sin serializar todo tras un solo lock. Beneficio: menos contención cuando el polling de telemetría y el chat leen a la vez.

## Prioridad BAJA

### C1. Polling de instalación de modelos en `ModelManagerModal.tsx` (L95–L110)
- `setInterval` consultando `getInstallStatus` mientras descarga. Podría reutilizarse el WebSocket de sesión para notificar progreso (el backend ya emite eventos). Margen: solo afecta con el modal abierto durante descargas.

### C2. Timeout/reintentos en `api.ts`
- `request<T>` (L31–L44) no tiene `AbortController` ni timeout. Para una app localhost es aceptable, pero añadir señal de abort al desmontar componentes evitaría "setState en componente desmontado" en cargas lentas (p. ej. búsqueda HF).

### C3. Dependencias frontend
- `package.json`: React 18.3.1 (existe React 19), lucide-react ^0.469 (desactualizado), vite ^6 (existe 7). No hay urgencia; React 19 requeriría validar xterm y react-markdown primero.

### C4. `subprocess.run` síncrono en `workspace.py` (L301, L367, L379, L567)
- Se ejecutan desde endpoints `def` (síncronos, FastAPI los delega al threadpool automáticamente, p. ej. `search_project` en `main.py` L601), por lo que **no bloquean el event loop**. Correcto tal cual; solo documentarlo para no romperlo en refactorizaciones.

---

## Qué NO hacer (verificado)
- **No migrar chat a SSE**: el chat ya usa WebSocket bidireccional con reconexión (`App.tsx` L775–L830); SSE sería retroceso.
- **No hay deuda de código muerto**: 0 `TODO/FIXME/HACK`, 0 `any`/`@ts-ignore` en `frontend/src`.
- **El event loop está bien protegido**: las operaciones pesadas usan `asyncio.to_thread` de forma consistente (tools.py: 20+ sitios; model_manager.py L508/L599; main.py L582/L977).