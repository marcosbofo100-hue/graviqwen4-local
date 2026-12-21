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
