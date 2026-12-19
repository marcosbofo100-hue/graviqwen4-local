"""Routers de proyectos: archivos, arbol, busqueda, git, fs y terminal."""

from __future__ import annotations

import asyncio
import mimetypes
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response

from ..tools import execute_powershell_command
from ..workspace import (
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
from ..models import (
    FileWriteIn,
    FsCopyIn,
    FsCreateIn,
    FsRenameIn,
    FsRevealIn,
    ProjectCreate,
    ProjectOut,
    SearchReplaceIn,
    TerminalExecIn,
)
from .deps import AppState


def register(app: FastAPI, st: AppState) -> None:
    cfg = st.cfg
    storage = st.storage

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

    @app.delete("/api/projects/{project_id}")
    def delete_project(project_id: str) -> dict[str, Any]:
        """Quita el proyecto de la lista de recientes (no borra archivos del disco).

        Elimina en cascada sus sesiones, mensajes y diffs de la base de datos.
        """
        proj = storage.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        if proj.get("is_scratch"):
            raise HTTPException(status_code=400, detail="El proyecto 'Sin proyecto' no se puede quitar")
        storage.delete_project(project_id)
        return {"ok": True, "deleted": project_id}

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
        image_exts = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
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

    # Shim de almacenamiento para la previsualizacion: los iframe sandbox sin
    # allow-same-origin tienen origen opaco y localStorage/sessionStorage lanzan
    # SecurityError, lo que puede romper scripts de pagina (p.ej. un juego que lee
    # su record). El shim solo se activa si el acceso real falla y sustituye el
    # almacenamiento por uno en memoria, sin exponer nada del origen de la app.
    _PREVIEW_STORAGE_SHIM = (
        "<script>(function(){function shim(name){try{var s=window[name];"
        "s.setItem('__probe__','1');s.removeItem('__probe__');return;}catch(e){}"
        "var mem={};var api={getItem:function(k){return Object.prototype.hasOwnProperty.call(mem,k)?mem[k]:null},"
        "setItem:function(k,v){mem[k]=String(v)},removeItem:function(k){delete mem[k]},"
        "clear:function(){mem={}},key:function(i){var ks=Object.keys(mem);return i<ks.length?ks[i]:null}};"
        "try{Object.defineProperty(api,'length',{get:function(){return Object.keys(mem).length}});}catch(e){}"
        "try{Object.defineProperty(window,name,{value:api,configurable:true});}catch(e){try{window[name]=api;}catch(e2){}}}"
        "shim('localStorage');shim('sessionStorage');})();</script>"
    )

    def _inject_preview_shim(html_text: str) -> str:
        m = re.search(r"<head[^>]*>", html_text, re.IGNORECASE)
        if m:
            pos = m.end()
        else:
            m2 = re.search(r"<html[^>]*>", html_text, re.IGNORECASE)
            pos = m2.end() if m2 else 0
        return html_text[:pos] + _PREVIEW_STORAGE_SHIM + html_text[pos:]

    @app.get("/api/projects/{project_id}/preview/{file_path:path}")
    def read_project_preview(
        project_id: str,
        file_path: str,
        session_id: str | None = None,
    ) -> FileResponse:
        """Sirve archivos HTML/CSS/JS/SVG/assets con ruta limpia para previsualizacion externa."""
        # Los sub-recursos relativos (css/, js/, imagenes) NO heredan el query ?session_id,
        # por lo que en modo 'Sin proyecto' se acepta el prefijo de sesion en la ruta:
        # /preview/session_<id>/css/style.css -> raiz de la sesion + css/style.css
        proj = storage.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        if proj.get("is_scratch") and not session_id:
            first, _, rest = file_path.partition("/")
            m = re.match(r"^session_([A-Za-z0-9_-]+)$", first)
            if m and rest:
                candidate = m.group(1)
                sess = storage.get_session(candidate)
                if sess and sess["project_id"] == project_id:
                    session_id = candidate
                    file_path = rest
        _proj, root = _resolve_project_session_root(project_id, session_id)
        try:
            target = resolve_safe_path(root, file_path)
        except WorkspaceSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="Archivo no encontrado")
        ext = target.suffix.lower()
        mime, _ = mimetypes.guess_type(str(target))
        if ext in (".html", ".htm"):
            mime = "text/html; charset=utf-8"
        elif ext == ".svg":
            mime = "image/svg+xml"
        elif ext == ".css":
            mime = "text/css; charset=utf-8"
        elif ext in (".js", ".mjs"):
            mime = "application/javascript; charset=utf-8"
        if ext in (".html", ".htm"):
            try:
                html_text = target.read_text(encoding="utf-8", errors="replace")
            except OSError:
                html_text = None
            if html_text is not None:
                return Response(
                    content=_inject_preview_shim(html_text),
                    media_type="text/html; charset=utf-8",
                    headers={
                        "Content-Disposition": "inline",
                        "Cache-Control": "no-store",
                    },
                )
        return FileResponse(
            path=str(target),
            media_type=mime or "application/octet-stream",
            headers={
                "Content-Disposition": "inline",
                "Cache-Control": "no-store",
            },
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