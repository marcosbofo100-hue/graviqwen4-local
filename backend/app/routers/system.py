"""Routers de salud, telemetria, modelos, ajustes UI y sistema."""

from __future__ import annotations

import asyncio
import ctypes
import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from ..config import load_llama_profile, load_ui_settings, save_ui_settings
from ..diagnostics import build_diagnostics_zip_bytes
from ..memory_guard import detect_memory_threat, normalize_memory_category, sanitize_memory_text
from ..model_manager import (
    CURATED_HF_CATALOG,
    discover_basalt_packs,
    discover_local_models,
    inspect_hf_repo,
    search_hf_models,
)
from ..models import (
    MemoryUndoIn,
    MemoryUpsertIn,
    ModelActivateIn,
    ModelDeleteIn,
    ModelInspectIn,
    ModelInstallIn,
    PickFolderIn,
    SkillLockIn,
    SkillUpsertIn,
    UiSettingsIn,
)
from ..skill_manager import (
    delete_skill,
    list_skills,
    restore_archived_skill,
    run_skill_curator,
    set_skill_lock,
    undo_skill_change,
    upsert_skill,
)
from ..basalt_updater import BasaltUpdater
from ..telemetry import collect_telemetry
from ..updates_radar import get_updates_radar
from .deps import AppState

_NATIVE_PICKER_SCRIPT = """
import ctypes, json, os, sys
if os.name == "nt":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
import tkinter as tk
from tkinter import filedialog

initial = sys.argv[1] if len(sys.argv) > 1 else ""
root = tk.Tk()
root.withdraw()
try:
    root.attributes("-topmost", True)
except Exception:
    pass
root.update_idletasks()
try:
    root.lift()
    root.focus_force()
except Exception:
    pass
opts = {"title": "Seleccionar carpeta de proyecto", "mustexist": True}
if initial and os.path.isdir(initial):
    opts["initialdir"] = initial
selected = filedialog.askdirectory(parent=root, **opts)
try:
    root.destroy()
except Exception:
    pass
sys.stdout.write(json.dumps({"path": selected or ""}, ensure_ascii=False))
""".strip()

_folder_picker_lock = asyncio.Lock()


def _resolve_windows_known_folder(csidl: int, fallback: Path) -> Path:
    """Resuelve carpetas conocidas de Windows (p. ej. Documentos redirigidos a otro disco)."""
    if os.name == "nt":
        try:
            buf = ctypes.create_unicode_buffer(260)
            hr = ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf)
            if hr == 0 and buf.value:
                candidate = Path(buf.value)
                if candidate.exists() and candidate.is_dir():
                    return candidate.resolve()
        except Exception:
            pass
    return fallback


def _default_browse_dir() -> Path:
    home_dir = Path.home()
    docs = _resolve_windows_known_folder(5, home_dir / "Documents")
    if docs.exists() and docs.is_dir():
        return docs.resolve()
    return home_dir.resolve()


def _is_local_request(request: Request) -> bool:
    host = (request.client.host if request.client else "") or ""
    low = host.strip().lower()
    if low not in ("127.0.0.1", "::1", "localhost", "testclient"):
        return False
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip().lower()
    if forwarded and forwarded not in ("127.0.0.1", "::1", "localhost"):
        return False
    return True


async def _run_native_folder_dialog(initial_dir: str | None = None) -> str | None:
    """Abre el selector nativo de carpetas del SO en un subproceso aislado sin consola."""
    resolved_initial = ""
    if initial_dir and initial_dir.strip():
        cand = Path(initial_dir.strip()).expanduser()
        if cand.exists() and cand.is_file():
            cand = cand.parent
        if cand.exists() and cand.is_dir():
            resolved_initial = str(cand.resolve())
    if not resolved_initial:
        resolved_initial = str(_default_browse_dir())

    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    kwargs: dict[str, Any] = {
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _NATIVE_PICKER_SCRIPT,
        resolved_initial,
        **kwargs,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=300.0)
    except asyncio.TimeoutError as exc:
        try:
            proc.kill()
            await proc.wait()
        except Exception:
            pass
        raise RuntimeError("Se agotó el tiempo esperando el selector de carpetas del sistema.") from exc
    except BaseException:
        try:
            proc.kill()
            await proc.wait()
        except Exception:
            pass
        raise

    if proc.returncode != 0:
        err_text = stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(err_text or f"El selector nativo falló (código {proc.returncode}).")

    raw = stdout.decode("utf-8", errors="replace").strip()
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Respuesta inesperada del selector de carpetas.") from exc
    picked = str(payload.get("path") or "").strip() if isinstance(payload, dict) else ""
    if not picked:
        return None
    picked_path = Path(picked)
    if not picked_path.exists() or not picked_path.is_dir():
        raise RuntimeError(f"La carpeta seleccionada no existe: {picked}")
    return str(picked_path.resolve())


def register(app: FastAPI, st: AppState) -> None:
    cfg = st.cfg
    storage = st.storage
    llama = st.llama
    orchestrator = st.orchestrator
    model_mgr = st.model_mgr
    profile_path = st.profile_path
    gpu_yield = st.gpu_yield

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        llama_health = await llama.health()
        return {"ok": True, "llama_server": llama_health}

    @app.get("/api/telemetry")
    async def telemetry():
        return await collect_telemetry(app.state.settings, llama, gpu_yield=gpu_yield)

    @app.get("/api/system/diagnostics.zip")
    async def export_diagnostics_zip() -> Response:
        try:
            telem_obj = await collect_telemetry(app.state.settings, llama, gpu_yield=gpu_yield)
            telem_dict = (
                telem_obj.model_dump()
                if hasattr(telem_obj, "model_dump")
                else (dict(telem_obj) if isinstance(telem_obj, dict) else {})
            )
        except Exception:
            telem_dict = {}
        zip_bytes = build_diagnostics_zip_bytes(
            cfg=app.state.settings,
            storage=storage,
            telemetry_data=telem_dict,
        )
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="graviqwen4-diagnostics.zip"'},
        )

    @app.get("/api/gpu/yield/status")
    async def gpu_yield_status() -> dict[str, Any]:
        return gpu_yield.status()

    @app.post("/api/gpu/yield/release")
    async def gpu_yield_release() -> dict[str, Any]:
        if gpu_yield.is_remote:
            raise HTTPException(
                status_code=400,
                detail="Motor LLM remoto: gestiona la GPU desde el equipo servidor.",
            )
        if orchestrator.is_inference_busy:
            raise HTTPException(
                status_code=409,
                detail="Espera a que termine la generacion actual antes de liberar la GPU.",
            )
        res = await gpu_yield.yield_gpu(
            owner="usuario (manual)",
            reason="Liberacion manual desde la barra superior",
            manual=True,
        )
        if not res.get("ok"):
            raise HTTPException(status_code=502, detail=str(res.get("error") or "No se pudo liberar la GPU"))
        return res

    @app.post("/api/gpu/yield/restore")
    async def gpu_yield_restore() -> dict[str, Any]:
        if gpu_yield.is_remote:
            raise HTTPException(
                status_code=400,
                detail="Motor LLM remoto: gestiona la GPU desde el equipo servidor.",
            )
        res = await gpu_yield.restore_gpu(
            wait_for_external_gpu=False,
            force=True,
        )
        if not res.get("ok"):
            raise HTTPException(status_code=502, detail=str(res.get("error") or "No se pudo recargar el LLM"))
        return res

    # --- Model Management (Local Discovery, HF Installer, Runtime Switch) ---
    @app.get("/api/models")
    async def list_models() -> dict[str, Any]:
        cur_profile = load_llama_profile(profile_path) if profile_path.exists() else app.state.settings.profile
        health = await llama.health()
        details = health.get("details") if isinstance(health.get("details"), dict) else {}
        svc = str(details.get("service") or "").lower()
        is_online = bool(health.get("online"))
        is_basalt = is_online and svc == "basalt"
        if is_basalt:
            active_engine = "basalt"
            active_engine_model = str(details.get("model") or "") or None
        else:
            active_engine = "llama.cpp"
            active_engine_model = None
        local_gguf = discover_local_models(cfg.models_dir, cur_profile)
        if is_basalt:
            for item in local_gguf:
                item["is_active"] = False
        return {
            "models_dir": str(cfg.models_dir),
            "catalog": CURATED_HF_CATALOG,
            "local": local_gguf,
            "basalt_packs": discover_basalt_packs(
                cfg.models_dir,
                is_basalt_running=is_basalt,
                active_model_name=active_engine_model if is_basalt else None,
            ),
            "active_engine": active_engine,
            "active_engine_model": active_engine_model,
            "llm_base_url": app.state.settings.llama_base_url,
        }

    @app.get("/api/models/search")
    async def search_models(q: str, limit: int = 20) -> dict[str, Any]:
        try:
            results = await search_hf_models(q, limit)
            return {"results": results}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Error buscando en Hugging Face: {exc}") from exc

    @app.post("/api/models/inspect")
    async def inspect_model_repo(body: ModelInspectIn) -> dict[str, Any]:
        try:
            return await inspect_hf_repo(body.repo)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Error consultando Hugging Face: {exc}") from exc

    @app.post("/api/models/install")
    async def install_model(body: ModelInstallIn) -> dict[str, Any]:
        try:
            job = model_mgr.start_install(
                repo=body.repo,
                variant_name=body.variant_name,
                files=body.files,
                mmproj_file=body.mmproj_file,
            )
            return {"ok": True, "job": job.to_dict()}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/models/install/{job_id}")
    def get_install_status(job_id: str) -> dict[str, Any]:
        job = model_mgr.jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Trabajo de instalacion no encontrado")
        return job.to_dict()

    @app.post("/api/models/install/{job_id}/cancel")
    def cancel_install(job_id: str) -> dict[str, Any]:
        if not model_mgr.cancel_install(job_id):
            raise HTTPException(status_code=404, detail="Trabajo de instalacion no encontrado")
        return {"ok": True}

    @app.post("/api/models/activate")
    async def activate_model(body: ModelActivateIn) -> dict[str, Any]:
        if orchestrator.is_inference_busy:
            raise HTTPException(status_code=409, detail="Espera a que termine la ejecucion activa antes de cambiar de modelo.")
        health = await llama.health()
        details = health.get("details") if isinstance(health.get("details"), dict) else {}
        if bool(health.get("online")) and str(details.get("service") or "").lower() == "basalt":
            raise HTTPException(
                status_code=409,
                detail="Basalt esta activo actualmente. Los modelos GGUF pertenecen a llama-server; pulsa la tecla E en el Panel de Servicios para cambiar a llama.cpp antes de activar un GGUF.",
            )
        try:
            res = await model_mgr.activate_model(
                model_path=body.model_path,
                llama_client=llama,
                n_cpu_moe=body.n_cpu_moe,
                ctx_size=body.ctx_size,
                enable_vision=body.enable_vision,
            )
            new_profile = load_llama_profile(profile_path)
            updated_settings = dataclasses.replace(
                app.state.settings,
                profile=new_profile,
                ctx_size=int(res["ctx_size"]),
            )
            app.state.settings = updated_settings
            orchestrator.settings = updated_settings
            return res
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc

    @app.post("/api/models/delete")
    def delete_model(body: ModelDeleteIn) -> dict[str, Any]:
        cur_profile = load_llama_profile(profile_path) if profile_path.exists() else app.state.settings.profile
        try:
            deleted = model_mgr.delete_local_model(body.model_path, cur_profile)
            return {"ok": True, "deleted": deleted}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/settings")
    def get_ui_settings() -> dict[str, Any]:
        return {
            "path": str(cfg.ui_settings_path),
            "settings": load_ui_settings(cfg.ui_settings_path),
        }

    @app.put("/api/settings")
    def update_ui_settings(body: UiSettingsIn) -> dict[str, Any]:
        updates = body.model_dump(exclude_none=True)
        updated = save_ui_settings(updates, cfg.ui_settings_path)
        return {
            "path": str(cfg.ui_settings_path),
            "settings": updated,
        }

    @app.get("/api/system/browse")
    def browse_directory(
        path: str | None = None, show_hidden: bool = False
    ) -> dict[str, Any]:
        drives: list[str] = []
        if os.name == "nt":
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                root_drive = Path(f"{letter}:\\")
                try:
                    if root_drive.exists():
                        drives.append(str(root_drive))
                except OSError:
                    continue

        home_dir = Path.home()
        docs_dir = _resolve_windows_known_folder(5, home_dir / "Documents")
        desktop_dir = _resolve_windows_known_folder(16, home_dir / "Desktop")
        quick_candidates = [
            ("Documentos", docs_dir),
            ("Escritorio", desktop_dir),
            ("Inicio", home_dir),
        ]
        seen_quick: set[str] = set()
        quick_paths: list[dict[str, str]] = []
        for label, p in quick_candidates:
            if p.exists() and p.is_dir():
                resolved_str = str(p.resolve())
                key = resolved_str.lower()
                if key not in seen_quick:
                    seen_quick.add(key)
                    quick_paths.append({"label": label, "path": resolved_str})

        if path and path.strip():
            candidate = Path(path.strip()).expanduser()
            if not candidate.exists() or not candidate.is_dir():
                # Ruta inexistente: en vez de fallar, cae a Documentos/home para que el
                # usuario siempre pueda seguir explorando el sistema.
                target = _default_browse_dir()
            else:
                target = candidate.resolve()
        else:
            target = _default_browse_dir()

        skip_names = {"$recycle.bin", "system volume information", "recovery"}
        directories: list[dict[str, Any]] = []
        try:
            for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
                try:
                    if not entry.is_dir() or entry.name.lower() in skip_names:
                        continue
                    hidden = entry.name.startswith(".") or (
                        os.name == "nt" and bool(entry.stat().st_file_attributes & 0x8)
                    )
                    if hidden and not show_hidden:
                        continue
                    directories.append(
                        {"name": entry.name, "path": str(entry.resolve()), "hidden": hidden}
                    )
                except OSError:
                    continue
        except OSError as exc:
            raise HTTPException(status_code=403, detail=f"No se puede leer la carpeta: {exc}") from exc

        # Breadcrumbs: cadena de ancestros hasta la raiz para navegar por segmentos.
        breadcrumbs: list[dict[str, str]] = []
        for ancestor in reversed(target.parents):
            breadcrumbs.append({"name": ancestor.name or str(ancestor), "path": str(ancestor)})
        breadcrumbs.append({"name": target.name or str(target), "path": str(target)})

        parent_path = str(target.parent) if target.parent != target else None
        return {
            "current_path": str(target),
            "parent_path": parent_path,
            "drives": drives,
            "quick_paths": quick_paths,
            "directories": directories,
            "breadcrumbs": breadcrumbs,
        }

    @app.post("/api/system/pick-folder")
    async def pick_native_folder(
        request: Request,
        body: PickFolderIn | None = None,
    ) -> dict[str, Any]:
        """Abre el explorador nativo del sistema operativo para elegir una carpeta local."""
        if not _is_local_request(request):
            raise HTTPException(
                status_code=400,
                detail="El explorador nativo solo está disponible desde el equipo local; usa la navegación integrada.",
            )
        if _folder_picker_lock.locked():
            raise HTTPException(
                status_code=409,
                detail="Ya hay una ventana del explorador de carpetas abierta. Revisa la barra de tareas.",
            )
        initial_dir = body.initial_dir if body else None
        async with _folder_picker_lock:
            try:
                picked = await _run_native_folder_dialog(initial_dir)
            except RuntimeError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc
        if not picked:
            return {"cancelled": True, "path": None}
        return {"cancelled": False, "path": picked}

    @app.get("/api/system/updates")
    async def system_updates(force: bool = False) -> dict[str, Any]:
        """Consulta el ultimo release de Basalt y modelos compatibles en Hugging Face (cache 24 h)."""
        return await get_updates_radar(
            repo_root=cfg.repo_root,
            models_dir=cfg.models_dir,
            force=force,
        )

    # --- Actualizacion de Basalt desde GitHub Releases ---
    basalt_updater = BasaltUpdater(repo_root=cfg.repo_root)

    @app.get("/api/system/basalt/update")
    def basalt_update_status() -> dict[str, Any]:
        """Ultimo job de actualizacion de Basalt (en curso o ya terminado)."""
        job = basalt_updater.last_job
        return {"job": job.to_dict() if job else None}

    @app.post("/api/system/basalt/update")
    async def basalt_update_start() -> dict[str, Any]:
        """Descarga e instala el ultimo release de Basalt desde GitHub."""
        try:
            job = basalt_updater.start_update()
            return {"ok": True, "job": job.to_dict()}
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/system/basalt/update/{job_id}/cancel")
    def basalt_update_cancel(job_id: str) -> dict[str, Any]:
        if not basalt_updater.cancel_update(job_id):
            raise HTTPException(status_code=404, detail="Job de actualizacion no encontrado")
        return {"ok": True}

    @app.post("/api/system/basalt/update/{job_id}/delete-previous")
    def basalt_update_delete_previous(job_id: str) -> dict[str, Any]:
        """Borra la carpeta de la version anterior de Basalt (decision del usuario)."""
        try:
            deleted = basalt_updater.delete_previous(job_id)
            return {"ok": True, "deleted": deleted}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/system/cleanup")
    def cleanup_system(vacuum: bool = True) -> dict[str, Any]:
        """Limpia adjuntos huerfanos en disco/SQLite y compacta la base de datos."""
        pruned = storage.prune_orphan_attachments(cfg.uploads_dir, min_age_seconds=600)
        storage.maintain(run_vacuum=vacuum)
        return {"ok": True, **pruned, "vacuumed": vacuum}

    # --- Memoria persistente dual (Global de Usuario + Proyecto) y Deshacer ---
    @app.get("/api/memories/user")
    def list_user_memories_api(q: str | None = None, limit: int = 40) -> dict[str, Any]:
        items = storage.list_user_memories(query=q, limit=limit)
        return {"memories": items}

    @app.post("/api/memories/user")
    def upsert_user_memory_api(body: MemoryUpsertIn) -> dict[str, Any]:
        threat = detect_memory_threat(body.title) or detect_memory_threat(body.content)
        if threat:
            raise HTTPException(status_code=400, detail=f"Memoria rechazada por seguridad: {threat}")
        title, _ = sanitize_memory_text(body.title)
        content, _ = sanitize_memory_text(body.content)
        if not title or not content:
            raise HTTPException(status_code=400, detail="Titulo y contenido son obligatorios")
        cat = normalize_memory_category(body.category, scope="user")
        saved = storage.upsert_user_memory(title=title, content=content, category=cat, auto_learned=False)
        return {"ok": True, "memory": saved}

    @app.delete("/api/memories/user/{memory_id}")
    def delete_user_memory_api(memory_id: str) -> dict[str, Any]:
        deleted = storage.delete_user_memory(memory_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Memoria de usuario no encontrada")
        return {"ok": True, "deleted": True, "id": memory_id}

    @app.get("/api/projects/{project_id}/memories")
    def list_project_memories_api(project_id: str, q: str | None = None, limit: int = 50) -> dict[str, Any]:
        if not storage.get_project(project_id):
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        items = storage.list_project_memories(project_id, query=q, limit=limit)
        return {"memories": items}

    @app.post("/api/projects/{project_id}/memories")
    def upsert_project_memory_api(project_id: str, body: MemoryUpsertIn) -> dict[str, Any]:
        if not storage.get_project(project_id):
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        threat = detect_memory_threat(body.title) or detect_memory_threat(body.content)
        if threat:
            raise HTTPException(status_code=400, detail=f"Memoria rechazada por seguridad: {threat}")
        title, _ = sanitize_memory_text(body.title)
        content, _ = sanitize_memory_text(body.content)
        if not title or not content:
            raise HTTPException(status_code=400, detail="Titulo y contenido son obligatorios")
        cat = normalize_memory_category(body.category, scope="project")
        saved = storage.upsert_project_memory(
            project_id,
            title=title,
            content=content,
            category=cat,
            verified=True,
            auto_learned=False,
        )
        return {"ok": True, "memory": saved}

    @app.delete("/api/projects/{project_id}/memories/{memory_id}")
    def delete_project_memory_api(project_id: str, memory_id: str) -> dict[str, Any]:
        if not storage.get_project(project_id):
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        deleted = storage.delete_project_memory(project_id, memory_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Memoria del proyecto no encontrada")
        return {"ok": True, "deleted": True, "id": memory_id}

    @app.post("/api/memories/undo")
    def undo_memory_change_api(body: MemoryUndoIn) -> dict[str, Any]:
        """Revierte un guardado automatico (memoria o skill): borra si fue creado o restaura el valor previo."""
        if body.kind == "skill":
            global_skills_dir = cfg.db_path.parent / "skills"
            proj_root: Path | None = None
            if body.scope == "project":
                if not body.project_id:
                    raise HTTPException(status_code=400, detail="project_id es obligatorio para revertir skill de proyecto")
                proj = storage.get_project(body.project_id)
                if not proj:
                    raise HTTPException(status_code=404, detail="Proyecto no encontrado")
                proj_root = Path(proj["root_path"]).resolve()
            skill_name = (body.name or body.id.split(":", 1)[-1]).strip()
            try:
                return undo_skill_change(
                    scope="project" if body.scope == "project" else "global",
                    name=skill_name,
                    action=body.action,
                    previous_content=body.previous_content,
                    global_skills_dir=global_skills_dir,
                    project_root=proj_root,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        if body.scope == "user":
            if body.action == "updated" and isinstance(body.previous, dict):
                prev_title = str(body.previous.get("title") or "").strip()
                prev_content = str(body.previous.get("content") or "").strip()
                prev_cat = normalize_memory_category(body.previous.get("category"), scope="user")
                if prev_title and prev_content:
                    restored = storage.upsert_user_memory(
                        title=prev_title,
                        content=prev_content,
                        category=prev_cat,
                        auto_learned=bool(body.previous.get("auto_learned", False)),
                    )
                    return {"ok": True, "reverted": "restored", "memory": restored}
            deleted = storage.delete_user_memory(body.id)
            return {"ok": True, "reverted": "deleted" if deleted else "already_absent", "id": body.id}

        if not body.project_id:
            raise HTTPException(status_code=400, detail="project_id es obligatorio para revertir memoria de proyecto")
        if body.action == "updated" and isinstance(body.previous, dict):
            prev_title = str(body.previous.get("title") or "").strip()
            prev_content = str(body.previous.get("content") or "").strip()
            prev_cat = normalize_memory_category(body.previous.get("category"), scope="project")
            if prev_title and prev_content:
                restored = storage.upsert_project_memory(
                    body.project_id,
                    title=prev_title,
                    content=prev_content,
                    category=prev_cat,
                    verified=True,
                    auto_learned=bool(body.previous.get("auto_learned", False)),
                )
                return {"ok": True, "reverted": "restored", "memory": restored}
        deleted = storage.delete_project_memory(body.project_id, body.id)
        return {"ok": True, "reverted": "deleted" if deleted else "already_absent", "id": body.id}

    # --- Skills auto-evolutivos (Global + Proyecto) y Curador ---
    def _resolve_optional_project_root(project_id: str | None) -> Path | None:
        if not project_id:
            return None
        proj = storage.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        if proj.get("is_scratch"):
            return None
        return Path(proj["root_path"]).resolve()

    @app.get("/api/skills")
    def list_skills_api(project_id: str | None = None, include_archived: bool = True) -> dict[str, Any]:
        proj_root = _resolve_optional_project_root(project_id)
        items = list_skills(
            global_skills_dir=cfg.db_path.parent / "skills",
            project_root=proj_root,
            scope="all",
            include_archived=include_archived,
            include_body=True,
        )
        return {"skills": items}

    @app.post("/api/skills")
    def upsert_skill_api(body: SkillUpsertIn) -> dict[str, Any]:
        proj_root = _resolve_optional_project_root(body.project_id) if body.scope == "project" else None
        if body.scope == "project" and proj_root is None:
            raise HTTPException(status_code=400, detail="project_id valido es obligatorio para skills de proyecto")
        res, _undo = upsert_skill(
            scope=body.scope,
            name=body.name,
            description=body.description,
            body=body.body,
            global_skills_dir=cfg.db_path.parent / "skills",
            project_root=proj_root,
            project_id=body.project_id,
            auto_learned=False,
            respect_lock=False,
        )
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=str(res.get("error") or "No se pudo guardar el skill"))
        return res

    @app.post("/api/skills/{scope}/{name}/lock")
    def lock_skill_api(scope: str, name: str, body: SkillLockIn) -> dict[str, Any]:
        proj_root = _resolve_optional_project_root(body.project_id) if scope == "project" else None
        try:
            return set_skill_lock(
                scope=scope,
                name=name,
                locked=body.locked,
                global_skills_dir=cfg.db_path.parent / "skills",
                project_root=proj_root,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/skills/{scope}/{name}/restore")
    def restore_skill_api(scope: str, name: str, project_id: str | None = None) -> dict[str, Any]:
        proj_root = _resolve_optional_project_root(project_id) if scope == "project" else None
        try:
            return restore_archived_skill(
                scope=scope,
                name=name,
                global_skills_dir=cfg.db_path.parent / "skills",
                project_root=proj_root,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/skills/{scope}/{name}")
    def delete_skill_api(scope: str, name: str, project_id: str | None = None) -> dict[str, Any]:
        proj_root = _resolve_optional_project_root(project_id) if scope == "project" else None
        try:
            removed = delete_skill(
                scope=scope,
                name=name,
                global_skills_dir=cfg.db_path.parent / "skills",
                project_root=proj_root,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not removed:
            raise HTTPException(status_code=404, detail="Skill no encontrado")
        return {"ok": True, "deleted": True, "scope": scope, "name": name}

    @app.post("/api/skills/curate")
    def curate_skills_api(project_id: str | None = None) -> dict[str, Any]:
        proj_root = _resolve_optional_project_root(project_id)
        return run_skill_curator(
            global_skills_dir=cfg.db_path.parent / "skills",
            project_root=proj_root,
        )