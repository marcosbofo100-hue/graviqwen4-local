# Qwen4 Resource Broker

Microservicio local (FastAPI) que expone el estado y el control de los servicios
de **Qwen4 Local Antigravity** para que **otros proyectos de la misma máquina**
(p. ej. *CanalInfantil*) puedan interactuar sin acoplarse al backend principal.

- **URL:** `http://127.0.0.1:8095` (solo loopback, sin autenticación)
- **Dependencias:** las del venv del backend (`fastapi`, `uvicorn`, `psutil`, `httpx`)
- **Arranque:** `powershell -ExecutionPolicy Bypass -File scripts\start_broker.ps1`

## Casos de uso (CanalInfantil)

1. **Antes de un proceso pesado** (render de vídeo, ComfyUI, etc.):
   consultar `GET /status` y, si hace falta, `POST /services/llama-server/stop`
   para liberar VRAM/RAM, y `POST /lock` para reservar el workspace.
2. **Al terminar:** `DELETE /lock?owner=canal-infantil` y
   `POST /services/llama-server/start` para devolver la IA al proyecto principal.

## Endpoints

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/health` | Salud del propio broker |
| GET | `/status` | Estado de todos los servicios + RAM/VRAM + lock activo |
| GET | `/services` | Lista de servicios con estado |
| GET | `/services/{name}` | Estado de un servicio (`llama-server` \| `backend`) |
| POST | `/services/{name}/stop` | Detiene el servicio (verifica CommandLine, nunca mata por nombre) |
| POST | `/services/{name}/start` | Arranca el servicio (llama-server desde `config/llama_profile.json`) |
| POST | `/services/{name}/restart` | Stop + start |
| POST | `/lock` | Adquiere/renueva el lock: `{"owner": "canal-infantil", "ttl_seconds": 600}` |
| GET | `/lock` | Lock actual (o `{"locked": false}`) |
| DELETE | `/lock?owner=X` | Libera el lock (solo si `owner` coincide) |

### Estados de servicio

`stopped` · `starting` (cargando modelo, < 120 s desde el arranque) ·
`ready` (saludable) · `busy` (generando respuesta) · `error` (proceso vivo
pero health sin respuesta > 120 s).

### Códigos de error

- `404` servicio o nombre desconocido
- `409` conflicto: servicio ya en ejecución al arrancar, o lock en manos de otro owner
- `422` payload inválido (owner vacío, TTL fuera de rango)

## Ejemplos (PowerShell)

```powershell
# Estado completo
Invoke-RestMethod http://127.0.0.1:8095/status | ConvertTo-Json -Depth 5

# Liberar VRAM: parar la inferencia local
Invoke-RestMethod -Method Post http://127.0.0.1:8095/services/llama-server/stop

# Reservar recursos durante 10 minutos
Invoke-RestMethod -Method Post -ContentType "application/json" `
  -Body '{"owner":"canal-infantil","ttl_seconds":600}' http://127.0.0.1:8095/lock

# Al terminar: liberar lock y reactivar la IA
Invoke-RestMethod -Method Delete "http://127.0.0.1:8095/lock?owner=canal-infantil"
Invoke-RestMethod -Method Post http://127.0.0.1:8095/services/llama-server/start
```

## Seguridad

- Bind exclusivo a `127.0.0.1`: solo procesos locales pueden llamarlo.
- La detención de procesos **siempre verifica el CommandLine** completo
  (`llama-server ... --port 8080`, `app.main:app`/`uvicorn`) antes de enviar
  señal; nunca se mata por nombre de proceso.
- El lock persiste en `data/broker_lock.json` y expira solo (TTL máx. 1 h);
  el owner debe renovarlo con `POST /lock` si el proceso alarga.

## Notas

- Parar `backend` desde el broker detiene el orquestador principal (libera su
  RAM, incluido Whisper). `POST /services/backend/start` lo relanza con
  `scripts/start_backend.ps1 -NoReload` (log en `data/backend_broker.log`).
- El arrastre de `llama-server` replica `model_manager.activate_model` /
  `scripts/start_llama.ps1` leyendo el perfil calibrado; el log queda en
  `data/llama_server.log`.
- Tests: `backend\.venv\Scripts\python.exe -m pytest broker\tests -q`