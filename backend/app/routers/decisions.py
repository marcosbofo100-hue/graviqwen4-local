"""Manejadores compartidos de decisiones de diffs y aprobaciones de comandos.

Se usan desde los routers de sesiones (REST) y desde el WebSocket de sesion.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from fastapi import HTTPException

from ..command_guard import check_protected_process_kill
from ..config import load_ui_settings, save_ui_settings
from ..tools import apply_diff_on_disk, execute_powershell_command
from .deps import AppState


def make_diff_decision_handler(st: AppState) -> Callable[[str, bool], Any]:
    storage = st.storage
    approvals = st.approvals
    hub = st.hub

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

    return handle_diff_decision


def make_command_decision_handler(st: AppState) -> Callable[..., Any]:
    storage = st.storage
    approvals = st.approvals
    hub = st.hub
    cfg = st.cfg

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

    return handle_command_decision