"""Routers de uploads multimodales y transcripcion de audio local."""

from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from ..config import load_ui_settings
from ..multimodal import process_image_frames, process_pdf, process_video
from ..speech import collect_project_symbols, rank_project_files, refine_dictation_with_llm
from ..storage import new_id
from ..workspace import list_all_files
from .deps import AppState


def register(app: FastAPI, st: AppState) -> None:
    cfg = st.cfg
    storage = st.storage
    speech_transcriber = st.transcriber
    orchestrator = st.orchestrator
    llama = st.llama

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
        session_id: str | None = Form(None),
        draft_context: str | None = Form(None),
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
                # Contexto real para el refinado: archivos recursivos
                # rankeados por el dictado + historial de la sesion +
                # borrador ya escrito. Antes solo se pasaban los 30
                # hijos de la raiz, sin historial ni borrador.
                project_files: list[str] = []
                project_root: Path | None = None
                recent_context: list[dict[str, str]] = []
                extra_terms: list[str] = []
                if project_id:
                    proj = storage.get_project(project_id)
                    if proj:
                        try:
                            project_root = Path(proj["root_path"])
                            project_files = list_all_files(project_root, max_files=5000)
                        except Exception:
                            project_files = []
                            project_root = None
                if session_id:
                    try:
                        sess = storage.get_session(session_id)
                        if not sess or not sess.get("project_id") or not project_id or sess["project_id"] == project_id:
                            msgs, _, _ = storage.list_messages_page(session_id, limit=6)
                            for msg in msgs:
                                role = str(msg.get("role") or "")
                                content = str(msg.get("content") or "").strip()
                                if role in {"user", "assistant"} and content:
                                    recent_context.append({"role": role, "content": content})
                                    extra_terms.append(content)
                    except Exception:
                        recent_context = []
                project_symbols: list[dict[str, str]] = []
                if project_root and project_files:
                    try:
                        project_symbols = await asyncio.to_thread(
                            collect_project_symbols,
                            project_root,
                            project_files,
                            raw_text,
                            extra_terms=extra_terms,
                            limit=25,
                        )
                    except Exception:
                        project_symbols = []
                final_text, refined = await refine_dictation_with_llm(
                    llama,
                    raw_text,
                    project_files=rank_project_files(project_files, raw_text, extra_terms=extra_terms),
                    project_symbols=project_symbols,
                    recent_context=recent_context,
                    draft_context=(draft_context or "")[:1500] or None,
                    language=language,
                )

        return {
            "raw_text": raw_text,
            "text": final_text,
            "refined": refined,
            "language": result.get("language", language),
            "duration_s": result.get("duration_s", 0.0),
        }