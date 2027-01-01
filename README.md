# GraviQwen 4: Agente local (Fork Mejorado · Edición IDE)

![GraviQwen 4: Agente local](assets/graviqwen4_banner.webp)

Entorno de desarrollo agéntico multimodal **100 % local y sin coste por token**, con soporte multi-modelo sobre **[Basalt](https://github.com/jesdga95/basalt)** (motor nativo para NVIDIA RTX 50 / Blackwell con **Muse Glimmer 1.5 STQ**, **Qwen 4 35B-A3B NVFP4**, **Mistral 5 Nano 95B MXFP4** y autodetección de cualquier nuevo pack `.basalt`) y **`llama.cpp` CUDA** como respaldo universal en cualquier GPU/CPU. Incluye backend FastAPI + WebSocket, cabina IDE en React + TypeScript estilo Antigravity, vista previa web interactiva HTML/CSS/JS, control de GPU bajo demanda y **Modo Cliente Remoto** para trabajar desde otra PC sin GPU.

> **Fork comunitario:** Basado en el proyecto original de [0utKast/graviqwen4-local](https://github.com/0utKast/graviqwen4-local) ([Outkast Dispatch](https://videotutoriales.com/) · [Vídeo 4K original](https://youtu.be/FlAcvQ-Yep0)), evolucionado en este fork con una arquitectura completa estilo IDE (terminal nativa `xterm.js`, editor con diffs lado a lado, vista previa HTML interactiva, checkpoints por turno, orquestador con subagentes, soporte PDF/video/voz local, gestor de modelos `.basalt`/GGUF, modo sin carpeta con explorador temporal y optimizaciones reales de VRAM, KV Cache y sampling).

---

## Capturas de la interfaz

### Cabina IDE completa (Explorador, Editor con resaltado, Terminal nativa y Chat con Checklist en vivo)
![Cabina IDE GraviQwen 4](assets/ui_ide_workbench.jpg)

### Modo "Sin proyecto" con carpeta temporal automática por sesión (`TEMPORAL`)
![Modo Sin proyecto y carpeta temporal](assets/ui_scratch_mode.jpg)

### Gestor de Modelos locales (`.basalt` + GGUF / Hugging Face) y Radar de actualizaciones
![Gestor de Modelos](assets/ui_model_manager.jpg)

### Panel de Configuración (Políticas de comandos/diffs, Auto-Yield opcional y Dictado local con Whisper)
![Configuración avanzada y dictado Whisper](assets/ui_settings.jpg)

---

## Qué incluye este fork

### 1. Experiencia IDE y Chat estilo Antigravity / VS Code
- **Compositor de chat rediseñado (`ChatComposer`):** barra compacta de una sola fila con 3 popovers limpios (**`+` Agregar contexto** habilitado dinámicamente solo cuando el motor activo reporta soporte real de visión, **Modelo y razonamiento** y **Permisos locales / Modo**), plus comandos rápidos (`/btw` pregunta al margen sin ensuciar el KV cache, `/context`, `/compact`, `/grill-me`, `/learn`), botón **Bifurcar** y cola de mensajes en vivo.
- **Selector nativo de carpetas de Windows (`OpenProjectModal`):** botón *"Explorar en Windows…"* (diálogo nativo HiDPI del sistema operativo) y filtro rápido insensible a acentos sobre proyectos recientes.
- **Gestor de Memoria y Skills + aviso con botón *Deshacer* (`MemoryManagerModal` + `AutoLearnToast`):** botón de cerebro en la barra superior para administrar el **Perfil global**, la **Memoria del proyecto** y la biblioteca de **Skills auto-evolutivos** (candado para fijar, curador de inactivos y restauración de archivados).
- **Progreso limpio por hitos (`ChatPane`):** durante las tareas largas el agente reporta hitos breves en el checklist sin saturar el chat con bloques de texto intermedios antes de entregar el resultado final.
- **Vista previa web interactiva HTML/CSS/JS (`HtmlPreviewFrame`):** al generar páginas o múltiples alternativas de diseño web, se abren como pestaña interactiva renderizada dentro del IDE cargando sus hojas de estilo y scripts locales reales.
- **Editor central multi-pestaña (`EditorPane`):**
  - Resaltado sintáctico, pestañas de código, Markdown con vista previa, diffs y visor multimedia integrado (**imágenes, video, audio y visor nativo de PDF** con botón *Abrir externo*).
  - **Diff Lado a Lado o Unificado (`UnifiedDiffView`)**, atajos `Ctrl+S` (guardar), `Ctrl+F` / `Ctrl+G` / `Ctrl+H` (buscar/reemplazar en editor), `Alt+Z` (Word Wrap habilitado por defecto) y **`Ctrl+Shift+O`** (*Quick Open*).
  - **Búsqueda y reemplazo global (`Code Search`)** con `ripgrep` (mayúsculas, palabra completa, regex, globs incluir/excluir) y revelado automático en el árbol de archivos.
  - Persistencia por proyecto de pestañas abiertas, cursor/scroll, carpetas expandidas y opción para quitar proyectos de la lista de recientes.
- **Terminal nativa interactiva (`xterm.js` + `pywinpty`):**
  - Terminal PowerShell/CMD real embebida vía WebSocket (`/ws/terminal/{project_id}`) con redimensionado dinámico, reconexión y *backpressure* controlado en `pty_bridge.py`.
- **Modo "Sin proyecto" aislado por sesión:**
  - Chatea sin abrir ninguna carpeta local; cada sesión recibe su propio directorio temporal aislado `data/scratch_workspace/session_<id>`. En cuanto se crean archivos, el Explorador selecciona automáticamente la carpeta temporal (`TEMPORAL`).

### 2. Flujo agéntico, herramientas y seguridad
- **Modos `Plan`, `Ejecutar` y `Orquestador`:**
  - **`Plan`:** solo lectura + preguntas interactivas (`ask_question`) y artefactos `.qwen4/artifacts/*.md`.
  - **`Ejecutar`:** edición directa (`edit_file`, `write_file`, `delete_file`, `file_outline`, comandos y subagentes `readonly` para explorar sin ensuciar el contexto principal).
  - **`Orquestador`:** delega sub-tareas paralelas de lectura o edición (`run_subagent` con `mode='edit'`) antes de consolidar la solución.
- **Checkpoints y Rollback a cualquier mensaje (`checkpoints/restore`):**
  - Además de `Deshacer turno`, cualquier mensaje con cambios posteriores ofrece **`Checkpoint`** para revertir **`Solo archivos`** o **`Archivos + chat aquí`**.
- **Política inteligente de comandos (`command_guard.py`):**
  - Políticas `strict`, `smart` (*Estilo Antigravity*) y `workspace_auto` (**Turbo**, con cambio en vivo incluso a mitad de turno), prefijos permitidos persistentes y protección contra comandos que intentarían terminar los procesos del propio IDE.
- **Motor Antibucles de 4 capas y ventanas amplias (`agent_loop.py` + `tools.py`):**
  - Límite amplio de `max_iterations = 250`, lectura de archivos expandida a **`800` líneas** (`36,000` chars) por llamada, recuperación ante `finish_reason == "length"` y **4 capas antibucles** (duplicados de solo lectura, errores repetidos idénticos, oscilación `A→B→A` por SHA-1 y detector global de estancamiento `stall_detected`).
- **Aprendizaje Automático estilo Hermes (Memoria Dual + Skills Auto-Evolutivos + FTS5):**
  - **Memoria dual congelada (`memory_guard.py` + `storage.py`):** separa **Perfil global del usuario** (preferencias transversales que no sesgan lenguajes nuevos) de la **Memoria por proyecto**, con redacción automática de secretos/tokens y bloqueo de *prompt-injection*.
  - **Revisión silenciosa en segundo plano (`background_review.py`):** reutiliza el mismo prefijo congelado y `tools[]` (**paridad de KV Cache en Basalt**), cancelación instantánea al escribir un nuevo turno, diferimiento automático cuando la GPU está cedida (Auto-Yield/ComfyUI) y notificación flotante con botón **Deshacer** reversible.
  - **Skills auto-evolutivos y curador (`skill_manager.py`):** herramienta `skill_manage` (`list`/`view`/`create`/`patch`/`edit`) sobre `data/skills/` (globales) y `.agents/skills/` (proyecto) con *read-before-write* obligatorio, bloqueo por usuario (`locked`) y curador determinista (archiva inactivos `>= 30` días sin borrar).
  - **Memoria episódica FTS5 (`search_sessions`):** búsqueda full-text instantánea (0 coste LLM, ranking BM25) sobre todo el historial SQLite entre proyectos, con lectura por ventanas acotadas.
- **Harness de Calidad, Recetas de Verificación y Desborde de Logs:**
  - **Validación estática multi-lenguaje (`tools_diff.py`):** valida en `< 20 ms` sintaxis Python + `NameError` + imports relativos rotos, y delimitadores/bloques en **TS/JS/TSX/JSX, PowerShell (`.ps1`), CSS/SCSS, HTML y JSON**.
  - **Recetas automáticas de proyecto y guardia de pipelines PS 5.1 (`project_recipes.py`):** detecta manifiestos reales (`Python/uv/pytest`, `TS/Node` con `pnpm`/`bun`/`yarn`/`npm`, `C#/.NET`, `PHP/Composer`, `Rust`, `Go`, `CMake`) y evita que pipelines en PowerShell 5.1 (`pytest | Select-Object`) oculten fallos de `exit_code`.
  - **Desborde de logs largos (`.qwen4/tool_logs/`):** salidas extensas de `run_command` se guardan completas en disco (con poda automática) devolviendo inicio + fin + ruta exacta para inspección sin saturar el contexto.
  - **Compuerta de Auto-Verificación (*Verification Gate*) y Subagente Revisor Adversarial (`mode='review'`):** audita estrictamente los diffs del turno actual en contexto limpio cuando se activa **`Máx. calidad`**, mostrando la insignia de verificación al pie del turno.
  - **`edit_file` tolerante a indentación**, firmas completas en `file_outline`, **Previsualización Visual Headless (`render_preview`)**, detección dinámica de parámetros de sampling por modelo (`/props`) y botón **`Sesión fresca`** (`/handoff`).

### 3. Multimodalidad ampliada (PDFs, Capturas 4K, Video y Voz local)
- **Visión sincronizada con el motor en vivo:** el backend y la UI consultan el estado real de visión (`/health` en Basalt y `/props` en `llama-server`). Si arrancas con visión apagada (`V:OFF`), el botón de adjuntos se deshabilita con aviso y se omite la hidratación de imágenes para evitar errores `400`.
- **Soporte completo de PDFs (`pymupdf`):** extrae texto por página (hasta `36,000` chars) y renderiza páginas clave a JPEG (`150 DPI`), con visor nativo embebido al hacer clic.
- **Franjas inteligentes en capturas largas (`process_image_frames`)** e inspección bajo demanda de adjuntos históricos (`inspect_image`).
- **Dictado de voz 100 % local (`speech.py`):** transcripción en CPU con `faster-whisper` (`small` / `medium` / `large-v3-turbo`) y refinamiento opcional.

### 4. Motores locales, rendimiento y optimizaciones de hardware
El proyecto opera con **dos motores locales unificados** (**Basalt** como motor principal en RTX 50 / Blackwell y **`llama.cpp`** como respaldo compatible universal; se retiró el motor experimental ExLlamaV3/TabbyAPI tras consolidar el soporte nativo STQ en Basalt):

- **Modelos destacados en Basalt (unificados sobre `v0.12.0+` con perfiles independientes por modelo al alternar con `E`):**
  1. **`Muse Glimmer 1.5 30B` (`STQ 3.50bpw-Attn4.00-STQDrafter.basalt`, `14.47 GiB`, con fallback a `3.00bpw`) — Predeterminado recomendado:** 100 % residente en VRAM de 16 GB y **más preciso que el pack oficial `NVFP4` de Meta en los 6 dominios (`−28.2 %` KLD)**. Gracias al **STQ DFlash 2 drafter (`0.87 GiB`, `#5181`)** + `--kv-resident auto` + parche SWA `I8` en `kernels.hpp:58` (ver [docs/COMPILAR_BASALT_WINDOWS.md](docs/COMPILAR_BASALT_WINDOWS.md)), corre **`128K` en `INT8` (máxima fidelidad STQ)** por defecto o **`256K` en `NVFP4`** (tecla `K`), ambos 100 % en VRAM con `DFlash 2` (`D:ON`), `Visión` (`V:ON`) y **`1,528 MiB` libres**. Soporta adaptadores LoRA `.gguf` opcionales (ej. `Muse-Glimmer-1.5-30B-Hermes-Agent-LoRA.gguf`, toggle con tecla **`F`**) dejando `1,460 MiB` libres.
  2. **`Qwen 4 35B-A3B` (`NVFP4.basalt`, `32.02 GiB`):** uso general ultra rápido (`131K` elástico, `INT8`, `--ple-io ram`, perfil de expertos persistente `--expert-profile-save` y `--pool-workers 10` en Ryzen 6C/12T).
  3. **`Mistral 5 Nano 95B-A7B` (`MXFP4.basalt`, `55.15 GiB`):** máxima inteligencia y razonamiento (`KLD 0.006`), con `--kv fp8`, MTP `--spec 4`, `--pool-workers 10` y cálculo automático de `--resident-budget-gib` según la RAM libre en Windows 11.
  4. **Autodetección de packs `.basalt` nuevos:** cualquier archivo `.basalt` adicional colocado en `C:\models\basalt\` aparece automáticamente en el submenú `[M] Más modelos y motores` y arranca sin flags exclusivos de `qwen4exp`.
- **Caché KV persistente en SSD (`--conversation-cache-disk-mib 4096`) y Prefix Cache:**
  - `start_basalt.ps1` habilita caché de conversaciones en RAM (`2048 MiB`) y en SSD (`4096 MiB`) para conservar sesiones largas tras `Liberar GPU` (`/v1/unload` + `/v1/load`) o reinicios, junto con `frozen_system_prefix` inmutable (~98–99 % acierto de caché) y compactación en 2 niveles.
- **Offload reversible de apps de escritorio a la iGPU ([`scripts/set_igpu_apps.ps1`](scripts/set_igpu_apps.ps1)):**
  - Mueve navegador, WebView2, Teams, IDE y utilidades de escritorio a la GPU integrada (`GpuPreference=1;`) **sin tocar juegos ni el monitor principal en la RTX 5070 Ti** (`-DryRun` para inspeccionar, `-Revert` restaura desde `data/gpu_prefs_backup.json`). En pruebas reales recuperó **`+535 MiB` de VRAM libre** (`14,277 → 14,812 MiB`).

#### Referencia real medida en `RTX 5070 Ti 16 GB + Ryzen 5 9600X (6C/12T) + 64 GB DDR5 + Windows 11` (`--seed 42`)

| Motor / Modelo | Config óptima verificada | `pp16384` | `tg conv` | `tg struct` | `tg prose` | Contexto práctico |
|---|---|---:|---:|---:|---:|---|
| **Basalt `0896bbf` · Muse 1.5 `STQ 3.50bpw-STQDrafter`** (`14.47 GiB`) | `INT8` (`128K`) / `NVFP4` (`256K`), `spec=16`, `V:ON` | **`3,671 tok/s`** | `173 tok/s` | **`811 tok/s`** | `129 tok/s` | **`128K` `INT8` / `256K` `NVFP4`** (`1,528 MiB` libres) |
| **Basalt `71258ef` · Muse 1.5 `STQ 3.00bpw` + `Hermes-LoRA`** | `INT8` (`128K`), `spec=16`, `V:ON`, `--adapter` (tecla `F`) | **`3,666 tok/s`** | **`195 tok/s`** | **`851 tok/s`** | **`134 tok/s`** | **`128K` `INT8`** (`1,550 MiB` libres) |
| **Basalt `v0.11+` · Qwen 4 35B-A3B** (`NVFP4`) | `INT8`, `spec=8` (default), `pool=10`, `ple-io=ram` | `18,048–19,102 tok/s` | `314–322 tok/s` | **`771 tok/s`** | **`288 tok/s`** | `131K` (`0 %` spill SSD) |
| **Basalt `v0.11+` · Mistral 5 Nano** (`MXFP4`) | `FP8`, `spec=4` (MTP), `pool=10`, `budget` auto | `2,706 tok/s` | `54 tok/s` | `164 tok/s` | `66 tok/s` | `64K` *(mejor con `V:OFF`, `−3.1 GiB` RAM)* |
| **`llama.cpp` · Qwen 4 35B-A3B** (`UD-Q6_K_XL`, respaldo) | `q8_0`, `t=6`, `ncmoe=27` (o `25` Solo Código) | `871–925 tok/s` | `45–50.7 tok/s` | — | — | `64K` (`100 %` exactitud `edit_file`) |

> Detalle completo de todas las pruebas A/B (incluyendo `v0.12.0+` y `Hermes-Agent-LoRA`) en [benchmarks/BASALT_RESULTADOS.md](benchmarks/BASALT_RESULTADOS.md).

### 5. Control de GPU, Broker local y Auto-Yield (0 % falsos positivos) (`gpu_yield.py` + `broker/`)
- **Control manual en 1 clic (activo siempre):** botón **`Liberar GPU` / `Cargar LLM`** en la barra superior (`/api/gpu/yield/status|release|restore`) para ceder VRAM/RAM antes de correr ComfyUI, PyTorch, Diffusers o juegos, usando `POST /v1/unload` + `POST /v1/load` en Basalt (conservando el KV Cache en SSD) o reinicio limpio en `llama-server`.
- **Auto-Yield automático (0 % falsos positivos, opcional en Configuración):** rediseñado sin heurísticas por nombre de script — solo descarga la GPU ante un **error real de CUDA OOM** (reintentando el comando automáticamente) o cuando detecta **trabajos activos en la cola de ComfyUI** (`http://127.0.0.1:8188/queue`). Usa **Restauración Perezosa (*Lazy Restore*)** (solo recarga el LLM al volver a chatear, liberando primero ComfyUI con `POST /free`) para evitar ciclos innecesarios de carga/descarga.
- **Broker local (`127.0.0.1:8095`):** microservicio atómico (`POST /gpu/yield` y `POST /gpu/restore`) para coordinar la GPU con proyectos externos (ver [broker/README.md](broker/README.md)).

### 6. Radar automático de actualizaciones y nuevos modelos (`updates_radar.py`)
- Disponible en `GET /api/system/updates` (caché de 24 h en `data/updates_radar_cache.json`) y en el **Gestor de Modelos** (*"Radar de actualizaciones"* con filtro *Solo compatibles* y botón *Buscar ahora*).
- Compara `basalt.exe --version` contra el último release de `jesdga95/basalt` (con actualizador automático seguro en `basalt_updater.py`), inspecciona los packs `.basalt` de `jesdga` en Hugging Face clasificándolos según tu VRAM/RAM y vigila nuevas generaciones de modelos.

### 7. Modo Cliente Remoto (otra PC sin GPU) y Servidor LAN
- **En la PC principal (servidor):** abre **`Lanzar_Qwen4_Local.bat`** y pulsa **`L`** en la portada o en el panel para activar **Servidor LAN** (`0.0.0.0:8080` + API Key automática en `config/basalt_api_key.txt`, ignorada por Git), o lanza directo con `Lanzar_Qwen4_Local.bat Muse LAN`, `Qwen4 LAN`, `Mistral LAN` o `Llama LAN`.
- **En la laptop remota (cliente):** ejecuta **`Lanzar_Cliente_Remoto.bat`** (o elige **`[C] Conectar a otra PC`** en `Lanzar_Qwen4_Local.bat`). Aprovisiona `backend\.venv` automáticamente, guarda la conexión en `config/remote_client.json` (ignorado por Git; pasa `-Reconfigure` para cambiarla) y levanta solo **Backend + Frontend**.
- **Acceso fuera de casa:** usa **Tailscale** (`100.x.y.z`) sin abrir puertos. En red local, si Windows Firewall bloquea `:8080`:
  ```powershell
  New-NetFirewallRule -DisplayName 'Basalt LLM 8080' -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow
  ```

---

## Instalación rápida en Windows 11

### Requisitos previos
- **Windows 11** x64 con **Python 3.12+**, **`uv`**, **Node.js 20+**, **Git**, **GitHub CLI (`gh`)** y **`ffmpeg`** (opcional, solo para videos).
- **GPU NVIDIA CUDA** recomendada (calibrado en **RTX 5070 Ti 16 GB**; compatible con perfiles desde 8 GB hasta 16+ GB VRAM).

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
Instala `ripgrep`, `llama.cpp` CUDA en `C:\tools\llama.cpp` y descarga el modelo GGUF inicial + `mmproj-F16.gguf` en `C:\models\qwen4`. Luego puedes gestionar variantes GGUF o packs `.basalt` desde la UI o en `C:\models\basalt`.

*(Opcional) Crear acceso directo en el Escritorio:*
```powershell
.\scripts\create_shortcut.ps1
```

### 3. Arranque en 1 clic (`Lanzar_Qwen4_Local.bat`)
Haz doble clic en [Lanzar_Qwen4_Local.bat](Lanzar_Qwen4_Local.bat) para abrir el **Panel de Supervisión** unificado (`LLM`, `Backend`, `Frontend` y `Broker` en una sola ventana con pestañas `1/2/3/4`):

- **Portada limpia con badges de motor (`[Basalt]` / `[llama.cpp]`):**
  - **`[1] Muse Glimmer 1.5 [Basalt]`** *(Recomendado · `Enter` en RTX 50)* — Código, 100 % en VRAM (`128K INT8` / `256K NVFP4`).
  - **`[2] Qwen 4 (35B-A3B) [Basalt]`** — Uso general ultra rápido (`131K, INT8`).
  - **`[3] Mistral 5 Nano (95B) [Basalt]`** — Razonamiento profundo (`64K, FP8`).
  - **`[M] Más modelos y motores`:** muestra `Qwen 4 (GGUF) [llama.cpp]` y **detecta automáticamente cualquier `.basalt` nuevo** en `C:\models\basalt\`, con navegación por flechas `↑/↓`, paginado `PgUp/PgDn` y filtro de motor con `Tab`.
  - **`[C] Conectar a otra PC`** *(Cliente remoto)* y **`[O] Opciones avanzadas`** (ayuda interactiva de `V`, `D`, `K`, `F`, `L`, que también funcionan como atajos directos en portada).
- **Arranque directo por argumento:**
  - `Lanzar_Qwen4_Local.bat Muse [LAN]` · `Qwen4 [LAN]` *(o `Basalt`)* · `Mistral [LAN]` · `Llama [LAN]` · `Remoto [-Reconfigure]` · `Legacy`.
  - Para laptops sin GPU sigue disponible [Lanzar_Cliente_Remoto.bat](Lanzar_Cliente_Remoto.bat).
- **Teclas en vivo dentro del Panel:**
  - **`E`**: alterna entre los motores/modelos locales instalados conservando el perfil óptimo de cada uno.
  - **`V`**: alterna visión ON/OFF al vuelo (muestra estado real de `/health` y aviso `auto-OFF` si hubo recorte por VRAM).
  - **`D`**: alterna el drafter especulativo (`DFlash 2` / `MTP`, `--spec 0` libera `1.74 GiB` en Muse para llegar a `256K–393K`).
  - **`K`**: alterna formato de caché KV (`INT8 128K ↔ NVFP4 256K` en Muse/Qwen; `FP8 ↔ INT8` en Mistral 5).
  - **`F`**: activa/desactiva adaptador LoRA `.gguf` detectado en `C:\models\basalt\adapters\` (ej. `Hermes-Agent-LoRA` en Muse, apagado por defecto).
  - **`L`**: activa/desactiva el modo Servidor LAN (`0.0.0.0:8080` + API Key).
- El navegador se abre automáticamente en **`http://127.0.0.1:5173`** en cuanto el frontend está listo.

### 4. (Opcional) Motor Basalt para NVIDIA RTX 50 / Blackwell
1. **GPU NVIDIA serie RTX 50 (`sm_120`).**
2. **`basalt.exe`** descargado de [jesdga95/basalt](https://github.com/jesdga95/basalt/releases) en `C:\basalt` (o compílalo desde `main` con `scripts\build_basalt_source.ps1`; guía paso a paso + parche SWA `I8` en [docs/COMPILAR_BASALT_WINDOWS.md](docs/COMPILAR_BASALT_WINDOWS.md)).
3. **Packs `.basalt`** en `C:\models\basalt\` (p. ej. `Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt`, `Qwen4-35B-A3B-NVFP4.basalt`, `Mistral-5-Nano-Preview-MXFP4.basalt` o cualquier pack futuro).

**Utilidades opcionales de optimización en Windows 11:**
- **Liberar VRAM moviendo apps de escritorio a la iGPU:**
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\set_igpu_apps.ps1 -DryRun
  powershell -ExecutionPolicy Bypass -File .\scripts\set_igpu_apps.ps1          # aplicar (-Revert para deshacer)
  ```
- **Large Pages (2 MB) para la tabla PLE de Qwen 4 (como Administrador):**
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\enable_large_pages.ps1
  ```

---

## Verificación y pruebas automáticas

```powershell
# Suite de pruebas unitarias e integración del backend y broker (sin necesidad de GPU activa)
backend\.venv\Scripts\python.exe -m pytest backend\tests broker\tests -k "not live_qwen4 and not ffmpeg"

# Prueba E2E real contra el servidor LLM activo en 127.0.0.1:8080
$env:RUN_LIVE_QWEN4 = "1"; uv run --directory .\backend pytest .\backend\tests\test_e2e_live_qwen4.py -v -s

# Comprobación TypeScript y compilación de producción del frontend
Push-Location .\frontend; npx tsc --noEmit; if ($LASTEXITCODE -eq 0) { npm run build }; Pop-Location
```

---

## Estructura principal

```text
├── assets/                       # Icono .ico, banner WebP y capturas reales de la UI
├── backend/                      # API FastAPI, loop agéntico, control GPU, radar, PTY, PyMuPDF, Whisper, SQLite y tests
├── benchmarks/                   # Resultados calibrados de Basalt (Qwen 4, Muse 1.5 STQ, Mistral 5 Nano y v0.11.0)
├── broker/                       # Microservicio local (127.0.0.1:8095) para coordinar GPU/servicios con otros proyectos
├── config/                       # llama_profile.json y ui_settings.json (los secretos están en .gitignore)
├── docs/                         # Guía de compilación de Basalt en Windows 11 y parche SWA I8 (COMPILAR_BASALT_WINDOWS.md)
├── frontend/                     # Interfaz IDE en React 18 + Vite + TypeScript + xterm.js + HtmlPreviewFrame
├── memoria/                      # Memoria técnica persistente del proyecto (AGENTS.md + diarios por ámbito)
├── scripts/                      # Setup CUDA/GGUF, lanzadores Basalt/llama/Remoto, build Basalt, iGPU offload y SupervisorUI
├── Lanzar_Qwen4_Local.bat        # Lanzador unificado (Muse / Qwen 4 / Mistral 5 / auto-.basalt / llama.cpp + V/D/K/L)
├── Lanzar_Cliente_Remoto.bat     # Arranque ligero en otra PC sin GPU conectada al servidor LLM en LAN/Tailscale
└── LICENSE                       # Licencia MIT
```

## Créditos y Licencia

Distribuido bajo licencia **MIT** ([LICENSE](LICENSE)).
Basado originalmente en **[0utKast/graviqwen4-local](https://github.com/0utKast/graviqwen4-local)** ([Outkast Dispatch / videotutoriales.com](https://videotutoriales.com/)).
