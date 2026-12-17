"""Aplicacion FastAPI principal del orquestador Qwen4 Local Antigravity."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import mimetypes
import os
import re
import shutil
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse

from .agent_loop import AgentOrchestrator
from .approvals import ApprovalManager
from .command_guard import check_protected_process_kill
from .config import PROFILE_PATH, Settings, load_llama_profile, load_ui_settings, save_ui_settings
from .llm_client import LlamaClient
from .model_manager import (
    CURATED_HF_CATALOG,
    ModelManager,
    discover_basalt_packs,
    discover_local_models,
    inspect_hf_repo,
    search_hf_models,
)
from .models import (
    ChatTurnRequest,
    CheckpointRestoreIn,
    DecisionIn,
    DiffReviewIn,
    EditorContextIn,
    FileWriteIn,
    FsCopyIn,
    FsCreateIn,
    FsRenameIn,
    FsRevealIn,
    ModelActivateIn,
    ModelDeleteIn,
    ModelInspectIn,
    ModelInstallIn,
    ProjectCreate,
    ProjectOut,
    QuestionResponseIn,
    SearchReplaceIn,
    SessionCreate,
    SessionRenameIn,
    TerminalExecIn,
    UiSettingsIn,
)
from .multimodal import process_image_frames, process_pdf, process_video
from .speech import SpeechTranscriber, refine_dictation_with_llm
from .storage import Storage, new_id
from .telemetry import collect_telemetry
from .tools import apply_diff_on_disk, execute_powershell_command, revert_diff_on_disk
from .workspace import (
    WorkspaceSecurityError,
    find_matching_file,
    get_file_tree,
    git_changes_summary,
    git_file_diff,
    git_status_summary,
    list_all_files,
    list_directory_children,
    replace_project_text,
    resolve_safe_path,
    search_project_text,
)


class WebSocketHub:
    """Difunde eventos de sesion a todos los clientes WebSocket suscritos."""

    def __init__(self) -> None:
        self._connections: dict[str, set[WebSocket]] = {}

    async def connect(self, session_id: str, ws: WebSocket) -> None:
        await ws.accept()
        self._connections.setdefault(session_id, set()).add(ws)

    def disconnect(self, session_id: str, ws: WebSocket) -> None:
        conns = self._connections.get(session_id)
        if conns:
            conns.discard(ws)
            if not conns:
                self._connections.pop(session_id, None)

    async def broadcast(self, session_id: str, payload: dict[str, Any]) -> None:
        if "session_id" not in payload:
            payload = {**payload, "session_id": session_id}
        conns = list(self._connections.get(session_id, ()))
        for ws in conns:
            try:
                await ws.send_json(payload)
            except Exception:
                self.disconnect(session_id, ws)


def create_app(
    *,
    settings: Settings | None = None,
    llama_client: LlamaClient | None = None,
    transcriber: SpeechTranscriber | None = None,
) -> FastAPI:
    cfg = settings or Settings.load()
    storage = Storage(cfg.db_path)
    llama = llama_client or LlamaClient(cfg.llama_base_url)
    speech_transcriber = transcriber or SpeechTranscriber(
        model_size=cfg.whisper_model,
        device=cfg.whisper_device,
        compute_type=cfg.whisper_compute_type,
    )
    approvals = ApprovalManager()
    orchestrator = AgentOrchestrator(
        settings=cfg,
        storage=storage,
        llama_client=llama,
        approvals=approvals,
    )
    hub = WebSocketHub()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        preload_task: asyncio.Task[Any] | None = None
        if (
            isinstance(speech_transcriber, SpeechTranscriber)
            and not os.environ.get("PYTEST_CURRENT_TEST")
            and os.environ.get("QWEN4_PRELOAD_WHISPER", "1") == "1"
        ):
            ui_cfg = load_ui_settings(cfg.ui_settings_path)
            chosen_whisper = str(ui_cfg.get("whisper_model") or cfg.whisper_model)
            preload_task = asyncio.create_task(asyncio.to_thread(speech_transcriber.preload, chosen_whisper))
        try:
            yield
        finally:
            if preload_task is not None and not preload_task.done():
                preload_task.cancel()
            aclose = getattr(llama, "aclose", None)
            if callable(aclose):
                await aclose()
            storage.close()

    app = FastAPI(
        title="Qwen4 Local Antigravity Backend",
        version="0.1.0",
        lifespan=lifespan,
        telemetry={"tracing": False, "metrics": False, "logs": False, "operation_spans": False},
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:3000",
            "http://localhost:3000",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    app.state.settings = cfg
    app.state.storage = storage
    app.state.llama = llama
    app.state.transcriber = speech_transcriber
    app.state.approvals = approvals
    app.state.orchestrator = orchestrator
    app.state.hub = hub
    profile_path = cfg.repo_root / "config" / "llama_profile.json"
    if cfg.models_dir == Path(r"C:\models") and PROFILE_PATH.exists():
        profile_path = PROFILE_PATH
    model_mgr = ModelManager(models_dir=cfg.models_dir, profile_path=profile_path, repo_root=cfg.repo_root)
    app.state.model_manager = model_mgr

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        llama_health = await llama.health()
        return {"ok": True, "llama_server": llama_health}

    @app.get("/api/telemetry")
    async def telemetry():
        return await collect_telemetry(app.state.settings, llama)

    # --- Model Management (Local Discovery, HF Installer, Runtime Switch) ---
    @app.get("/api/models")
    async def list_models() -> dict[str, Any]:
        cur_profile = load_llama_profile(profile_path) if profile_path.exists() else app.state.settings.profile
        health = await llama.health()
        details = health.get("details") if isinstance(health.get("details"), dict) else {}
        is_basalt = bool(health.get("online")) and str(details.get("service") or "").lower() == "basalt"
        active_engine = "basalt" if is_basalt else "llama.cpp"
        active_engine_model = str(details.get("model") or "") if is_basalt else None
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
                active_model_name=active_engine_model,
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

    @app.post("/api/system/cleanup")
    def cleanup_system(vacuum: bool = True) -> dict[str, Any]:
        """Limpia adjuntos huerfanos en disco/SQLite y compacta la base de datos."""
        pruned = storage.prune_orphan_attachments(cfg.uploads_dir, min_age_seconds=600)
        storage.maintain(run_vacuum=vacuum)
        return {"ok": True, **pruned, "vacuumed": vacuum}

    # --- Projects ---
    def _build_project_out(proj: dict[str, Any]) -> ProjectOut:
        if proj.get("is_scratch"):
            proj["git"] = {"is_git_repo": False}
        else:
            p = Path(proj["root_path"])
            proj["git"] = git_status_summary(p) if p.exists() else {"is_git_repo": False}
        return ProjectOut(**proj)

    @app.get("/api/projects/scratch", response_model=ProjectOut)
    def get_scratch_project() -> ProjectOut:
        scratch_dir = (cfg.db_path.parent / "scratch_workspace").resolve()
        scratch_dir.mkdir(parents=True, exist_ok=True)
        proj = storage.create_or_get_project(str(scratch_dir), name="Sin proyecto", is_scratch=True)
        return _build_project_out(proj)

    @app.post("/api/projects", response_model=ProjectOut)
    def create_or_open_project(body: ProjectCreate) -> ProjectOut:
        p = Path(body.root_path).expanduser()
        if not p.exists() or not p.is_dir():
            raise HTTPException(status_code=400, detail=f"La carpeta no existe: {body.root_path}")
        resolved = str(p.resolve())
        proj = storage.create_or_get_project(resolved, body.name)
        return _build_project_out(proj)

    @app.get("/api/projects", response_model=list[ProjectOut])
    def list_projects() -> list[ProjectOut]:
        return [_build_project_out(proj) for proj in storage.list_projects(include_scratch=False)]

    def _resolve_project_session_root(
        project_id: str,
        session_id: str | None = None,
    ) -> tuple[dict[str, Any], Path]:
        proj = storage.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        if session_id:
            sess = storage.get_session(session_id)
            if not sess or sess["project_id"] != project_id:
                raise HTTPException(status_code=404, detail="Sesion no encontrada en el proyecto")
        return proj, storage.resolve_workspace_root(proj, session_id)

    @app.get("/api/projects/{project_id}/tree")
    def project_tree(
        project_id: str,
        max_depth: int = 4,
        path: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        _proj, root = _resolve_project_session_root(project_id, session_id)
        if path is not None:
            try:
                entries = list_directory_children(root, path)
            except WorkspaceSecurityError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            return {"project_id": project_id, "path": path, "entries": entries, "workspace_root": str(root)}
        return {"project_id": project_id, "entries": get_file_tree(root, max_depth=max_depth), "workspace_root": str(root)}

    @app.get("/api/projects/{project_id}/files")
    def project_files(project_id: str, session_id: str | None = None) -> dict[str, Any]:
        """Lista plana de rutas relativas de todos los archivos (para Quick Open)."""
        _proj, root = _resolve_project_session_root(project_id, session_id)
        return {"project_id": project_id, "files": list_all_files(root)}

    @app.get("/api/projects/{project_id}/resolve-file")
    def resolve_project_file(
        project_id: str,
        ref: str,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        _proj, root = _resolve_project_session_root(project_id, session_id)
        matched = find_matching_file(root, ref)
        if not matched:
            art = storage.find_artifact_by_filename(project_id, ref)
            if art:
                return {"path": f".qwen4/artifacts/{art['filename']}"}
            raise HTTPException(status_code=404, detail=f"Archivo no encontrado: {ref}")
        return {"path": matched}

    @app.get("/api/projects/{project_id}/file")
    def read_project_file(
        project_id: str,
        path: str,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        _proj, root = _resolve_project_session_root(project_id, session_id)
        try:
            target = resolve_safe_path(root, path)
        except WorkspaceSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if not target.exists() or not target.is_file():
            norm_p = path.replace("\\", "/").lower()
            if ".qwen4/artifacts/" in norm_p or norm_p.endswith(".md"):
                art = storage.find_artifact_by_filename(project_id, path)
                if art:
                    return {
                        "path": f".qwen4/artifacts/{art['filename']}",
                        "kind": "text",
                        "content": art["content"],
                    }
            raise HTTPException(status_code=404, detail="Archivo no encontrado")
        rel = target.relative_to(root).as_posix()
        ext = target.suffix.lower()
        image_exts = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg"}
        video_exts = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"}
        audio_exts = {".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac"}
        if ext in image_exts:
            return {"path": rel, "kind": "image", "content": ""}
        if ext in video_exts:
            return {"path": rel, "kind": "video", "content": ""}
        if ext in audio_exts:
            return {"path": rel, "kind": "audio", "content": ""}
        if ext == ".pdf":
            return {"path": rel, "kind": "pdf", "content": ""}

        max_bytes = 512 * 1024
        total_size = target.stat().st_size
        with target.open("rb") as fh:
            raw = fh.read(max_bytes + 1)
        sample = raw[:4096]
        if b"\x00" in sample:
            size_kb = total_size / 1024
            return {
                "path": rel,
                "kind": "binary",
                "content": f"[Archivo binario: {rel} ({size_kb:.1f} KB). No se puede visualizar como texto plano.]",
            }
        truncated = len(raw) > max_bytes or total_size > max_bytes
        content = raw[:max_bytes].decode("utf-8", errors="replace")
        if truncated:
            content += f"\n\n...[archivo truncado en el visor a 512 KB de {total_size // 1024} KB totales]"
        return {"path": rel, "kind": "text", "content": content}

    @app.put("/api/projects/{project_id}/file")
    def write_project_file(project_id: str, body: FileWriteIn) -> dict[str, Any]:
        _proj, root = _resolve_project_session_root(project_id, body.session_id)
        try:
            target = resolve_safe_path(root, body.path)
        except WorkspaceSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        _guard_not_git_internal(root, target)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body.content, encoding="utf-8")
        rel = target.relative_to(root).as_posix()
        return {"ok": True, "path": rel, "size": len(body.content)}

    @app.get("/api/projects/{project_id}/raw")
    def read_project_raw(
        project_id: str,
        path: str,
        session_id: str | None = None,
    ) -> FileResponse:
        _proj, root = _resolve_project_session_root(project_id, session_id)
        try:
            target = resolve_safe_path(root, path)
        except WorkspaceSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="Archivo no encontrado")
        mime, _ = mimetypes.guess_type(str(target))
        if target.suffix.lower() == ".pdf":
            mime = "application/pdf"
        return FileResponse(
            path=str(target),
            media_type=mime or "application/octet-stream",
            headers={"Content-Disposition": "inline"},
        )

    @app.post("/api/projects/{project_id}/terminal")
    async def run_project_terminal(project_id: str, body: TerminalExecIn) -> dict[str, Any]:
        _proj, root = _resolve_project_session_root(project_id, body.session_id)
        cmd = body.command.strip()
        if not cmd:
            return {"ok": True, "exit_code": 0, "stdout": "", "stderr": "", "cwd": body.cwd}
        try:
            exit_code, stdout, stderr = await asyncio.to_thread(
                execute_powershell_command,
                root,
                body.cwd,
                cmd,
                cfg.command_timeout_s,
            )
        except WorkspaceSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return {
            "ok": exit_code == 0,
            "exit_code": exit_code,
            "stdout": stdout,
            "stderr": stderr,
            "cwd": body.cwd,
        }

    # --- Busqueda, Git y Operaciones de Archivos ---
    @app.get("/api/projects/{project_id}/search")
    def search_project(
        project_id: str,
        query: str = "",
        path: str = ".",
        case_sensitive: bool = False,
        whole_word: bool = False,
        use_regex: bool = False,
        include_glob: str = "",
        exclude_glob: str = "",
        include_ignored: bool = False,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        _proj, root = _resolve_project_session_root(project_id, session_id)
        try:
            return search_project_text(
                root,
                query,
                rel_scope=path,
                include_ignored=include_ignored,
                case_sensitive=case_sensitive,
                whole_word=whole_word,
                use_regex=use_regex,
                include_glob=include_glob,
                exclude_glob=exclude_glob,
            )
        except WorkspaceSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/replace")
    def replace_in_project(project_id: str, body: SearchReplaceIn) -> dict[str, Any]:
        _proj, root = _resolve_project_session_root(project_id, body.session_id)
        try:
            return replace_project_text(
                root,
                query=body.query,
                replacement=body.replacement,
                rel_scope=body.path,
                case_sensitive=body.case_sensitive,
                whole_word=body.whole_word,
                use_regex=body.use_regex,
                preserve_case=body.preserve_case,
                include_glob=body.include_glob,
                exclude_glob=body.exclude_glob,
                include_ignored=body.include_ignored,
                target_path=body.target_path,
                target_line=body.target_line,
            )
        except WorkspaceSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (ValueError, re.error) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/git/status")
    def project_git_status(project_id: str) -> dict[str, Any]:
        proj = storage.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        if proj.get("is_scratch"):
            return {"is_git_repo": False, "branch": None, "changes": []}
        return git_changes_summary(Path(proj["root_path"]))

    @app.get("/api/projects/{project_id}/git/diff")
    def project_git_diff(project_id: str, path: str) -> dict[str, Any]:
        proj = storage.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        try:
            return git_file_diff(Path(proj["root_path"]), path)
        except WorkspaceSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    def _guard_not_git_internal(root: Path, *targets: Path) -> None:
        for tp in targets:
            try:
                rel_parts = tp.resolve().relative_to(root).parts
            except ValueError:
                continue
            if ".git" in rel_parts:
                raise HTTPException(
                    status_code=403,
                    detail="No se permiten modificaciones directas dentro de la carpeta .git.",
                )

    @app.post("/api/projects/{project_id}/fs/create")
    def create_fs_item(project_id: str, body: FsCreateIn) -> dict[str, Any]:
        _proj, root = _resolve_project_session_root(project_id, body.session_id)
        try:
            target = resolve_safe_path(root, body.path)
        except WorkspaceSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if target == root:
            raise HTTPException(status_code=400, detail="Ruta invalida")
        _guard_not_git_internal(root, target)
        if target.exists():
            raise HTTPException(status_code=409, detail=f"Ya existe: {body.path}")
        if body.is_dir:
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("", encoding="utf-8")
        return {"ok": True, "path": target.relative_to(root).as_posix(), "is_dir": body.is_dir}

    @app.post("/api/projects/{project_id}/fs/rename")
    def rename_fs_item(project_id: str, body: FsRenameIn) -> dict[str, Any]:
        _proj, root = _resolve_project_session_root(project_id, body.session_id)
        try:
            src = resolve_safe_path(root, body.old_path)
            dst = resolve_safe_path(root, body.new_path)
        except WorkspaceSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if src == root or dst == root:
            raise HTTPException(status_code=400, detail="No se puede mover la raiz del proyecto")
        _guard_not_git_internal(root, src, dst)
        if not src.exists():
            raise HTTPException(status_code=404, detail=f"No existe: {body.old_path}")
        if dst.exists():
            raise HTTPException(status_code=409, detail=f"Ya existe el destino: {body.new_path}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
        return {"ok": True, "path": dst.relative_to(root).as_posix()}

    @app.post("/api/projects/{project_id}/fs/copy")
    def copy_fs_item(project_id: str, body: FsCopyIn) -> dict[str, Any]:
        _proj, root = _resolve_project_session_root(project_id, body.session_id)
        try:
            src = resolve_safe_path(root, body.src_path)
            dst = resolve_safe_path(root, body.dst_path)
        except WorkspaceSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if src == root or dst == root:
            raise HTTPException(status_code=400, detail="Operacion invalida sobre la raiz")
        _guard_not_git_internal(root, src, dst)
        if not src.exists():
            raise HTTPException(status_code=404, detail=f"No existe: {body.src_path}")
        if dst.exists():
            raise HTTPException(status_code=409, detail=f"Ya existe el destino: {body.dst_path}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        return {"ok": True, "path": dst.relative_to(root).as_posix()}

    @app.delete("/api/projects/{project_id}/fs")
    def delete_fs_item(project_id: str, path: str, session_id: str | None = None) -> dict[str, Any]:
        _proj, root = _resolve_project_session_root(project_id, session_id)
        try:
            target = resolve_safe_path(root, path)
        except WorkspaceSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if target == root:
            raise HTTPException(status_code=400, detail="No se puede eliminar la raiz del proyecto")
        _guard_not_git_internal(root, target)
        if not target.exists():
            raise HTTPException(status_code=404, detail=f"No existe: {path}")
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        return {"ok": True, "deleted": path}

    @app.post("/api/projects/{project_id}/fs/reveal")
    def reveal_fs_item(project_id: str, body: FsRevealIn) -> dict[str, Any]:
        _proj, root = _resolve_project_session_root(project_id, body.session_id)
        try:
            target = resolve_safe_path(root, body.path)
        except WorkspaceSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if not target.exists():
            raise HTTPException(status_code=404, detail=f"No existe: {body.path}")
        subprocess.Popen(
            ["explorer.exe", "/select,", str(target)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return {"ok": True, "path": body.path}

    # --- Sessions & Messages ---
    @app.post("/api/projects/{project_id}/sessions")
    def create_session(project_id: str, body: SessionCreate) -> dict[str, Any]:
        proj = storage.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        created = storage.create_session(project_id, body.title, body.mode, body.reasoning_effort)
        if proj.get("is_scratch"):
            storage.resolve_workspace_root(proj, created["id"])
        return created

    @app.get("/api/projects/{project_id}/sessions")
    def list_sessions(project_id: str) -> list[dict[str, Any]]:
        if not storage.get_project(project_id):
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        sessions_list = storage.list_sessions(project_id)
        for sess in sessions_list:
            sid = str(sess.get("id") or "")
            sess["is_running"] = orchestrator.is_running(sid)
            sess["has_pending_question"] = approvals.has_pending_question(sid)
        return sessions_list

    @app.get("/api/projects/{project_id}/sessions/search")
    def search_sessions(project_id: str, q: str, limit: int = 40) -> dict[str, Any]:
        if not storage.get_project(project_id):
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        return {"results": storage.search_project_messages(project_id, q, limit=limit)}

    @app.patch("/api/sessions/{session_id}")
    def rename_session(session_id: str, body: SessionRenameIn) -> dict[str, Any]:
        updated = storage.rename_session(session_id, body.title)
        if not updated:
            raise HTTPException(status_code=404, detail="Sesion no encontrada")
        return updated

    @app.get("/api/sessions/{session_id}/export")
    def export_session_markdown(session_id: str) -> dict[str, Any]:
        sess = storage.get_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="Sesion no encontrada")
        messages = storage.list_messages(session_id)
        lines = [f"# {sess['title']}", ""]
        for m in messages:
            role = m.get("role")
            if role not in ("user", "assistant", "error"):
                continue
            label = "Usuario" if role == "user" else ("Error" if role == "error" else "Asistente")
            lines.append(f"## {label} ({m.get('created_at', '')})")
            lines.append("")
            if m.get("content"):
                lines.append(str(m["content"]))
                lines.append("")
        return {"session_id": session_id, "title": sess["title"], "markdown": "\n".join(lines)}

    @app.get("/api/sessions/{session_id}")
    def get_session_detail(session_id: str) -> dict[str, Any]:
        sess = storage.get_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="Sesion no encontrada")

        messages = storage.list_messages(session_id)

        # Resolver previews de adjuntos en una sola consulta SQLite.
        attachment_ids = [aid for msg in messages for aid in (msg.get("attachments") or [])]
        previews = storage.get_attachment_previews(attachment_ids)
        for msg in messages:
            msg["attachment_previews"] = {
                aid: previews[aid] for aid in (msg.get("attachments") or []) if aid in previews
            }

        return {
            "session": sess,
            "messages": messages,
            "diffs": storage.list_diffs(session_id),
            "command_approvals": storage.list_command_approvals(session_id),
            "artifacts": storage.list_artifacts(session_id),
            "is_running": orchestrator.is_running(session_id),
            "pending_question": approvals.get_pending_question(session_id),
        }

    @app.post("/api/sessions/{session_id}/messages")
    async def run_chat_turn(session_id: str, body: ChatTurnRequest) -> dict[str, Any]:
        if not storage.get_session(session_id):
            raise HTTPException(status_code=404, detail="Sesion no encontrada")
        if orchestrator.is_running(session_id):
            raise HTTPException(status_code=409, detail="La sesion ya tiene una ejecucion activa")

        async def emit(ev: dict[str, Any]) -> None:
            await hub.broadcast(session_id, ev)

        return await orchestrator.run_turn(session_id=session_id, req=body, emit_event=emit)

    @app.post("/api/sessions/{session_id}/cancel")
    def cancel_session_run(session_id: str) -> dict[str, Any]:
        cancelled = orchestrator.cancel_session(session_id)
        return {"ok": True, "cancelled": cancelled}

    @app.delete("/api/sessions/{session_id}")
    def delete_session(session_id: str) -> dict[str, Any]:
        sess = storage.get_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="Sesion no encontrada")
        if orchestrator.is_running(session_id):
            raise HTTPException(
                status_code=409,
                detail="No se puede eliminar una sesion con una ejecucion activa",
            )
        proj = storage.get_project(sess["project_id"])
        storage.delete_session(session_id)
        if proj and proj.get("is_scratch"):
            base = Path(proj["root_path"]).resolve()
            clean_sid = "".join(ch for ch in str(session_id) if ch.isalnum() or ch in ("-", "_"))
            if clean_sid:
                session_dir = (base / f"session_{clean_sid}").resolve()
                if base in session_dir.parents and session_dir.is_dir():
                    shutil.rmtree(session_dir, ignore_errors=True)
        pruned = storage.prune_orphan_attachments(cfg.uploads_dir)
        return {"ok": True, "deleted": True, "session_id": session_id, **pruned}

    # --- Diffs & Approvals ---
    async def handle_diff_decision(diff_id: str, approved: bool) -> dict[str, Any]:
        diff = storage.get_diff(diff_id)
        if not diff:
            raise HTTPException(status_code=404, detail="Diff no encontrado")
        resolved = approvals.resolve_diff(diff_id, approved)
        if resolved:
            return {"ok": True, "resolved_live": True, "decision": "approve" if approved else "reject"}
        if diff["status"] != "pending":
            return {"ok": True, "resolved_live": False, "diff": diff}

        if not approved:
            updated = storage.update_diff_status(diff_id, "rejected", review_status="rejected")
            await hub.broadcast(diff["session_id"], {"type": "diff_rejected", "diff_id": diff_id, "rel_path": diff["rel_path"]})
            return {"ok": True, "resolved_live": False, "diff": updated}

        proj = storage.get_project(diff["project_id"])
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        sess_root = storage.resolve_workspace_root(proj, diff["session_id"])
        updated = apply_diff_on_disk(storage, sess_root, diff_id)
        await hub.broadcast(diff["session_id"], {"type": "diff_applied", "diff": updated})
        return {"ok": True, "resolved_live": False, "diff": updated}

    async def handle_command_decision(
        approval_id: str,
        approved: bool,
        always_allow_prefix: str | None = None,
    ) -> dict[str, Any]:
        item = storage.get_command_approval(approval_id)
        if not item:
            raise HTTPException(status_code=404, detail="Aprobacion no encontrada")
        updated_settings: dict[str, Any] | None = None
        if approved and always_allow_prefix and always_allow_prefix.strip():
            clean_pref = always_allow_prefix.strip()
            current_cfg = load_ui_settings(cfg.ui_settings_path)
            existing = list(current_cfg.get("allowed_command_prefixes") or [])
            if not any(str(p).strip().lower() == clean_pref.lower() for p in existing):
                existing.append(clean_pref)
                updated_settings = save_ui_settings(
                    {"allowed_command_prefixes": existing},
                    cfg.ui_settings_path,
                )
        resolved = approvals.resolve_command(approval_id, approved)
        if resolved:
            resp: dict[str, Any] = {
                "ok": True,
                "resolved_live": True,
                "decision": "approve" if approved else "reject",
            }
            if updated_settings is not None:
                resp["updated_settings"] = updated_settings
            return resp
        if item["status"] != "pending":
            resp_done: dict[str, Any] = {"ok": True, "resolved_live": False, "approval": item}
            if updated_settings is not None:
                resp_done["updated_settings"] = updated_settings
            return resp_done

        if not approved:
            updated = storage.update_command_approval(approval_id, status="rejected")
            await hub.broadcast(item["session_id"], {"type": "command_rejected", "approval_id": approval_id})
            return {"ok": True, "resolved_live": False, "approval": updated}

        proj = storage.get_project(item["project_id"])
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        kill_block = check_protected_process_kill(item["command"])
        if kill_block:
            updated = storage.update_command_approval(
                approval_id,
                status="rejected",
                exit_code=-1,
                stderr=kill_block,
            )
            await hub.broadcast(item["session_id"], {"type": "command_rejected", "approval_id": approval_id})
            return {"ok": False, "resolved_live": False, "approval": updated, "error": kill_block}
        storage.update_command_approval(approval_id, status="approved")
        try:
            sess_root = storage.resolve_workspace_root(proj, item["session_id"])
            exit_code, stdout, stderr = await asyncio.to_thread(
                execute_powershell_command,
                sess_root,
                item["cwd_rel"],
                item["command"],
                cfg.command_timeout_s,
            )
        except Exception as exc:
            exit_code, stdout, stderr = -1, "", f"{type(exc).__name__}: {exc}"

        updated = storage.update_command_approval(
            approval_id,
            status="executed",
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
        )
        await hub.broadcast(item["session_id"], {"type": "command_finished", "approval": updated})
        offline_resp: dict[str, Any] = {"ok": True, "resolved_live": False, "approval": updated}
        if updated_settings is not None:
            offline_resp["updated_settings"] = updated_settings
        return offline_resp

    @app.post("/api/diffs/{diff_id}/decision")
    async def decide_diff(diff_id: str, body: DecisionIn) -> dict[str, Any]:
        return await handle_diff_decision(diff_id, body.decision == "approve")

    @app.post("/api/diffs/{diff_id}/revert")
    async def revert_diff(diff_id: str) -> dict[str, Any]:
        diff = storage.get_diff(diff_id)
        if not diff:
            raise HTTPException(status_code=404, detail="Diff no encontrado")
        proj = storage.get_project(diff["project_id"])
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        try:
            sess_root = storage.resolve_workspace_root(proj, diff["session_id"])
            updated = revert_diff_on_disk(storage, sess_root, diff_id)
            await hub.broadcast(diff["session_id"], {"type": "diff_reverted", "diff": updated})
            return {"ok": True, "diff": updated}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sessions/{session_id}/diffs/review")
    async def review_session_diffs(session_id: str, body: DiffReviewIn) -> dict[str, Any]:
        sess = storage.get_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="Sesion no encontrada")
        proj = storage.get_project(sess["project_id"])
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        proj_root = storage.resolve_workspace_root(proj, session_id)

        all_diffs = storage.list_diffs(session_id)
        targets = [
            d
            for d in all_diffs
            if (body.rel_path is None or d["rel_path"] == body.rel_path)
            and (d.get("review_status") == "unreviewed" or d["status"] == "pending")
        ]

        updated_diffs: list[dict[str, Any]] = []
        if body.decision == "accept":
            for d in reversed(targets):
                if d["status"] == "pending":
                    if approvals.resolve_diff(d["id"], True):
                        continue
                    upd = apply_diff_on_disk(storage, proj_root, d["id"])
                    updated_diffs.append(upd)
                elif d["status"] == "approved":
                    upd = storage.update_diff_review_status(d["id"], "accepted")
                    if upd:
                        updated_diffs.append(upd)
        else:
            # Revertir en orden cronologico inverso (targets ya viene del mas reciente al mas antiguo)
            for d in targets:
                if d["status"] == "pending":
                    if approvals.resolve_diff(d["id"], False):
                        continue
                    upd = storage.update_diff_status(d["id"], "rejected", review_status="rejected")
                    if upd:
                        updated_diffs.append(upd)
                elif d["status"] == "approved":
                    upd = revert_diff_on_disk(storage, proj_root, d["id"])
                    updated_diffs.append(upd)

        await hub.broadcast(
            session_id,
            {"type": "diffs_reviewed", "decision": body.decision, "diffs": updated_diffs},
        )
        return {"ok": True, "decision": body.decision, "diffs": updated_diffs}

    def _revert_diffs_from_timestamp(
        session_id: str,
        proj_root: Path,
        cutoff_ts: str,
    ) -> list[dict[str, Any]]:
        all_diffs = storage.list_diffs(session_id)
        targets = [
            d
            for d in all_diffs
            if d["status"] == "approved" and (not cutoff_ts or str(d["created_at"]) >= cutoff_ts)
        ]
        reverted: list[dict[str, Any]] = []
        for d in targets:
            upd = revert_diff_on_disk(storage, proj_root, d["id"])
            reverted.append(upd)
        return reverted

    @app.post("/api/sessions/{session_id}/diffs/revert-last-turn")
    async def revert_last_turn_diffs(session_id: str) -> dict[str, Any]:
        """Revierte en orden inverso todos los diffs aprobados desde el ultimo mensaje de usuario."""
        sess = storage.get_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="Sesion no encontrada")
        proj = storage.get_project(sess["project_id"])
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        proj_root = storage.resolve_workspace_root(proj, session_id)

        msgs = storage.list_messages(session_id)
        last_user = next((m for m in reversed(msgs) if m.get("role") == "user"), None)
        cutoff_ts = str(last_user["created_at"]) if last_user else ""
        reverted = _revert_diffs_from_timestamp(session_id, proj_root, cutoff_ts)
        if reverted:
            await hub.broadcast(
                session_id,
                {"type": "diffs_reviewed", "decision": "reject", "diffs": reverted},
            )
        return {"ok": True, "reverted_count": len(reverted), "diffs": reverted}

    @app.post("/api/sessions/{session_id}/checkpoints/restore")
    async def restore_session_checkpoint(session_id: str, body: CheckpointRestoreIn) -> dict[str, Any]:
        """Restaura archivos (y opcionalmente historial del chat) al estado previo a `message_id`."""
        if orchestrator.is_running(session_id):
            raise HTTPException(
                status_code=409,
                detail="Deten o espera a que termine la ejecucion activa antes de restaurar un checkpoint.",
            )
        sess = storage.get_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="Sesion no encontrada")
        proj = storage.get_project(sess["project_id"])
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        target_msg = storage.get_message_with_rowid(session_id, body.message_id)
        if not target_msg:
            raise HTTPException(status_code=404, detail="Mensaje de checkpoint no encontrado")
        if target_msg.get("role") != "user":
            raise HTTPException(status_code=400, detail="Solo se pueden restaurar checkpoints de mensajes de usuario")

        compacted_rowid = int(sess.get("compacted_before_rowid") or 0)
        if body.restore_chat and compacted_rowid > 0 and int(target_msg["_rowid"]) < compacted_rowid:
            raise HTTPException(
                status_code=400,
                detail="Este mensaje ya fue compactado; puedes revertir solo los archivos o continuar desde aqui.",
            )

        proj_root = storage.resolve_workspace_root(proj, session_id)
        cutoff_ts = str(target_msg["created_at"])
        reverted = _revert_diffs_from_timestamp(session_id, proj_root, cutoff_ts)
        reverted_paths = sorted({d["rel_path"] for d in reverted})

        rewound_counts: dict[str, int] = {}
        if body.restore_chat:
            rewound_counts = storage.rewind_session_from_message(
                session_id,
                int(target_msg["_rowid"]),
                cutoff_ts,
            )

        await hub.broadcast(
            session_id,
            {
                "type": "checkpoint_restored",
                "message_id": body.message_id,
                "restore_chat": body.restore_chat,
                "reverted_paths": reverted_paths,
                "diffs": reverted,
            },
        )
        return {
            "ok": True,
            "message_id": body.message_id,
            "restore_chat": body.restore_chat,
            "restored_prompt": target_msg.get("content") or "",
            "reverted_count": len(reverted),
            "reverted_paths": reverted_paths,
            "diffs": reverted,
            **rewound_counts,
        }

    @app.post("/api/approvals/{approval_id}/decision")
    async def decide_command(approval_id: str, body: DecisionIn) -> dict[str, Any]:
        return await handle_command_decision(
            approval_id,
            body.decision == "approve",
            always_allow_prefix=body.always_allow_prefix,
        )

    @app.post("/api/questions/{question_id}/answer")
    async def answer_user_question(question_id: str, body: QuestionResponseIn) -> dict[str, Any]:
        resolved = approvals.resolve_question(
            question_id,
            {
                "cancelled": body.cancelled,
                "mode": body.mode,
                "clarification_question": body.clarification_question.strip(),
                "answers": [a.model_dump() for a in body.answers],
            },
        )
        if not resolved:
            raise HTTPException(
                status_code=404,
                detail="Consulta no encontrada o ya expirada.",
            )
        return {"ok": True, "resolved": True, "question_id": question_id}

    # --- Multimodal Upload ---
    @app.post("/api/uploads/media")
    async def upload_media(
        project_id: str = Form(...),
        file: UploadFile = File(...),
        keep_original: bool = Form(False),
        fps: float = Form(1.0),
        max_frames: int = Form(12),
    ) -> dict[str, Any]:
        if not storage.get_project(project_id):
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")

        raw_bytes = await file.read()
        orig_name = Path(file.filename or "upload.bin").name
        suffix = Path(orig_name).suffix.lower()
        content_type = (file.content_type or "").lower()

        cfg.uploads_dir.mkdir(parents=True, exist_ok=True)
        stored_path = cfg.uploads_dir / f"{new_id()}_{orig_name}"
        stored_path.write_bytes(raw_bytes)

        is_video = content_type.startswith("video/") or suffix in {".mp4", ".mov", ".mkv", ".webm", ".avi"}
        is_pdf = content_type == "application/pdf" or suffix == ".pdf"
        try:
            if is_video:
                frames = await asyncio.to_thread(
                    process_video,
                    stored_path,
                    fps=fps,
                    max_frames=max_frames,
                    max_px=cfg.default_image_max_px,
                )
                att = storage.add_attachment(
                    project_id=project_id,
                    kind="video",
                    original_filename=orig_name,
                    stored_path=str(stored_path),
                    processed_frames=frames,
                    metadata={"fps": fps, "max_frames": max_frames},
                )
            elif is_pdf:
                frames, pdf_meta = await asyncio.to_thread(
                    process_pdf,
                    raw_bytes,
                    max_px=cfg.default_image_max_px,
                )
                att = storage.add_attachment(
                    project_id=project_id,
                    kind="pdf",
                    original_filename=orig_name,
                    stored_path=str(stored_path),
                    processed_frames=frames,
                    metadata=pdf_meta,
                )
            else:
                frames = await asyncio.to_thread(
                    process_image_frames,
                    raw_bytes,
                    max_px=cfg.default_image_max_px,
                    keep_original=keep_original,
                )
                first_frame = frames[0]
                att = storage.add_attachment(
                    project_id=project_id,
                    kind="image",
                    original_filename=orig_name,
                    stored_path=str(stored_path),
                    processed_frames=frames,
                    metadata={
                        "original_width": first_frame["original_width"],
                        "original_height": first_frame["original_height"],
                        "width": first_frame["width"],
                        "height": first_frame["height"],
                        "resized": any(bool(f.get("resized")) for f in frames),
                        "tiles": len(frames),
                    },
                )
        except Exception as exc:
            stored_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=400,
                detail=f"No se pudo procesar '{orig_name}'. Usa imagenes, videos o archivos PDF validos ({exc}).",
            ) from exc

        # Preview: primera imagen/pagina procesada (data URL) para miniatura en el cliente.
        frames = att.get("frames") or []
        preview_url = frames[0].get("data_url") if frames else None
        resp_meta = dict(att["metadata"])
        resp_meta.pop("extracted_text", None)

        return {
            "id": att["id"],
            "project_id": att["project_id"],
            "kind": att["kind"],
            "original_filename": att["original_filename"],
            "frame_count": att["frame_count"],
            "metadata": resp_meta,
            "preview_url": preview_url,
            "created_at": att["created_at"],
        }

    @app.get("/api/uploads/attachments/{attachment_id}")
    def get_attachment_info(attachment_id: str) -> dict[str, Any]:
        att = storage.get_attachment(attachment_id)
        if not att:
            raise HTTPException(status_code=404, detail="Adjunto no encontrado")
        meta = dict(att.get("metadata") or {})
        meta.pop("extracted_text", None)
        return {
            "id": att["id"],
            "project_id": att["project_id"],
            "kind": att["kind"],
            "original_filename": att["original_filename"],
            "frame_count": att["frame_count"],
            "metadata": meta,
            "created_at": att["created_at"],
        }

    @app.get("/api/uploads/attachments/{attachment_id}/raw")
    def read_attachment_raw(attachment_id: str) -> FileResponse:
        att = storage.get_attachment(attachment_id)
        if not att:
            raise HTTPException(status_code=404, detail="Adjunto no encontrado")
        stored_path = Path(str(att.get("stored_path") or ""))
        uploads_root = cfg.uploads_dir.resolve()
        try:
            resolved = stored_path.resolve()
        except OSError as exc:
            raise HTTPException(status_code=404, detail="Archivo adjunto no disponible") from exc
        if not resolved.is_relative_to(uploads_root) or not resolved.exists() or not resolved.is_file():
            raise HTTPException(status_code=404, detail="Archivo adjunto no encontrado en disco")
        mime, _ = mimetypes.guess_type(str(resolved))
        if att.get("kind") == "pdf" or resolved.suffix.lower() == ".pdf":
            mime = "application/pdf"
        return FileResponse(
            path=str(resolved),
            media_type=mime or "application/octet-stream",
            headers={"Content-Disposition": "inline"},
        )

    # --- Local Speech-to-Text (faster-whisper + Qwen4 cleanup) ---
    @app.post("/api/audio/transcribe")
    async def transcribe_audio(
        file: UploadFile = File(...),
        project_id: str | None = Form(None),
        language: str = Form("es"),
        model_size: str | None = Form(None),
        interim: bool = Form(False),
        refine: bool = Form(True),
    ) -> dict[str, Any]:
        audio_bytes = await file.read()
        if not audio_bytes:
            return {"raw_text": "", "text": "", "refined": False, "language": language, "duration_s": 0.0}

        ui_cfg = load_ui_settings(cfg.ui_settings_path)
        chosen_model = model_size or str(ui_cfg.get("whisper_model") or cfg.whisper_model)

        project_hints: list[str] = []
        if project_id:
            proj = storage.get_project(project_id)
            if proj:
                try:
                    entries = list_directory_children(Path(proj["root_path"]), ".", max_entries=30)
                    project_hints = [e["name"] for e in entries]
                except Exception:
                    project_hints = []

        result = await asyncio.to_thread(
            speech_transcriber.transcribe_bytes,
            audio_bytes,
            filename=file.filename or "dictation.wav",
            language=language,
            model_size=chosen_model,
            interim=interim,
        )
        raw_text = str(result.get("raw_text") or "").strip()
        final_text = raw_text
        refined = False

        if not interim and refine and raw_text and not orchestrator.is_inference_busy:
            health = await llama.health()
            if health.get("online"):
                final_text, refined = await refine_dictation_with_llm(
                    llama,
                    raw_text,
                    project_hints=project_hints,
                )

        return {
            "raw_text": raw_text,
            "text": final_text,
            "refined": refined,
            "language": result.get("language", language),
            "duration_s": result.get("duration_s", 0.0),
        }

    # --- PTY Terminal WebSocket ---
    @app.websocket("/ws/terminal/{project_id}")
    async def terminal_pty_ws(
        ws: WebSocket,
        project_id: str,
        shell: str = "powershell",
        cwd: str = ".",
        cols: int = 120,
        rows: int = 30,
        session_id: str | None = None,
    ) -> None:
        """Real PTY terminal: bridges xterm.js client to a system shell via pywinpty."""
        from app.pty_bridge import run_pty_websocket

        project = storage.get_project(project_id)
        if not project:
            await ws.close(code=4004)
            return

        project_root = storage.resolve_workspace_root(project, session_id)
        target_cwd = project_root
        if cwd and cwd != ".":
            try:
                candidate = resolve_safe_path(project_root, cwd)
                if candidate.exists() and candidate.is_dir():
                    target_cwd = candidate
            except WorkspaceSecurityError:
                target_cwd = project_root

        await run_pty_websocket(ws, shell=shell, cwd=str(target_cwd), cols=cols, rows=rows)

    # --- WebSocket Streaming ---
    @app.websocket("/ws/sessions/{session_id}")
    async def session_ws(ws: WebSocket, session_id: str) -> None:
        if not storage.get_session(session_id):
            await ws.close(code=4004)
            return

        await hub.connect(session_id, ws)
        ws_tasks: set[asyncio.Task[Any]] = getattr(app.state, "ws_tasks", set())
        app.state.ws_tasks = ws_tasks

        async def emit(ev: dict[str, Any]) -> None:
            await hub.broadcast(session_id, ev)

        async def run_ws_turn(req: ChatTurnRequest) -> None:
            try:
                await orchestrator.run_turn(session_id=session_id, req=req, emit_event=emit)
            except Exception as exc:
                detail = f"{type(exc).__name__}: {exc}"
                err_msg = None
                try:
                    err_msg = storage.add_message(session_id, "error", detail)
                except Exception:
                    err_msg = None
                payload: dict[str, Any] = {"type": "error", "detail": detail}
                if err_msg is not None:
                    payload["message"] = err_msg
                await emit(payload)

        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    await ws.send_json({"type": "error", "detail": "JSON invalido"})
                    continue

                action = msg.get("action")
                if action == "start_turn":
                    if orchestrator.is_running(session_id):
                        await ws.send_json({"type": "error", "detail": "Ya hay una ejecucion activa"})
                        continue
                    raw_ec = msg.get("editor_context")
                    editor_ctx = None
                    if isinstance(raw_ec, dict):
                        try:
                            editor_ctx = EditorContextIn.model_validate(raw_ec)
                        except Exception:
                            editor_ctx = None
                    req = ChatTurnRequest(
                        content=str(msg.get("content", "")),
                        mode=msg.get("mode", "execute"),
                        reasoning_effort=msg.get("reasoning_effort", "auto"),
                        diff_policy=msg.get("diff_policy", "auto"),
                        auto_approve_readonly_cmds=bool(msg.get("auto_approve_readonly_cmds", True)),
                        command_policy=msg.get("command_policy"),
                        attachments=list(msg.get("attachments", [])),
                        editor_context=editor_ctx,
                    )
                    task = asyncio.create_task(run_ws_turn(req))
                    ws_tasks.add(task)
                    task.add_done_callback(ws_tasks.discard)
                elif action == "cancel":
                    orchestrator.cancel_session(session_id)
                elif action == "diff_decision":
                    asyncio.create_task(
                        handle_diff_decision(str(msg.get("diff_id", "")), msg.get("decision") == "approve")
                    )
                elif action == "command_decision":
                    asyncio.create_task(
                        handle_command_decision(
                            str(msg.get("approval_id", "")),
                            msg.get("decision") == "approve",
                            always_allow_prefix=msg.get("always_allow_prefix"),
                        )
                    )
                elif action == "question_answer":
                    q_id = str(msg.get("question_id", ""))
                    approvals.resolve_question(
                        q_id,
                        {
                            "cancelled": bool(msg.get("cancelled", False)),
                            "mode": str(msg.get("mode") or "answer"),
                            "clarification_question": str(msg.get("clarification_question") or "").strip(),
                            "answers": list(msg.get("answers", [])),
                        },
                    )
        except WebSocketDisconnect:
            hub.disconnect(session_id, ws)
        finally:
            hub.disconnect(session_id, ws)

    return app


app = create_app()
