# GraviQwen 4: Agente local (Fork Mejorado · Edición IDE)

![GraviQwen 4: Agente local](assets/graviqwen4_banner.webp)

Entorno de desarrollo agéntico multimodal **100 % local y sin coste por token**, impulsado por **`Qwen4-35B-A3B`** con **motor dual** (**[Basalt](https://github.com/jesdga95/basalt)** nativo NVFP4 + DFlash 2 para NVIDIA RTX 50 / Blackwell, o **`llama.cpp` CUDA** para cualquier GPU/CPU) en Windows 11, con backend FastAPI + WebSocket, cabina IDE en React + TypeScript, **Auto-Yield automático de GPU** y **Modo Cliente Remoto** para trabajar desde otra PC sin GPU.

> **Fork comunitario:** Basado en el proyecto original de [0utKast/graviqwen4-local](https://github.com/0utKast/graviqwen4-local) ([Outkast Dispatch](https://videotutoriales.com/) · [Vídeo 4K original](https://youtu.be/FlAcvQ-Yep0)), evolucionado en este fork con una arquitectura completa estilo IDE (terminal nativa `xterm.js`, editor con diffs lado a lado, checkpoints por turno, orquestador con subagentes, soporte PDF/video/voz local, gestor de modelos Hugging Face, modo sin carpeta con explorador temporal y optimizaciones reales de KV Cache y sampling).

---

## Capturas de la nueva interfaz

### Cabina IDE completa (Explorador, Editor con resaltado, Terminal nativa y Chat con Checklist en vivo)
![Cabina IDE GraviQwen 4](assets/ui_ide_workbench.jpg)

### Modo "Sin proyecto" con carpeta temporal automática por sesión (`TEMPORAL`)
![Modo Sin proyecto y carpeta temporal](assets/ui_scratch_mode.jpg)

### Gestor de Modelos GGUF locales + Hugging Face + Modo Solo Código
![Gestor de Modelos GGUF](assets/ui_model_manager.jpg)

### Panel de Configuración (Políticas de comandos/diffs y Dictado local con Whisper)
![Configuración avanzada y dictado Whisper](assets/ui_settings.jpg)

---

## Qué incluye de nuevo este fork

### 1. Experiencia IDE estilo Antigravity / VS Code
- **Editor central multi-pestaña (`EditorPane`):**
  - Resaltado sintáctico, pestañas de código, Markdown con vista previa, diffs y visor multimedia integrado (**imágenes, video, audio y visor nativo de PDF** con botón *Abrir externo*).
  - **Diff Lado a Lado o Unificado (`UnifiedDiffView`)**, atajos `Ctrl+S` (guardar), `Ctrl+F` / `Ctrl+G` / `Ctrl+H` (buscar/reemplazar en editor), `Alt+Z` (Word Wrap habilitado por defecto) y **`Ctrl+Shift+O`** (*Quick Open*).
  - **Búsqueda y reemplazo global (`Code Search`)** con `ripgrep` (sensible a mayúsculas, palabra completa, regex, globs incluir/excluir) y revelado automático en el árbol de archivos al abrir coincidencias.
  - Persistencia por proyecto de pestañas abiertas, posición de cursor/scroll y carpetas expandidas en el explorador.
- **Terminal nativa interactiva (`xterm.js` + `pywinpty`):**
  - Terminal PowerShell/CMD real embebida en WebSocket (`/ws/terminal/{project_id}`) con redimensionado dinámico, reconexión y *backpressure* controlado en `pty_bridge.py` para ráfagas grandes sin cortes silenciosos.
- **Modo "Sin proyecto" aislado por sesión:**
  - Chatea sin abrir ninguna carpeta local; cada sesión recibe su propio directorio temporal aislado `data/scratch_workspace/session_<id>`.
  - En cuanto la IA o un comando genera archivos en esa sesión, **el Explorador selecciona automáticamente la carpeta temporal (`TEMPORAL`)** con soporte completo para búsqueda, Quick Open (`Ctrl+Shift+O`) y `@archivo`.

### 2. Flujo agéntico, herramientas y seguridad mejorada
- **Modos `Plan`, `Ejecutar` y `Orquestador`:**
  - **`Plan`:** solo lectura + preguntas interactivas (`ask_question`) y artefactos `.qwen4/artifacts/*.md`.
  - **`Ejecutar`:** edición directa (`edit_file`, `write_file`, `delete_file`, `file_outline`, comandos y subagentes `readonly` para explorar sin ensuciar el contexto principal).
  - **`Orquestador`:** delega sub-tareas paralelas de lectura o edición (`run_subagent` con `mode='edit'` y presupuesto completo de `16384` tokens) antes de consolidar la solución.
- **Checkpoints y Rollback a cualquier mensaje del chat (`checkpoints/restore`):**
  - Además de `Deshacer turno`, cualquier mensaje de usuario con cambios posteriores ofrece **`Checkpoint`**: puedes revertir **`Solo archivos`** o **`Archivos + chat aqui`** (rebobina disco + historial SQLite y devuelve el prompt al compositor).
- **Política inteligente de comandos (`command_guard.py`):**
  - Políticas `strict`, `smart` (*Estilo Antigravity*, auto-aprueba lectura/tests dentro del workspace y pide confirmación solo en acciones sensibles o externas) y `workspace_auto`, más lista de prefijos permitidos persistente y protección contra comandos que intentarían matar los procesos del propio IDE (`llama-server`, backend o frontend).
- **Checklist vivo (`update_steps`), preguntas interactivas (`ask_question`) y recuperación robusta:**
  - Tarjetas colapsables de pasos (`TaskStepsCard`), resúmenes de archivos modificados (`TaskSummaryCard`), **pausa consultiva** (si respondes a una pregunta del modelo con una duda o contra-pregunta, analiza y responde antes de editar), aislamiento multi-pestaña por `session_id`, auto-continuación ante `finish_reason == "length"` y reintentos ante `503`.
- **Harness de Máxima Calidad, Verificación y Memoria Persistente:**
  - **Validación estática multi-lenguaje en caliente (`tools_diff.py`):** al aplicar `edit_file`/`write_file`, valida en < 20 ms sintaxis Python + `NameError` + **imports relativos locales rotos**, y delimitadores/bloques/comentarios en **TypeScript/JS/TSX/JSX, PowerShell (`.ps1`), CSS/SCSS, HTML y JSON**.
  - **Compuerta de Auto-Verificación (*Verification Gate*):** intercepta cierres prematuros si quedan `syntax_warning` sin corregir o ediciones de código sin ejecutar tests/build en repositorios con suite detectable, mostrando una **insignia de verificación** al pie del turno (`✓ Verificado`, `✓ Diff auditado` o advertencia).
  - **Subagente Revisor Adversarial de Diff (`run_subagent(mode='review')`) y Perfil `Máx. calidad`:** disponible en `Ejecutar` y `Orquestador` en contexto 100 % limpio (inyectando los diffs reales de la sesión con esfuerzo `high`). Al activar **`Máx. calidad`** en el compositor, se fuerza razonamiento `High` y se ejecuta automáticamente la auditoría adversarial antes de cerrar (obligando a corregir `VEREDICTO: HALLAZGOS`).
  - **`edit_file` tolerante a indentación y firmas exactas en `file_outline`:** fallback no ambiguo para espacios finales o desplazamiento uniforme de indentación (re-indentando automáticamente el reemplazo) y firmas completas de funciones/métodos con parámetros, defaults y retorno en Python y TS/JS.
  - **Memoria Persistente Verificada por Proyecto (`remember_fact` / `search_memory`):** tabla SQLite `project_memories` con deduplicación por título; se inyecta de forma compacta únicamente en el turno inicial de cada nueva sesión (preservando el KV Prefix Cache).
  - **Previsualización Visual Web nativa (`render_preview`):** renderiza HTML locales o URLs `localhost` con Playwright o Edge/Chrome `--headless=new` nativo de Windows, recoge errores de consola/red y devuelve franjas visuales listas para inspección multimodal.
  - **Botón `Sesión fresca` (`POST /api/sessions/{id}/handoff`):** genera un relevo estructurado (objetivo, archivos tocados, decisiones y pendientes) y abre una sesión nueva con contexto 100 % limpio.

### 3. Multimodalidad ampliada (PDFs, Capturas 4K, Video y Voz local)
- **Soporte completo de PDFs en chat y visor (`pymupdf`):**
  - Arrastra o adjunta `.pdf`: el backend extrae texto por página (hasta `36,000` chars) y renderiza páginas clave en JPEG (`150 DPI`) para que Qwen4 lea tanto PDFs digitales como escaneados/diagramas; al hacer clic en un PDF del chat o explorador se abre el visor nativo embebido.
  - Aviso explícito en el chat si se suelta un formato no compatible en lugar de ignorarlo en silencio.
- **Franjas inteligentes en capturas verticales largas (`process_image_frames`):** las capturas altas (`>= 2:1`) se dividen automáticamente en franjas legibles traslapadas, y los adjuntos históricos quedan indexados bajo demanda (`inspect_image(attachment_id=...)`).
- **Dictado de voz 100 % local (`speech.py`):** transcripción en CPU con `faster-whisper` (`small` / `medium` / `large-v3-turbo`) y refinamiento opcional con Qwen4.

### 4. Rendimiento, KV Cache y Calibración Real
- **Preservación exacta del KV Prefix Cache, contexto dinámico (`131k`) y compactación en 2 niveles:**
  - Cada mensaje de usuario persiste su `context_note` inmutable en SQLite (`storage.py`), evitando re-evaluar turnos previos completos cuando cambias de archivo/línea en el editor (~98–99 % de acierto en caché dentro del turno).
  - **Sincronización dinámica de contexto (`llm_client.py`):** detecta en vivo el `max_context` real de Basalt (`131,072`) para no recortar `max_output_tokens` ni disparar compactaciones prematuras a `49k`, fijando el punto dulce de compactación en `81,920` tokens (`QWEN4_COMPACTION_MAX_TOKENS`) con resumen estructurado ampliado a `4,096` tokens y `session_id` aislado.
  - **Poda ligera Nivel 1 (sin coste LLM):** al cruzar el 70 % del umbral de compactación, recorta salidas antiguas y extensas de herramientas (`> 2,200` chars) preservando metadatos clave y congelando el corte para no invalidar el KV Cache en pasos posteriores (manteniendo intactas las 6 salidas más recientes y el registro original en SQLite).
- **Resúmenes compactos de diffs grandes al LLM:** `_build_diff_tool_result` envía `diff_summary` al modelo en ediciones `> 1200` chars sin perder el diff completo en SQLite/UI.
- **Gestor de Modelos GGUF (`model_manager.py`) + Modo `Solo Código`:**
  - Descubre shards en `C:\models`, busca/inspecciona e instala modelos desde Hugging Face con descarga HTTP Range paralela y activa modelos en caliente.
  - Incluye toggle **`Modo Solo Codigo (sin mmproj)`**, que libera `~900 MiB` VRAM, habilita `--cache-reuse 256` y baja `--n-cpu-moe` (`27 → 25` en `UD-Q6_K_XL`).
- **Calibración A/B verificada en `Ryzen 5 9600X + 64 GB DDR5 + RTX 5070 Ti 16 GB` (`UD-Q6_K_XL`, `ctx=65536`, `q8_0` KV):**

| Configuración probada | VRAM usada / libre | Prefill | Generación | Exactitud `edit_file` | Resultado |
|---|---:|---:|---:|---:|---|
| **Multimodal (`Con Visión`, por defecto)** (`t=6, ncmoe=27, temp=0.4`) | `14.6 GB / ~1.0–1.4 GB` | `871 tok/s` | `45–47 tok/s` | **`18/18 (100 %)`** vs `14/18` a `temp=0.6` | **Activo por defecto** |
| **Solo Código (`sin mmproj + cache-reuse 256`)** (`t=6, ncmoe=25, temp=0.4`) | `14.8 GB / 1.16 GB` | **`925 tok/s`** | **`49.1–50.7 tok/s`** | `100 %` | **Disponible en 1 clic** |
| `draft-dflash Q8_0` / `--threads-batch 12` | `15.7 GB / 244 MiB` | `839–866 tok/s` | `35.6–45.4 tok/s` | — | Descartado en A/B (peor rendimiento) |

- **Calibración A/B con Basalt `v0.9.0` (`Qwen4-35B-A3B-NVFP4.basalt`, `kv=int8`, `ple-io=ram`, `ctx=131072` elástico, RTX 5070 Ti 16 GB + Ryzen 5 9600X + 64 GB DDR5):**
  - En benchmark formal (`basalt-bench --seed 42`, `build e013a79b3a`, 300 W): **prefill `19,102 tok/s` (16K) / `17,121 tok/s` (64K)** y **decode `322.2 tok/s` (conv) · `730.9 tok/s` (struct) · `266.6 tok/s` (prose)** (`40.0 GiB` cargados en `8 s`, listo en `13 s`). En sesiones agénticas en vivo a 50–56K ctx: **prefill `15,000–16,100 tok/s`**, **decode `230–311 tok/s`** (`93–97 %` hit VRAM, `0.0 %` spill PCIe).
  - Con `scripts/start_basalt.ps1` se activa automáticamente el **perfil de expertos persistente** (`--expert-profile-save` en `data/basalt_profiles/`, para arrancar caliente tras reinicios o *Auto-Yield*), **caché de conversaciones en RAM** (`--conversation-cache-mib 2048`), cabecera de **afinidad de sesión** (`x-session-id` desde `llm_client.py`) y **`--pool-workers 10`** en Ryzen 6C/12T (manteniendo la reserva segura de `700 MiB` para evitar paginación WDDM):

| Configuración Basalt (`basalt-bench --seed 42`) | `tg conv` | `tg struct` | `tg prose` | Resultado |
|---|---:|---:|---:|---|
| `v0.8.0` Default (`vram-reserve=700`, `pool=5`) | `277.1 tok/s` | `723.1 tok/s` | — | Base anterior |
| `v0.8.0` (`vram-reserve=350`, `pool=5`) | `290.7 tok/s` | `535.6 tok/s` (`-26 %`) | — | Descartada (paginación WDDM) |
| `v0.8.0` (`vram-reserve=700`, `pool=10`) | `300.0 tok/s` (`+8.3 %`) | `717.4 tok/s` | — | Calibración SMT previa |
| **`v0.9.0` (`vram-reserve=700`, `pool=10`)** | **`322.2 tok/s` (`+7.4 %`)** | **`730.9 tok/s` (`+1.9 %`)** | **`266.6 tok/s`** | **Activo actual (ver [BASALT_RESULTADOS.md](benchmarks/BASALT_RESULTADOS.md))** |

### 5. Auto-Yield de GPU y Broker local (`gpu_yield.py` + `broker/`)
Permite lanzar **cualquier otro proyecto de IA local** (ComfyUI, PyTorch, Diffusers, Whisper, TTS, upscaling, etc.) desde el chat **sin cerrar el IDE ni modificar el otro proyecto**:
- **Detección en 3 niveles antes de `run_command`:** parámetro explícito `needs_gpu=true` (con timeout ampliado a `1800 s`), patrones de comando GPU (excluyendo `--help`, `--validate`, `--check`, `--status`, `pytest`, `git`) e **inspector estático rápido de scripts `.py`** (analiza imports y hasta 1 salto local buscando `torch`, `diffusers`, `ComfyClient`/`:8188`, `realesrgan`, etc.).
- **Cesión y restauración con verificación de hardware:**
  - En **Basalt**, llama a `POST /v1/unload` (libera VRAM y RAM manteniendo vivo el servidor en `:8080`) y al terminar llama a `POST /v1/load` (~10–20 s). En **`llama-server`**, detiene y relanza el proceso limpiamente.
  - Verifica VRAM real sin caché (NVML/`nvidia-smi`), consulta la cola `GET /queue` de ComfyUI (`:8188`) y llama a `POST /free` cuando termina para soltar modelos cacheados antes de recargar el LLM.
  - Si un comando sin `needs_gpu` falla con `CUDA out of memory`, devuelve `gpu_oom_hint` para reintentar automáticamente.
- **Control manual en la UI y API:** botón de 1 clic **`Liberar GPU` / `Cargar LLM`** en la barra superior (`/api/gpu/yield/status|release|restore`) e indicador en vivo (`GPU Libre`, `Esperando CUDA...`, `Recargando LLM...`).
- **Broker local (`127.0.0.1:8095`):** soporta tanto Basalt (`/v1/unload` + `/v1/load`) como `llama-server`, con endpoints atómicos `POST /gpu/yield` y `POST /gpu/restore` (ver [broker/README.md](broker/README.md)).

### 6. Radar automático de actualizaciones y nuevos modelos (`updates_radar.py`)
- Disponible en `GET /api/system/updates` (caché local de 24 h en `data/updates_radar_cache.json`) y dentro del **Gestor de Modelos** (*"Radar de actualizaciones"* con filtro *Solo compatibles* y botón *Buscar ahora*).
- Compara tu `basalt.exe --version` contra el último release de `jesdga95/basalt` en GitHub.
- Consulta los packs `.basalt` publicados por `jesdga` en Hugging Face, mide su tamaño real y los clasifica según tu VRAM/RAM detectadas (**Compatible**, **Justo**, **Requiere más RAM/VRAM**).
- Vigila el repositorio oficial de `Qwen` para avisar con un badge en la barra superior cuando aparezca una nueva generación (`Qwen4.5`, `Qwen5`, etc.) o una nueva versión de Basalt.

### 7. Modo Cliente Remoto (otra PC sin GPU) y Servidor LAN
Permite ejecutar el LLM únicamente en tu PC principal (con GPU) y trabajar de forma nativa sobre las carpetas, terminal y `git` de otra laptop o PC **sin GPU ni modelos de 34 GB**:
- **En la PC principal (servidor):** ejecuta **`Lanzar_Qwen4_Local.bat`** y pulsa **`L`** en el menú inicial (o dentro del panel) para activar el modo **Servidor LAN** sobre cualquier motor local (**Basalt Qwen 4**, **Basalt Muse 1.5** o **llama.cpp**), o arranca directo con `Lanzar_Qwen4_Local.bat Qwen4 LAN` / `Lanzar_Qwen4_Local.bat Muse LAN`. Genera automáticamente una API Key en `config/basalt_api_key.txt` (ignorada por Git) y expone el motor elegido en `0.0.0.0:8080`.
- **En la laptop remota (cliente):** clona el repo y ejecuta **`Lanzar_Cliente_Remoto.bat`** (o elige **`[4] Cliente remoto`** en `Lanzar_Qwen4_Local.bat`). Crea `backend\.venv` automáticamente si no existe, guarda la URL/clave en `config/remote_client.json` (ignorado por Git; pasa `-Reconfigure` para cambiarla) y arranca solo **Backend + Frontend** (sin LLM local, sin Broker, sin precargar Whisper y con *Auto-Yield* deshabilitado).
- **Acceso fuera de casa:** instala **Tailscale** en ambos equipos y usa la IP privada `100.x.y.z` sin abrir puertos en tu router. Para red local, abre el puerto `8080` si Windows Firewall lo bloquea:
  ```powershell
  New-NetFirewallRule -DisplayName 'Basalt LLM 8080' -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow
  ```

---

## Instalación rápida en Windows 11

### Requisitos previos
- **Windows 11** x64 con **Python 3.12+**, **`uv`**, **Node.js 20+**, **Git**, **GitHub CLI (`gh`)** y **`ffmpeg`** (solo necesario para procesar videos).
- **GPU NVIDIA CUDA** recomendada (calibrado en **RTX 5070 Ti 16 GB** con perfiles adaptables desde 8 GB hasta 16+ GB VRAM).

### 1. Clonar e instalar dependencias
```powershell
git clone https://github.com/marcosbofo100-hue/graviqwen4-local.git
Set-Location .\graviqwen4-local

# Dependencias del backend Python (FastAPI, PyMuPDF, faster-whisper, pywinpty, etc.)
uv sync --directory .\backend

# Dependencias del frontend React + Vite + xterm.js
Push-Location .\frontend; npm install; Pop-Location
```

### 2. Aprovisionar `ripgrep`, `llama.cpp` CUDA y modelo base (`Qwen4-35B-A3B`)
```powershell
.\scripts\setup_env.ps1
```
Este script automatiza la instalación de `ripgrep` (`winget`), la descarga de `llama.cpp` (`b12977` CUDA 13.5 x64 + `cudart`) en `C:\tools\llama.cpp` y la descarga inicial verificada de `Qwen4-35B-A3B` (`UD-IQ3_XXS`) + `mmproj-F16.gguf` en `C:\models\qwen4`. Luego puedes descargar variantes superiores como **`UD-Q4_K_M`** o **`UD-Q6_K_XL`** directamente desde la UI en el **Gestor de Modelos**.

*(Opcional) Crear acceso directo en el Escritorio:*
```powershell
.\scripts\create_shortcut.ps1
```

### 3. Arranque en 1 clic (`Lanzar_Qwen4_Local.bat`)
Haz doble clic en [Lanzar_Qwen4_Local.bat](Lanzar_Qwen4_Local.bat). El **Panel de Supervisión** unificado te permite elegir motor y modo de red antes de arrancar los 4 servicios (`LLM`, `Backend`, `Frontend` y `Broker`) en una sola ventana con pestañas conmutables (`1/2/3/4`):
- **Selector inicial claro y unificado:** pulsa `1` para **Qwen 4** (*Recomendado: veloz y con gran memoria*), `2` para **Muse Glimmer 1.5** (*Creativo y con muy buena redacción*), `3` para **Modo Compatible** (*llama.cpp / GGUF*), `4` para **Conectar a otra PC** (*Cliente remoto*), **`V`** para activar/desactivar **leer imágenes** (activado por defecto) o **`L`** para activar/desactivar **red local (`0.0.0.0:8080` + API Key)**; `Enter` acepta el recomendado.
- **Arranque directo por argumento:** `Lanzar_Qwen4_Local.bat Qwen4` (o `Basalt`), `Lanzar_Qwen4_Local.bat Muse`, `Lanzar_Qwen4_Local.bat Llama`, añadiendo `LAN` al final si quieres exponer el motor en red (p. ej. `Lanzar_Qwen4_Local.bat Qwen4 LAN` o `Lanzar_Qwen4_Local.bat Muse LAN`). Para laptops secundarias sin GPU sigue disponible `Lanzar_Cliente_Remoto.bat`.
- **Teclas `E`, `V` y `L` en el Panel:** `E` cambia en caliente entre los motores/modelos locales instalados (`Basalt Qwen4 → Basalt Muse 1.5 → llama.cpp`); `V` alterna imágenes ON/OFF (en Muse 1.5, apagar visión libera VRAM para ampliar el contexto a 48K–64K); `L` activa o desactiva el modo Servidor LAN en caliente.
- `scripts/start_llama.ps1` autodetecta el mejor `.gguf` disponible en `C:\models` si la ruta de `config/llama_profile.json` no existe en tu máquina.
- `scripts/start_frontend.ps1` instala `node_modules` automáticamente si faltan antes de iniciar Vite.
- `scripts/start_backend.ps1` limpia instancias previas colgadas en el puerto `8000` y levanta FastAPI + WebSockets con `uv run`.
- El navegador se abre solo en **`http://127.0.0.1:5173`** cuando el frontend responde.

> ¿Prefieres el estilo antiguo con 3 pestañas de Windows Terminal? Ejecuta `Lanzar_Qwen4_Local.bat Legacy`.

### 4. (Opcional) Motor Basalt para NVIDIA RTX 50 / Blackwell

**Basalt** es un motor de inferencia nativo optimizado para GPU Blackwell (Tensor Cores NVFP4 + drafter especulativo DFlash 2 + visión dinámica), que en pruebas locales ofrece un rendimiento varias veces superior al de `llama.cpp` en la serie RTX 50. Es **completamente opcional**: sin Basalt instalado, el proyecto arranca con `llama.cpp` sin ningún cambio.

Requisitos (a cuenta del usuario):
1. **GPU NVIDIA serie RTX 50 (Blackwell)**.
2. **`basalt.exe`** descargado de [jesdga95/basalt](https://github.com/jesdga95/basalt/releases) en `C:\basalt` (o define la variable de entorno `BASALT_DIR`).
3. **Pack de modelo `.basalt`** (p. ej. `Qwen4-35B-A3B-NVFP4.basalt` desde [Hugging Face](https://huggingface.co/jesdga/Qwen4-35B-A3B-Basalt)) en `C:\models\basalt`.

Con Basalt activo, la UI lo detecta automáticamente: la barra de telemetría muestra `Basalt · DFlash 2`, el Gestor de Modelos lista los packs `.basalt` locales y el selector de GGUF se bloquea con un aviso hasta que vuelvas a `llama.cpp` (tecla `E` en el Panel).

**Opciones extra de `scripts/start_basalt.ps1`:**
- `-IdleUnloadSeconds <N>` (o `BASALT_IDLE_UNLOAD_SECONDS`): descarga automáticamente VRAM/RAM tras *N* segundos de inactividad.
- `-AllowLan` / `-MaxRunning <N>` / `-ApiKeyFile <ruta>`: expone Basalt en red con autenticación.
- `-NoExpertProfileSave` / `-PoolWorkers <N>` / `-VramReserveMiB <N>` / `-ConversationCacheMiB <N>`: sobrescribe los defaults calibrados.
- **Large Pages (2 MB) en Windows (opcional):** para evitar `VirtualAlloc error 1314` en la tabla PLE de `10.73 GiB`, ejecuta una vez como Administrador y reinicia sesión/Windows:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\enable_large_pages.ps1
  ```
- **Compilar Basalt desde `main` (opcional, para nuevos modelos/STQ antes del release):** consulta [docs/COMPILAR_BASALT_WINDOWS.md](docs/COMPILAR_BASALT_WINDOWS.md) o ejecuta `powershell -ExecutionPolicy Bypass -File .\scripts\build_basalt_source.ps1`.

---

## Verificación y pruebas automáticas

```powershell
# Suite de pruebas unitarias e integración del backend y broker (sin necesidad de GPU activa)
backend\.venv\Scripts\python.exe -m pytest backend\tests broker\tests -k "not live_qwen4 and not ffmpeg"

# Prueba E2E real contra llama-server activo en 127.0.0.1:8080
$env:RUN_LIVE_QWEN4 = "1"; uv run --directory .\backend pytest .\backend\tests\test_e2e_live_qwen4.py -v -s

# Comprobación TypeScript y compilación de producción del frontend
Push-Location .\frontend; npx tsc --noEmit; if ($LASTEXITCODE -eq 0) { npm run build }; Pop-Location
```

---

## Estructura principal

```text
├── assets/                       # Icono .ico, banner WebP y capturas reales de la UI
├── backend/                      # API FastAPI, loop orquestador, Auto-Yield GPU, radar, PTY, PyMuPDF, Whisper, SQLite y tests
├── benchmarks/                   # Resultados calibrados y métricas JSON
├── broker/                       # Microservicio local (127.0.0.1:8095) para coordinar GPU/servicios con otros proyectos
├── config/                       # llama_profile.json (los secretos remote_client.json y basalt_api_key.txt están en .gitignore)
├── frontend/                     # Interfaz IDE en React 18 + Vite + TypeScript + xterm.js
├── memoria/                      # Diario técnico persistente del proyecto (AGENTS.md + diarios por ámbito)
├── scripts/                      # Aprovisionamiento CUDA/GGUF, lanzadores Basalt/llama.cpp/Remoto, compilación Basalt y SupervisorUI
├── Lanzar_Qwen4_Local.bat        # Lanzador unificado en 1 clic (Qwen 4 / Muse 1.5 / llama.cpp + visión + LAN)
├── Lanzar_Cliente_Remoto.bat     # Arranque ligero en otra PC sin GPU conectada al servidor LLM en LAN/Tailscale
└── LICENSE                       # Licencia MIT
```

## Créditos y Licencia

Distribuido bajo licencia **MIT** ([LICENSE](LICENSE)).
Basado originalmente en **[0utKast/graviqwen4-local](https://github.com/0utKast/graviqwen4-local)** ([Outkast Dispatch / videotutoriales.com](https://videotutoriales.com/)).
