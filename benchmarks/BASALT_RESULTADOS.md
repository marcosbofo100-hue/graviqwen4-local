# Resultados de Referencia — Motor Principal Basalt `v0.9.0` (`Qwen4-35B-A3B-NVFP4.basalt`)

- **Fecha de medición:** `2026-12-18`
- **Hardware medido (`basalt-bench --hardware`):**
  - **SO:** `Windows 11 Pro`
  - **CPU:** `AMD Ryzen 5 9600X` (`6 cores / 12 hilos`)
  - **RAM:** `64 GB DDR5` (`61.64 GiB` útiles · lectura `58.0 GB/s`)
  - **GPU:** `NVIDIA GeForce RTX 5070 Ti 16 GB` (`Blackwell sm_120` · límite `300 W` · `PCIe 4.0 x16` · copia H2D `28.9 GB/s`)
- **Motor principal:** **Basalt `v0.9.0`** (`build e013a79b3a`, `C:\basalt\basalt-v0.9.0-windows-x64\bin\basalt.exe`)
- **Modelo principal:** `C:\models\basalt\Qwen4-35B-A3B-NVFP4.basalt` (`32.02 GB` en disco · `40.0 GiB` cargados en `8 s`, motor listo en `13 s` · drafter **DFlash 2** activo)
- **Perfil de arranque (`scripts/start_basalt.ps1`):** `--max-context 131072` (elástico) · `--kv int8` · `--ple-io ram` · `--vision dynamic` · `--pool-workers 10` · `--vram-reserve-mib 700` · `--conversation-cache-mib 2048` · `--expert-profile-save`

> Los antiguos resultados de Fase 0 (`FASE0_RESULTADOS.md` / `fase0_report.json`, tomados sobre `i7-14700KF + 32 GB RAM + llama.cpp + UD-IQ3_XXS`) fueron eliminados por estar obsoletos. `llama.cpp` se mantiene únicamente como motor de respaldo secundario.

---

## 1. Benchmark Formal `basalt-bench` en Basalt `v0.9.0` (`build e013a79b3a`)

Comando exacto ejecutado con GPU libre (`--seed 42`):

```powershell
.\bin\basalt-bench.exe --model "C:\models\basalt\Qwen4-35B-A3B-NVFP4.basalt" `
  -p 16384,65536 -t conv,struct,prose --seed 42 -- `
  --kv int8 --ple-io ram --max-context 131072 --pool-workers 10 --vram-reserve-mib 700
```

| Prueba (`basalt-bench`, cold run 1) | Tokens | Velocidad engine | Velocidad wall | Aceptación DFlash 2 | Draft len |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **`pp16384`** (prefill 16K) | `16,676` | **`19,102 tok/s`** | `17,565 tok/s` | — | — |
| **`pp65536`** (prefill 64K) | `66,617` | **`17,121 tok/s`** | `16,123 tok/s` | — | — |
| **`tg conv`** (conversación) | `914` | **`322.2 tok/s`** | — | `60.2 %` | `2.91` |
| **`tg struct`** (código / estructurado) | `7,230` | **`730.9 tok/s`** | — | `92.9 %` | `6.89` |
| **`tg prose`** (prosa) | `1,109` | **`266.6 tok/s`** | — | `50.4 %` | `1.98` |

### Comparativa histórica A/B (`v0.8.0` → `v0.9.0`, `--seed 42`)

| Versión / Configuración Basalt | `tg conv` | `tg struct` | `tg prose` | Notas |
| :--- | ---: | ---: | ---: | :--- |
| `v0.8.0` Default (`vram-reserve=700`, `pool=5`) | `277.1 tok/s` | `723.1 tok/s` | — | Base anterior |
| `v0.8.0` (`vram-reserve=350`, `pool=5`) | `290.7 tok/s` | `535.6 tok/s` (`-26 %`) | — | Descartada (paginación WDDM) |
| `v0.8.0` (`vram-reserve=700`, `pool=10`) | `300.0 tok/s` | `717.4 tok/s` | — | Calibración SMT Ryzen 6C/12T |
| **`v0.9.0` (`vram-reserve=700`, `pool=10`)** | **`322.2 tok/s` (`+7.4 %`)** | **`730.9 tok/s` (`+1.9 %`)** | **`266.6 tok/s`** | **Activo actual (`build e013a79b3a`)** |

---

## 2. Telemetría Real en Vivo en Basalt `v0.9.0` (`logs/LLM.log`, 2026-12-18)

Sesiones agénticas reales de desarrollo con contexto largo (`10K–56K` tokens activos, `thinking budget` activo y DFlash 2):

| Escenario medido en producción | Contexto (`pp / cached`) | Prefill | Decode (`tg`) | Aceptación DFlash 2 | Acierto VRAM (`hit`) | Spill PCIe |
| :--- | :---: | ---: | ---: | :---: | :---: | :---: |
| Prefill frío / largo (`s2`) | `50,978 / 0c` | **`16,095 tok/s`** (`ttft 3.3 s`) | **`301.8 tok/s`** (`1,580 tok`) | `61 %` (`dl=3.0`) | `95.0 %` | `0.0 %` |
| Turno largo sostenido (`s1`) | `48,750 / 47,839c` | `3,193 tok/s` (`ttft 0.3 s`) | **`286.0 tok/s`** (`7,187 tok`) | `61 %` (`dl=2.7`) | `96.0 %` | `0.0 %` |
| Prefill largo tras recache (`s1`) | `53,147 / 4,808c` | **`15,083 tok/s`** (`ttft 3.2 s`) | **`311.0 tok/s`** (`2,604 tok`) | `72 %` (`dl=4.0`) | `93.7 %` | `0.0 %` |
| Turnos cortos cacheados (`s2`) | `19K–20K` | `3,653–4,026 tok/s` (`ttft 0.3–0.4 s`) | **`373.5–385.3 tok/s`** | `79–84 %` (`dl=4.1–4.8`) | `96.3–96.4 %` | `0.0 %` |
| Contexto profundo (`s1`) | `56,792 / 56,674c` | `ttft 0.1–0.2 s` | **`231.6 tok/s`** (`1,098 tok`) | `58 %` (`dl=2.7`) | `96.6 %` | `0.0 %` |

---

## 3. Límites de Memoria de Hardware en Windows 11 (Referencia para Evaluar Otros Modelos `.basalt`)

- **VRAM RTX 5070 Ti (`15.9 GiB`):** ~12.1–14.5 GiB disponibles según escritorio, menos reserva WDDM (`700 MiB`).
- **RAM *page-locked* en Windows/WDDM (Basalt `v0.9.0`):** Basalt aplica un tope de **~45–50 % de la RAM total** para la copia *page-locked* de expertos en Windows (`~28–30 GiB` útiles sobre `61.64 GiB`).
- **Presupuesto real sin spill a SSD:** packs cuyos pesos residentes (sin contar tabla PLE/Engram en `--ple-io direct`) no superen **~35–42 GiB** combinados entre VRAM + RAM *pinned*.
  - `Qwen4-35B-A3B-NVFP4.basalt` (`32.02 GB` en disco, `~10.7 GiB` PLE + `~21 GiB` núcleo/expertos): **encaja con holgura (`93–97 %` hit VRAM, `0 %` spill)**.
  - `Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt` (`13.86 GiB` en disco, `12.2 GiB` cargados en VRAM con DFlash 2 + Visión en RAM): **100 % residente en VRAM de 16 GB sin spill**.
  - Modelos gigantes como `DeepSeek-V4.1-Flash-1214-UD-IQ1_M.basalt` (`242.1 GiB` en disco, `~125–132 GiB` residentes sin Engram): **desbordan masivamente a disco (SSD)** en 64 GB RAM + 16 GB VRAM.

---

## 4. Benchmark Formal `Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt` (Basalt `main` @ `6abc13f`, 2026-12-21)

Compilado desde `jesdga95/basalt` `main` (incluyendo PR `#3637` STQ denso) mediante `scripts/build_basalt_source.ps1` (`MSVC 19.44 + Ninja + CUDA 13.5.79`, `sm_120`, instalado en `C:\basalt\basalt-v0.10.1-dev-6abc13f-windows-x64`).

Comando ejecutado con GPU libre (`--seed 42`):

```powershell
& "C:\basalt\basalt-v0.10.1-dev-6abc13f-windows-x64\bin\basalt-bench.exe" `
  --model "C:\models\basalt\Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt" `
  --kv int8 --spec 16 --vram-reserve-mib 400 --seed 42
```

- **Carga de pesos:** `12.2 / 12.2 GiB` en **`2 s`** · motor listo en **`3 s`** (vs. `31.6 s` en ExLlamaV3/TabbyAPI).

| Prueba (`basalt-bench`, RTX 5070 Ti 300 W) | Tokens | Velocidad | Aceptación DFlash 2 | Draft len | Comparativa vs. ExLlamaV3 `3.0bpw` |
| :--- | ---: | ---: | ---: | ---: | :--- |
| **`pp16384`** (prefill 16K) | `16,546` | **`2,583 tok/s`** | — | — | `2,400 tok/s` en ExLlamaV3 |
| **`tg conv`** (conversación / código) | `1,200` | **`169.8 tok/s`** | `21.8 %` | `14.88` | `76–125 tok/s` en ExLlamaV3 (`+35%` a `+123%`) |
| **`tg struct`** (código / JSON repetitivo) | `6,160` | **`593.9 tok/s`** | `97.4 %` | `14.91` | Hasta `180.5 tok/s` en ExLlamaV3 (`~3.3×`) |
| **`tg prose`** (prosa creativa) | `770` | **`115.6 tok/s`** | `12.7 %` | `14.81` | — |

---

## 5. Benchmark Formal `Mistral-5-Nano-Preview-MXFP4.basalt` (Basalt `main` @ `f4f4a07`, 2026-12-21)

Compilado con `-Models "qwen4exp;museglimmer;mistral5"` (`MSVC 19.44 + Ninja + CUDA 13.5.79`, `sm_120`, preservando el parche SWA `I8` de Muse). Peso en disco: **`55.15 GiB`** (`59,214,119,810 bytes`).

Hardware durante la prueba: `RTX 5070 Ti 16 GB` (`14,815 MiB` libres) + `Ryzen 5 9600X (6C/12T)` + **`45.6 GiB` RAM libres** de `61.64 GiB` (`DDR5-4800`, 4×16 GB).

| Configuración A/B (`basalt-bench --seed 42`) | Spill SSD | `pp16384` | `tg conv` | `tg struct` | `tg prose` | Notas |
| :--- | :---: | ---: | ---: | ---: | ---: | :--- |
| Auto budget, `pool=10`, `spec=4`, `fp8`, `ctx=64K` | `9.3 GiB` | — | `62.3 tok/s` | `ERR RAM low` | — | `1,332 < 2,048 MiB` guard |
| `budget=36`, `pool=10`, `spec=4`, `fp8`, `ctx=64K` | `7.8 GiB` | `888 tok/s` | `52.7 tok/s` | `166.4 tok/s` | `57.4 tok/s` | `398` RAM + `56` VRAM / capa |
| `budget=39`, `pool=5` (auto), `spec=4`, `fp8`, `ctx=59K` | `4.7 GiB` | `1,284 tok/s` | `45.7 tok/s` | `128.0 tok/s` | `52.8 tok/s` | 1/29 capas no *pinned* |
| **`budget=39`, `pool=10`, `spec=4`, `fp8`, `ctx=59K`** | **`4.7 GiB`** | **`2,706 tok/s`** | **`53.7 tok/s`** | **`163.7 tok/s`** | **`65.8 tok/s`** | **Ganador A/B (`+111% pp`, `+18–28% tg`)** |
| `budget=39`, `pool=10`, `spec=0` (sin MTP), `fp8` | `2.7 GiB` | `2,498 tok/s` | `62.5 tok/s` | `78.0 tok/s` | `67.8 tok/s` | Descartada (`struct -52%`) |
| `budget=39`, `pool=12`, `vram-res=256`, `spec=4` | `4.4 GiB` | `1,627 tok/s` | `56.7 tok/s` | `154.4 tok/s` | `67.6 tok/s` | Descartada (`pp -40%`) |
| `budget=37`, `pool=10`, `spec=4`, `fp8`, `ctx=64K` | `6.8 GiB` | `2,214 tok/s` | `51.3 tok/s` | `148.3 tok/s` | `58.7 tok/s` | Todo *pinned*, pero +2.1 GiB SSD |

- **Nota práctica:** en `scripts/start_basalt.ps1`, `-Pack mistral` calcula automáticamente `--resident-budget-gib` (`FreeRAM_GiB - 11.5` sin visión o `- 14.6` con visión, acotado `28–40 GiB`) con `--pool-workers 10`, `--spec 4`, `--kv fp8`, `--max-context 65536` y `ConvCache=1024 MiB` para evitar `ERR RAM low` (`< 2,048 MiB` guard), mantener el `checkpoint pool` activo y aprovechar automáticamente más RAM si cierras navegador/apps.
- **Hallazgo clave:** `--prefill-cpu-share` no existe en `basalt` `f4f4a07` (devuelve `unknown argument`).

---

## 6. Comparativa Real Basalt `v0.11.0` (`14a54d723`, parche SWA `I8`) vs. Anterior (`2026-12-23`)

Compilado desde el tag oficial `v0.11.0` (`454/454` targets en `344.1 s`, instalado en `C:\basalt\basalt-v0.11.1-dev-14a54d723-windows-x64`; se conserva `basalt-v0.10.1-dev-f4f4a07-windows-x64` como respaldo). Condiciones: `RTX 5070 Ti 16 GB` (`14,861 MiB` libres), `41.17 GiB` RAM libres de `61.64 GiB`, `--seed 42`.

| Modelo / Prueba | Anterior (`v0.9.0` / `f4f4a07`) | **`v0.11.0` (`14a54d7`)** | Cambio real en tu PC |
| :--- | ---: | ---: | :--- |
| **Muse 1.5 STQ (`int8`, `spec=16`)** `pp16384` | `2,583 tok/s` | **`2,620 tok/s`** | `+1.4 %` |
| **Muse 1.5 STQ (`int8`, `spec=16`)** `tg conv` | `169.8 tok/s` | **`173.3 tok/s`** | `+2.1 %` |
| **Muse 1.5 STQ (`int8`, `spec=16`)** `tg struct` | `593.9 tok/s` | **`604.7 tok/s`** | `+1.8 %` |
| **Muse 1.5 STQ (`int8`, `spec=16`)** `tg prose` | `115.6 tok/s` | **`118.7 tok/s`** | `+2.7 %` |
| **Muse 1.5 STQ (`nvfp4`, `D:ON`, `V:ON`)** techo ctx | **`128K`** (`1,765 MiB` disp.) | **`48K`** (`1,504 MiB` disp.) | **Regresión de planificador** (`#3810` / `ddeec9a`) |
| **Qwen 4 (`int8`, `spec=8` default)** `pp16384` | **`19,102 tok/s`** | `18,048 tok/s` | `−5.5 %` (menos RAM libre) |
| **Qwen 4 (`int8`, `spec=8` default)** `tg conv` | **`322.2 tok/s`** | `314.1 tok/s` | `−2.5 %` |
| **Qwen 4 (`int8`, `spec=8` default)** `tg struct` | `730.9 tok/s` | **`771.3 tok/s`** | **`+5.5 %`** |
| **Qwen 4 (`int8`, `spec=8` default)** `tg prose` | `266.6 tok/s` | **`288.0 tok/s`** | **`+8.0 %`** |
| **Qwen 4 (`int8`, `--spec 32`)** `pp / struct / prose` | — | `15,469 / 664 / 236 tok/s` | **Descartada en 16 GB** (`−14 %` a `−18 %`) |
| **Mistral 5 (`budget=35`, `pool=10`, `spec=4`)** `conv / struct / prose` | `52.7 / 166.4 / 57.4` *(36G)* | `45.2 / 137.6 / 46.0` *(35G)* | `10.5 GiB` SSD; reveló límite `pagefile` |

### Hallazgos clave de `v0.11.0` en Windows 11
- **Qwen 4 `--spec 32` NO conviene en 16 GB VRAM:** reduce la caché de expertos (`39.7 → 38.7 GiB`) y empeora todas las métricas (`struct 771 → 664`, `prose 288 → 236`, `pp16K 18,048 → 15,469`). Mantener `--spec` por defecto (`8`).
- **Mistral 5 Nano reveló el cuello de botella real de Windows (`#3956`):** `pagefile.sys` actual es de **`19.5 GiB`** (límite de *commit charge* = `80.6 GiB` entre RAM + GPU + pagefile). Durante la carga quedó en **`281 MiB` de commit libre** aunque quedaban `7,728 MiB` de RAM física libre — ampliar el *pagefile* de Windows (ej. a `32–48 GiB`) evitará que desactive el `checkpoint pool` y los aparcados.
- **Muse Glimmer `nvfp4` con `v0.11.0`:** aunque el requisito `needs` bajó (`1,756 → 1,725 MiB` en `131K`), la nueva secuencia `vis_.stage()` antes de `plan()` y el cálculo más estricto bajaron `available` de `1,765 → 1,504 MiB` (`V:ON`) y `1,527 MiB` (`V:OFF`), limitando a **`48K` (`V:ON`)** y **`96K` (`V:OFF`)** con `D:ON`.
- **Enrutamiento óptimo anterior (`v0.11.0`):** superado el `2026-12-30` por `v0.12.1-dev-71258ef30` (ver secc. 7).

---

## 7. Comparativa Real Basalt `v0.12.0+` (`main` @ `71258ef30`, `2026-12-30`) vs. `v0.11.0`

Compilado desde `jesdga95/basalt` `main` (`71258ef30`, post-`v0.12.0`, `707/707` targets en `371.9 s` con `-Models "qwen4exp;museglimmer;mistral5"` + parche SWA `I8` en `kernels.hpp:58`, instalado en `C:\basalt\basalt-v0.12.1-dev-71258ef30-windows-x64`, `basalt doctor: no problems found`). Condiciones: `RTX 5070 Ti 16 GB` (`15,072–15,205 MiB` libres), `43 GiB` RAM libres de `61.64 GiB`, `--seed 42`.

| Modelo / Prueba | Anterior (`v0.11.0` / `f4f4a07`) | **`v0.12.0+` (`71258ef30`)** | Cambio real en tu PC |
| :--- | ---: | ---: | :--- |
| **Muse 1.5 STQ (`int8`, `spec=16`)** `pp16384` | `2,620 tok/s` | **`3,375 tok/s`** | **`+28.8 %`** (`#4794` chunks 4K + kernels STQ) |
| **Muse 1.5 STQ (`int8`, `spec=16`)** `tg conv` | `173.3 tok/s` | **`177.7 tok/s`** | **`+2.5 %`** |
| **Muse 1.5 STQ (`int8`, `spec=16`)** `tg struct` | `604.7 tok/s` | **`770.5 tok/s`** | **`+27.4 %`** (`#4703` verify 32 filas, `dl=24.57`) |
| **Muse 1.5 STQ (`int8`, `spec=16`)** `tg prose` | `118.7 tok/s` | **`120.4 tok/s`** | **`+1.4 %`** |
| **Muse 1.5 STQ (`int8`, `D:ON`, `V:ON`, `--kv-resident auto`)** | `48K` (`V:OFF`) / `16–24K` (`V:ON`) | **`128K` (100 % VRAM)** | **`1,414 MiB` libres** (`#5204` −232 MiB + `#4414/#5449`) |
| **Muse 1.5 STQ (`nvfp4`, `D:ON`, `V:ON`, `--kv-resident auto`)** | `128K` (`f4f4a07`) / `48K` (`v0.11.0`) | **`256K` (100 % VRAM)** | **`1,417 MiB` libres** (`2×` contexto en VRAM) |
| **Qwen 4 (`int8`, `spec=8`, `pool=10`)** `pp16384` | `18,048 tok/s` | `16,753 tok/s` | Variación de RAM/cache fría (`40.1 GiB`) |
| **Qwen 4 (`int8`, `spec=8`, `pool=10`)** `tg conv / struct / prose` | `314 / 771 / 288 tok/s` | `270 / 715 / 268 tok/s` | Sin perfil experto cargado (cold run 1) |

### Hallazgos clave de `v0.12.0+` en RTX 5070 Ti 16 GB
- **Unificación total de binarios:** `scripts/start_basalt.ps1` elimina el anclaje al build viejo `f4f4a07`; **Muse, Qwen 4 y Mistral 5** corren todos sobre **`basalt-v0.12.1-dev-71258ef30-windows-x64`**.
- **Muse 1.5 STQ da un salto de generación en 16 GB VRAM:** gracias a `−232 MiB` en buffers de prompt STQ (`#5204`) + `--kv-resident auto` (`#4414`/`#5449`), **`--kv int8` a `128K` (máxima fidelidad STQ)** y **`--kv nvfp4` a `256K`** caben ambos **100 % en VRAM** (`all 13 global layers in VRAM`) con DFlash 2 ON, Visión ON y **`~1,415 MiB` libres reales** tras cargar.
- **Nuevo perfil predeterminado de Muse en `SupervisorUI.ps1`:** `INT8` (`128K`, máxima fidelidad STQ) por defecto, alternando con tecla **`K`** a `NVFP4` (`256K`, contexto extra largo).

---

## 8. Benchmark A/B Adaptador LoRA en Muse 1.5 (`Hermes-Agent-LoRA`, `2026-12-30`)

Adaptador evaluado: **`AtomicChat/Muse-Glimmer-1.5-30B-Hermes-Agent-LoRA`** (`C:\models\basalt\adapters\Muse-Glimmer-1.5-30B-Hermes-Agent-LoRA.gguf`, `56.07 MiB`, licencia Apache-2.0) sobre **`Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt`** en **`basalt-v0.12.1-dev-71258ef30-windows-x64`** (`--kv int8`, `--spec 16`, `--vram-reserve-mib 400`, `--seed 42`, `15,199 MiB` VRAM libres).

| Prueba | Muse Base (sin LoRA) | **Muse + `Hermes-Agent-LoRA`** | Diferencia |
| :--- | ---: | ---: | :---: |
| **`pp16384`** | `3,375 tok/s` | **`3,666 tok/s`** | **`+8.6 %`** |
| **`tg conv`** | `177.7 tok/s` (`21.8 %` acc) | **`195.4 tok/s`** (`23.1 %` acc, `dl=14.90`) | **`+10.0 %`** |
| **`tg struct`** | `770.5 tok/s` (`95.9 %` acc) | **`851.4 tok/s`** (`96.9 %` acc, `dl=24.79`) | **`+10.5 %`** |
| **`tg prose`** | `120.4 tok/s` (`12.7 %` acc) | **`134.3 tok/s`** (`13.6 %` acc, `dl=14.96`) | **`+11.5 %`** |
| **Tiempo de carga** | `3 s` | **`4 s`** | `+1 s` |

### Verificación en vivo (`basalt serve`)
- **Configuración completa:** `128K INT8` + `--kv-resident auto` + `D:ON (spec=16)` + `V:ON (dynamic)` + `--conversation-cache-disk-mib 4096` + `--adapter ...\Muse-Glimmer-1.5-30B-Hermes-Agent-LoRA.gguf`.
- **Resultado:** `READY` sin errores; **`1,550 MiB` VRAM libres** reportados por Basalt (`11.50 GiB` pesos + `1.10 GiB` KV pool `INT8` de `131,072` posiciones en GPU; `token_embd` `0.70 GiB` en RAM fijada; caché KV en SSD `4096 MiB` indexada en `5 ms`).
- **Integración:** parámetro `-Adapter` en `scripts/start_basalt.ps1` y toggle opcional con tecla **`F`** (apagado por defecto para evaluación A/B en español y `<atem:function_calls>`) en `scripts/supervisor/SupervisorUI.ps1`.

---

## 9. Benchmark A/B Muse Glimmer 1.5 `STQ 3.50bpw-Attn4.00-STQDrafter` (`2026-12-31`, Basalt `0896bbf462`)

Pack evaluado: **`Muse-Glimmer-1.5-30B-STQ-3.50bpw-Attn4.00-STQDrafter.basalt`** (`14.47 GiB`, `florian862-art/Muse-Glimmer-1.5-30B-STQ-Basalt`) sobre **`basalt-v0.12.1-dev-0896bbf46-windows-x64`** (incluye `#5181` soporte de **STQ DFlash 2 drafter** `0.87 GiB`, optimizaciones CUDA STQ del `2026-12-31` y parche SWA `I8` en `kernels.hpp:58`). Condiciones: RTX 5070 Ti 16 GB (`15,130 MiB` libres), `--kv int8`, `--spec 16`, `--vram-reserve-mib 400`, `--seed 42`.

| Prueba | Anterior `STQ 3.00bpw-Attn3.50` (`71258ef30`) | **Nuevo `STQ 3.50bpw-Attn4.00-STQDrafter` (`0896bbf462`)** | Cambio real |
| :--- | ---: | ---: | :---: |
| **`pp16384`** | `3,375 tok/s` | **`3,671 tok/s`** | **`+8.8 %`** |
| **`tg conv`** | `177.7 tok/s` (`21.8 %` acc) | **`172.6 tok/s`** (`20.8 %` acc, `dl=14.92`) | `−2.9 %` |
| **`tg struct`** | `770.5 tok/s` (`95.9 %` acc) | **`810.7 tok/s`** (`96.1 %` acc, `dl=24.91`) | **`+5.2 %`** |
| **`tg prose`** | `120.4 tok/s` (`12.7 %` acc) | **`129.0 tok/s`** (`13.5 %` acc, `dl=14.96`) | **`+7.1 %`** |
| **Error KLD en código / herramientas** *(vs BF16)* | `0.0325` / `0.0142` | **`0.0182` / `0.0076`** *(supera a NVFP4 oficial)* | **`−44 %` / `−46 %`** |
| **Tiempo de carga** | `3 s` | **`2.2 s`** (`12.1 GiB` GPU + `0.7 GiB` RAM) | Más rápido |

### Verificación en vivo (`basalt serve`, `D:ON + V:ON + --kv-resident auto + DiskKV=4096 MiB`)
- **`128K INT8`:** `READY` — **`1,528 MiB` VRAM libres** (`12.1 GiB` GPU + `0.7 GiB` `token_embd` RAM + `1.10 GiB` KV pool).
- **`256K NVFP4` (SWA `I8`):** `READY` — **`1,528 MiB` VRAM libres** (`1.15 GiB` KV pool de `262,144` posiciones).
- **`128K INT8 + Hermes-Agent-LoRA`:** `READY` — **`1,460 MiB` VRAM libres**.
- **Conclusión:** gana en calidad (`−44 %` a `−50 %` error KLD, superior al NVFP4 oficial de Meta en los 6 dominios), gana en velocidad (`+5.2 %` a `+8.8 %` en `pp`/`struct`/`prose`) y deja **más VRAM libre (`1,528 MiB` vs `1,414 MiB`)** que el antiguo `3.00bpw` con drafter NVFP4. Promovido a pack predeterminado de `-Pack muse` en `start_basalt.ps1` y `SupervisorUI.ps1`.
