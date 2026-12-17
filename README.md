# GraviQwen 4: Agente local (Fork Mejorado · Edición IDE)

![GraviQwen 4: Agente local](assets/graviqwen4_banner.webp)

Entorno de desarrollo agéntico multimodal **100 % local y sin coste por token**, impulsado por **`Qwen4-35B-A3B` (`UD-Q6_K_XL` / `UD-Q4_K_M` / `UD-IQ3_XXS` + `mmproj-F16.gguf`)** sobre `llama.cpp` CUDA en Windows 11, con backend FastAPI + WebSocket y cabina IDE completa en React + TypeScript.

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
  - Tarjetas colapsables de pasos (`TaskStepsCard`), resúmenes de archivos modificados (`TaskSummaryCard`), auto-continuación transparente cuando la salida alcanza `finish_reason == "length"`, reintentos ante `503`/conexión inicial y aislamiento por `session_id` al cancelar ejecuciones.

### 3. Multimodalidad ampliada (PDFs, Capturas 4K, Video y Voz local)
- **Soporte completo de PDFs en chat y visor (`pymupdf`):**
  - Arrastra o adjunta `.pdf`: el backend extrae texto por página (hasta `36,000` chars) y renderiza páginas clave en JPEG (`150 DPI`) para que Qwen4 lea tanto PDFs digitales como escaneados/diagramas; al hacer clic en un PDF del chat o explorador se abre el visor nativo embebido.
  - Aviso explícito en el chat si se suelta un formato no compatible en lugar de ignorarlo en silencio.
- **Franjas inteligentes en capturas verticales largas (`process_image_frames`):** las capturas altas (`>= 2:1`) se dividen automáticamente en franjas legibles traslapadas, y los adjuntos históricos quedan indexados bajo demanda (`inspect_image(attachment_id=...)`).
- **Dictado de voz 100 % local (`speech.py`):** transcripción en CPU con `faster-whisper` (`small` / `medium` / `large-v3-turbo`) y refinamiento opcional con Qwen4.

### 4. Rendimiento, KV Cache y Calibración Real
- **Preservación exacta del KV Prefix Cache entre turnos:** cada mensaje de usuario persiste su `context_note` inmutable en SQLite (`storage.py`), evitando re-evaluar turnos previos completos cuando cambias de archivo/línea en el editor (en pruebas A/B redujo la re-evaluación del Turno 2 de `580` tokens / `1403 ms` a `101` tokens / `704 ms` con `8,583` tokens en caché).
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
Haz doble clic en [Lanzar_Qwen4_Local.bat](Lanzar_Qwen4_Local.bat). El **Panel de Supervisión** te pregunta qué motor LLM quieres usar (con sugerencia automática según tu GPU) y lanza los 3 servicios en una sola ventana con pestañas conmutables:
- **Selector de motor inicial:** pulsa `1` para **Basalt** (RTX 50 / Blackwell) o `2` para **llama.cpp** (cualquier GPU/CPU); `Enter` acepta el recomendado. También puedes saltarte el menú: `Lanzar_Qwen4_Local.bat Basalt`, `Lanzar_Qwen4_Local.bat Llama`.
- **Tecla `E` en el Panel:** cambia en caliente entre Basalt y llama.cpp sin reiniciar backend ni frontend.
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

---

## Verificación y pruebas automáticas

```powershell
# Suite de pruebas unitarias e integración del backend (sin necesidad de GPU activa)
backend\.venv\Scripts\python.exe -m pytest backend\tests -k "not live_qwen4 and not ffmpeg"

# Prueba E2E real contra llama-server activo en 127.0.0.1:8080
$env:RUN_LIVE_QWEN4 = "1"; uv run --directory .\backend pytest .\backend\tests\test_e2e_live_qwen4.py -v -s

# Comprobación TypeScript y compilación de producción del frontend
Push-Location .\frontend; npx tsc --noEmit; if ($LASTEXITCODE -eq 0) { npm run build }; Pop-Location
```

---

## Estructura principal

```text
├── assets/                   # Icono .ico, banner WebP y capturas reales de la UI
├── backend/                  # API FastAPI, loop orquestador, PTY, guardas, PyMuPDF, Whisper, SQLite y tests
├── benchmarks/               # Resultados calibrados y métricas JSON
├── config/                   # Perfil llama_profile.json (configuración local del servidor LLM)
├── frontend/                 # Interfaz IDE en React 18 + Vite + TypeScript + xterm.js
├── memoria/                  # Diario técnico persistente del proyecto (AGENTS.md + diarios por ámbito)
├── scripts/                  # Aprovisionamiento CUDA/GGUF, lanzadores portables y acceso directo
├── Lanzar_Qwen4_Local.bat    # Arranque en 1 clic (Windows Terminal + navegador)
└── LICENSE                   # Licencia MIT
```

## Créditos y Licencia

Distribuido bajo licencia **MIT** ([LICENSE](LICENSE)).
Basado originalmente en **[0utKast/graviqwen4-local](https://github.com/0utKast/graviqwen4-local)** ([Outkast Dispatch / videotutoriales.com](https://videotutoriales.com/)).
