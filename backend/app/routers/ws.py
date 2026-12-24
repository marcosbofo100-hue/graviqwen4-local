"""Routers WebSocket: terminal PTY y streaming de sesion."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from ..models import ChatTurnRequest, EditorContextIn
from ..workspace import WorkspaceSecurityError, resolve_safe_path
from .decisions import make_command_decision_handler, make_diff_decision_handler
from .deps import AppState


def register(app: FastAPI, st: AppState) -> None:
    storage = st.storage
    orchestrator = st.orchestrator
    approvals = st.approvals
    hub = st.hub

    handle_diff_decision = make_diff_decision_handler(st)
    handle_command_decision = make_command_decision_handler(st)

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
                    try:
                        req = ChatTurnRequest(
                            content=str(msg.get("content", "")),
                            mode=msg.get("mode", "execute"),
                            reasoning_effort=msg.get("reasoning_effort", "auto"),
                            quality_profile=msg.get("quality_profile", "standard"),
                            diff_policy=msg.get("diff_policy", "auto"),
                            auto_approve_readonly_cmds=bool(msg.get("auto_approve_readonly_cmds", True)),
                            auto_yield_gpu=msg.get("auto_yield_gpu") if isinstance(msg.get("auto_yield_gpu"), bool) else None,
                            command_policy=msg.get("command_policy"),
                            attachments=list(msg.get("attachments", [])),
                            editor_context=editor_ctx,
                        )
                    except Exception as exc:
                        await ws.send_json({"type": "error", "detail": f"Parametros invalidos: {exc}"})
                        continue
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