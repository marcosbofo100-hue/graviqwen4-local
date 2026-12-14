"""WebSocket PTY bridge: spawns a real interactive shell (PowerShell/CMD) via pywinpty
and relays stdin/stdout between the WebSocket client and the pseudo-terminal."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
from typing import Any

from fastapi import WebSocket

from .tools import _clean_child_env

try:
    from winpty import PtyProcess

    HAS_WINPTY = True
except ImportError:
    HAS_WINPTY = False


SHELL_MAP: dict[str, list[str]] = {
    "powershell": ["powershell.exe", "-NoLogo"],
    "pwsh": ["pwsh.exe", "-NoLogo"],
    "cmd": ["cmd.exe"],
}


def _resolve_shell_cmd(shell: str) -> list[str]:
    key = (shell or "powershell").strip().lower()
    if key == "pwsh" and not shutil.which("pwsh"):
        key = "powershell"
    return list(SHELL_MAP.get(key, SHELL_MAP["powershell"]))


class PtySession:
    """Manages a single ConPTY process tied to one WebSocket connection."""

    def __init__(
        self,
        shell: str = "powershell",
        cwd: str | None = None,
        cols: int = 120,
        rows: int = 30,
    ) -> None:
        self.shell = shell
        self.cwd = cwd
        self.cols = max(20, min(500, int(cols)))
        self.rows = max(5, min(200, int(rows)))
        self._proc: Any = None
        self._running = False
        self._lock = threading.Lock()

    def start(self) -> None:
        if not HAS_WINPTY:
            raise RuntimeError("pywinpty no esta instalado en backend/.venv.")

        shell_cmd = _resolve_shell_cmd(self.shell)
        env = _clean_child_env()
        env["TERM"] = "xterm-256color"
        env["COLORTERM"] = "truecolor"

        self._proc = PtyProcess.spawn(
            shell_cmd,
            cwd=self.cwd or os.getcwd(),
            env=env,
            dimensions=(self.rows, self.cols),
        )
        self._running = True

    def read_chunk(self) -> str:
        """Blocking single read from PTY; returns '' on EOF."""
        if not self._proc or not self._running:
            return ""
        try:
            data = self._proc.read(4096)
            return data if data else ""
        except EOFError:
            self._running = False
            return ""
        except Exception:
            self._running = False
            return ""

    def write_input(self, data: str) -> None:
        if not data:
            return
        with self._lock:
            if self._proc and self._running:
                try:
                    self._proc.write(data)
                except Exception:
                    self._running = False

    def resize(self, cols: int, rows: int) -> None:
        safe_cols = max(20, min(500, int(cols)))
        safe_rows = max(5, min(200, int(rows)))
        self.cols = safe_cols
        self.rows = safe_rows
        with self._lock:
            if self._proc and self._running:
                try:
                    self._proc.setwinsize(safe_rows, safe_cols)
                except Exception:
                    pass

    def stop(self) -> None:
        self._running = False
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc:
            try:
                proc.terminate(force=True)
            except Exception:
                pass


async def run_pty_websocket(
    ws: WebSocket,
    shell: str = "powershell",
    cwd: str | None = None,
    cols: int = 120,
    rows: int = 30,
) -> None:
    """Main WebSocket loop: bridges binary PTY I/O + JSON control messages."""
    await ws.accept()
    session = PtySession(shell=shell, cwd=cwd, cols=cols, rows=rows)

    try:
        session.start()
    except Exception as exc:
        await ws.send_json({"type": "error", "detail": str(exc)})
        await ws.close(code=1011)
        return

    await ws.send_json({"type": "pty_ready", "shell": shell, "cwd": cwd or os.getcwd()})

    loop = asyncio.get_running_loop()
    out_queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=256)

    def _thread_reader() -> None:
        try:
            while session._running:
                chunk = session.read_chunk()
                if not chunk:
                    if not session._running:
                        break
                    continue
                payload = chunk.encode("utf-8", errors="replace")
                while session._running:
                    try:
                        fut = asyncio.run_coroutine_threadsafe(out_queue.put(payload), loop)
                        fut.result(timeout=1.0)
                        break
                    except TimeoutError:
                        continue
        except Exception:
            pass
        finally:
            try:
                fut_end = asyncio.run_coroutine_threadsafe(out_queue.put(None), loop)
                fut_end.result(timeout=1.0)
            except Exception:
                pass

    reader_thread = threading.Thread(
        target=_thread_reader,
        name=f"pty-reader-{shell}",
        daemon=True,
    )
    reader_thread.start()

    async def _sender() -> None:
        while True:
            item = await out_queue.get()
            if item is None:
                try:
                    await ws.send_json({"type": "pty_exit"})
                except Exception:
                    pass
                break
            await ws.send_bytes(item)

    sender_task = asyncio.create_task(_sender())

    try:
        while True:
            msg = await ws.receive()
            mtype = msg.get("type")
            if mtype == "websocket.disconnect":
                break
            raw_bytes = msg.get("bytes")
            if raw_bytes is not None:
                session.write_input(raw_bytes.decode("utf-8", errors="replace"))
                continue
            raw_text = msg.get("text")
            if raw_text is None:
                continue
            if raw_text.startswith("{") and '"__pty__"' in raw_text:
                try:
                    ctrl = json.loads(raw_text)
                except Exception:
                    session.write_input(raw_text)
                    continue
                if isinstance(ctrl, dict) and ctrl.get("__pty__"):
                    action = ctrl.get("action")
                    if action == "resize":
                        session.resize(
                            int(ctrl.get("cols", session.cols)),
                            int(ctrl.get("rows", session.rows)),
                        )
                    elif action == "input":
                        session.write_input(str(ctrl.get("data", "")))
                    elif action == "stop":
                        break
                    continue
            session.write_input(raw_text)
    except Exception:
        pass
    finally:
        session.stop()
        sender_task.cancel()
        try:
            await ws.close()
        except Exception:
            pass
