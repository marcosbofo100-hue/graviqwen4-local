# Diario Episódico — `inference` (Qwen4 Local Antigravity)

Descubrimientos técnicos verificados y trampas semánticas del ámbito `inference`.

---

## [QW4-EP-001] Calibracion y benchmarks Fase 0 de Qwen4-35B-A3B (UD-IQ3_XXS) en RTX 5070 Ti
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-04`
- **Ámbito:** `inference`
- **Entorno / Herramientas:** `Windows 11 Pro, i7-14700KF, 31.76 GB RAM, RTX 5070 Ti 16 GB (Driver 621.47 / CUDA 13.5), pantalla 4K, llama.cpp b12977, Qwen4-35B-A3B-UD-IQ3_XXS + mmproj-F16.gguf`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** Necesidad de calibrar reparto VRAM/RAM y validar velocidad, vision, reasoning_effort y tool calling en Fase 0 antes de construir el backend/frontend de Antigravity local.
- **Trampa Semántica (Hipótesis Descartadas):** Asumir que --spec-type draft-mtp siempre acelera (con --n-cpu-moe 28 fue mas lento: 58.86 vs 63.51 tok/s) o que -ngl 99 sin limite cabe en 16 GB VRAM con pantalla 4K activa. Tambien evitar interpretar llamadas validas a grep_search/read_file previas a edit_file en prompts sin contexto previo como errores de formato JSON (--jinja produjo 20/20 tool_calls JSON validos).
- **Causa Raíz:** Con escritorio 4K + navegador/apps consumiendo ~3.6-3.9 GB VRAM y ~12.9 GB RAM de partida, -ngl 99 sin --n-cpu-moe satura VRAM; ademas, con 28 capas MoE en CPU el cabezal MTP introduce sobrecarga de ancho de banda mayor que la ganancia especulativa y consume ~1.2 GB VRAM/RAM extra. Por otro lado, los archivos mmap de PLE (20.5B) van ocupando cache de RAM durante la sesion hasta dejar ~0.72 GB libres si el escritorio ya parte de 12.9 GB usados.
- **Solución Determinista:** Usar llama.cpp b12977 CUDA 13.5 + cudart con: -np 1 --n-cpu-moe 28 -ngl 99 --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU --flash-attn on --jinja --reasoning-format deepseek. Desactivar MTP (--spec-type draft-mtp) por defecto con offload CPU alto, ya que MTP OFF rinde 63.51 tok/s vs 58.86 tok/s y libera ~1.2 GB VRAM. Redimensionar capturas 4K a <=1280 px antes de enviarlas por image_url.
- **Evidencia de Verificación (Provenance):** Ejecucion real de scripts/calibrate_vram.py y scripts/benchmark_qwen4.py el 2026-12-04: benchmarks/fase0_report.json, benchmarks/FASE0_RESULTADOS.md y logs/calibrate_ncmoe_28.log (exit_code=0, zero llama-server processes left).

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

## [QW4-EP-013] Calibración A/B en Ryzen 5 9600X + 64 GB DDR5 + RTX 5070 Ti con Qwen4-35B-A3B-UD-Q6_K_XL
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
