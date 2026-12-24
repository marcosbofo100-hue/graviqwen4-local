"""Tests for Phase 4: session pinning, archiving, SQLite migration, and session forking."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.storage import Storage
from test_agent_loop_mock import FakeLlamaClient, make_test_app


def test_session_schema_migration_adds_phase4_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE projects (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            root_path TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            mode TEXT NOT NULL,
            reasoning_effort TEXT NOT NULL,
            total_prompt_tokens INTEGER NOT NULL DEFAULT 0,
            total_completion_tokens INTEGER NOT NULL DEFAULT 0,
            compacted_summary TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.commit()
    conn.close()

    storage = Storage(db_path)
    proj = storage.create_or_get_project(str(tmp_path / "ws"), name="WS")
    sess = storage.create_session(proj["id"], "Migrada", "execute", "auto")
    assert sess["pinned"] is False
    assert sess["archived"] is False
    assert sess["forked_from_session_id"] is None
    assert sess["forked_from_message_id"] is None


def test_pin_archive_ordering_and_updated_at_preserved(tmp_path: Path) -> None:
    ws, app = make_test_app(tmp_path, FakeLlamaClient([]))
    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        pid = proj["id"]
        s1 = client.post(f"/api/projects/{pid}/sessions", json={"title": "Uno"}).json()
        s2 = client.post(f"/api/projects/{pid}/sessions", json={"title": "Dos"}).json()
        s3 = client.post(f"/api/projects/{pid}/sessions", json={"title": "Tres"}).json()

        orig_s1_updated = s1["updated_at"]
        r_pin = client.patch(f"/api/sessions/{s1['id']}", json={"pinned": True})
        assert r_pin.status_code == 200
        assert r_pin.json()["pinned"] is True
        assert r_pin.json()["updated_at"] == orig_s1_updated

        r_arch = client.patch(f"/api/sessions/{s3['id']}", json={"archived": True})
        assert r_arch.status_code == 200
        assert r_arch.json()["archived"] is True

        ordered = client.get(f"/api/projects/{pid}/sessions").json()
        assert [s["id"] for s in ordered] == [s1["id"], s2["id"], s3["id"]]

        # Backward-compatible title rename still works and updates title.
        r_ren = client.patch(f"/api/sessions/{s2['id']}", json={"title": "Dos Renombrada"})
        assert r_ren.status_code == 200
        assert r_ren.json()["title"] == "Dos Renombrada"
        assert r_ren.json()["archived"] is False


def test_fork_session_copies_prefix_and_maps_compaction_rowid(tmp_path: Path) -> None:
    ws, app = make_test_app(tmp_path, FakeLlamaClient([]))
    storage: Storage = app.state.storage
    orch = app.state.orchestrator

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        pid = proj["id"]
        sess = client.post(f"/api/projects/{pid}/sessions", json={"title": "Base"}).json()
        sid = sess["id"]

        m1 = storage.add_message(sid, "user", "Turno 1", attachments=["att_1"])
        m2 = storage.add_message(sid, "assistant", "Respuesta 1")
        m3 = storage.add_message(sid, "user", "Turno 2")
        m4 = storage.add_message(sid, "assistant", "Respuesta 2")
        m5 = storage.add_message(sid, "user", "Turno 3")
        m6 = storage.add_message(sid, "assistant", "Respuesta 3")

        # Mark compaction strictly before m4 (so m1..m3 are compacted).
        llm_rows = storage.list_recent_llm_messages(sid, 0)
        m4_rowid = next(int(r["_rowid"]) for r in llm_rows if r["id"] == m4["id"])
        storage.update_session_settings(
            sid,
            compacted_summary="Resumen hasta Turno 1",
            compacted_before_rowid=m4_rowid,
        )

        # Fork BEFORE compaction cutoff (at m2): compaction summary MUST be cleared.
        r_early = client.post(f"/api/sessions/{sid}/fork", json={"up_to_message_id": m2["id"]})
        assert r_early.status_code == 200
        early_data: dict[str, Any] = r_early.json()
        assert early_data["copied_messages"] == 2
        early_sess = early_data["session"]
        assert early_sess["title"] == "Base (rama)"
        assert early_sess["forked_from_session_id"] == sid
        assert early_sess["forked_from_message_id"] == m2["id"]
        assert early_sess["compacted_summary"] is None
        early_msgs = storage.list_messages(early_sess["id"])
        assert [m["content"] for m in early_msgs] == ["Turno 1", "Respuesta 1"]
        assert early_msgs[0]["id"] != m1["id"]
        assert early_msgs[0]["attachments"] == ["att_1"]

        # Fork AFTER compaction cutoff (at m4): compaction_before_rowid remapped to copied m4.
        r_after = client.post(
            f"/api/sessions/{sid}/fork",
            json={"up_to_message_id": m4["id"], "title": "Experimento B"},
        )
        assert r_after.status_code == 200
        after_data = r_after.json()
        assert after_data["copied_messages"] == 4
        after_sess = after_data["session"]
        assert after_sess["title"] == "Experimento B"
        assert after_sess["compacted_summary"] == "Resumen hasta Turno 1"
        after_rows = storage.list_recent_llm_messages(after_sess["id"], 0)
        assert [r["content"] for r in after_rows] == ["Turno 1", "Respuesta 1", "Turno 2", "Respuesta 2"]
        expected_cutoff = int(after_rows[3]["_rowid"])
        assert int(after_sess["compacted_before_rowid"]) == expected_cutoff
        assert m5["id"] not in {r["id"] for r in after_rows}
        assert m6["id"] not in {r["id"] for r in after_rows}

        # 404 when session or message does not exist.
        assert client.post("/api/sessions/no-existe/fork", json={}).status_code == 404
        assert client.post(f"/api/sessions/{sid}/fork", json={"up_to_message_id": "msg-no"}).status_code == 404

        # 409 when source session is running.
        orch._running_sessions.add(sid)
        try:
            assert client.post(f"/api/sessions/{sid}/fork", json={}).status_code == 409
        finally:
            orch._running_sessions.discard(sid)
