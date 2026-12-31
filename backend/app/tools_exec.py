"""Ejecución de comandos PowerShell confinada al proyecto (extraído de tools.py).

Implementa la ejecución síncrona con archivos temporales (evita bloqueos de
pipes heredados en Windows), limpieza del entorno del venv interno y
tail incremental opcional vía `on_output`.
"""

from __future__ import annotations

import codecs
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .workspace import resolve_safe_path


BACKEND_VENV_DIR = (Path(__file__).resolve().parents[1] / ".venv").resolve()


def _kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    """Termina de forma segura el subproceso y su arbol hijo (Windows/POSIX)."""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        except Exception:
            pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _clean_child_env() -> dict[str, str]:
    """Elimina el .venv interno de Qwen4 de PATH y VIRTUAL_ENV para no contaminar proyectos del usuario."""
    env = os.environ.copy()
    venv_str = str(BACKEND_VENV_DIR).lower()

    cur_venv = env.get("VIRTUAL_ENV", "")
    if cur_venv and Path(cur_venv).resolve() == BACKEND_VENV_DIR:
        env.pop("VIRTUAL_ENV", None)
    if env.get("UV_PROJECT_ENVIRONMENT"):
        env.pop("UV_PROJECT_ENVIRONMENT", None)

    raw_path = env.get("PATH", "")
    if raw_path:
        cleaned_parts = [
            part
            for part in raw_path.split(os.pathsep)
            if part and venv_str not in part.lower()
        ]
        env["PATH"] = os.pathsep.join(cleaned_parts)
    return env


def execute_powershell_command(
    project_root: Path,
    cwd_rel: str,
    command: str,
    timeout_s: int = 60,
    on_output: Callable[[str, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[int, str, str]:
    """Ejecuta PowerShell de forma sincrona evitando bloqueos de pipes heredados en Windows."""
    if cancel_event is not None and cancel_event.is_set():
        return -2, "", "Comando cancelado por el usuario."
    cwd_path = resolve_safe_path(project_root, cwd_rel)
    if not cwd_path.exists() or not cwd_path.is_dir():
        return -1, "", f"Directorio de trabajo invalido: {cwd_rel}"

    wrapped_cmd = f"[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; {command}"
    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

    # Usar archivos temporales independientes (no pipes) evita bloqueos de EOF con
    # subprocesos en segundo plano (Start-Process) y permite tail incremental seguro.
    with tempfile.TemporaryDirectory(prefix="qwen4_cmd_", ignore_cleanup_errors=True) as tmp_dir:
        out_path = Path(tmp_dir) / "stdout.log"
        err_path = Path(tmp_dir) / "stderr.log"
        out_f = out_path.open("wb")
        err_f = err_path.open("wb")
        try:
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", wrapped_cmd],
                cwd=str(cwd_path),
                env=_clean_child_env(),
                stdin=subprocess.DEVNULL,
                stdout=out_f,
                stderr=err_f,
                **popen_kwargs,
            )
        finally:
            out_f.close()
            err_f.close()

        timed_out = False
        cancelled = False
        if on_output is None and cancel_event is None:
            try:
                proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_process_tree(proc)
        else:
            dec_out = codecs.getincrementaldecoder("utf-8")(errors="replace") if on_output is not None else None
            dec_err = codecs.getincrementaldecoder("utf-8")(errors="replace") if on_output is not None else None
            pos_out = 0
            pos_err = 0

            def _drain(final: bool = False) -> None:
                nonlocal pos_out, pos_err
                if on_output is None or dec_out is None or dec_err is None:
                    return
                for stream_name, p, pos_val, dec in (
                    ("stdout", out_path, pos_out, dec_out),
                    ("stderr", err_path, pos_err, dec_err),
                ):
                    try:
                        with p.open("rb") as rf:
                            rf.seek(pos_val)
                            data = rf.read()
                    except OSError:
                        data = b""
                    if data:
                        if stream_name == "stdout":
                            pos_out += len(data)
                        else:
                            pos_err += len(data)
                        text = dec.decode(data, final=final)
                    elif final:
                        text = dec.decode(b"", final=True)
                    else:
                        text = ""
                    if text:
                        on_output(stream_name, text)

            deadline = time.monotonic() + timeout_s
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                try:
                    proc.wait(timeout=min(0.25, remaining))
                    break
                except subprocess.TimeoutExpired:
                    _drain(final=False)
            if timed_out or cancelled:
                _kill_process_tree(proc)
            _drain(final=True)

        try:
            stdout = out_path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            stdout = ""
        try:
            stderr = err_path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            stderr = ""

    if cancelled:
        cancel_msg = "Comando cancelado por el usuario."
        combined_err = f"{stderr.rstrip()}\n{cancel_msg}".strip() if stderr.strip() else cancel_msg
        return -2, stdout, combined_err

    if timed_out:
        timeout_msg = f"Timeout ejecutando comando tras {timeout_s}s."
        combined_err = f"{stderr.rstrip()}\n{timeout_msg}".strip() if stderr.strip() else timeout_msg
        return -1, stdout, combined_err

    return int(proc.returncode or 0), stdout, stderr


def spill_large_output(
    project_root: Path,
    text: str,
    *,
    stream: str = "stdout",
    max_inline_chars: int = 8000,
    max_kept_logs: int = 25,
) -> tuple[str, str | None]:
    """Si una salida supera `max_inline_chars`, guarda el texto completo en `.qwen4/tool_logs/`
    y devuelve inicio + fin + ruta relativa para inspeccion con `grep_search`/`read_file`."""
    if not text or len(text) <= max_inline_chars:
        return text, None

    log_rel: str | None = None
    try:
        logs_dir = (project_root / ".qwen4" / "tool_logs").resolve()
        logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        nonce = f"{time.time_ns() % 1_000_000:06d}"
        safe_stream = "stderr" if stream == "stderr" else "stdout"
        fname = f"{stamp}_{nonce}_{safe_stream}.log"
        log_path = logs_dir / fname
        log_path.write_text(text, encoding="utf-8", errors="replace")
        log_rel = f".qwen4/tool_logs/{fname}"

        # Podar logs antiguos para no acumular basura en disco.
        existing = sorted(
            (p for p in logs_dir.glob("*.log") if p.is_file()),
            key=lambda p: p.stat().st_mtime_ns,
            reverse=True,
        )
        for old_p in existing[max_kept_logs:]:
            try:
                old_p.unlink()
            except OSError:
                pass
    except OSError:
        log_rel = None

    head_len = int(max_inline_chars * 0.45)
    tail_len = max_inline_chars - head_len
    omitted = len(text) - head_len - tail_len
    note = (
        f"\n...[{omitted} caracteres omitidos; salida completa guardada en `{log_rel}` "
        f"(usa `grep_search` o `read_file` si necesitas ver el detalle)]...\n"
        if log_rel
        else f"\n...[{omitted} caracteres omitidos]...\n"
    )
    return text[:head_len] + note + text[-tail_len:], log_rel