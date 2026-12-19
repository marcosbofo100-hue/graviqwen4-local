# Diario Episódico — `inference` (Qwen4 Local Antigravity)

Descubrimientos técnicos verificados y trampas semánticas del ámbito `inference`.

---

## [QW4-EP-014] Motor principal Basalt v0.9.0 con Qwen4-35B-A3B-NVFP4.basalt en Ryzen 5 9600X + 64 GB DDR5 + RTX 5070 Ti
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-18`
- **Ámbito:** `inference`
- **Entorno / Herramientas:** `Windows 11 Pro, AMD Ryzen 5 9600X (6C/12T), 64 GB DDR5 (61.64 GiB), RTX 5070 Ti 16 GB (Blackwell sm_120), Basalt v0.9.0 (C:\basalt\basalt-v0.9.0-windows-x64), Qwen4-35B-A3B-NVFP4.basalt (32.02 GB) + DFlash 2`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** El motor principal de producción ya no es `llama.cpp` sino **Basalt** (`scripts/start_basalt.ps1`, `Lanzar_Servidor_Basalt_LAN.bat`). Referenciar benchmarks antiguos de `llama.cpp` (Fase 0 en i7-14700KF/32 GB o Q6_K_XL a ~50 tok/s) distorsiona cualquier análisis de rendimiento o viabilidad de nuevos modelos.
- **Trampa Semántica (Hipótesis Descartadas):** Asumir que el sistema sigue limitado a ~50 tok/s en `llama.cpp`, o que en Windows 11 con 64 GB RAM Basalt puede fijar toda la RAM física como tier de expertos (Basalt `v0.9.0` aplica el tope WDDM de ~45–50% de RAM para copias page-locked en Windows, es decir ~28–30 GiB útiles). También descartado bajar `vram-reserve` de 700 MiB a 350 MiB (degrada `tg struct` -26% por paginación WDDM).
- **Causa Raíz:** Basalt aprovecha kernels nativos Blackwell NVFP4 + DFlash 2 + perfil persistente de expertos (`--expert-profile-save`) + caché de conversaciones en RAM (`--conversation-cache-mib 2048`), multiplicando por ~5–6x el decode y por ~15x el prefill frente a `llama.cpp` en RTX 5070 Ti.
- **Solución Determinista:** Usar **Basalt `v0.9.0`** con `Qwen4-35B-A3B-NVFP4.basalt`, `--max-context 131072`, `--kv int8`, `--ple-io ram`, `--vision dynamic`, `--pool-workers 10` (SMT 6C/12T), reserva VRAM 700 MiB y perfil de expertos persistente. Mantener `llama.cpp` únicamente como respaldo secundario. Para evaluar nuevos packs `.basalt` en este equipo, verificar que sus pesos residentes (excluyendo tabla PLE/Engram en `--ple-io direct`) no excedan el presupuesto VRAM + RAM page-locked WDDM (~35–42 GiB sin spill a SSD).
- **Evidencia de Verificación (Provenance):** Benchmark formal `basalt-bench --seed 42` en Basalt `v0.9.0` (`build e013a79b3a`, 300 W, RAM `58.0 GB/s`, H2D `28.9 GB/s`): `pp16384 = 19,102 tok/s`, `pp65536 = 17,121 tok/s`, `tg conv = 322.2 tok/s` (`60.2%` acc), `tg struct = 730.9 tok/s` (`92.9%` acc), `tg prose = 266.6 tok/s` (`50.4%` acc), carga `40.0 GiB` en `8 s` (`ready 13 s`); más telemetría en vivo `logs/LLM.log` del 2026-12-18 (`pp 14,827–16,095 tok/s`, `tg 230–311 tok/s` sostenido a 50–56K ctx, `hit 93–97%`, `pcie 0.0%`) consolidado en `benchmarks/BASALT_RESULTADOS.md`.

---

## [QW4-EP-006] Truncado por max_tokens=2048 en tool_calls largos, fallo Jinja en reintento y telemetria de progreso en vivo
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-04`
- **Ámbito:** `inference`
- **Entorno / Herramientas:** `Windows 11 Pro, llama.cpp b12977 (--jinja), FastAPI backend + React/Vite frontend en vivo (sesion pruebaFeed)`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** El agente quedaba aparentemente colgado mas de 30s escribiendo un backend largo y terminaba sin responder tras truncarse el JSON de write_file.
- **Trampa Semántica (Hipótesis Descartadas):** Asumir que max_tokens=2048 basta para write_file de archivos medianos/grandes o que reenviar tool_calls truncados en el historial del turno de recuperacion es inocuo con --jinja.
- **Causa Raíz:** max_tokens=2048 trunco una llamada grande a write_file a mitad del JSON; al reenviar ese JSON truncado en assistant.tool_calls en la siguiente iteracion, el parser --jinja de llama-server devolvio error HTTP, y ademas el cliente SSE silenciaba los fragmentos de tool_calls hasta el final del turno.
- **Solución Determinista:** Elevar max_output_tokens a 8192, emitir eventos llm_phase y tool_call_progress cada 150 chars desde llm_client.py, sanitizar argumentos JSON truncados en _build_llm_messages antes de reenviar historial a llama-server (--jinja), y mostrar fase, reloj en vivo, progreso de tool_calls y /slots is_processing en el frontend.
- **Evidencia de Verificación (Provenance):** Diagnosticado en vivo sobre sesion 15b4208f5ef34605b7db7d5cde4acfec (completion_tokens=2048, 8073 chars en write_file truncado) y verificado tras el fix con 11 passed + 1 skipped en pytest (1.97s), tsc + vite build (1.10s) y GET /api/telemetry en vivo devolviendo llama_is_processing.

---

## [QW4-EP-013] [Fallback secundario `llama.cpp`] Calibración A/B en Ryzen 5 9600X + 64 GB DDR5 + RTX 5070 Ti con Qwen4-35B-A3B-UD-Q6_K_XL
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-13`
- **Ámbito:** `inference`
- **Entorno / Herramientas:** `Windows 11, AMD Ryzen 5 9600X (6 cores / 12 hilos), 61.64 GiB DDR5, RTX 5070 Ti 16 GB (Driver 621.47), llama.cpp b12977, Qwen4-35B-A3B-UD-Q6_K_XL + mmproj-F16.gguf + dflash-Qwen4-35B-A3B-Q8_0.gguf`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** Validar en hardware real qué optimizaciones (draft-dflash, --threads-batch 12, --prio 2, modo sin mmproj, preservación KV cache entre turnos y sampling temperature/presence_penalty) ofrecen ganancia real sin perder calidad ni margen VRAM.
- **Trampa Semántica (Hipótesis Descartadas):** Asumir que draft-dflash (29.2–32.3% accept, 35.6–45.4 tok/s, VRAM libre 244 MiB) o --threads-batch 12 --prio 2 (41.5–44.1 tok/s) aceleran bajo offload MoE alto en Ryzen 5 9600X, o que presence_penalty=0.1 ayuda en edit_file (baja acierto a 5/6 al penalizar copia verbatim).
- **Causa Raíz:** Con n_cpu_moe=27-28 el cuello de botella está en ancho de banda DDR5; draft-dflash y los hilos SMT extra compiten por ancho de banda/VRAM. En contraste, desactivar mmproj libera ~900 MiB VRAM permitiendo n_cpu_moe=25 + --cache-reuse 256 (49.1–50.7 tok/s, 925 tok/s prefill, 1,164 MiB libres); congelar context_note por mensaje de usuario evita re-evaluación KV entre turnos (101 vs 580 tokens re-evaluados, 704 ms vs 1403 ms); y temperature=0.4 (pp=0.0) sube exactitud de edit_file de 14/18 (77.8%) a 18/18 (100%).
- **Solución Determinista:** Mantener threads=6, n_cpu_moe=27 con mmproj (o modo opcional Solo Código sin mmproj con n_cpu_moe=25 y --cache-reuse 256), MTP/dflash desactivado por defecto, context_note persistido por turno de usuario en SQLite y temperature=0.4 con herramientas activas.
- **Evidencia de Verificación (Provenance):** Benchmarks A/B ejecutados en vivo contra llama-server b12977 (bench_q6.py + bench_sampling.py) y suite backend pytest: 72 passed, 2 deselected en 14.18s + tsc/vite build en verde.
