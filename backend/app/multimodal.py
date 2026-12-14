"""Preprocesamiento multimodal local: redimensionado de imagenes (Pillow) y frames de video (ffmpeg)."""

from __future__ import annotations

import base64
import io
import math
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image

from .config import resolve_ffmpeg_binary


def _encode_pil_frame(
    work: Image.Image,
    *,
    orig_w: int,
    orig_h: int,
    label: str = "image",
    resized: bool = False,
    keep_original: bool = False,
) -> dict[str, Any]:
    """Codifica un frame PIL en JPEG/PNG base64 respetando transparencia real."""
    out_w, out_h = work.size
    buf = io.BytesIO()
    if work.mode in ("RGBA", "LA", "P"):
        rgba = work.convert("RGBA")
        alpha_min, _ = rgba.getchannel("A").getextrema()
        has_meaningful_alpha = alpha_min < 250
        if has_meaningful_alpha and keep_original:
            work.save(buf, format="PNG", compress_level=4)
            mime = "image/png"
        elif has_meaningful_alpha:
            rgba.save(buf, format="PNG", compress_level=4)
            mime = "image/png"
        else:
            rgba.convert("RGB").save(buf, format="JPEG", quality=88)
            mime = "image/jpeg"
    else:
        if work.mode != "RGB":
            work = work.convert("RGB")
        work.save(buf, format="JPEG", quality=88)
        mime = "image/jpeg"

    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return {
        "label": label,
        "original_width": orig_w,
        "original_height": orig_h,
        "width": out_w,
        "height": out_h,
        "resized": resized,
        "mime": mime,
        "data_url": f"data:{mime};base64,{b64}",
    }


def process_image(
    image_bytes: bytes,
    *,
    max_px: int = 1280,
    keep_original: bool = False,
) -> dict[str, Any]:
    """Redimensiona una imagen conservando proporcion y devuelve su data URL base64."""
    with Image.open(io.BytesIO(image_bytes)) as im:
        orig_w, orig_h = im.size
        work = im.copy()

    if not keep_original and max(orig_w, orig_h) > max_px:
        work.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)

    out_w, out_h = work.size
    return _encode_pil_frame(
        work,
        orig_w=orig_w,
        orig_h=orig_h,
        label="image",
        resized=(out_w != orig_w or out_h != orig_h),
        keep_original=keep_original,
    )


def process_image_frames(
    image_bytes: bytes,
    *,
    max_px: int = 1280,
    keep_original: bool = False,
    max_tiles: int = 5,
) -> list[dict[str, Any]]:
    """Preprocesa una imagen; si es muy alta o panoramica, la divide en franjas traslapadas legibles."""
    with Image.open(io.BytesIO(image_bytes)) as im:
        orig_w, orig_h = im.size
        work = im.copy()

    if keep_original:
        return [
            _encode_pil_frame(
                work,
                orig_w=orig_w,
                orig_h=orig_h,
                label="image",
                resized=False,
                keep_original=True,
            )
        ]

    # Capturas verticales largas (ej. landings desktop o moviles): dividir en franjas a ancho legible
    if orig_h > max_px and orig_w >= 320 and (orig_h / max(1, orig_w)) >= 2.0:
        target_w = min(orig_w, max_px)
        target_h = max(1, round(orig_h * (target_w / orig_w)))
        if (target_w, target_h) != (orig_w, orig_h):
            work = work.resize((target_w, target_h), Image.Resampling.LANCZOS)

        n_tiles = max(2, min(max_tiles, math.ceil(target_h / (max_px * 0.88))))
        overlap = max(64, round(target_h * 0.04))
        tile_h = min(target_h, math.ceil((target_h + (n_tiles - 1) * overlap) / n_tiles))
        step = max(1, (target_h - tile_h) // (n_tiles - 1))

        frames: list[dict[str, Any]] = []
        for idx in range(n_tiles):
            y0 = (target_h - tile_h) if idx == n_tiles - 1 else min(idx * step, target_h - tile_h)
            y1 = min(target_h, y0 + tile_h)
            crop = work.crop((0, y0, target_w, y1))
            frames.append(
                _encode_pil_frame(
                    crop,
                    orig_w=orig_w,
                    orig_h=orig_h,
                    label=f"franja {idx + 1}/{n_tiles} (vertical y={y0}-{y1}px)",
                    resized=True,
                    keep_original=False,
                )
            )
        return frames

    # Capturas horizontales panoramicas: dividir en franjas horizontales traslapadas
    if orig_w > max_px and orig_h >= 320 and (orig_w / max(1, orig_h)) >= 2.5:
        target_h = min(orig_h, max_px)
        target_w = max(1, round(orig_w * (target_h / orig_h)))
        if (target_w, target_h) != (orig_w, orig_h):
            work = work.resize((target_w, target_h), Image.Resampling.LANCZOS)

        n_tiles = max(2, min(max_tiles, math.ceil(target_w / (max_px * 0.88))))
        overlap = max(64, round(target_w * 0.04))
        tile_w = min(target_w, math.ceil((target_w + (n_tiles - 1) * overlap) / n_tiles))
        step = max(1, (target_w - tile_w) // (n_tiles - 1))

        frames = []
        for idx in range(n_tiles):
            x0 = (target_w - tile_w) if idx == n_tiles - 1 else min(idx * step, target_w - tile_w)
            x1 = min(target_w, x0 + tile_w)
            crop = work.crop((x0, 0, x1, target_h))
            frames.append(
                _encode_pil_frame(
                    crop,
                    orig_w=orig_w,
                    orig_h=orig_h,
                    label=f"franja {idx + 1}/{n_tiles} (horizontal x={x0}-{x1}px)",
                    resized=True,
                    keep_original=False,
                )
            )
        return frames

    if max(orig_w, orig_h) > max_px:
        work.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)

    out_w, out_h = work.size
    return [
        _encode_pil_frame(
            work,
            orig_w=orig_w,
            orig_h=orig_h,
            label="image",
            resized=(out_w != orig_w or out_h != orig_h),
            keep_original=False,
        )
    ]


def process_video(
    video_path: Path,
    *,
    fps: float = 1.0,
    max_frames: int = 12,
    max_px: int = 1280,
) -> list[dict[str, Any]]:
    """Extrae fotogramas clave de un video usando ffmpeg y los codifica en JPEG base64."""
    ffmpeg_bin = resolve_ffmpeg_binary()
    if not ffmpeg_bin:
        raise RuntimeError("ffmpeg no esta disponible en el sistema para procesar videos.")

    safe_fps = max(0.2, min(fps, 5.0))
    safe_max_frames = max(1, min(max_frames, 16))

    with tempfile.TemporaryDirectory(prefix="qwen4_frames_") as tmp_dir:
        out_pattern = str(Path(tmp_dir) / "frame_%04d.jpg")
        vf_filter = f"fps={safe_fps},scale='min({max_px},iw)':-2"
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(video_path),
                "-vf",
                vf_filter,
                "-q:v",
                "3",
                out_pattern,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg fallo extrayendo fotogramas: {proc.stderr.strip()}")

        all_frames = sorted(Path(tmp_dir).glob("frame_*.jpg"))
        if not all_frames:
            raise RuntimeError("No se extrajo ningun fotograma del video proporcionado.")

        if len(all_frames) > safe_max_frames:
            step = (len(all_frames) - 1) / float(safe_max_frames - 1) if safe_max_frames > 1 else 0
            selected = [all_frames[round(i * step)] for i in range(safe_max_frames)]
        else:
            selected = all_frames

        encoded: list[dict[str, Any]] = []
        for idx, frame_file in enumerate(selected):
            raw = frame_file.read_bytes()
            with Image.open(io.BytesIO(raw)) as fim:
                fw, fh = fim.size
            # Estimar marca de tiempo aproximada segun indice original
            orig_idx = all_frames.index(frame_file)
            ts_sec = round(orig_idx / safe_fps, 2)
            b64 = base64.b64encode(raw).decode("ascii")
            encoded.append(
                {
                    "index": idx,
                    "timestamp_s": ts_sec,
                    "label": f"t={ts_sec:.1f}s",
                    "width": fw,
                    "height": fh,
                    "mime": "image/jpeg",
                    "data_url": f"data:image/jpeg;base64,{b64}",
                }
            )
        return encoded


def process_pdf(
    pdf_bytes: bytes,
    *,
    max_px: int = 1280,
    max_render_pages: int = 6,
    max_text_chars: int = 36_000,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Extrae texto por pagina y renderiza paginas clave de un PDF para analisis multimodal."""
    import pymupdf

    if not pdf_bytes:
        raise ValueError("El archivo PDF esta vacio.")

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        page_count = len(doc)
        if page_count <= 0:
            raise ValueError("El PDF no contiene paginas.")

        page_texts: list[str] = []
        sparse_pages: list[int] = []
        for idx in range(page_count):
            txt = (doc[idx].get_text("text") or "").strip()
            page_texts.append(txt)
            if len(txt) < 80:
                sparse_pages.append(idx)

        joined_parts: list[str] = []
        acc_len = 0
        text_truncated = False
        for idx, txt in enumerate(page_texts):
            if not txt:
                continue
            section = f"[Pagina {idx + 1}/{page_count}]\n{txt}"
            if acc_len + len(section) > max_text_chars:
                remain = max(0, max_text_chars - acc_len)
                if remain > 60:
                    joined_parts.append(section[:remain])
                text_truncated = True
                break
            joined_parts.append(section)
            acc_len += len(section) + 2
        extracted_text = "\n\n".join(joined_parts)

        # Seleccionar paginas a renderizar: todas si son pocas/escaneadas, o portada + escasas si es extenso con texto
        if page_count <= max_render_pages or len(extracted_text) < 200:
            render_indices = list(range(min(page_count, max_render_pages)))
        else:
            chosen: list[int] = [0]
            for sp in sparse_pages:
                if sp not in chosen and len(chosen) < max_render_pages:
                    chosen.append(sp)
            render_indices = sorted(chosen)

        frames: list[dict[str, Any]] = []
        zoom = 150.0 / 72.0
        matrix = pymupdf.Matrix(zoom, zoom)
        for p_idx in render_indices:
            pix = doc[p_idx].get_pixmap(matrix=matrix, alpha=False)
            im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            orig_w, orig_h = im.size
            resized = False
            if max(orig_w, orig_h) > max_px:
                im.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
                resized = True
            frames.append(
                _encode_pil_frame(
                    im,
                    orig_w=orig_w,
                    orig_h=orig_h,
                    label=f"pagina {p_idx + 1}/{page_count}",
                    resized=resized,
                    keep_original=False,
                )
            )
    finally:
        doc.close()

    first_frame = frames[0] if frames else {}
    meta: dict[str, Any] = {
        "page_count": page_count,
        "rendered_pages": len(frames),
        "has_text": bool(extracted_text),
        "text_truncated": text_truncated,
        "extracted_text": extracted_text,
        "width": first_frame.get("width"),
        "height": first_frame.get("height"),
    }
    return frames, meta
