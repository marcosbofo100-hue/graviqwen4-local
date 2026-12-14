"""Pruebas del pipeline multimodal (redimensionado Pillow 4K->1280px y extraccion ffmpeg)."""

from __future__ import annotations

import base64
import io
import subprocess
from pathlib import Path

from PIL import Image

from app.config import resolve_ffmpeg_binary
from app.multimodal import process_image, process_image_frames, process_pdf, process_video


def test_process_image_resizes_4k_and_preserves_original_when_requested() -> None:
    img = Image.new("RGB", (3840, 2160), (20, 40, 80))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()

    resized = process_image(raw, max_px=1280, keep_original=False)
    assert resized["original_width"] == 3840
    assert resized["original_height"] == 2160
    assert resized["width"] == 1280
    assert resized["height"] == 720
    assert resized["resized"] is True
    assert resized["data_url"].startswith("data:image/jpeg;base64,")

    b64_part = resized["data_url"].split(",", 1)[1]
    with Image.open(io.BytesIO(base64.b64decode(b64_part))) as decoded:
        assert decoded.size == (1280, 720)

    original = process_image(raw, max_px=1280, keep_original=True)
    assert original["width"] == 3840
    assert original["height"] == 2160
    assert original["resized"] is False


def test_process_image_flattens_opaque_rgba_screenshot_to_jpeg() -> None:
    """Capturas RGBA opacas de Windows se comprimen como JPEG rapido, conservando PNG si hay transparencia real."""
    opaque_rgba = Image.new("RGBA", (800, 600), (30, 40, 60, 255))
    b1 = io.BytesIO()
    opaque_rgba.save(b1, format="PNG")
    out1 = process_image(b1.getvalue(), max_px=1280, keep_original=False)
    assert out1["mime"] == "image/jpeg"
    assert out1["data_url"].startswith("data:image/jpeg;base64,")

    transparent_rgba = Image.new("RGBA", (200, 200), (30, 40, 60, 0))
    b2 = io.BytesIO()
    transparent_rgba.save(b2, format="PNG")
    out2 = process_image(b2.getvalue(), max_px=1280, keep_original=False)
    assert out2["mime"] == "image/png"


def test_speech_in_memory_wav_decode_avoids_tempfile() -> None:
    import io
    import wave
    import numpy as np
    from app.speech import SpeechTranscriber

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        samples = (np.sin(np.linspace(0, 10, 1600)) * 10000).astype(np.int16)
        wf.writeframes(samples.tobytes())

    arr = SpeechTranscriber._decode_wav_float32_16k(buf.getvalue())
    assert arr is not None
    assert arr.dtype == np.float32
    assert arr.shape == (1600,)
    assert SpeechTranscriber._decode_wav_float32_16k(b"not a wav") is None


def test_process_video_extracts_frames_with_ffmpeg(tmp_path: Path) -> None:
    ffmpeg_bin = resolve_ffmpeg_binary()
    assert ffmpeg_bin is not None, "ffmpeg debe estar instalado"

    video_path = tmp_path / "sample.mp4"
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=3:size=640x360:rate=10",
            "-pix_fmt",
            "yuv420p",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr

    frames = process_video(video_path, fps=1.0, max_frames=8, max_px=1280)
    assert 2 <= len(frames) <= 8
    assert frames[0]["label"].startswith("t=")
    assert frames[0]["data_url"].startswith("data:image/jpeg;base64,")
    assert frames[0]["width"] == 640
    assert frames[0]["height"] == 360


def test_process_image_frames_tiles_tall_landing_preserving_readable_width() -> None:
    """Capturas verticales largas (p. ej. 1294x5122) se dividen en franjas a ~1280px de ancho sin aplastarse."""
    tall = Image.new("RGB", (1294, 5122), (245, 245, 250))
    buf = io.BytesIO()
    tall.save(buf, format="PNG")

    frames = process_image_frames(buf.getvalue(), max_px=1280, keep_original=False, max_tiles=5)
    assert len(frames) == 5
    for idx, f in enumerate(frames):
        assert f["original_width"] == 1294
        assert f["original_height"] == 5122
        assert f["width"] == 1280
        assert f["height"] >= 1000
        assert f["resized"] is True
        assert f"franja {idx + 1}/5" in f["label"]
    assert frames[-1]["label"].endswith("5067px)")

    mobile = Image.new("RGB", (375, 2400), (245, 245, 250))
    mbuf = io.BytesIO()
    mobile.save(mbuf, format="PNG")
    mframes = process_image_frames(mbuf.getvalue(), max_px=1280, keep_original=False, max_tiles=5)
    assert len(mframes) >= 2
    assert all(f["width"] == 375 for f in mframes)


def test_process_pdf_extracts_text_and_renders_pages() -> None:
    """process_pdf extrae texto por pagina y renderiza miniaturas/paginas para analisis multimodal."""
    import pymupdf

    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 72), "Especificacion tecnica Qwen4 PDF - Pagina 1", fontsize=14)
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 72), "Requisitos funcionales y pruebas - Pagina 2", fontsize=14)
    pdf_bytes = doc.tobytes()
    doc.close()

    frames, meta = process_pdf(pdf_bytes, max_px=1280)
    assert meta["page_count"] == 2
    assert meta["rendered_pages"] == 2
    assert meta["has_text"] is True
    assert "Especificacion tecnica Qwen4 PDF" in meta["extracted_text"]
    assert "Requisitos funcionales" in meta["extracted_text"]
    assert len(frames) == 2
    assert frames[0]["label"] == "pagina 1/2"
    assert frames[0]["data_url"].startswith("data:image/jpeg;base64,")

