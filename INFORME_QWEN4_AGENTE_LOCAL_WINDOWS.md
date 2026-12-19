# Informe Técnico de Arquitectura y Rendimiento: Agente Local Multimodal con Qwen 4 en Windows (RTX 5070 Ti + Basalt)

> **Última actualización:** `2026-12-18` (arquitectura en producción con **Basalt `v0.9.0`** y benchmarks reales en [BASALT_RESULTADOS.md](benchmarks/BASALT_RESULTADOS.md))  
> **Artículo original de referencia:** [Welcome Qwen 4: Cutting-edge intelligence on-device (Hugging Face Blog)](https://huggingface.co/blog/qwen4)  
> **Repositorio oficial del modelo:** [`Qwen/Qwen4-35B-A3B`](https://huggingface.co/Qwen/Qwen4-35B-A3B)  
> **Motor principal (RTX 50 / Blackwell):** [`jesdga95/basalt`](https://github.com/jesdga95/basalt) + pack [`jesdga/Qwen4-35B-A3B-Basalt`](https://huggingface.co/jesdga/Qwen4-35B-A3B-Basalt) (`Qwen4-35B-A3B-NVFP4.basalt`)  
> **Motor secundario (fallback GGUF):** `llama.cpp` CUDA + [`unsloth/Qwen4-35B-A3B-GGUF`](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF) (`UD-Q6_K_XL`)

---

## 1. Resumen Ejecutivo y Estado Actual

Este informe documenta la arquitectura real y el rendimiento verificado en **Windows 11** de **GraviQwen 4 Local**, una cabina IDE agéntica multimodal **100 % local y sin coste por token** impulsada por **`Qwen4-35B-A3B`**.

### Alcance operativo implementado
- **Motor dual conmutables en caliente:** **Basalt `v0.9.0`** como motor principal nativo para Blackwell (NVFP4 + DFlash 2 + KV `int8` elástico hasta `131K` tokens), manteniendo **`llama.cpp` CUDA** únicamente como respaldo secundario.
- **Modo servidor LAN / cliente remoto:** posibilidad de exponer Basalt en `0.0.0.0:8080` con API Key (`Lanzar_Servidor_Basalt_LAN.bat`, `--max-running 2`) para trabajar desde otras PCs/laptops sin GPU (`Lanzar_Cliente_Remoto.bat`).
- **Capacidades multimodales nativas:** procesamiento de **texto, imágenes, PDFs** (`PyMuPDF`), **vídeo** (`ffmpeg`) y **dictado de voz local** (`faster-whisper`).
- **Auto-Yield de GPU y Broker (`127.0.0.1:8095`):** cesión y recarga automática de VRAM (`/v1/unload` + `/v1/load` en Basalt) para convivir con ComfyUI, PyTorch u otras cargas CUDA sin cerrar el IDE.

### Veredicto de rendimiento verificado
Con **AMD Ryzen 5 9600X + 64 GB DDR5 + NVIDIA RTX 5070 Ti (16 GB VRAM)** y **Basalt `v0.9.0`**, `Qwen4-35B-A3B-NVFP4.basalt` alcanza **`19,102 tok/s`** de prefill (16K), **`17,121 tok/s`** de prefill (64K), **`322.2 tok/s`** en conversación, **`730.9 tok/s`** en código/salida estructurada y **`230–311 tok/s` sostenidos en sesiones agénticas reales a 50–56K tokens**, con **`93–97 %`** de acierto de expertos en VRAM y **`0.0 %`** de *spill* PCIe.

---

## 2. Especificaciones del Equipo Windows (Entorno Real Medido)

| Componente | Especificación confirmada (`basalt-bench --hardware`) | Implicación técnica |
| :--- | :--- | :--- |
| **Sistema Operativo** | Microsoft Windows 11 Pro (x64) | WDDM limita la RAM *page-locked* de expertos a ~45–50 % de la RAM total (`~28–30 GiB` útiles) y exige reserva VRAM de `700 MiB`. |
| **GPU** | **NVIDIA GeForce RTX 5070 Ti (16 GB GDDR7, Blackwell `sm_120`, 300 W)** · `PCIe 4.0 x16` · H2D **`28.9 GB/s`** | Kernels nativos NVFP4 + DFlash 2; `~12.1–14.5 GiB` VRAM útiles con escritorio activo. |
| **CPU** | **AMD Ryzen 5 9600X** (`6 núcleos / 12 hilos`) | Calibrado A/B con `--pool-workers 10` (SMT) para maximizar los pocos expertos servidos desde RAM. |
| **Memoria RAM** | **64 GB DDR5** (`61.64 GiB` útiles · lectura **`58.0 GB/s`**) | Aloja cómodamente los expertos residuales de `Qwen4-35B-A3B`, la tabla PLE (`10.73 GiB` en `--ple-io ram`) y `--conversation-cache-mib 2048`. |
| **Almacenamiento** | SSD NVMe interno (`C:\` con >1.1 TB libres) | Carga `40.0 GiB` del pack `.basalt` en **`8 s`** (motor listo en **`13 s`**). |

---

## 3. Análisis Técnico de `Qwen4-35B-A3B` en Basalt

- **Arquitectura (`qwen4exp`):** 40 capas híbridas (**30 × Gated DeltaNet** + **10 × Qwen Sparse Attention** con indexador), 256 expertos enrutados (**top-8**) + 1 experto compartido (~3B activos), tabla n-gram **PLE** (`IQ4_NL` en `.basalt`, ~10.73 GiB) y contexto nativo de **1M tokens** (configurado a **`131,072` elástico** en producción).
- **Fidelidad de cuantización (`Qwen4-35B-A3B-NVFP4.basalt`, medido por Basalt contra BF16):**
  - Global (205,459 filas): **KLD `0.0721`** · **Top-1 `93.71 %`**.
  - **Código:** **KLD `0.0144`** · **Top-1 `97.63 %`**.
  - **Razonamiento:** **KLD `0.0188`** · **Top-1 `97.76 %`**.
  - **Herramientas (*tools*):** **KLD `0.0525`** · **Top-1 `96.60 %`**.
- **Drafter especulativo:** **DFlash 2** embebido en el pack (activo por defecto, acepta `60 %` en conversación y `93 %` en código/JSON estructurado, sin alterar la distribución exacta del modelo).
- **Multimodalidad:** soporta **texto, imágenes (`--vision dynamic`, 0 VRAM en reposo) y vídeo**.

---

## 4. Estrategia de Inferencia Local y Benchmarks Verificados

### 4.1 Motor principal: Basalt `v0.9.0` (`scripts/start_basalt.ps1`)

Comando base equivalente ejecutado por `scripts/start_basalt.ps1`:

```powershell
C:\basalt\basalt-v0.9.0-windows-x64\bin\basalt.exe serve `
  "C:\models\basalt\Qwen4-35B-A3B-NVFP4.basalt" `
  --host 127.0.0.1 --port 8080 `
  --max-context 131072 `
  --kv int8 `
  --ple-io ram `
  --vision dynamic `
  --pool-workers 10 `
  --vram-reserve-mib 700 `
  --conversation-cache-mib 2048 `
  --expert-profile-save "data\basalt_profiles\Qwen4-35B-A3B-NVFP4.prof" `
  --expert-profile-save-every 5 `
  --health-loading 503
```

### 4.2 Benchmarks formales (`basalt-bench`, Basalt `v0.9.0` build `e013a79b3a`, 300 W)

Medidos el `2026-12-18` con `--seed 42` y los parámetros exactos de producción (ver detalle completo en [BASALT_RESULTADOS.md](benchmarks/BASALT_RESULTADOS.md)):

| Prueba | Tokens | Velocidad engine | Velocidad wall | Aceptación DFlash 2 | Draft len |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **`pp16384`** | `16,676` | **`19,102 tok/s`** | `17,565 tok/s` | — | — |
| **`pp65536`** | `66,617` | **`17,121 tok/s`** | `16,123 tok/s` | — | — |
| **`tg conv`** | `914` | **`322.2 tok/s`** | — | `60.2 %` | `2.91` |
| **`tg struct`** | `7,230` | **`730.9 tok/s`** | — | `92.9 %` | `6.89` |
| **`tg prose`** | `1,109` | **`266.6 tok/s`** | — | `50.4 %` | `1.98` |

En sesiones agénticas reales de producción (`logs/LLM.log`, 50–56K tokens de contexto activo): **prefill `14,827–16,095 tok/s`**, **decode sostenido `230–311 tok/s`** (picos `373–385 tok/s` en turnos cortos), **`93–97 %`** hit rate en VRAM y **`0.0 %`** *spill* PCIe.

### 4.3 Motor de respaldo secundario: `llama.cpp` CUDA (`scripts/start_llama.ps1`)

Se conserva únicamente como alternativa portable/fallback (`Lanzar_Qwen4_Local.bat Llama` o tecla `E` en el Panel) con `Qwen4-35B-A3B-UD-Q6_K_XL` (`n_cpu_moe=27`, `threads=6`, `ctx=65536`, `kv=q8_0`), rindiendo **`45–50.7 tok/s`** en decode y **`871–925 tok/s`** en prefill.

### 4.4 Regla de dimensionamiento en Windows 11 para evaluar modelos más grandes

En **Windows 11 + 64 GB RAM + RTX 5070 Ti 16 GB**, el presupuesto real de Basalt sin *spill* a SSD es de **~35–42 GiB** combinados de pesos residentes (VRAM disponible + tope WDDM del ~45–50 % de RAM *page-locked*).
- **Encajan de forma óptima:** `Qwen4-35B-A3B-NVFP4.basalt` (`32.02 GB`), `Inkling-2-Mini-NVFP4-MX8.basalt` (`18.26 GB`), `Gemma-4-26B-A4B-it-NVFP4-F8.basalt` (`17.16 GB`).
- **No son viables sin *spill* masivo a SSD:** modelos frontera de cientos de miles de millones de parámetros como `DeepSeek-V4.1-Flash-1214-UD-IQ1_M.basalt` (`242.1 GiB` en disco, `~125–132 GiB` residentes sin Engram), que requieren **128–192+ GB de RAM** (preferiblemente en Linux) para evitar caer a velocidades de un solo dígito leyendo expertos desde SSD.

---

## 5. Arquitectura Implementada (4 Servicios Coordinados)

```text
┌────────────────────────────────────────────────────────────────────────────┐
│  CAPA 1: CABINA IDE LIGERA (React 18 + Vite + TypeScript + xterm.js)       │
│  • Explorador de archivos, búsqueda global (ripgrep), Quick Open (Ctrl+O)  │
│  • Editor multi-pestaña, Diff unificado/lado a lado, visor PDF/Img/Video   │
│  • Terminal PowerShell/CMD embebida (WebSocket + pywinpty)                 │
│  • Chat agéntico (Plan / Ejecutar / Orquestador), Checkpoints y Dictado    │
│  • Radar de actualizaciones (Basalt + packs HF) y barra de telemetría      │
└───────────────────────────────────────┬────────────────────────────────────┘
                                        │ HTTP REST + WebSocket / SSE (:8000)
┌───────────────────────────────────────▼────────────────────────────────────┐
│  CAPA 2: BACKEND ORQUESTADOR (FastAPI + uvicorn + SQLite)                  │
│  • Loop agéntico + subagentes (readonly / edit / review adversarial)       │
│  • Validación estática en caliente (Python/TS/JS/PS1/CSS/HTML/JSON)        │
│  • Preservación KV Prefix Cache (`x-session-id`, `context_note` inmutable) │
│  • Compactación en 2 niveles (umbral 81,920 tok sobre contexto 131K)       │
│  • Ingesta multimodal (PyMuPDF, Pillow franjas, ffmpeg, faster-whisper)    │
│  • Auto-Yield GPU (detector 3 niveles + Broker :8095 + ComfyUI /free)      │
└───────────────────────────────────────┬────────────────────────────────────┘
                                        │ OpenAI API + /v1/unload|/load (:8080)
┌───────────────────────────────────────▼────────────────────────────────────┐
│  CAPA 3: MOTOR DE INFERENCIA PRINCIPAL — Basalt v0.9.0 (Blackwell CUDA)    │
│  • Qwen4-35B-A3B-NVFP4.basalt + DFlash 2 + --vision dynamic + --kv int8    │
│  • Perfil de expertos persistente + caché de conversaciones (2048 MiB RAM) │
│  • Respaldo conmutable en caliente: llama-server CUDA (GGUF UD-Q6_K_XL)    │
└────────────────────────────────────────────────────────────────────────────┘
```

---

## 6. Criterios de Verificación y Estado (Cumplidos)

- [x] **Prefill y decode de alta velocidad:** `19,102 tok/s` (16K), `17,121 tok/s` (64K), `322 tok/s` conv, `731 tok/s` struct (`basalt-bench` `v0.9.0`).
- [x] **Estabilidad VRAM/RAM en Windows 11:** `93–97 %` hit VRAM, `0.0 %` PCIe spill, reserva WDDM `700 MiB`, sin OOM a `131K` elástico.
- [x] **Precisión en herramientas y ediciones (`edit_file`):** validado con validación estática, compuerta de verificación y subagente revisor adversarial.
- [x] **Multimodalidad completa:** imágenes dinámicas, PDFs (texto + renderizado), vídeo por fotogramas y dictado local con `faster-whisper`.
- [x] **Convivencia GPU y modo remoto:** Auto-Yield + Broker (`:8095`) + Servidor LAN (`0.0.0.0:8080` con API Key).
