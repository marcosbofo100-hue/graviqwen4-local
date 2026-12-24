"""Tests for Phase 1: frozen_system_prefix, obsolete-read micro-compaction, /context, /compact, and /btw."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.agent_context import (
    _compute_obsolete_read_tool_ids,
    _norm_tool_path,
    _stub_obsolete_tool_output,
)
from app.llm_client import StreamResult
from test_agent_loop_mock import FakeLlamaClient, make_test_app


def _done_event(content: str, prompt_tokens: int = 120, completion_tokens: int = 24) -> list[dict[str, Any]]:
    return [
        {
            "type": "done",
            "result": StreamResult(
                content=content,
                reasoning_content="",
                tool_calls=[],
                finish_reason="stop",
                usage={
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                },
            ),
        }
    ]


def test_frozen_system_prefix_persists_and_refreshes_on_compact(tmp_path: Path) -> None:
    fake = FakeLlamaClient(
        [
            _done_event("Respuesta 1"),
            _done_event("Respuesta 2"),
            _done_event("Resumen con foco API"),
            _done_event("Respuesta 3"),
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    agents_md = ws / "AGENTS.md"
    agents_md.write_text("REGLA_V1: usa snake_case.", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(
            f"/api/projects/{proj['id']}/sessions",
            json={"title": "KV Freeze Test", "mode": "execute", "reasoning_effort": "auto"},
        ).json()
        sid = sess["id"]

        r1 = client.post(f"/api/sessions/{sid}/messages", json={"content": "hola", "mode": "execute"})
        assert r1.status_code == 200
        assert "REGLA_V1" in fake.calls[0]["messages"][0]["content"]

        # Modify AGENTS.md mid-session: frozen prefix MUST NOT change on next turn.
        agents_md.write_text("REGLA_V2: usa camelCase.", encoding="utf-8")
        r2 = client.post(f"/api/sessions/{sid}/messages", json={"content": "sigue", "mode": "execute"})
        assert r2.status_code == 200
        assert "REGLA_V1" in fake.calls[1]["messages"][0]["content"]
        assert "REGLA_V2" not in fake.calls[1]["messages"][0]["content"]

        # Manual directed /compact refreshes frozen_system_prefix.
        rc = client.post(
            f"/api/sessions/{sid}/compact",
            json={"focus": "Conservar contratos de API", "keep_recent": 2},
        )
        assert rc.status_code == 200
        c_data = rc.json()
        assert c_data["ok"] is True
        assert c_data["compacted"] is True
        assert "Conservar contratos de API" in fake.calls[2]["messages"][0]["content"]
        assert "Resumen con foco API" in c_data["summary"]

        r3 = client.post(f"/api/sessions/{sid}/messages", json={"content": "despues", "mode": "execute"})
        assert r3.status_code == 200
        assert "REGLA_V2" in fake.calls[3]["messages"][0]["content"]


def test_obsolete_read_micro_compaction_only_before_cutoff() -> None:
    big_content = "line\n" * 160
    old_read_json = json.dumps(
        {
            "ok": True,
            "path": "app.py",
            "start_line": 1,
            "end_line": 120,
            "total_lines": 120,
            "content": big_content,
        }
    )
    history = [
        {
            "_rowid": 1,
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "tc_old_read",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": json.dumps({"path": "app.py", "start_line": 1, "end_line": 120})},
                }
            ],
        },
        {"_rowid": 2, "role": "tool", "tool_call_id": "tc_old_read", "content": old_read_json},
        {
            "_rowid": 3,
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "tc_edit",
                    "type": "function",
                    "function": {"name": "edit_file", "arguments": json.dumps({"path": "app.py"})},
                }
            ],
        },
        {"_rowid": 4, "role": "tool", "tool_call_id": "tc_edit", "content": '{"ok": true}'},
        {
            "_rowid": 5,
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "tc_recent_read",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": json.dumps({"path": "app.py", "start_line": 1, "end_line": 120})},
                }
            ],
        },
        {"_rowid": 6, "role": "tool", "tool_call_id": "tc_recent_read", "content": old_read_json},
    ]

    obsolete = _compute_obsolete_read_tool_ids(history, before_rowid=5)
    assert "tc_old_read" in obsolete
    assert "tc_recent_read" not in obsolete

    stubbed = _stub_obsolete_tool_output(old_read_json, obsolete["tc_old_read"])
    parsed = json.loads(stubbed)
    assert parsed["_superseded"] is True
    assert parsed["path"] == "app.py"
    assert len(stubbed) < len(old_read_json)


def test_context_inspector_and_btw_zero_pollution(tmp_path: Path) -> None:
    fake = FakeLlamaClient(
        [
            _done_event("Primer turno listo", prompt_tokens=300, completion_tokens=40),
            _done_event("Respuesta rapida al margen", prompt_tokens=350, completion_tokens=18),
        ]
    )
    ws, app = make_test_app(tmp_path, fake, ctx_size=32768)
    (ws / "AGENTS.md").write_text("Regla local de prueba", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(
            f"/api/projects/{proj['id']}/sessions",
            json={"title": "Context & BTW", "mode": "execute", "reasoning_effort": "auto"},
        ).json()
        sid = sess["id"]

        client.post(f"/api/sessions/{sid}/messages", json={"content": "hola", "mode": "execute"})
        before_detail = client.get(f"/api/sessions/{sid}").json()
        msg_count_before = len(before_detail["messages"])

        ctx_resp = client.get(f"/api/sessions/{sid}/context")
        assert ctx_resp.status_code == 200
        ctx = ctx_resp.json()
        assert ctx["kv_prefix_frozen"] is True
        assert ctx["effective_ctx_size"] == 32768
        assert ctx["system_tokens"] > 0
        assert ctx["tool_schemas_tokens"] > 0
        assert ctx["total_tokens"] == (
            ctx["system_tokens"]
            + ctx["compacted_summary_tokens"]
            + ctx["conversation_tokens"]
            + ctx["tool_outputs_tokens"]
            + ctx["media_tokens"]
            + ctx["tool_schemas_tokens"]
        )

        btw_resp = client.post(f"/api/sessions/{sid}/btw", json={"question": "Que dijimos?"})
        assert btw_resp.status_code == 200
        btw = btw_resp.json()
        assert btw["ok"] is True
        assert btw["answer"] == "Respuesta rapida al margen"

        # Verify isolated session_id, tools=None, and zero DB pollution.
        btw_call = fake.calls[1]
        assert btw_call["session_id"] == f"{sid}:btw"
        assert btw_call["tools"] is None
        after_detail = client.get(f"/api/sessions/{sid}").json()
        assert len(after_detail["messages"]) == msg_count_before


def test_compact_endpoint_rejects_409_while_running(tmp_path: Path) -> None:
    fake = FakeLlamaClient([])
    ws, app = make_test_app(tmp_path, fake)
    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(
            f"/api/projects/{proj['id']}/sessions",
            json={"title": "Busy Session", "mode": "execute", "reasoning_effort": "auto"},
        ).json()
        sid = sess["id"]
        app.state.orchestrator._running_sessions.add(sid)
        try:
            resp = client.post(f"/api/sessions/{sid}/compact", json={"focus": "x"})
            assert resp.status_code == 409
        finally:
            app.state.orchestrator._running_sessions.discard(sid)


def test_norm_tool_path_preserves_dotfiles_and_failed_edit_does_not_stub_read() -> None:
    assert _norm_tool_path(".agents/rules/x.md") == ".agents/rules/x.md"
    assert _norm_tool_path("./.agents/rules/x.md") == ".agents/rules/x.md"
    assert _norm_tool_path(".env") == ".env"

    history = [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "tc_read",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": json.dumps({"path": "app.py"})},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "tc_read",
            "_rowid": 1,
            "content": json.dumps({"ok": True, "path": "app.py", "content": "x" * 500}),
        },
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "tc_edit_fail",
                    "type": "function",
                    "function": {"name": "edit_file", "arguments": json.dumps({"path": "app.py"})},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "tc_edit_fail",
            "_rowid": 2,
            "content": json.dumps({"ok": False, "error": "target not found"}),
        },
    ]
    assert _compute_obsolete_read_tool_ids(history, before_rowid=10) == {}
