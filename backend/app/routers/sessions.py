"""Routers de sesiones, mensajes, diffs, checkpoints, aprobaciones y preguntas."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query

from ..llm_client import LlamaServerError
from ..models import (
    ChatTurnRequest,
    CheckpointRestoreIn,
    DecisionIn,
    DiffReviewIn,
    QuestionResponseIn,
    SessionBtwIn,
    SessionCompactIn,
    SessionCreate,
    SessionForkIn,
    SessionRenameIn,
)
from ..tools import apply_diff_on_disk, revert_diff_on_disk
from .decisions import make_command_decision_handler, make_diff_decision_handler
from .deps import AppState


def register(app: FastAPI, st: AppState) -> None:
    cfg = st.cfg
    storage = st.storage
    orchestrator = st.orchestrator
    approvals = st.approvals
    hub = st.hub

    handle_diff_decision = make_diff_decision_handler(st)
    handle_command_decision = make_command_decision_handler(st)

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
        updated = storage.update_session_meta(
            session_id,
            title=body.title,
            pinned=body.pinned,
            archived=body.archived,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Sesion no encontrada")
        return updated

    @app.post("/api/sessions/{session_id}/fork")
    def fork_session(session_id: str, body: SessionForkIn) -> dict[str, Any]:
        src = storage.get_session(session_id)
        if not src:
            raise HTTPException(status_code=404, detail="Sesion no encontrada")
        if orchestrator.is_running(session_id):
            raise HTTPException(
                status_code=409,
                detail="Espera o detén la ejecución actual antes de bifurcar la sesión.",
            )
        proj = storage.get_project(src["project_id"])
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")
        try:
            new_session, copied_count = storage.fork_session(
                session_id,
                up_to_message_id=body.up_to_message_id,
                title=body.title,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if proj.get("is_scratch"):
            src_dir = storage.resolve_workspace_root(proj, session_id)
            dst_dir = storage.resolve_workspace_root(proj, new_session["id"])
            if src_dir.is_dir() and src_dir != dst_dir:
                try:
                    shutil.copytree(src_dir, dst_dir, dirs_exist_ok=True)
                except OSError:
                    pass
        return {"session": new_session, "copied_messages": copied_count}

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

    @app.post("/api/sessions/{session_id}/handoff")
    async def handoff_to_fresh_session(session_id: str) -> dict[str, Any]:
        """Crea una sesion nueva con contexto limpio y un relevo estructurado de la sesion actual."""
        sess = storage.get_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="Sesion no encontrada")
        if orchestrator.is_running(session_id):
            raise HTTPException(status_code=409, detail="Deten primero la ejecucion actual antes de pasar a sesion fresca.")
        proj = storage.get_project(sess["project_id"])
        if not proj:
            raise HTTPException(status_code=404, detail="Proyecto no encontrado")

        summary = await orchestrator.generate_session_handoff(session_id)
        base_title = str(sess.get("title") or "Sesion").replace(" (fresca)", "").strip()
        new_title = f"{base_title[:95]} (fresca)"
        created = storage.create_session(
            sess["project_id"],
            new_title,
            sess.get("mode") or "execute",
            sess.get("reasoning_effort") or "auto",
        )
        if proj.get("is_scratch"):
            storage.resolve_workspace_root(proj, created["id"])
        storage.update_session_settings(created["id"], compacted_summary=summary)
        fresh = storage.get_session(created["id"]) or created
        return {"session": fresh, "handoff_summary": summary}

    @app.get("/api/sessions/{session_id}/context")
    async def get_session_context(session_id: str) -> dict[str, Any]:
        """Devuelve el desglose real de tokens de la ventana de contexto actual (/context)."""
        try:
            return await orchestrator.inspect_session_context(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/sessions/{session_id}/compact")
    async def compact_session(session_id: str, body: SessionCompactIn) -> dict[str, Any]:
        """Compacta manualmente el historial de una sesion (/compact [foco])."""
        if not storage.get_session(session_id):
            raise HTTPException(status_code=404, detail="Sesion no encontrada")
        if orchestrator.is_running(session_id):
            raise HTTPException(
                status_code=409,
                detail="Deten o espera a que termine la ejecucion activa antes de compactar.",
            )

        async def emit(ev: dict[str, Any]) -> None:
            await hub.broadcast(session_id, ev)

        try:
            return await orchestrator.compact_session_manual(
                session_id,
                focus=body.focus,
                keep_recent=body.keep_recent,
                emit_event=emit,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/sessions/{session_id}/btw")
    async def ask_session_btw(session_id: str, body: SessionBtwIn) -> dict[str, Any]:
        """Responde una pregunta rapida al margen (/btw) sin escribir en el historial principal."""
        if not storage.get_session(session_id):
            raise HTTPException(status_code=404, detail="Sesion no encontrada")
        try:
            return await orchestrator.ask_side_question(session_id, body.question)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LlamaServerError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    def _attach_previews(messages: list[dict[str, Any]]) -> None:
        # Resolver previews de adjuntos en una sola consulta SQLite.
        attachment_ids = [aid for msg in messages for aid in (msg.get("attachments") or [])]
        previews = storage.get_attachment_previews(attachment_ids)
        for msg in messages:
            msg["attachment_previews"] = {
                aid: previews[aid] for aid in (msg.get("attachments") or []) if aid in previews
            }

    @app.get("/api/sessions/{session_id}")
    def get_session_detail(
        session_id: str,
        limit: int = Query(default=80, ge=1, le=500),
    ) -> dict[str, Any]:
        sess = storage.get_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="Sesion no encontrada")

        # Paginacion inversa: solo los ultimos `limit` mensajes para que
        # abrir una pestana/sesion no cargue todo el historial de golpe.
        messages, has_more, oldest_rowid = storage.list_messages_page(
            session_id, limit=limit
        )
        _attach_previews(messages)

        return {
            "session": sess,
            "messages": messages,
            "has_more_messages": has_more,
            "oldest_rowid": oldest_rowid,
            "diffs": storage.list_diffs(session_id),
            "command_approvals": storage.list_command_approvals(session_id),
            "artifacts": storage.list_artifacts(session_id),
            "is_running": orchestrator.is_running(session_id),
            "pending_question": approvals.get_pending_question(session_id),
        }

    @app.get("/api/sessions/{session_id}/messages")
    def get_session_messages_page(
        session_id: str,
        limit: int = Query(default=80, ge=1, le=500),
        before_rowid: int | None = Query(default=None, ge=1),
    ) -> dict[str, Any]:
        """Pagina del historial (mas reciente primero al pedir `before_rowid`).
        El frontend la usa al scrollear hacia arriba para cargar mensajes
        anteriores sin recargar la sesion completa.
        """
        if not storage.get_session(session_id):
            raise HTTPException(status_code=404, detail="Sesion no encontrada")
        messages, has_more, oldest_rowid = storage.list_messages_page(
            session_id, limit=limit, before_rowid=before_rowid
        )
        _attach_previews(messages)
        return {
            "messages": messages,
            "has_more": has_more,
            "oldest_rowid": oldest_rowid,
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