# Informe de Auditoría de Seguridad — GraviQwen4 Local

**Fecha:** 17 de diciembre de 2026  
**Alcance:** Backend Python (`backend/app/`), Frontend React (`frontend/src/`), dependencias (`pyproject.toml`, `package.json`)

---

## Resumen Ejecutivo

El proyecto **no contiene malware, backdoors ni código malicioso intencional**. Las únicas conexiones de red salientes son:

1. **Verificación de actualizaciones** (GitHub + Hugging Face) al iniciar la app — automática, sin datos personales.
2. **Descarga de modelos** desde Hugging Face — solo cuando el usuario pulsa "Instalar".

No hay envío de telemetría, datos de uso, hardware, ni información del proyecto a servicios externos sin intervención del usuario.

---

## Hallazgos Detallados

### 1. Conexiones de Red Salientes

#### 1.1 Radar de Actualizaciones (Automático al Iniciar)

**Ubicación:**
- `backend/app/updates_radar.py` L28-30, L197-260
- `frontend/src/App.tsx` L763-777

**Comportamiento:**
- Al cargar la UI, el frontend llama `api.getSystemUpdates(false)` automáticamente.
- El backend consulta:
  - `https://api.github.com/repos/jesdga95/basalt/releases/latest`
  - `https://huggingface.co/api/models?author=jesdga&...`
  - `https://huggingface.co/api/models?author=Qwen&...`

**Datos enviados:**
- Solo `User-Agent: graviqwen4-local-radar/1.0` y `Accept: application/json`.
- **No se envía** información del hardware (VRAM, RAM), rutas de archivos, ni datos del proyecto.
- El hardware se consulta localmente (`psutil.virtual_memory()`, `query_gpu_vram_realtime()`) pero **no se transmite**.

**Caché:** 24 horas en `data/updates_radar_cache.json` (L27, L204-216).

**Riesgo:** Bajo. Es una verificación de actualizaciones estándar, similar a lo que hacen muchos software. No hay envío de datos sensibles.

**Recomendación:** Si prefieres desactivar esto, comenta la llamada en `App.tsx` L766-777 o bloquea las URLs en `updates_radar.py` L28-30.

---

#### 1.2 Descarga de Modelos desde Hugging Face

**Ubicación:**
- `backend/app/model_manager.py` L620-700 (`_download_job`)

**Comportamiento:**
- Solo se activa cuando el usuario pulsa "Instalar" en el modal de gestión de modelos.
- Descarga archivos `.gguf` o `.basalt` desde `https://huggingface.co/{repo}/resolve/main/{path}`.
- Usa descargas paralelas con reanudación (Range requests) y verificación de tamaño.

**Datos enviados:** Ninguno (solo GET requests estándar).

**Riesgo:** Bajo. El usuario controla explícitamente qué descargar y desde qué repositorio.

---

### 2. Ejecución de Comandos y Confinamiento

#### 2.1 Ejecución de PowerShell

**Ubicación:**
- `backend/app/tools_exec.py` L46-100 (`execute_powershell_command`)

**Confinamiento:**
- Usa `resolve_safe_path()` (`workspace.py` L40-60) que:
  - Bloquea rutas absolutas fuera del proyecto.
  - Detecta path traversal (`../`).
  - Verifica symlinks/junctions que apunten fuera del workspace.
- Ejecuta con `CREATE_NEW_PROCESS_GROUP` y limpia el entorno (`_clean_child_env()` L24-43) para no contaminar el PATH del usuario.

**Clasificación de riesgo:**
- `command_guard.py` L16-24 define niveles: `safe_readonly`, `workspace_check`, `allowlisted`, `sensitive`, `destructive`, `outside_project`, `system_global`.
- Comandos destructivos o fuera del proyecto requieren aprobación del usuario.

**Riesgo:** Bajo. El confinamiento es robusto y hay capas de validación.

---

### 3. Patrones de Código Sospechoso

**Búsquedas realizadas:**
- `eval(`, `exec(`, `pickle`, `marshal`, `base64.b64decode` → **No encontrados** en código de aplicación (solo `base64.b64encode` para imágenes en `multimodal.py`).
- Ofuscación, codificación personalizada, URLs cortas → **No encontrados**.
- Llamadas a APIs de telemetría (Sentry, Google Analytics, etc.) → **No encontrados**.

**Conclusión:** No hay código malicioso oculto ni backdoors.

---

### 4. Dependencias

#### 4.1 Backend (`pyproject.toml`)

```toml
fastapi>=0.115
uvicorn[standard]>=0.32
httpx>=0.27
pydantic>=2.7
psutil>=6.0
pillow>=10.4
pymupdf>=1.25
python-multipart>=0.0.12
faster-whisper>=1.2.1
av>=12,<17
nvidia-ml-py>=13.620.70
pywinpty>=2.0
```

**Análisis:** Todas son librerías legítimas y ampliamente usadas. Ninguna es conocida por vulnerabilidades críticas o comportamiento malicioso.

#### 4.2 Frontend (`package.json`)

```json
{
  "@xterm/addon-fit": "^0.11.0",
  "@xterm/addon-search": "^0.16.0",
  "@xterm/addon-web-links": "^0.12.0",
  "@xterm/xterm": "^6.0.0",
  "lucide-react": "^0.469.0",
  "react": "^18.3.1",
  "react-dom": "^18.3.1",
  "react-markdown": "^9.0.1",
  "remark-gfm": "^4.0.0"
}
```

**Análisis:** Dependencias estándar de React. Ninguna es sospechosa.

---

### 5. Configuración de Red y CORS

#### 5.1 CORS (`main.py` L93-104)

```python
allow_origins=[
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:3000",
    "http://localhost:3000",
]
```

**Análisis:** Restringido a localhost. No permite acceso desde dominios externos.

#### 5.2 Binding del Servidor

**Ubicación:**
- `backend/app/config.py` L155-162

**Comportamiento:**
- El backend escucha en `127.0.0.1` por defecto.
- Solo se expone a la red local si el usuario configura explícitamente un host diferente en el perfil de llama-server.

**Riesgo:** Bajo. Por defecto es local-only.

---

### 6. Almacenamiento Local

**Ubicación:**
- Base de datos SQLite: `data/agent.sqlite`
- Adjuntos: `uploads/`
- Caché de radar: `data/updates_radar_cache.json`

**Análisis:** Todo se guarda localmente. No hay sincronización en la nube ni envío de datos a servicios externos.

---

## Riesgos Identificados y Recomendaciones

| Riesgo | Severidad | Recomendación |
|--------|-----------|---------------|
| Verificación automática de actualizaciones al iniciar | Baja | Si prefieres control total, desactiva la llamada en `App.tsx` L766-777 o bloquea las URLs en `updates_radar.py` L28-30. |
| Descarga de modelos desde Hugging Face | Baja | El usuario controla explícitamente qué instalar. Asegúrate de confiar en los repositorios que usas. |
| Ejecución de comandos PowerShell | Baja | El confinamiento es robusto (`resolve_safe_path`, `command_guard`). Mantén las políticas de aprobación activas. |
| Dependencias de terceros | Muy baja | Todas son librerías legítimas. Mantén actualizadas las versiones para parches de seguridad. |

---

## Conclusión

**El proyecto es seguro.** No hay malware, backdoors, ni envío de datos a la nube sin tu permiso. Las únicas conexiones salientes son:

1. Verificación de actualizaciones (automática, sin datos personales).
2. Descarga de modelos (solo cuando tú lo inicias explícitamente).

Si prefieres una configuración 100% offline, puedes desactivar el radar de actualizaciones comentando la llamada en `App.tsx` L766-777 o bloqueando las URLs en `updates_radar.py`.

**No se encontró ningún virus, troyano, ni código malicioso en el repositorio.**