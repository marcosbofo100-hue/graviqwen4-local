# Diario Episódico — `backend` (Qwen4 Local Antigravity)

Descubrimientos técnicos verificados y trampas semánticas del ámbito `backend`.

---

## [QW4-EP-003] Arquitectura backend FastAPI + agente local Qwen4 y fix FastAPI 0.165.1 telemetry
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-04`
- **Ámbito:** `backend`
- **Entorno / Herramientas:** `Windows 11 Pro, Python 3.12.16 (uv venv en backend/.venv), FastAPI 0.165.1, opentelemetry-api 1.46.0, pytest 9.2.0, llama.cpp b12977 CUDA 13.5, Qwen4-35B-A3B UD-IQ3_XXS`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** TypeError: get_logger() takes 1 positional argument but 3 positional arguments were given al invocar endpoints ASGI en FastAPI 0.165.1 y ModuleNotFoundError: No module named 'app' al lanzar pytest desde la raiz.
- **Trampa Semántica (Hipótesis Descartadas):** Suponer que FastAPI(...) sin argumentos funciona sin errores cuando resuelve dependencias recientes (0.165.1 + opentelemetry-api 1.46.0), o que uv run --project backend resuelve imports de app sin ajustar pythonpath/directory.
- **Causa Raíz:** FastAPI 0.165.1 activa por defecto middleware de telemetria que invoca opentelemetry._logs.get_logger con 3 argumentos posicionales incompatibles con opentelemetry-api 1.46.0 (TypeError en TestClient/ASGI). Ademas, ejecutar pytest desde la raiz sin pythonpath=["."] impedia importar el paquete app.
- **Solución Determinista:** Pasar telemetry={"tracing": False, "metrics": False, "logs": False, "operation_spans": False} al instanciar FastAPI(...) en app/main.py, y configurar pythonpath=["."] en backend/pyproject.toml mas tests/conftest.py. Para el agente local, usar system prompt determinista sin datos volatiles para maximizar Prefix Caching en llama-server (MTP OFF, --n-cpu-moe 28).
- **Evidencia de Verificación (Provenance):** Verificado tras edicion final: 9 passed + 1 skipped en suite unitaria/integracion (1.41s) y 1 passed en test_e2e_live_qwen4.py (25.83s, RUN_LIVE_QWEN4=1), con zero procesos llama-server/uvicorn residuales.

---

## [QW4-EP-007] NotImplementedError en asyncio.create_subprocess_exec bajo uvicorn --reload en Windows y aprobaciones huerfanas
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-04`
- **Ámbito:** `backend`
- **Entorno / Herramientas:** `Windows 11 Pro, Python 3.12.16, uvicorn --reload (SelectorEventLoop), FastAPI + SQLite + WebSocket`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** Qwen4 reporta NotImplementedError al invocar run_command desde el backend con uvicorn --reload en Windows, y las tarjetas pendientes quedan inactivas al pulsar Ejecutar.
- **Trampa Semántica (Hipótesis Descartadas):** Suponer que asyncio.create_subprocess_exec funciona en Windows bajo uvicorn solo porque funciono en pytest (pytest-asyncio usa ProactorEventLoop por defecto en Windows, mientras que uvicorn --reload fuerza SelectorEventLoop).
- **Causa Raíz:** En Windows, uvicorn --reload arranca bajo asyncio.SelectorEventLoop donde asyncio.create_subprocess_exec lanza NotImplementedError; ademas, al quedar filas pending en SQLite sin Future vivo tras un error o recarga, el endpoint de decision solo resolvia futures en memoria sin ejecutar ni actualizar la BD.
- **Solución Determinista:** Ejecutar comandos PowerShell mediante subprocess.run dentro de asyncio.to_thread (helper execute_powershell_command en tools.py) en lugar de asyncio.create_subprocess_exec, e implementar fallback en REST/WS (handle_command_decision y handle_diff_decision) para ejecutar o rechazar aprobaciones huerfanas en estado pending tras reinicios/errores.
- **Evidencia de Verificación (Provenance):** Verificado con pytest (13 passed, 1 skipped) incluyendo test_run_command_works_on_windows_selector_event_loop y test_orphaned_pending_command_approval_can_be_executed_and_rejected, mas healthcheck del servidor en vivo en 127.0.0.1:8000.

---

## [QW4-EP-008] Fuga de .venv de uv hacia subprocesos del usuario, reinicio de uvicorn --reload y reconexion WS
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-04`
- **Ámbito:** `backend`
- **Entorno / Herramientas:** `Windows 11 Pro, uv run --directory backend, uvicorn --reload, Python 3.13 sistema + backend/.venv (Python 3.12 sin pip), React + Vite`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** python -m pip falla dentro de run_command y python -m ensurepip provoca WS Sin sesion dejando la aprobacion colgada; ademas Ctx mostraba 221.757/32.768 (100%).
- **Trampa Semántica (Hipótesis Descartadas):** Ejecutar subprocesos del proyecto del usuario heredando PATH/VIRTUAL_ENV de uv run o lanzar uvicorn --reload sin --reload-dir app cerca de un .venv.
- **Causa Raíz:** uv run inyecta backend/.venv (sin pip) en PATH y VIRTUAL_ENV; al ejecutar python -m ensurepip en el proyecto del usuario modifico backend/.venv y disparo un reinicio completo de uvicorn --reload (que vigilaba todo backend/), cortando el WebSocket en mitad del comando. Ademas TelemetryBar mostraba total_prompt_tokens acumulado.
- **Solución Determinista:** Limpiar VIRTUAL_ENV, UV_PROJECT_ENVIRONMENT y entradas de backend/.venv en PATH mediante _clean_child_env() antes de lanzar subprocess.run en execute_powershell_command, acotar uvicorn --reload con --reload-dir backend/app en start_backend.ps1, anadir reconexion automatica WS en App.tsx y mostrar en TelemetryBar los prompt_tokens del ultimo turno en lugar del acumulado historico.
- **Evidencia de Verificación (Provenance):** Verificado con pytest (14 passed, 1 skipped, incluyendo test_clean_child_env_strips_backend_venv_and_exposes_system_pip), tsc + vite build (1.01s) y healthcheck vivo en 127.0.0.1:8000.

---

## [QW4-EP-009] Bucle repetitivo por perdida del turno user tras compactacion (history[-4:]) y breaker anti-duplicados
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-04`
- **Ámbito:** `backend`
- **Entorno / Herramientas:** `Windows 11 Pro, FastAPI + SQLite WAL + React/Vite en sesion real pruebaFeed (Qwen4-35B-A3B UD-IQ3_XXS)`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** El agente repite exactamente el mismo comando (requests.get a dummyjson) decenas de veces pidiendo permiso cada vez y luego se detiene sin mensaje final.
- **Trampa Semántica (Hipótesis Descartadas):** Usar un slice fijo como history[-4:] cuando compacted_summary esta activo sin fijar un cursor (compacted_before_rowid) ni garantizar la presencia del turno user activo.
- **Causa Raíz:** Tras dispararse una compactacion previa, _build_llm_messages recortaba invariablemente history[-4:] en cada iteracion, eliminando el ultimo mensaje de usuario y dejando solo los 4 mensajes assistant/tool mas recientes. Sin meta ni objetivo visible, Qwen4 repetia el mismo run_command 20 veces seguidas hasta agotar max_iterations y detenerse en silencio.
- **Solución Determinista:** Persistir compacted_before_rowid en sessions (storage.py) para recortar solo mensajes anteriores al ultimo turno user activo en _build_llm_messages (evitando history[-4:]), anadir detector de tool_calls consecutivos identicos en agent_loop.py (error sintetico en la 2a llamada y loop_detected en la 3a), y mostrar avisos de max_iterations / loop_detected en App.tsx.
- **Evidencia de Verificación (Provenance):** Verificado con pytest (15 passed, 1 skipped, incluyendo test_auto_compaction_triggers_at_threshold y test_duplicate_tool_call_loop_breaker), tsc + vite build (1.08s) y healthcheck vivo en 127.0.0.1:8000.

---

## [QW4-EP-010] Resumen final persistido al agotar max_iterations/bucle y desacoplo de desconexion WS
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-04`
- **Ámbito:** `backend`
- **Entorno / Herramientas:** `Windows 11 Pro, FastAPI + SQLite + WebSocket en sesion real pruebaFeed (166 mensajes, 52 mensajes tras el ultimo user)`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** El agente se detiene tras muchos pasos dejando la sesion parada sin mensaje final visible ni explicacion tras recargar la pagina.
- **Trampa Semántica (Hipótesis Descartadas):** Emitir unicamente un evento WebSocket run_finished cuando se agota max_iterations sin persistir un mensaje assistant en SQLite, y acoplar la vida del turno agéntico a una sola conexion WebSocket.
- **Causa Raíz:** Al alcanzar max_iterations=20 inspeccionando codigo, el bucle salia sin guardar ningun mensaje final de assistant en SQLite (dejando un ultimo mensaje tool); ademas, cualquier recarga de pagina o desconexion WS disparaba orchestrator.cancel_session en el finally de session_ws.
- **Solución Determinista:** Subir max_iterations por defecto a 30 en config.py, anadir _finalize_interrupted_turn en agent_loop.py para generar y guardar siempre un mensaje final del asistente en SQLite cuando termina por max_iterations o loop_detected, y quitar cancel_session del bloque finally de session_ws en main.py para que un F5 o reconexion WS nunca aborte un turno activo.
- **Evidencia de Verificación (Provenance):** Verificado con pytest (16 passed, 1 skipped, incluyendo test_duplicate_tool_call_loop_breaker y test_max_iterations_persists_final_summary_message) y healthcheck vivo en 127.0.0.1:8000.

---

## [QW4-EP-011] Previews de adjuntos resueltos server-side en GET /api/sessions/{id}
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-04`
- **Ámbito:** `backend`
- **Entorno / Herramientas:** `Windows 11 Pro, FastAPI + SQLite, pytest 9.2.0 (uv run pytest), Python 3.12.16`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** Al recargar la pagina, los chips de adjuntos del historial de chat no mostraban miniaturas porque el frontend solo tenia las URLs de preview emitidas en tiempo real por el stream WS.
- **Trampa Semántica (Hipótesis Descartadas):** Hacer que el frontend pida una llamada REST por cada adjunto del historial (N round-trips al montar el chat), o persistir las preview URLs en la fila del mensaje en SQLite (URLs efimeras que caducan).
- **Causa Raíz:** Las preview URLs de adjuntos se generaban solo durante el turno en vivo; GET /api/sessions/{id} devolvia el historial sin informacion de adjuntos, dejando al frontend sin fuente para reconstruir las miniaturas tras un F5.
- **Solución Determinista:** En GET /api/sessions/{id} (main.py), recopilar los attachment_ids del historial, resolver cada uno via storage.get_attachment() e inyectar un dict attachment_previews (id -> preview_url) en cada mensaje; el frontend (types.ts Message.attachment_previews) lo consume con opcional chaining.
- **Evidencia de Verificación (Provenance):** Verificado con pytest (24 passed, 1 skipped en 5.36s, excluyendo test_multimodal.py por ffmpeg ausente) y tsc --noEmit + vite build en verde (1844 modulos, 1.17s).
