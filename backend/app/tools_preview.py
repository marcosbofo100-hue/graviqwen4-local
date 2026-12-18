"""Herramienta nativa de previsualizacion visual web (`render_preview`).

Renderiza archivos HTML locales o URLs localhost en un navegador headless
(Playwright si esta instalado, o Microsoft Edge/Chrome nativo de Windows),
captura franjas visuales listas para `inspect_image`/vision y recoge errores
de consola/red cuando el motor lo soporta.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .multimodal import process_image_frames
from .storage import Storage
from .workspace import WorkspaceSecurityError, resolve_safe_path


def _find_chromium_binary() -> str | None:
    """Localiza Edge o Chrome instalado localmente en Windows/Linux/macOS."""
    for name in ("msedge", "chrome", "google-chrome", "chromium", "brave"):
        found = shutil.which(name)
        if found:
            return found
    win_candidates = (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
    )
    for cand in win_candidates:
        if cand and Path(cand).is_file():
            return cand
    return None


def _parse_viewport(raw: str | None) -> tuple[int, int]:
    text = str(raw or "1440x900").strip().lower()
    m = re.match(r"^(\d{3,4})\s*x\s*(\d{3,4})$", text)
    if not m:
        return (1440, 900)
    w = max(320, min(2560, int(m.group(1))))
    h = max(320, min(4000, int(m.group(2))))
    return (w, h)


def _resolve_preview_target(project_root: Path, raw_target: str) -> tuple[str, str]:
    """Valida y resuelve el objetivo de render_preview (archivo HTML local o URL localhost)."""
    clean = str(raw_target or "").strip()
    if not clean:
        raise ValueError("Debes indicar 'target' (ruta relativa de archivo HTML o URL http://localhost/127.0.0.1).")

    if clean.lower().startswith(("http://", "https://")):
        parsed = urlparse(clean)
        host = (parsed.hostname or "").strip().lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise WorkspaceSecurityError(
                "Por seguridad, `render_preview` solo admite archivos HTML del proyecto o URLs locales (localhost / 127.0.0.1)."
            )
        return clean, clean

    target_path = resolve_safe_path(project_root, clean)
    if not target_path.exists() or not target_path.is_file():
        raise FileNotFoundError(f"Archivo no encontrado para previsualizar: {clean}")
    rel = target_path.relative_to(project_root).as_posix()
    return target_path.resolve().as_uri(), rel


def _capture_with_playwright(
    url: str,
    out_png: Path,
    *,
    width: int,
    height: int,
    full_page: bool,
    wait_ms: int,
) -> dict[str, Any] | None:
    """Captura con Playwright si esta disponible en el entorno Python."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
    except Exception:
        return None

    console_errors: list[str] = []
    failed_requests: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            page.on(
                "console",
                lambda msg: console_errors.append(f"[{msg.type}] {msg.text}")
                if msg.type in ("error", "warning") and len(console_errors) < 20
                else None,
            )
            page.on(
                "pageerror",
                lambda exc: console_errors.append(f"[pageerror] {exc}") if len(console_errors) < 20 else None,
            )
            page.on(
                "response",
                lambda res: failed_requests.append(f"{res.status} {res.url}")
                if res.status >= 400 and len(failed_requests) < 20
                else None,
            )
            page.goto(url, wait_until="networkidle", timeout=20000)
            if wait_ms > 0:
                page.wait_for_timeout(min(5000, wait_ms))
            doc_height = int(page.evaluate("() => Math.max(document.body.scrollHeight, document.documentElement.scrollHeight)") or height)
            page.screenshot(path=str(out_png), full_page=full_page)
        finally:
            browser.close()

    return {
        "engine": "playwright",
        "doc_height": doc_height,
        "console_errors": console_errors,
        "failed_requests": failed_requests,
    }


def _capture_with_chromium_cli(
    url: str,
    out_png: Path,
    *,
    width: int,
    height: int,
    full_page: bool,
    wait_ms: int,
) -> dict[str, Any]:
    """Captura headless usando Edge/Chrome nativo instalado en el sistema."""
    browser_bin = _find_chromium_binary()
    if not browser_bin:
        raise RuntimeError(
            "No se encontro Playwright ni un navegador Chromium local (Edge/Chrome) para ejecutar render_preview."
        )

    eff_height = max(height, 2400) if full_page else height
    cmd = [
        browser_bin,
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-scrollbars",
        f"--virtual-time-budget={max(300, min(8000, wait_ms))}",
        f"--window-size={width},{eff_height}",
        f"--screenshot={out_png}",
        url,
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=25,
        creationflags=creationflags,
    )
    if proc.returncode != 0 or not out_png.exists() or out_png.stat().st_size == 0:
        err_tail = (proc.stderr or proc.stdout or "").strip()[-300:]
        raise RuntimeError(f"Error al capturar vista previa con navegador headless (code={proc.returncode}): {err_tail}")

    return {
        "engine": Path(browser_bin).stem.lower(),
        "doc_height": eff_height,
        "console_errors": [],
        "failed_requests": [],
    }


def render_preview_sync(
    *,
    project_root: Path,
    storage: Storage,
    project_id: str,
    target: str,
    viewport: str = "1440x900",
    full_page: bool = True,
    wait_ms: int = 1200,
    max_px: int = 1280,
) -> dict[str, Any]:
    """Renderiza una pagina web/HTML local y guarda la captura como adjunto visual inspeccionable."""
    url, label = _resolve_preview_target(project_root, target)
    width, height = _parse_viewport(viewport)
    eff_max_px = max(480, min(1600, int(max_px or 1280)))

    with tempfile.TemporaryDirectory(prefix="qwen4_preview_") as tmp_dir:
        out_png = Path(tmp_dir) / "preview.png"
        meta_cap = _capture_with_playwright(
            url,
            out_png,
            width=width,
            height=height,
            full_page=full_page,
            wait_ms=wait_ms,
        )
        if meta_cap is None:
            meta_cap = _capture_with_chromium_cli(
                url,
                out_png,
                width=width,
                height=height,
                full_page=full_page,
                wait_ms=wait_ms,
            )

        raw_bytes = out_png.read_bytes()
        frames = process_image_frames(raw_bytes, max_px=eff_max_px, keep_original=False, max_tiles=4)
        first = frames[0]
        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", label)[:60] or "preview"
        att = storage.add_attachment(
            project_id=project_id,
            kind="image",
            original_filename=f"preview_{safe_name}.png",
            stored_path="",
            processed_frames=frames,
            metadata={
                "original_width": first["original_width"],
                "original_height": first["original_height"],
                "width": first["width"],
                "height": first["height"],
                "resized": any(bool(f.get("resized")) for f in frames),
                "tiles": len(frames),
                "source": "render_preview",
                "preview_target": label,
                "viewport": f"{width}x{height}",
                "engine": meta_cap["engine"],
            },
        )

    return {
        "ok": True,
        "attachment_id": att["id"],
        "target": label,
        "engine": meta_cap["engine"],
        "viewport": f"{width}x{height}",
        "full_page": full_page,
        "strip_count": len(frames),
        "width": first["original_width"],
        "height": first["original_height"],
        "console_errors": meta_cap.get("console_errors") or [],
        "failed_requests": meta_cap.get("failed_requests") or [],
    }
