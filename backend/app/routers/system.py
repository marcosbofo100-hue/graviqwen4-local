"""Routers de salud, telemetria, modelos, ajustes UI y sistema."""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response

from ..config import load_llama_profile, load_ui_settings, save_ui_settings
from ..diagnostics import build_diagnostics_zip_bytes
from ..model_manager import (
    CURATED_HF_CATALOG,
    discover_basalt_packs,
    discover_local_models,
    inspect_hf_repo,
    search_hf_models,
)
from ..models import (
    ModelActivateIn,
    ModelDeleteIn,
    ModelInspectIn,
    ModelInstallIn,
    UiSettingsIn,
)
from ..basalt_updater import BasaltUpdater
from ..telemetry import collect_telemetry
from ..updates_radar import get_updates_radar
from .deps import AppState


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
        quick_candidates = [
            ("Documentos", home_dir / "Documents"),
            ("Escritorio", home_dir / "Desktop"),
            ("Inicio", home_dir),
        ]
        quick_paths = [
            {"label": label, "path": str(p.resolve())}
            for label, p in quick_candidates
            if p.exists() and p.is_dir()
        ]

        if path and path.strip():
            candidate = Path(path.strip()).expanduser()
            if not candidate.exists() or not candidate.is_dir():
                # Ruta inexistente: en vez de fallar, cae al home para que el
                # usuario siempre pueda seguir explorando el sistema.
                docs = home_dir / "Documents"
                target = (docs if docs.exists() and docs.is_dir() else home_dir).resolve()
            else:
                target = candidate.resolve()
        else:
            docs = home_dir / "Documents"
            target = (docs if docs.exists() and docs.is_dir() else home_dir).resolve()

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