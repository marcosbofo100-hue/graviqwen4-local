# Diario Episódico — `inference` (Qwen4 Local Antigravity)

Descubrimientos técnicos verificados y trampas semánticas del ámbito `inference`.

---

## [QW4-EP-020] Basalt `v0.12.0+` (`main` @ `71258ef30`, parche SWA `I8`): Muse STQ +29 % prefill/+27 % struct, 128K `INT8` y 256K `NVFP4` 100 % en VRAM
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-30`
- **Ámbito:** `inference`
- **Entorno / Herramientas:** `Windows 11 Pro, Ryzen 5 9600X (6C/12T), 61.64 GiB DDR5-4800 (43 GiB libres), RTX 5070 Ti 16 GB (15,072–15,205 MiB libres), jesdga95/basalt main @ 71258ef30 (post-v0.12.0) + parche local kernels.hpp:58 (F16->I8), C:\basalt\basalt-v0.12.1-dev-71258ef30-windows-x64`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** En `v0.11.0`, Muse Glimmer 1.5 STQ quedaba limitado a `48K` (`V:ON`) / `96K` (`V:OFF`), obligando a mantener un anclaje al build antiguo `f4f4a07` y usar `--kv nvfp4` para llegar a `128K`. Además, al probar `int8 256K` con `--kv-resident auto` en `71258ef30`, el planificador reportó `host-VMM auto: the whole KV fits` tras mover `token_embd` (0.70 GiB) a RAM, pero luego falló con `--max-context 262144 needs 2008 MiB of KV, 1954 MiB available`.
- **Trampa Semántica (Hipótesis Descartadas):** Asumir que en `v0.12.0+` se debe mantener el anclaje viejo `f4f4a07` para Muse, o que `--kv-resident auto` garantiza cualquier contexto en `int8` sin validar el techo de `KV pool` (256K `int8` falla por 54 MiB con `D:ON`).
- **Causa Raíz:** En `v0.12.0+` (`#5204` −232 MiB en buffers de prompt STQ, `#4794` chunks 4K, `#4703` verificación STQ de 32 filas, `#4414`/`#5449` `--kv-resident auto` con chunks 2K y `c2aa009`/`#5420` kernels CUDA STQ), la memoria VRAM liberada permite alojar las 13 capas globales completas en VRAM hasta **`128K` en `int8`** (`1.10 GiB` KV pool, `1,414 MiB` libres reales) y **`256K` en `nvfp4`** (`1.15 GiB` KV pool, `1,417 MiB` libres reales) con `D:ON + V:ON`.
- **Solución Determinista:** Compilado `C:\basalt\basalt-v0.12.1-dev-71258ef30-windows-x64` (`707/707` targets en `371.9 s`, `basalt doctor: no problems found`). `scripts/start_basalt.ps1` elimina el pin a `f4f4a07` (conservándolo solo como fallback si el build activo fuese `v0.11.x`), pasa `--kv-resident auto` para Muse en `v0.12+` y calibra techos seguros (`128K` `int8` / `256K` `nvfp4` con `D:ON + V:ON`). `scripts/supervisor/SupervisorUI.ps1` cambia el default de Muse a `int8` (`128K` máxima fidelidad STQ) con tecla `K` hacia `nvfp4` (`256K`).
- **Evidencia de Verificación (Provenance):** `basalt-bench --seed 42` en `71258ef30`: Muse `int8 spec=16`: `pp16384 = 3,375 tok/s (+28.8%)`, `tg conv = 177.7 tok/s (+2.5%)`, `tg struct = 770.5 tok/s (+27.4%, dl=24.57)`, `tg prose = 120.4 tok/s (+1.4%)`. Pruebas en vivo `basalt serve`: `int8 131072` -> `READY (1,414 MiB free, all 13 global layers in VRAM)`, `nvfp4 262144` -> `READY (1,417 MiB free, all 13 global layers in VRAM)`. Consolidado en `benchmarks/BASALT_RESULTADOS.md` secc. 7.

---

## [QW4-EP-019] Basalt `v0.11.0` (`14a54d7`, parche SWA `I8`) en RTX 5070 Ti 16 GB + Windows 11: mejoras reales, trampa `--spec 32`, pagefile y regresión de planificación Muse `V:ON`
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-23`
- **Ámbito:** `inference`
- **Entorno / Herramientas:** `Windows 11 Pro, Ryzen 5 9600X (6C/12T), 61.64 GiB DDR5-4800 (41.2 GiB libres), pagefile.sys 19.5 GiB (commit 80.6 GiB), RTX 5070 Ti 16 GB (14,861 MiB libres), jesdga95/basalt tag v0.11.0 (14a54d723) + parche local kernels.hpp:58 (F16->I8)`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** Al probar `v0.11.0` en vivo: (1) Muse Glimmer `nvfp4` rechazó `131072` (`needs 1725 MiB, 1504 MiB available`), `98304` (`1608 / 1447 MiB`) y `65536` (`1491 / 1446 MiB`) pese a tener `14,819 MiB` libres en `nvidia-smi` y dejar `1,026 MiB` reales libres al cargar `49152`. (2) Qwen 4 `--spec 32` empeoró todas las métricas. (3) Mistral 5 Nano reportó `commit charge low: 281 MiB free (RAM plus page file; GPU memory counts too), 7728 MiB of RAM free`.
- **Trampa Semántica (Hipótesis Descartadas):** Asumir que los números de RTX 5090 del changelog (`--spec 32` -> `2,336 tok/s`, Muse `struct` -> `1,805 tok/s`) se trasladan directo a una RTX 5070 Ti 16 GB en Windows 11, o que `v0.11.0` ya incluye el parche SWA `I8` (sigue `KvType::F16` en `kernels.hpp:58`).
- **Causa Raíz:** En `v0.11.0`: (1) `vis_.stage()` corre antes de `plan()` (`ddeec9a1a` + `#3810`) y el planificador queda ~240–320 MiB más estricto en Windows (`14,819 -> 1,504 MiB` `V:ON`, `1,527 MiB` `V:OFF`), limitando `Muse nvfp4 D:ON` a `48K` (`V:ON`) / `96K` (`V:OFF`). (2) `--spec 32` en Qwen 4 consume ~1 GiB extra de VRAM (`39.7 -> 38.7 GiB`), expulsando expertos cacheados. (3) `pagefile.sys` de `19.5 GiB` agota el *commit charge* (`80.6 GiB`) bajo Mistral 5 Nano antes que la RAM física.
- **Solución Determinista:** `v0.11.0` instalado en `C:\basalt\basalt-v0.11.1-dev-14a54d723-windows-x64` (`454/454`, `344.1 s`, `doctor` OK), conservando `basalt-v0.10.1-dev-f4f4a07-windows-x64` en disco. `scripts/start_basalt.ps1` fija `-Pack muse` a `basalt-v0.10.1-dev-f4f4a07-windows-x64` (`128K D:ON+V:ON+K:FP4`, con fallback automático si se elimina) mientras `qwen4` y `mistral` corren en `v0.11.0` (`+5.5% struct / +8.0% prose` en Qwen 4, fixes SSD/commit en Mistral 5). Mantener `--spec` default (`8`) en Qwen 4.
- **Evidencia de Verificación (Provenance):** `basalt-bench --seed 42`: Muse `int8` `pp16K 2,583->2,620 (+1.4%), conv 169.8->173.3 (+2.1%), struct 593.9->604.7 (+1.8%), prose 115.6->118.7 (+2.7%)`; Qwen 4 default `struct 730.9->771.3 (+5.5%), prose 266.6->288.0 (+8.0%), conv 322.2->314.1, pp16K 19,102->18,048` (vs `--spec 32`: `15,469 / 303 / 664 / 236`). `AST: 0 errores · 0 no-ASCII`. Consolidado en `benchmarks/BASALT_RESULTADOS.md` secc. 6.

---

## [QW4-EP-018] Mistral 5 Nano (`95B-A7B MXFP4`, `55.15 GiB`) en Basalt sobre Windows 11 + 64 GB RAM: calibración A/B y guardia `ERR RAM low`
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-21`
- **Ámbito:** `inference`
- **Entorno / Herramientas:** `Windows 11 Pro, Ryzen 5 9600X (6C/12T), 61.64 GiB DDR5-4800 (~45.6 GiB libres), RTX 5070 Ti 16 GB (14,815 MiB libres), jesdga95/basalt main @ f4f4a07 (qwen4exp;museglimmer;mistral5 + parche SWA I8 Muse), Mistral-5-Nano-Preview-MXFP4.basalt (59,214,119,810 B)`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** Con `hf download` la descarga quedó en `0 bytes` (mismo bloqueo `hf_xet` de `QW4-EP-002`). Al arrancar `basalt-bench` con presupuesto automático, cargó `42.7 GiB` (`2,987` expertos / `9.3 GiB` en SSD) y `struct` falló con `ERR RAM low (1332 MiB free < 2048 MiB guard): request stopped; lower --resident-budget-gib`. Con `budget=36` (`7.8 GiB` SSD) y `pool=5`, `pp16384` cayó a `888–1,284 tok/s`.
- **Trampa Semántica (Hipótesis Descartadas):** Asumir que `--spec 0` acelera Mistral 5 Nano al quitar 512 expertos MTP (`struct` cayó `164 -> 78 tok/s`, `-52%`), o que `--pool-workers 12` ayuda (`pp16384` cayó `2,706 -> 1,627 tok/s`, `-40%`), o que `--kv nvfp4` es válido en `mistral5` (`memory_plan.cpp` solo acepta `fp8` o `int8`), o que `--prefill-cpu-share` existe en este build (`unknown argument`), o que `mistral5` acepta `--expert-profile-save` (`unknown argument: --expert-profile-save`).
- **Causa Raíz:** El pack de `55.15 GiB` + SO + apps deja `4.7–9.3 GiB` de expertos en SSD cuando hay `~45.6 GiB` RAM libres, y Basalt conserva `~4.2 GiB` libres en VRAM (`prompt reserve`) dejando solo `56/512` expertos/capa en GPU. Además, compartir un único `KvFormat` en `SupervisorUI.ps1` mezclaría `nvfp4` de Muse con Mistral 5 o Qwen 4.
- **Solución Determinista:** (1) Descarga por HTTP Range (`http2=False`, 6 hilos × `32 MiB`, `32.4 MB/s` sostenidos). (2) Compilación incremental `qwen4exp;museglimmer;mistral5` con `-SkipPull` (`54/54` en `25.4 s`, preserva `kernels.hpp:58`). (3) Perfiles independientes en `SupervisorUI.ps1` (`[1] Qwen 4`: `INT8/131K/D:ON`; `[2] Muse 1.5`: `NVFP4/128K/D:ON`; `[3] Mistral 5`: `FP8/64K/spec=4/pool=10`). (4) `start_basalt.ps1 -Pack mistral` auto-calcula `--resident-budget-gib` (`FreeRAM - 11.5` sin visión / `- 14.6` con visión, acotado `28–40 GiB`), `ConvCache=1024 MiB`, `--pool-workers 10`, `--spec 4`, `--kv fp8`.
- **Evidencia de Verificación (Provenance):** `basalt.exe doctor` -> `no problems found`; `basalt-bench` ganador (`budget=39, pool=10, spec=4, fp8, ctx=59375`, `4.7 GiB` SSD): **`pp16384 = 2,706 tok/s`, `tg conv = 53.7 tok/s`, `tg struct = 163.7 tok/s`, `tg prose = 65.8 tok/s`** (vs `pool=5`: `1,284 / 45.7 / 128.0 / 52.8`); `AST: 0 errores · 0 no-ASCII` en ambos scripts. Consolidado en `benchmarks/BASALT_RESULTADOS.md` secc. 5.

---

## [QW4-EP-017] Offload a iGPU + `--kv nvfp4` con parche SWA `I8`: Muse STQ 3.00bpw a 128K con DFlash 2 y Visión ON en 16 GB (Windows 11)
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-21`
- **Ámbito:** `inference`
- **Entorno / Herramientas:** `Windows 11 Pro, Ryzen 5 9600X (AMD Radeon iGPU) + 64 GB DDR5, RTX 5070 Ti 16 GB (sm_120), jesdga95/basalt main @ f4f4a07 + parche local 1 linea en kernels.hpp:58, Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** Antes de optimizar Windows 11, el escritorio + 2.o monitor + apps (`PhoneExperienceHost`, `Comfy Desktop`, Edge/WebView2, Teams) dejaban solo `14,277–14,457 MiB` libres en la RTX 5070 Ti, causando que `start_basalt.ps1` auto-desactivara Visión (`16K–24K` `int8`) y el panel `SupervisorUI.ps1` no mostraba el estado real de `/health`. Además, en upstream Basalt, `--kv nvfp4` mantenía los 39 anillos SWA en `fp16` (`+~73 MiB` fijos).
- **Trampa Semántica (Hipótesis Descartadas):** Asumir que el drafter DFlash 2 (`1.74 GiB`) puede ejecutarse en RAM DDR5 (`58 GB/s`) o PCIe (`28.9 GB/s`) para liberar VRAM (tarda `~55–80 ms`/ventana, más lento que `--spec 0`), o que mover el monitor principal a la iGPU es obligatorio (mover solo el 2.o monitor + 18 apps de escritorio a `AMD Radeon` preserva 0% pérdida en juegos y G-SYNC nativo).
- **Causa Raíz:** El overhead WDDM del escritorio y apps residentes en la dGPU reducía el margen crítico de `1.5–1.8 GiB` sobre los `12.21 GiB` de pesos de Muse + DFlash 2; y `layer_kv()` devolvía `KvType::F16` para capas con ventana bajo `KvType::N4`.
- **Solución Determinista:** (1) `scripts/set_igpu_apps.ps1` (reversible con `-Revert`, respaldo en `data/gpu_prefs_backup.json`) asigna 17+ apps a `GpuPreference=1;` (`AMD Radeon`) manteniendo `wow.exe` en `2` (`RTX 5070 Ti`); 2.o monitor conectado a placa madre y principal en GPU -> `FreeVRAM` subió de `14,277` a `14,757–14,812 MiB` (`+~535 MiB`). (2) `SupervisorUI.ps1` muestra `[V:ON/OFF D:ON/OFF K:FP4/I8 LAN]` en vivo desde `/health` y agrega teclas `V` (`-NoVision`), `D` (`-NoSpec`) y `K` (`--kv int8|nvfp4`) con espera WDDM de `1.2 s`. (3) Parche de 1 línea en `C:\basalt\src\include\basalt\models\museglimmer\kernels.hpp:58` (`KvType::F16` -> `KvType::I8` para `N4 && window`), compilado incrementalmente (`30/30` targets en `12.4 s`, documentado en `docs/COMPILAR_BASALT_WINDOWS.md`). (4) `scripts/start_basalt.ps1` calibrado sin `$kvRingExtra` (`nvfp4`: `baseOverhead=13000`, `fixedBase=1023/1218`, `kvPer8k=29.6 MiB`).
- **Evidencia de Verificación (Provenance):** `basalt.exe doctor` -> `no problems found`; prueba en vivo con `FreeVRAM=14,776 MiB` (`ctx=98304`, `D:ON`, `V:ON`, `nvfp4`) -> carga `2.2 s`, `217.4 tok/s` (`acc=46%`, `dl=5.3`), `1,063 MiB` libres; prueba techo (`FreeVRAM=14,757 MiB`) -> `ctx=131072` **OK** en `6.7 s` (`KV pool: 1.04 GiB / 296,981 pos @ 3.7 KiB`, **`1,081 MiB` libres reales**), mientras `ctx=163840` rechaza con `needs 1874 MiB, 1765 MiB available`.

---

## [QW4-EP-016] Compilación reproducible de Basalt `main` (CUDA 13.5 + MSVC + Ninja) y Muse-Glimmer-1.5-30B-STQ-3.00bpw en RTX 5070 Ti 16 GB
- **Estado:** `VERIFIED`
- **Fecha:** `2026-12-21`
- **Ámbito:** `inference`
- **Entorno / Herramientas:** `Windows 11 Pro, Ryzen 5 9600X (6C/12T), 64 GB DDR5, RTX 5070 Ti 16 GB (sm_120, Driver 621.47), CMake 4.4.4, Ninja 1.13.2, VS 2022 BuildTools 17.14 (MSVC 19.44), CUDA Toolkit 13.5.79, jesdga95/basalt main @ 6abc13f, Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt (13.86 GiB)`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** Los packs densos STQ de Muse Glimmer 1.5 requieren PR `#3637` (post-`v0.10.0`). Al empaquetar el build compilado desde fuente, `basalt.exe doctor` falló inicialmente con `FileNotFoundError: ...\data\flags.toml` al faltar la carpeta `data/` junto a `serve/`, y PowerShell 5.1 rechazó un guion largo UTF-8 (`—`) sin BOM en `build_basalt_source.ps1`.
- **Trampa Semántica (Hipótesis Descartadas):** Asumir que copiar solo `bin/` + `serve/` + `pyproject.toml` basta para ejecutar `basalt serve`/`doctor` desde un build compilado, o que en Windows 11 con `winget` el `PATH` heredado ve `cmake` inmediatamente sin recargar las variables de registro Machine+User.
- **Causa Raíz:** `serve/flag_table.py` carga `data/flags.toml` relativo al directorio raíz de Basalt; además los scripts `.ps1` sin BOM UTF-8 en PowerShell 5.1 deben mantenerse en ASCII puro.
- **Solución Determinista:** Automatizado en `scripts/build_basalt_source.ps1` (recarga `PATH` desde registro, carga `vcvarsall.bat x64`, compila con Ninja `-DBASALT_MODELS="qwen4exp;museglimmer"`, empaqueta `bin/` + `cublas*64_13.dll` + `serve/` + `data/` + `tools/` + `uv sync` en `C:\basalt\basalt-v<X.Y.Z+1>-dev-<sha>-windows-x64` y valida con `basalt.exe doctor`), documentado en `docs/COMPILAR_BASALT_WINDOWS.md` e integrado en `scripts/start_basalt.ps1 -Pack muse` (omite flags MoE `--ple-io`/`--expert-profile`/`--pool-workers`, mantiene `--max-running 1` incluso en modo LAN, ajusta `--max-context` según VRAM libre de `nvidia-smi`, arranca con Visión ON por defecto y permite alternar Visión ON/OFF en vivo con tecla `V` en `SupervisorUI.ps1` para expandir contexto a 48K–64K).
- **Evidencia de Verificación (Provenance):** Compilación limpia (`540/540` targets en `353.9 s`), `basalt.exe doctor` -> `no problems found`, y `basalt-bench --model Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt --kv int8 --spec 16 --vram-reserve-mib 400 --seed 42`: carga `12.2 GiB` en `2 s` (listo en `3 s`), `pp16384 = 2,583 tok/s`, `tg conv = 169.8 tok/s` (`21.8%` acc), `tg struct = 593.9 tok/s` (`97.4%` acc), `tg prose = 115.6 tok/s` (`12.7%` acc); en sesiones agénticas en vivo `237–278 tok/s`.

---

## [QW4-EP-015] [RETIRADO] Motor ExLlamaV3 (TabbyAPI) con Muse-Glimmer-1.5-30B-EXL3-3.0bpw + DFlash-2 en RTX 5070 Ti 16 GB
- **Estado:** `DEPRECATED` (retirado y eliminado de disco y código el `2026-12-21` tras compilar Basalt `main` con soporte STQ nativo, ver `QW4-EP-016`: Basalt arranca en `3–5 s` vs `31.6 s` y genera a `170–594 tok/s` vs `76–180 tok/s`)
- **Fecha:** `2026-12-21`
- **Ámbito:** `inference`
- **Entorno / Herramientas:** `Windows 11 Pro, Ryzen 5 9600X + 64 GB DDR5, RTX 5070 Ti 16 GB (sm_120, Driver 621.47), C:\tools\tabbyAPI (.venv Python 3.12.15, PyTorch 2.11.0+cu130, ExLlamaV3 1.7.5+cu132.torch2.11.0), C:\models\exl3\Muse-Glimmer-1.5-30B-EXL3-3.0bpw + Muse-Glimmer-1.5-30B-assistant-EXL3-4.0bpw-mixed`
- **Ocurrencias:** `1`
- **Regla Promovida:** `Ninguna`
- **Síntoma / Log Exacto:** El pack `Muse-Glimmer-1.5-30B-NVFP4.basalt` (17.98 GiB denso) no cabe en 16 GB VRAM y Basalt no tiene offload de capas densas a RAM; además al configurar TabbyAPI en Windows 11 con `autosplit_reserve: [1024]` falló el módulo `55/56` con `RuntimeError: Insufficient VRAM in split for model and cache`, y con `128K Q6` + `warmup: false` dejó solo `402 MiB` libres (`CoopKernelAutotuner` sin buffer L2 y primer turno a `17.1 tok/s`).
- **Trampa Semántica (Hipótesis Descartadas):** Asumir que `Muse-Glimmer-1.5-30B` necesita `autosplit_reserve: [1024]` o `128K` en VRAM sobre 16 GB en Windows 11 (~14.6–15.1 GiB libres tras DWM), o que `/v1/status` de TabbyAPI equivale al `/v1/status` de Basalt (ambos exponen `"model"`, por lo que `gpu_yield.py` debe comprobar `backend.name == "exllamav3"` antes de clasificar como Basalt).
- **Causa Raíz:** Los 4 shards de texto de `aktor-lab/Muse-Glimmer-1.5-30B-EXL3-3.0bpw` + drafter DFlash-2 `4.0bpw-mixed` (`1.59 GiB`) + KV cache ocupan ~`14.1 GiB` en VRAM; reservar `1024 MiB` deja sin espacio al módulo `lm_head`. Por otro lado, sin `warmup: true`, ExLlamaV3 compila/autotunea kernels en el primer turno de usuario.
- **Solución Determinista:** Instalar TabbyAPI (`[cu13]` wheels precompilados) en `C:\tools\tabbyAPI` con `max_seq_len: 65536`, `cache_size: 65536`, `cache_mode: Q6`, `draft_cache_mode: Q4`, `autosplit_reserve: [512]`, `max_batch_size: 1`, `vision: true`, `vision_offload: true` (torre visión 6.0 bpw en RAM DDR5, 0 GiB VRAM estáticos), `sysmem_kv_cache: 4096`, `hybrid_draft_tokens: 16`, `muse_glimmer: true`, `warmup: true`. Lanzar vía `scripts/start_exllamav3.ps1` o `Lanzar_Qwen4_Local.bat Muse`.
- **Evidencia de Verificación (Provenance):** Prueba en vivo contra `LlamaClient` real (`verify_exl3_live.py`, 2026-12-21): carga + warmup en `31.6 s`, VRAM tras carga `15,091 / 16,303 MiB` (`905 MiB` libres, libera a `719 MiB` al detener), `health()` detecta `service=exllamav3, drafter="DFlash 2", max_context=65536, images=true`; decode `75.9–79.0 tok/s` en código largo con razonamiento (`58–60%` acc DFlash-2) y **`180.5 tok/s`** (`2,400 tok/s` prefill, `72%` acc) en tool calling nativo `<atem:function_calls>` -> `tool_calls` OpenAI; `187 passed` en `pytest` (único fallo ajeno por `ffmpeg` ausente en PATH) y `tsc --noEmit && vite build` en verde (`2.23 s`).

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
