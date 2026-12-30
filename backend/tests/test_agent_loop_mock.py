"""Pruebas del loop agéntico, modo Plan, compactacion, cancelacion y WebSocket usando LlamaClient simulado."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi.testclient import TestClient

from app.config import Settings
from app.llm_client import ContextSizeExceededError, LlamaClient, StreamResult, _parse_llama_error
from app.main import create_app


class FakeLlamaClient:
    """Simula respuestas SSE de llama-server para verificar el orquestador sin GPU."""

    def __init__(self, script: list[list[dict[str, Any]]]) -> None:
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []
        self.last_gen_tps = 61.5
        self.last_prompt_tps = 550.0

    async def health(self) -> dict[str, Any]:
        return {"online": True, "details": {"status": "ok"}}

    async def stream_chat(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        reasoning_effort: str = "low",
        temperature: float = 0.1,
        max_tokens: int = 2048,
        session_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        self.calls.append(
            {
                "messages": messages,
                "tools": tools,
                "reasoning_effort": reasoning_effort,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "session_id": session_id,
            }
        )
        events = self.script.pop(0)
        for ev in events:
            if isinstance(ev, Exception):
                raise ev
            yield ev


def make_test_app(
    tmp_path: Path,
    fake_llama: FakeLlamaClient,
    ctx_size: int = 32768,
    transcriber: Any = None,
):
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    cfg = Settings(
        repo_root=tmp_path,
        llama_base_url="http://127.0.0.1:8080",
        db_path=tmp_path / "agent.sqlite",
        uploads_dir=tmp_path / "uploads",
        ctx_size=ctx_size,
        compaction_threshold=0.75,
        max_iterations=10,
        default_image_max_px=1280,
        default_video_max_frames=8,
        command_timeout_s=20,
        profile={"n_cpu_moe": 28, "mtp_enabled": False},
        ui_settings_path=tmp_path / "ui_settings.json",
    )
    return ws, create_app(settings=cfg, llama_client=fake_llama, transcriber=transcriber)  # type: ignore[arg-type]


def test_websocket_full_agent_loop_with_diff_and_command_approvals(tmp_path: Path) -> None:
    fake = FakeLlamaClient(
        [
            [
                {"type": "thinking_delta", "delta": "Primero leere el archivo."},
                {
                    "type": "done",
                    "result": StreamResult(
                        content="",
                        reasoning_content="Primero leere el archivo.",
                        tool_calls=[
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": '{"path":"app.py","start_line":1,"end_line":10}'},
                            }
                        ],
                        usage={"prompt_tokens": 100, "completion_tokens": 20},
                    ),
                },
            ],
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        content="",
                        tool_calls=[
                            {
                                "id": "c2",
                                "type": "function",
                                "function": {
                                    "name": "edit_file",
                                    "arguments": json.dumps(
                                        {"path": "app.py", "target": "VAL = 1", "replacement": "VAL = 2"}
                                    ),
                                },
                            }
                        ],
                        usage={"prompt_tokens": 150, "completion_tokens": 25},
                    ),
                }
            ],
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        content="",
                        tool_calls=[
                            {
                                "id": "c3",
                                "type": "function",
                                "function": {"name": "run_command", "arguments": '{"command":"Write-Output \'ok\'; exit 0"}'},
                            }
                        ],
                        usage={"prompt_tokens": 200, "completion_tokens": 20},
                    ),
                }
            ],
            [
                {"type": "content_delta", "delta": "Cambio aplicado y verificado."},
                {
                    "type": "done",
                    "result": StreamResult(
                        content="Cambio aplicado y verificado.",
                        usage={"prompt_tokens": 250, "completion_tokens": 15},
                    ),
                },
            ],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "app.py").write_text("VAL = 1\n", encoding="utf-8")

    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
    sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"title": "ws-test"}).json()

    seen_types: list[str] = []
    with client.websocket_connect(f"/ws/sessions/{sess['id']}") as websocket:
        websocket.send_json(
            {
                "action": "start_turn",
                "content": "Cambia VAL a 2 y compruebalo",
                "diff_policy": "ask",
                # "strict" garantiza que el comando del mock (Write-Output 'ok'; exit 0,
                # clasificado como "sensitive") exija aprobacion explicita y no se
                # auto-ejecute bajo la politica "smart" por defecto.
                "command_policy": "strict",
            }
        )
        while True:
            ev = websocket.receive_json()
            seen_types.append(ev["type"])
            if ev["type"] == "diff_proposed":
                websocket.send_json({"action": "diff_decision", "diff_id": ev["diff"]["id"], "decision": "approve"})
            elif ev["type"] == "command_approval_required":
                websocket.send_json(
                    {"action": "command_decision", "approval_id": ev["approval"]["id"], "decision": "approve"}
                )
            elif ev["type"] == "run_finished":
                break

    assert "thinking_delta" in seen_types
    assert "diff_proposed" in seen_types
    assert "command_approval_required" in seen_types
    assert "content_delta" in seen_types
    assert (ws / "app.py").read_text(encoding="utf-8") == "VAL = 2\n"


def test_plan_mode_blocks_writes_and_allows_artifacts(tmp_path: Path) -> None:
    fake = FakeLlamaClient(
        [
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "bad_edit",
                                "type": "function",
                                "function": {"name": "edit_file", "arguments": '{"path":"a.py","target":"1","replacement":"2"}'},
                            },
                            {
                                "id": "good_art",
                                "type": "function",
                                "function": {"name": "save_artifact", "arguments": '{"filename":"plan.md","title":"Plan","content":"# Plan\\n- Paso 1"}'},
                            },
                        ],
                        usage={"prompt_tokens": 80, "completion_tokens": 30},
                    ),
                }
            ],
            [
                {
                    "type": "done",
                    "result": StreamResult(content="Plan guardado.", usage={"prompt_tokens": 120, "completion_tokens": 10}),
                }
            ],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "a.py").write_text("1\n", encoding="utf-8")

    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
    sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "plan"}).json()

    resp = client.post(
        f"/api/sessions/{sess['id']}/messages",
        json={"content": "Planifica", "mode": "plan"},
    )
    assert resp.status_code == 200
    assert (ws / "a.py").read_text(encoding="utf-8") == "1\n"
    assert (ws / ".qwen4" / "artifacts" / "plan.md").exists()

    detail = client.get(f"/api/sessions/{sess['id']}").json()
    tool_msgs = [m for m in detail["messages"] if m["role"] == "tool"]
    assert "bloqueada en modo 'plan'" in tool_msgs[0]["content"]


def test_auto_compaction_triggers_at_threshold(tmp_path: Path) -> None:
    # ctx_size=100 -> umbral 75 tokens; 5 turnos (>8 mensajes) activan compactacion preservando el turno activo
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(content="r1", usage={"prompt_tokens": 20, "completion_tokens": 5})}],
            [{"type": "done", "result": StreamResult(content="r2", usage={"prompt_tokens": 35, "completion_tokens": 5})}],
            [{"type": "done", "result": StreamResult(content="r3", usage={"prompt_tokens": 50, "completion_tokens": 5})}],
            [{"type": "done", "result": StreamResult(content="r4", usage={"prompt_tokens": 65, "completion_tokens": 5})}],
            [{"type": "done", "result": StreamResult(content="r5", usage={"prompt_tokens": 82, "completion_tokens": 5})}],
            # Llamada automatica de resumen de compactacion
            [{"type": "done", "result": StreamResult(content="Resumen compacto de decisiones.", usage={"prompt_tokens": 40, "completion_tokens": 10})}],
            # Turno posterior a la compactacion: debe incluir el mensaje de usuario activo
            [{"type": "done", "result": StreamResult(content="r6", usage={"prompt_tokens": 50, "completion_tokens": 5})}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake, ctx_size=100)
    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
    sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()

    for i in range(6):
        r = client.post(f"/api/sessions/{sess['id']}/messages", json={"content": f"turno {i}"})
        assert r.status_code == 200

    detail = client.get(f"/api/sessions/{sess['id']}").json()
    assert detail["session"]["compacted_summary"] == "Resumen compacto de decisiones."
    assert detail["session"]["compacted_before_rowid"] > 0
    last_call_msgs = fake.calls[-1]["messages"]
    assert any(m["role"] == "user" and m["content"] == "turno 5" for m in last_call_msgs)


def test_browse_directory_endpoint(tmp_path: Path) -> None:
    fake = FakeLlamaClient([])
    ws, app = make_test_app(tmp_path, fake)
    (ws / "sub_alpha").mkdir()
    (ws / "sub_beta").mkdir()

    client = TestClient(app)
    resp = client.get("/api/system/browse", params={"path": str(ws)})
    assert resp.status_code == 200
    data = resp.json()
    assert data["current_path"] == str(ws.resolve())
    names = [d["name"] for d in data["directories"]]
    assert names == ["sub_alpha", "sub_beta"]
    assert isinstance(data["drives"], list)


def test_max_output_tokens_default_and_invalid_tool_json_recovery(tmp_path: Path) -> None:
    cfg = Settings.load()
    assert cfg.max_output_tokens == 16384
    assert cfg.max_iterations == 250

    fake = FakeLlamaClient(
        [
            [
                {"type": "llm_phase", "phase": "prefill"},
                {"type": "tool_call_progress", "index": 0, "name": "write_file", "chars": 200, "preview": '{"path": "big.py"'},
                {
                    "type": "done",
                    "result": StreamResult(
                        content="",
                        tool_calls=[
                            {
                                "id": "trunc_1",
                                "type": "function",
                                "function": {"name": "write_file", "arguments": '{"path":"big.py","content":"abc'},
                            }
                        ],
                        finish_reason="length",
                        usage={"prompt_tokens": 100, "completion_tokens": 8192},
                    ),
                },
            ],
            [
                {"type": "content_delta", "delta": "Dividire el archivo."},
                {
                    "type": "done",
                    "result": StreamResult(
                        content="Dividire el archivo.",
                        usage={"prompt_tokens": 180, "completion_tokens": 12},
                    ),
                },
            ],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
    sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()

    seen: list[str] = []
    with client.websocket_connect(f"/ws/sessions/{sess['id']}") as websocket:
        websocket.send_json({"action": "start_turn", "content": "Crea big.py"})
        while True:
            ev = websocket.receive_json()
            seen.append(ev["type"])
            if ev["type"] == "run_finished":
                break

    assert "llm_phase" in seen
    assert "tool_call_progress" in seen
    # Verificar que en la segunda llamada el historial sanitizo el JSON truncado para que sea parseable por Jinja
    second_call_msgs = fake.calls[1]["messages"]
    assistant_with_tc = next(m for m in second_call_msgs if m["role"] == "assistant" and m.get("tool_calls"))
    repaired_args = assistant_with_tc["tool_calls"][0]["function"]["arguments"]
    assert json.loads(repaired_args) == {"_truncated_invalid_json": True}


def test_orphaned_pending_command_approval_can_be_executed_and_rejected(tmp_path: Path) -> None:
    fake = FakeLlamaClient([])
    ws, app = make_test_app(tmp_path, fake)
    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
    sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()

    storage = app.state.storage
    cmd1 = storage.create_command_approval(
        session_id=sess["id"],
        project_id=proj["id"],
        command="Write-Output 'orphan_ok'; exit 0",
        cwd_rel=".",
        status="pending",
    )
    cmd2 = storage.create_command_approval(
        session_id=sess["id"],
        project_id=proj["id"],
        command="Write-Output 'orphan_reject'",
        cwd_rel=".",
        status="pending",
    )

    r1 = client.post(f"/api/approvals/{cmd1['id']}/decision", json={"decision": "approve"})
    assert r1.status_code == 200
    data1 = r1.json()
    assert data1["approval"]["status"] == "executed"
    assert data1["approval"]["exit_code"] == 0
    assert "orphan_ok" in data1["approval"]["stdout"]

    r2 = client.post(f"/api/approvals/{cmd2['id']}/decision", json={"decision": "reject"})
    assert r2.status_code == 200
    assert r2.json()["approval"]["status"] == "rejected"


def test_duplicate_tool_call_loop_breaker(tmp_path: Path) -> None:
    tc = {
        "id": "dup_1",
        "type": "function",
        "function": {"name": "list_dir", "arguments": '{"path":"."}'},
    }
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(tool_calls=[tc], usage={"prompt_tokens": 50, "completion_tokens": 10})}],
            [{"type": "done", "result": StreamResult(tool_calls=[{**tc, "id": "dup_2"}], usage={"prompt_tokens": 60, "completion_tokens": 10})}],
            [{"type": "done", "result": StreamResult(tool_calls=[{**tc, "id": "dup_3"}], usage={"prompt_tokens": 70, "completion_tokens": 10})}],
            # Resumen automatico tras loop_detected
            [{"type": "done", "result": StreamResult(content="Resumen tras detener bucle.", usage={"prompt_tokens": 80, "completion_tokens": 12})}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
    sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()

    reasons: list[str] = []
    with client.websocket_connect(f"/ws/sessions/{sess['id']}") as websocket:
        websocket.send_json({"action": "start_turn", "content": "Lista archivos"})
        while True:
            ev = websocket.receive_json()
            if ev["type"] == "run_finished":
                reasons.append(ev.get("reason", ""))
                break

    assert reasons == ["loop_detected"]
    detail = client.get(f"/api/sessions/{sess['id']}").json()
    tool_msgs = [m for m in detail["messages"] if m["role"] == "tool"]
    assert "Bucle repetitivo detectado" in tool_msgs[1]["content"]
    assert detail["messages"][-1]["role"] == "assistant"
    assert detail["messages"][-1]["content"] == "Resumen tras detener bucle."


def test_max_iterations_persists_final_summary_message(tmp_path: Path) -> None:
    fake = FakeLlamaClient(
        [
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[{"id": "m1", "type": "function", "function": {"name": "list_dir", "arguments": '{"path":"."}'}}],
                        usage={"prompt_tokens": 40, "completion_tokens": 10},
                    ),
                }
            ],
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[{"id": "m2", "type": "function", "function": {"name": "find_files", "arguments": '{"pattern":"*"}'}}],
                        usage={"prompt_tokens": 55, "completion_tokens": 10},
                    ),
                }
            ],
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        content="He listado el proyecto; falta ejecutar pruebas.",
                        usage={"prompt_tokens": 70, "completion_tokens": 15},
                    ),
                }
            ],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    app.state.orchestrator.settings = Settings(
        repo_root=tmp_path,
        llama_base_url="http://127.0.0.1:8080",
        db_path=tmp_path / "agent.sqlite",
        uploads_dir=tmp_path / "uploads",
        ctx_size=32768,
        compaction_threshold=0.75,
        max_iterations=2,
        default_image_max_px=1280,
        default_video_max_frames=8,
        command_timeout_s=20,
        profile={},
    )
    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
    sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()

    reasons: list[str] = []
    with client.websocket_connect(f"/ws/sessions/{sess['id']}") as websocket:
        websocket.send_json({"action": "start_turn", "content": "Haz todo"})
        while True:
            ev = websocket.receive_json()
            if ev["type"] == "run_finished":
                reasons.append(ev.get("reason", ""))
                break

    assert reasons == ["max_iterations"]
    detail = client.get(f"/api/sessions/{sess['id']}").json()
    assert detail["messages"][-1]["role"] == "assistant"
    assert "He listado el proyecto" in detail["messages"][-1]["content"]


def test_compaction_inside_single_long_turn_preserves_user_goal(tmp_path: Path) -> None:
    def tc(cid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": cid,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }

    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(tool_calls=[tc("s1", "list_dir", {"path": "."})], usage={"prompt_tokens": 25, "completion_tokens": 5})}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("s2", "find_files", {"pattern": "*.py"})], usage={"prompt_tokens": 45, "completion_tokens": 5})}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("s3", "read_file", {"path": "a.py"})], usage={"prompt_tokens": 60, "completion_tokens": 5})}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("s4", "read_file", {"path": "b.py"})], usage={"prompt_tokens": 82, "completion_tokens": 5})}],
            # Compactacion disparada dentro del mismo primer turno (prompt_tokens=82 >= 75)
            [{"type": "done", "result": StreamResult(content="Resumen de pasos s1-s2.", usage={"prompt_tokens": 30, "completion_tokens": 10})}],
            # Siguiente iteracion tras compactar: debe conservar el mensaje user original y terminar
            [{"type": "done", "result": StreamResult(content="Analisis completado.", usage={"prompt_tokens": 40, "completion_tokens": 8})}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake, ctx_size=100)
    (ws / "a.py").write_text("x = 1\n", encoding="utf-8")
    (ws / "b.py").write_text("y = 2\n", encoding="utf-8")

    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
    sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()

    resp = client.post(
        f"/api/sessions/{sess['id']}/messages",
        json={"content": "Objetivo unico del primer turno"},
    )
    assert resp.status_code == 200
    detail = client.get(f"/api/sessions/{sess['id']}").json()
    assert detail["session"]["compacted_summary"] == "Resumen de pasos s1-s2."
    last_call_msgs = fake.calls[-1]["messages"]
    assert any(m["role"] == "user" and m["content"] == "Objetivo unico del primer turno" for m in last_call_msgs)
    assert any(m["role"] == "assistant" and "Resumen de pasos s1-s2." in (m.get("content") or "") for m in last_call_msgs)


def test_context_size_exceeded_triggers_forced_compaction_and_retry(tmp_path: Path) -> None:
    big_content = "\n".join(f"linea_{i} = 'valor_largo_{i}'" for i in range(600))

    def tc(cid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": cid,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }

    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(tool_calls=[tc("r1", "read_file", {"path": "big.py", "start_line": 1, "end_line": 400})], usage={"prompt_tokens": 2000, "completion_tokens": 20})}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("r2", "read_file", {"path": "big.py", "start_line": 200, "end_line": 600})], usage={"prompt_tokens": 12000, "completion_tokens": 20})}],
            # Simula que llama-server rechaza la 3a iteracion con 32768 tokens
            [
                ContextSizeExceededError(
                    "request (32768 tokens) exceeds the available context size (32768 tokens), try increasing it",
                    status_code=400,
                    prompt_tokens=32768,
                    ctx_size=32768,
                )
            ],
            # Llamada de compactacion forzada
            [{"type": "done", "result": StreamResult(content="Resumen compacto de big.py.", usage={"prompt_tokens": 500, "completion_tokens": 15})}],
            # Reintento automatico tras compactar y recortar tool outputs
            [{"type": "done", "result": StreamResult(content="Recuperado tras compactacion.", usage={"prompt_tokens": 1800, "completion_tokens": 12})}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake, ctx_size=32768)
    (ws / "big.py").write_text(big_content, encoding="utf-8")

    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
    sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()

    resp = client.post(
        f"/api/sessions/{sess['id']}/messages",
        json={"content": "Lee big.py y resumelo"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "completed"
    assert data["message"]["content"] == "Recuperado tras compactacion."
    retry_msgs = fake.calls[-1]["messages"]
    tool_lengths = [len(m["content"]) for m in retry_msgs if m["role"] == "tool"]
    assert all(length <= 3000 for length in tool_lengths)


def test_parse_llama_error_detects_context_overflow() -> None:
    raw = json.dumps(
        {
            "error": {
                "code": 400,
                "message": "request (32768 tokens) exceeds the available context size (32768 tokens), try increasing it",
                "type": "exceed_context_size_error",
                "n_prompt_tokens": 32768,
                "n_ctx": 32768,
            }
        }
    )
    err = _parse_llama_error(raw, status_code=400)
    assert isinstance(err, ContextSizeExceededError)
    assert err.prompt_tokens == 32768
    assert err.ctx_size == 32768


def test_preflight_compaction_prevents_overflow_before_llm_call(tmp_path: Path) -> None:
    huge_file = "\n".join(f"dato_{i} = 'contenido_extenso_{i}_abcdef0123456789'" for i in range(500))

    def tc(cid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": cid,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }

    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(tool_calls=[tc("p1", "read_file", {"path": "f1.py", "start_line": 1, "end_line": 400})], usage={"prompt_tokens": 8000, "completion_tokens": 20})}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("p2", "read_file", {"path": "f2.py", "start_line": 1, "end_line": 400})], usage={"prompt_tokens": 23500, "completion_tokens": 20})}],
            # Tras p2 (23500 < 24576), p2 devuelve ~24000 chars (~8000 tokens).
            # El pre-flight detecta ~31500 >= 28835 y compacta ANTES de enviar la 3a iteracion al LLM.
            [{"type": "done", "result": StreamResult(content="Resumen pre-flight.", usage={"prompt_tokens": 600, "completion_tokens": 12})}],
            [{"type": "done", "result": StreamResult(content="Listo sin superar 32768.", usage={"prompt_tokens": 2200, "completion_tokens": 10})}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake, ctx_size=32768)
    (ws / "f1.py").write_text("x = 1\n", encoding="utf-8")
    (ws / "f2.py").write_text(huge_file, encoding="utf-8")

    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
    sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()

    resp = client.post(
        f"/api/sessions/{sess['id']}/messages",
        json={"content": "Analiza f1.py y f2.py"},
    )
    assert resp.status_code == 200
    assert resp.json()["message"]["content"] == "Listo sin superar 32768."
    detail = client.get(f"/api/sessions/{sess['id']}").json()
    assert detail["session"]["compacted_summary"] == "Resumen pre-flight."
    # La ultima llamada al LLM debe haber sido compactada (sin p1 ni su salida)
    last_call_msgs = fake.calls[-1]["messages"]
    assert any("Resumen pre-flight." in (m.get("content") or "") for m in last_call_msgs)


def test_lazy_tree_resolve_file_and_binary_guard(tmp_path: Path) -> None:
    fake = FakeLlamaClient([])
    ws, app = make_test_app(tmp_path, fake)
    (ws / "alpha").mkdir()
    (ws / "alpha" / "nested.py").write_text("print('ok')\n", encoding="utf-8")
    (ws / "zeta.txt").write_text("hola\n", encoding="utf-8")
    (ws / "clip.bin").write_bytes(b"\x00\x01\x02\x03binary")

    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()

    root_tree = client.get(f"/api/projects/{proj['id']}/tree", params={"path": "."})
    assert root_tree.status_code == 200
    root_entries = root_tree.json()["entries"]
    assert [e["name"] for e in root_entries] == ["alpha", "clip.bin", "zeta.txt"]
    assert root_entries[0]["is_dir"] is True
    assert root_entries[0]["has_children"] is True

    sub_tree = client.get(f"/api/projects/{proj['id']}/tree", params={"path": "alpha"})
    assert sub_tree.status_code == 200
    assert [e["path"] for e in sub_tree.json()["entries"]] == ["alpha/nested.py"]

    resolved = client.get(f"/api/projects/{proj['id']}/resolve-file", params={"ref": "nested.py"})
    assert resolved.status_code == 200
    assert resolved.json()["path"] == "alpha/nested.py"

    bin_read = client.get(f"/api/projects/{proj['id']}/file", params={"path": "clip.bin"})
    assert bin_read.status_code == 200
    assert "Archivo binario" in bin_read.json()["content"]


class FakeTranscriber:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls: list[dict[str, Any]] = []

    def transcribe_bytes(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "dictation.wav",
        language: str | None = "es",
        model_size: str | None = None,
        interim: bool = False,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "size": len(audio_bytes),
                "filename": filename,
                "language": language,
                "model_size": model_size,
                "interim": interim,
            }
        )
        return {"raw_text": self.text, "language": language or "es", "duration_s": 1.5}


def test_audio_transcribe_interim_and_final_with_llm_refinement(tmp_path: Path) -> None:
    fake_llama = FakeLlamaClient(
        [
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        content="Revisa agent_loop.py y corrige el error.",
                        usage={"prompt_tokens": 50, "completion_tokens": 12},
                    ),
                }
            ]
        ]
    )
    fake_transcriber = FakeTranscriber("ehh revisa agent loop punto py y corrige el error")
    ws, app = make_test_app(tmp_path, fake_llama, transcriber=fake_transcriber)
    (ws / "agent_loop.py").write_text("# ok\n", encoding="utf-8")

    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()

    # Interim no debe invocar a Qwen4 para mantener baja latencia
    r_interim = client.post(
        "/api/audio/transcribe",
        data={"project_id": proj["id"], "language": "es", "interim": "true", "refine": "true"},
        files={"file": ("dictation.wav", b"RIFFfakewav", "audio/wav")},
    )
    assert r_interim.status_code == 200
    d_interim = r_interim.json()
    assert d_interim["refined"] is False
    assert d_interim["text"] == "ehh revisa agent loop punto py y corrige el error"
    assert len(fake_llama.calls) == 0

    # Final con refine=true debe usar los archivos del proyecto y pulir el texto con Qwen4
    r_final = client.post(
        "/api/audio/transcribe",
        data={"project_id": proj["id"], "language": "es", "interim": "false", "refine": "true"},
        files={"file": ("dictation.wav", b"RIFFfakewav", "audio/wav")},
    )
    assert r_final.status_code == 200
    d_final = r_final.json()
    assert d_final["refined"] is True
    assert d_final["text"] == "Revisa agent_loop.py y corrige el error."
    assert d_final["raw_text"] == "ehh revisa agent loop punto py y corrige el error"
    assert fake_transcriber.calls[-1]["model_size"] == "small"
    assert len(fake_llama.calls) == 1


def test_orphan_tool_call_gets_synthetic_tool_response_on_resume(tmp_path: Path) -> None:
    fake = FakeLlamaClient(
        [
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        content="Retomado tras interrupcion.",
                        usage={"prompt_tokens": 120, "completion_tokens": 10},
                    ),
                }
            ]
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
    sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()

    storage = app.state.storage
    storage.add_message(sess["id"], "user", "Arranca el servidor")
    storage.add_message(
        sess["id"],
        "assistant",
        "",
        tool_calls=[
            {
                "id": "orphan_tc_1",
                "type": "function",
                "function": {"name": "run_command", "arguments": '{"command":"Start-Sleep 5"}'},
            }
        ],
    )

    resp = client.post(f"/api/sessions/{sess['id']}/messages", json={"content": "Continua"})
    assert resp.status_code == 200
    assert resp.json()["message"]["content"] == "Retomado tras interrupcion."
    sent_msgs = fake.calls[-1]["messages"]
    assert any(m.get("role") == "tool" and m.get("tool_call_id") == "orphan_tc_1" for m in sent_msgs)


def test_ui_settings_json_file_edit_media_raw_and_terminal(tmp_path: Path) -> None:
    fake = FakeLlamaClient([])
    ws, app = make_test_app(tmp_path, fake)
    (ws / "demo.py").write_text("print('v1')\n", encoding="utf-8")
    (ws / "clip.mp4").write_bytes(b"FAKE_MP4_BYTES")
    (ws / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    client = TestClient(app)

    # 1. Configuracion persistida en JSON
    s1 = client.get("/api/settings")
    assert s1.status_code == 200
    assert s1.json()["settings"]["theme"] == "antigravity"
    assert (tmp_path / "ui_settings.json").exists()

    s2 = client.put("/api/settings", json={"theme": "monokai", "keep_original_image": True})
    assert s2.status_code == 200
    assert s2.json()["settings"]["theme"] == "monokai"
    assert s2.json()["settings"]["keep_original_image"] is True
    persisted = json.loads((tmp_path / "ui_settings.json").read_text(encoding="utf-8"))
    assert persisted["theme"] == "monokai"
    assert persisted["keep_original_image"] is True

    # 2. Edicion de archivo + deteccion multimedia + stream raw
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
    saved = client.put(
        f"/api/projects/{proj['id']}/file",
        json={"path": "demo.py", "content": "print('v2')\n"},
    )
    assert saved.status_code == 200
    assert (ws / "demo.py").read_text(encoding="utf-8") == "print('v2')\n"

    vid_meta = client.get(f"/api/projects/{proj['id']}/file", params={"path": "clip.mp4"})
    assert vid_meta.status_code == 200
    assert vid_meta.json()["kind"] == "video"

    pic_meta = client.get(f"/api/projects/{proj['id']}/file", params={"path": "pic.png"})
    assert pic_meta.status_code == 200
    assert pic_meta.json()["kind"] == "image"

    raw_vid = client.get(f"/api/projects/{proj['id']}/raw", params={"path": "clip.mp4"})
    assert raw_vid.status_code == 200
    assert raw_vid.content == b"FAKE_MP4_BYTES"

    # 3. Terminal interactiva
    term = client.post(
        f"/api/projects/{proj['id']}/terminal",
        json={"command": "Write-Output 'TERM_OK'", "cwd": "."},
    )
    assert term.status_code == 200
    assert term.json()["ok"] is True
    assert "TERM_OK" in term.json()["stdout"]


def test_explorer_search_git_and_fs_crud(tmp_path: Path) -> None:
    fake = FakeLlamaClient([])
    ws, app = make_test_app(tmp_path, fake)
    (ws / "src").mkdir()
    (ws / "src" / "alpha.py").write_text("TOKEN = 'ANTIGRAVITY_FIND'\n", encoding="utf-8")

    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()

    # Busqueda de texto
    sr = client.get(f"/api/projects/{proj['id']}/search", params={"query": "ANTIGRAVITY_FIND"})
    assert sr.status_code == 200
    assert len(sr.json()["matches"]) == 1
    assert sr.json()["matches"][0]["path"] == "src/alpha.py"
    assert sr.json()["matches"][0]["line"] == 1

    # Crear archivo y carpeta, copiar, renombrar y eliminar
    c_dir = client.post(f"/api/projects/{proj['id']}/fs/create", json={"path": "docs", "is_dir": True})
    assert c_dir.status_code == 200
    assert (ws / "docs").is_dir()

    c_file = client.post(f"/api/projects/{proj['id']}/fs/create", json={"path": "docs/note.md", "is_dir": False})
    assert c_file.status_code == 200
    assert (ws / "docs" / "note.md").is_file()

    cp = client.post(
        f"/api/projects/{proj['id']}/fs/copy",
        json={"src_path": "docs/note.md", "dst_path": "docs/note_copy.md"},
    )
    assert cp.status_code == 200
    assert (ws / "docs" / "note_copy.md").is_file()

    rn = client.post(
        f"/api/projects/{proj['id']}/fs/rename",
        json={"old_path": "docs/note_copy.md", "new_path": "docs/renamed.md"},
    )
    assert rn.status_code == 200
    assert (ws / "docs" / "renamed.md").is_file()
    assert not (ws / "docs" / "note_copy.md").exists()

    dl = client.delete(f"/api/projects/{proj['id']}/fs", params={"path": "docs/renamed.md"})
    assert dl.status_code == 200
    assert not (ws / "docs" / "renamed.md").exists()

    # Git status (carpeta sin .git)
    gs = client.get(f"/api/projects/{proj['id']}/git/status")
    assert gs.status_code == 200
    assert gs.json()["is_git_repo"] is False


def test_session_diffs_review_accept_and_reject_all(tmp_path: Path) -> None:
    fake = FakeLlamaClient([])
    ws, app = make_test_app(tmp_path, fake)
    client = TestClient(app)
    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
    sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()
    storage = app.state.storage

    sample = ws / "sample.py"
    sample.write_text("VAL = 1\n", encoding="utf-8")

    # Dos ediciones sucesivas sobre sample.py + un archivo nuevo en estado unreviewed
    sample.write_text("VAL = 3\n", encoding="utf-8")
    created = ws / "new_file.txt"
    created.write_text("hola\n", encoding="utf-8")

    storage.create_diff(
        session_id=sess["id"],
        project_id=proj["id"],
        rel_path="sample.py",
        diff_text="--- a/sample.py\n+++ b/sample.py\n-VAL = 1\n+VAL = 2\n",
        original_content="VAL = 1\n",
        new_content="VAL = 2\n",
        existed_before=True,
        status="approved",
        review_status="unreviewed",
    )
    storage.create_diff(
        session_id=sess["id"],
        project_id=proj["id"],
        rel_path="sample.py",
        diff_text="--- a/sample.py\n+++ b/sample.py\n-VAL = 2\n+VAL = 3\n",
        original_content="VAL = 2\n",
        new_content="VAL = 3\n",
        existed_before=True,
        status="approved",
        review_status="unreviewed",
    )
    storage.create_diff(
        session_id=sess["id"],
        project_id=proj["id"],
        rel_path="new_file.txt",
        diff_text="--- /dev/null\n+++ b/new_file.txt\n+hola\n",
        original_content="",
        new_content="hola\n",
        existed_before=False,
        status="approved",
        review_status="unreviewed",
    )

    # Rechazar todo revierte en orden inverso y elimina archivos nuevos
    rj = client.post(f"/api/sessions/{sess['id']}/diffs/review", json={"decision": "reject"})
    assert rj.status_code == 200
    assert len(rj.json()["diffs"]) == 3
    assert all(d["review_status"] == "reverted" for d in rj.json()["diffs"])
    assert sample.read_text(encoding="utf-8") == "VAL = 1\n"
    assert not created.exists()

    # Nuevo diff unreviewed y Aceptar todo lo marca como accepted sin revertir disco
    sample.write_text("VAL = 9\n", encoding="utf-8")
    storage.create_diff(
        session_id=sess["id"],
        project_id=proj["id"],
        rel_path="sample.py",
        diff_text="--- a/sample.py\n+++ b/sample.py\n-VAL = 1\n+VAL = 9\n",
        original_content="VAL = 1\n",
        new_content="VAL = 9\n",
        existed_before=True,
        status="approved",
        review_status="unreviewed",
    )
    ac = client.post(f"/api/sessions/{sess['id']}/diffs/review", json={"decision": "accept"})
    assert ac.status_code == 200
    assert len(ac.json()["diffs"]) == 1
    assert ac.json()["diffs"][0]["review_status"] == "accepted"
    assert sample.read_text(encoding="utf-8") == "VAL = 9\n"


def test_code_search_options_and_replace(tmp_path: Path) -> None:
    fake = FakeLlamaClient([])
    ws, app = make_test_app(tmp_path, fake)
    client = TestClient(app)

    (ws / "src").mkdir()
    (ws / "src" / "demo.ts").write_text(
        "const FooBar = 1;\nconst foo = 2;\nconst fooBar2 = 3;\n",
        encoding="utf-8",
    )
    (ws / "src" / "other.py").write_text("foo = 10\nFOO = 20\n", encoding="utf-8")

    proj = client.post("/api/projects", json={"root_path": str(ws)}).json()

    # Case sensitive + whole word
    sr = client.get(
        f"/api/projects/{proj['id']}/search",
        params={"query": "foo", "case_sensitive": True, "whole_word": True},
    )
    assert sr.status_code == 200
    data = sr.json()
    assert len(data["matches"]) == 2
    assert all(m["highlights"] for m in data["matches"])

    # Regex + include_glob
    sr_re = client.get(
        f"/api/projects/{proj['id']}/search",
        params={"query": r"fooBar\d+", "use_regex": True, "include_glob": "*.ts"},
    )
    assert sr_re.status_code == 200
    assert len(sr_re.json()["matches"]) == 1
    assert sr_re.json()["matches"][0]["path"] == "src/demo.ts"

    # Replace con preserve_case solo en whole_word sobre other.py
    rp = client.post(
        f"/api/projects/{proj['id']}/replace",
        json={
            "query": "foo",
            "replacement": "baz",
            "whole_word": True,
            "preserve_case": True,
            "target_path": "src/other.py",
        },
    )
    assert rp.status_code == 200
    assert rp.json()["replacements"] == 2
    assert (ws / "src" / "other.py").read_text(encoding="utf-8") == "baz = 10\nBAZ = 20\n"


def test_old_user_images_dehydrated_and_parallel_readonly_tools(tmp_path: Path) -> None:
    from PIL import Image
    import io

    img_buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=(10, 20, 30)).save(img_buf, format="PNG")

    tc1 = {
        "id": "p_1",
        "type": "function",
        "function": {"name": "read_file", "arguments": '{"path":"a.txt"}'},
    }
    tc2 = {
        "id": "p_2",
        "type": "function",
        "function": {"name": "read_file", "arguments": '{"path":"b.txt"}'},
    }
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(content="ok1")}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc1, tc2])}],
            [{"type": "done", "result": StreamResult(content="ambos leidos")}],
            [{"type": "done", "result": StreamResult(content="img2")}],
            [{"type": "done", "result": StreamResult(content="img3")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "a.txt").write_text("alpha", encoding="utf-8")
    (ws / "b.txt").write_text("beta", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()
        att = client.post(
            "/api/uploads/media",
            data={"project_id": proj["id"]},
            files={"file": ("shot.png", img_buf.getvalue(), "image/png")},
        ).json()
        att2 = client.post(
            "/api/uploads/media",
            data={"project_id": proj["id"]},
            files={"file": ("shot2.png", img_buf.getvalue(), "image/png")},
        ).json()
        att3 = client.post(
            "/api/uploads/media",
            data={"project_id": proj["id"]},
            files={"file": ("shot3.png", img_buf.getvalue(), "image/png")},
        ).json()

        with client.websocket_connect(f"/ws/sessions/{sess['id']}") as websocket:
            websocket.send_json(
                {
                    "action": "start_turn",
                    "content": "Primer turno con imagen",
                    "attachments": [att["id"]],
                }
            )
            while websocket.receive_json()["type"] != "run_finished":
                pass

            websocket.send_json({"action": "start_turn", "content": "Lee a.txt y b.txt en paralelo"})
            while websocket.receive_json()["type"] != "run_finished":
                pass

            # En el segundo turno sin nueva imagen, la imagen 1 sigue disponible
            second_turn_msgs = fake.calls[1]["messages"]
            first_user_t2 = next(m for m in second_turn_msgs if m["role"] == "user")
            assert isinstance(first_user_t2["content"], list)

            websocket.send_json(
                {
                    "action": "start_turn",
                    "content": "Segunda imagen",
                    "attachments": [att2["id"]],
                }
            )
            while websocket.receive_json()["type"] != "run_finished":
                pass

            websocket.send_json(
                {
                    "action": "start_turn",
                    "content": "Tercera imagen",
                    "attachments": [att3["id"]],
                }
            )
            while websocket.receive_json()["type"] != "run_finished":
                pass

        # Al superar las 2 ultimas cargas multimedia, la primera se deshidrata
        fourth_turn_msgs = fake.calls[4]["messages"]
        first_user = next(m for m in fourth_turn_msgs if m["role"] == "user")
        assert isinstance(first_user["content"], str)
        assert "ya analizados" in first_user["content"]

        # El ultimo mensaje assistant confirma lectura paralela ordenada en DB
        detail = client.get(f"/api/sessions/{sess['id']}").json()
        tool_msgs = [m for m in detail["messages"] if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in tool_msgs] == ["p_1", "p_2"]
        assert "alpha" in tool_msgs[0]["content"]
        assert "beta" in tool_msgs[1]["content"]

        # El prompt del sistema prohibe sugerir prompts y describir capturas sin peticion
        sys_prompt = fake.calls[0]["messages"][0]["content"]
        assert "NO sugieras prompts" in sys_prompt
        assert "no describas la captura" in sys_prompt


def test_models_discovery_with_shards_and_orchestrator_subagent(tmp_path: Path) -> None:
    models_root = tmp_path / "models"
    qwen_dir = models_root / "qwen4" / "UD-IQ3_XXS"
    qwen_dir.mkdir(parents=True)
    shard1 = qwen_dir / "Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf"
    shard2 = qwen_dir / "Qwen4-35B-A3B-UD-IQ3_XXS-00002-of-00002.gguf"
    mmproj = models_root / "qwen4" / "mmproj-F16.gguf"
    shard1.write_bytes(b"1" * 1024)
    shard2.write_bytes(b"2" * 2048)
    mmproj.write_bytes(b"m" * 512)

    coder_dir = models_root / "qwen3-8b"
    coder_dir.mkdir(parents=True)
    coder = coder_dir / "Qwen3-8B-Q4_K_M.gguf"
    coder.write_bytes(b"c" * 4096)

    # Script para modo orchestrator:
    # 1. Orquestador llama a run_subagent (mode='edit')
    # 2. Subagente edita sub_demo.txt
    # 3. Subagente devuelve resumen
    # 4. Orquestador entrega respuesta final
    orch_tc = {
        "id": "orch_1",
        "type": "function",
        "function": {
            "name": "run_subagent",
            "arguments": json.dumps(
                {
                    "role": "Editor puntual",
                    "task": "Cambia VAL=1 a VAL=42 en sub_demo.txt",
                    "mode": "edit",
                    "max_steps": 5,
                }
            ),
        },
    }
    sub_tc = {
        "id": "sub_edit_1",
        "type": "function",
        "function": {
            "name": "edit_file",
            "arguments": json.dumps(
                {"path": "sub_demo.txt", "target": "VAL = 1", "replacement": "VAL = 42"}
            ),
        },
    }
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(tool_calls=[orch_tc])}],
            [{"type": "done", "result": StreamResult(tool_calls=[sub_tc])}],
            [{"type": "done", "result": StreamResult(content="sub_demo.txt actualizado a 42")}],
            [{"type": "done", "result": StreamResult(content="Listo, el subagente actualizo sub_demo.txt")}],
        ]
    )

    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "sub_demo.txt").write_text("VAL = 1\n", encoding="utf-8")

    cfg = Settings(
        repo_root=tmp_path,
        llama_base_url="http://127.0.0.1:8080",
        db_path=tmp_path / "agent.sqlite",
        uploads_dir=tmp_path / "uploads",
        ctx_size=32768,
        compaction_threshold=0.75,
        max_iterations=15,
        default_image_max_px=1280,
        default_video_max_frames=8,
        command_timeout_s=20,
        profile={"model_path": str(shard1), "n_cpu_moe": 28, "mtp_enabled": False},
        ui_settings_path=tmp_path / "ui_settings.json",
        models_dir=models_root,
    )
    app = create_app(settings=cfg, llama_client=fake)

    with TestClient(app) as client:
        mres = client.get("/api/models")
        assert mres.status_code == 200
        local = mres.json()["local"]
        assert len(local) == 2
        qwen_entry = next(m for m in local if "Qwen4" in m["name"])
        assert qwen_entry["shards"] == 2
        assert qwen_entry["size_bytes"] == 3072
        assert qwen_entry["supports_vision"] is True
        assert qwen_entry["is_active"] is True
        coder_entry = next(m for m in local if "Qwen3" in m["name"])
        assert coder_entry["supports_vision"] is False
        assert coder_entry["is_active"] is False

        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()
        seen_events: list[str] = []
        with client.websocket_connect(f"/ws/sessions/{sess['id']}") as websocket:
            websocket.send_json(
                {
                    "action": "start_turn",
                    "content": "Usa un subagente para actualizar sub_demo.txt",
                    "mode": "orchestrator",
                    "diff_policy": "auto",
                }
            )
            while True:
                ev = websocket.receive_json()
                seen_events.append(ev["type"])
                if ev["type"] == "run_finished":
                    break

        assert "subagent_started" in seen_events
        assert "subagent_step" in seen_events
        assert "subagent_finished" in seen_events
        assert (ws / "sub_demo.txt").read_text(encoding="utf-8") == "VAL = 42\n"

        # El diff creado por el subagente queda en la sesion con review_status='unreviewed'
        detail = client.get(f"/api/sessions/{sess['id']}").json()
        assert len(detail["diffs"]) == 1
        assert detail["diffs"][0]["review_status"] == "unreviewed"
        # El subagente no ensucia los mensajes persistidos del chat principal
        tool_msgs = [m for m in detail["messages"] if m["role"] == "tool"]
        assert len(tool_msgs) == 1
        assert tool_msgs[0]["tool_call_id"] == "orch_1"


def test_update_steps_parallel_persistence_and_reset(tmp_path: Path) -> None:
    tc_steps_1 = {
        "id": "st_1",
        "type": "function",
        "function": {
            "name": "update_steps",
            "arguments": json.dumps(
                {
                    "steps": [
                        {"title": "Inspeccionar codigo", "status": "in_progress"},
                        {"title": "Aplicar ajuste", "status": "pending"},
                    ]
                }
            ),
        },
    }
    tc_read = {
        "id": "rd_1",
        "type": "function",
        "function": {"name": "read_file", "arguments": '{"path":"notes.txt"}'},
    }
    tc_steps_2 = {
        "id": "st_2",
        "type": "function",
        "function": {
            "name": "update_steps",
            "arguments": json.dumps(
                {
                    "steps": [
                        {"title": "Inspeccionar codigo", "status": "done"},
                        {"title": "Aplicar ajuste", "status": "done"},
                    ]
                }
            ),
        },
    }
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(tool_calls=[tc_steps_1, tc_read])}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc_steps_2])}],
            [{"type": "done", "result": StreamResult(content="Checklist completada.")}],
            [{"type": "done", "result": StreamResult(content="Pregunta simple sin pasos.")}],
        ]
    )

    ws, app = make_test_app(tmp_path, fake)
    (ws / "notes.txt").write_text("hola mundo\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()

        step_events: list[list[dict[str, Any]]] = []
        with client.websocket_connect(f"/ws/sessions/{sess['id']}") as websocket:
            websocket.send_json({"action": "start_turn", "content": "Haz tarea de varios pasos"})
            while True:
                ev = websocket.receive_json()
                if ev["type"] == "task_steps_updated":
                    step_events.append(ev["steps"])
                if ev["type"] == "run_finished":
                    break

        assert any(len(s) == 2 and s[0]["status"] == "in_progress" for s in step_events)
        assert step_events[-1] == [
            {"title": "Inspeccionar codigo", "status": "done"},
            {"title": "Aplicar ajuste", "status": "done"},
        ]

        detail1 = client.get(f"/api/sessions/{sess['id']}").json()
        assert detail1["session"]["steps"] == [
            {"title": "Inspeccionar codigo", "status": "done"},
            {"title": "Aplicar ajuste", "status": "done"},
        ]

        # Un segundo turno sin update_steps limpia steps en session
        with client.websocket_connect(f"/ws/sessions/{sess['id']}") as websocket:
            websocket.send_json({"action": "start_turn", "content": "Pregunta rapida"})
            while websocket.receive_json()["type"] != "run_finished":
                pass

        detail2 = client.get(f"/api/sessions/{sess['id']}").json()
        assert detail2["session"]["steps"] == []


def test_ws_error_persisted_in_session_and_excluded_from_llm(tmp_path: Path) -> None:
    """Los errores no manejados en WS se persisten en SQLite con role='error' sin ensuciar la peticion al LLM."""
    class ExplodingFirstTurnLlama(FakeLlamaClient):
        async def stream_chat(self, *args: Any, **kwargs: Any):
            if len(self.calls) == 0:
                self.calls.append({"messages": kwargs.get("messages", []), "tools": kwargs.get("tools")})
                raise RuntimeError("Fallo simulado de llama-server")
            async for item in super().stream_chat(*args, **kwargs):
                yield item

    fake = ExplodingFirstTurnLlama([[{"type": "done", "result": StreamResult(content="Reanudado OK.")}]])
    ws, app = make_test_app(tmp_path, fake)

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()

        with client.websocket_connect(f"/ws/sessions/{sess['id']}") as websocket:
            websocket.send_json({"action": "start_turn", "content": "Haz algo"})
            events: list[dict[str, Any]] = []
            while True:
                ev = websocket.receive_json()
                events.append(ev)
                if ev["type"] == "error":
                    break

        err_ev = next(e for e in events if e["type"] == "error")
        assert "Fallo simulado de llama-server" in err_ev["detail"]
        assert err_ev["message"]["role"] == "error"

        detail = client.get(f"/api/sessions/{sess['id']}").json()
        assert any(m["role"] == "error" and "Fallo simulado" in (m["content"] or "") for m in detail["messages"])

        with client.websocket_connect(f"/ws/sessions/{sess['id']}") as websocket:
            websocket.send_json({"action": "start_turn", "content": "continua"})
            while websocket.receive_json()["type"] != "run_finished":
                pass

        # El mensaje role='error' no debe reenviarse al LLM
        second_call_msgs = fake.calls[1]["messages"]
        assert all(m.get("role") != "error" for m in second_call_msgs)


def test_storage_recent_messages_bulk_previews_and_lightweight_diffs(tmp_path: Path) -> None:
    """Verifica list_recent_llm_messages, get_attachment_previews y list_diffs ligero."""
    ws, app = make_test_app(tmp_path, FakeLlamaClient([]))
    storage = app.state.storage
    proj = storage.create_or_get_project(str(ws))
    sess = storage.create_session(proj["id"], title="PerfTest", mode="execute", reasoning_effort="low")

    m1 = storage.add_message(sess["id"], "user", "Primer mensaje")
    m2 = storage.add_message(sess["id"], "assistant", "Paso previo")
    m3 = storage.add_message(sess["id"], "user", "Segundo mensaje")
    m4 = storage.add_message(sess["id"], "assistant", "Respuesta reciente")

    full = storage.list_messages(sess["id"])
    assert len(full) == 4
    cutoff = int(full[2]["_rowid"])
    recent = storage.list_recent_llm_messages(sess["id"], cutoff)
    assert [m["id"] for m in recent] == [m3["id"], m4["id"]]

    # Si cutoff apunta a un mensaje 'tool' posterior al ultimo 'user', debe incluir al assistant previo y active_user
    m5_tool = storage.add_message(sess["id"], "tool", '{"ok": true}', tool_call_id="tc_1")
    full2 = storage.list_messages(sess["id"])
    cutoff_tool = int(full2[-1]["_rowid"])
    recent2 = storage.list_recent_llm_messages(sess["id"], cutoff_tool)
    assert [m["id"] for m in recent2] == [m3["id"], m4["id"], m5_tool["id"]]
    assert m1["id"] not in [m["id"] for m in recent2]
    assert m2["id"] not in [m["id"] for m in recent2]

    att = storage.add_attachment(
        proj["id"],
        "image",
        "cap.png",
        "cap.png",
        [{"data_url": "data:image/png;base64,AAA"}, {"data_url": "data:image/png;base64,BBB"}],
        {"width": 100, "height": 100},
    )
    previews = storage.get_attachment_previews([att["id"], "no_existe"])
    assert previews == {att["id"]: "data:image/png;base64,AAA"}

    storage.create_diff(
        session_id=sess["id"],
        project_id=proj["id"],
        rel_path="a.py",
        diff_text="+x=1",
        original_content="OLD_BIG",
        new_content="NEW_BIG",
        existed_before=True,
        status="approved",
        review_status="accepted",
    )
    light_diffs = storage.list_diffs(sess["id"])
    assert len(light_diffs) == 1
    assert "original_content" not in light_diffs[0]
    assert "new_content" not in light_diffs[0]
    full_diffs = storage.list_diffs(sess["id"], include_contents=True)
    assert full_diffs[0]["original_content"] == "OLD_BIG"


def test_subagent_stops_repetitive_loop_early(tmp_path: Path) -> None:
    """_run_subagent bloquea llamadas repetidas en lugar de agotar max_steps."""
    dup_tc = {
        "id": "sub_dup",
        "type": "function",
        "function": {"name": "list_dir", "arguments": '{"path": "."}'},
    }
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(tool_calls=[{"id": "orch1", "type": "function", "function": {"name": "run_subagent", "arguments": '{"role": "Explorer", "task": "Inspect root", "mode": "readonly", "max_steps": 10}'}}])}],
            # Subagente repite la misma llamada 3 veces consecutivas -> debe cortarse al paso 3
            [{"type": "done", "result": StreamResult(tool_calls=[dup_tc])}],
            [{"type": "done", "result": StreamResult(tool_calls=[dup_tc])}],
            [{"type": "done", "result": StreamResult(tool_calls=[dup_tc])}],
            [{"type": "done", "result": StreamResult(content="Resumen orquestador tras subagente detenido.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "hello.txt").write_text("hi\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "orchestrator"}).json()
        resp = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Usa un subagente", "mode": "orchestrator"},
        )
        assert resp.status_code == 200
        assert "orquestador" in resp.json()["message"]["content"].lower()
        # Total de llamadas: 1 orquestador + 3 subagente + 1 final = 5 (no 10 del subagente)
        assert len(fake.calls) == 5


def test_bounded_file_reader_orphan_cleanup_and_nvml_telemetry(tmp_path: Path) -> None:
    """Verifica lectura parcial >512KB, limpieza de adjuntos huerfanos y telemetria NVML."""
    from app.telemetry import _query_nvml

    ws, app = make_test_app(tmp_path, FakeLlamaClient([]))
    storage = app.state.storage
    uploads_dir = app.state.settings.uploads_dir
    uploads_dir.mkdir(parents=True, exist_ok=True)

    # 1. Archivo grande (>512 KB) debe truncarse reportando tamano total exacto
    big_file = ws / "huge.log"
    big_file.write_text("A" * (600 * 1024), encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        res_file = client.get(f"/api/projects/{proj['id']}/file", params={"path": "huge.log"})
        assert res_file.status_code == 200
        assert "truncado en el visor a 512 KB de 600 KB totales" in res_file.json()["content"]

        # 2. Adjunto huerfano tras borrar sesion vs adjunto referenciado
        keep_path = uploads_dir / "keep.bin"
        drop_path = uploads_dir / "drop.bin"
        keep_path.write_bytes(b"k")
        drop_path.write_bytes(b"d")

        att_keep = storage.add_attachment(
            proj["id"], "image", "keep.png", str(keep_path), [{"data_url": "data:x"}], {}
        )
        att_drop = storage.add_attachment(
            proj["id"], "image", "drop.png", str(drop_path), [{"data_url": "data:y"}], {}
        )
        s_keep = storage.create_session(proj["id"], title="Keep", mode="execute", reasoning_effort="low")
        storage.add_message(s_keep["id"], "user", "Con imagen", attachments=[att_keep["id"]])

        s_drop = storage.create_session(proj["id"], title="Drop", mode="execute", reasoning_effort="low")
        storage.add_message(s_drop["id"], "user", "Borrable", attachments=[att_drop["id"]])
        assert client.delete(f"/api/sessions/{s_drop['id']}").status_code == 200

        # Con min_age_seconds=0 limpia inmediatamente el huerfano pero conserva att_keep
        pruned = storage.prune_orphan_attachments(uploads_dir, min_age_seconds=0)
        assert pruned == {"removed_rows": 1, "removed_files": 1}
        assert keep_path.exists()
        assert not drop_path.exists()
        assert storage.get_attachment(att_keep["id"]) is not None
        assert storage.get_attachment(att_drop["id"]) is None

        clean_resp = client.post("/api/system/cleanup")
        assert clean_resp.status_code == 200
        assert clean_resp.json()["ok"] is True

    # 3. NVML en memoria
    nvml = _query_nvml()
    assert nvml is not None
    used, free, total = nvml
    assert total > 0 and used >= 0 and free >= 0


def test_session_rename_search_export_git_guard_and_revert_last_turn(tmp_path: Path) -> None:
    """Verifica renombrado, busqueda, export Markdown, guarda .git y revert-last-turn."""
    ws, app = make_test_app(tmp_path, FakeLlamaClient([]))
    storage = app.state.storage
    (ws / ".git").mkdir()
    (ws / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (ws / "mod.py").write_text("v = 1\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()

        # Guarda .git en endpoints FS
        assert client.delete(f"/api/projects/{proj['id']}/fs", params={"path": ".git/HEAD"}).status_code == 403
        assert (
            client.put(
                f"/api/projects/{proj['id']}/file",
                json={"path": ".git/HEAD", "content": "x"},
            ).status_code
            == 403
        )

        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"title": "Inicial"}).json()
        renamed = client.patch(f"/api/sessions/{sess['id']}", json={"title": "Refactor Auth"})
        assert renamed.status_code == 200
        assert renamed.json()["title"] == "Refactor Auth"

        storage.add_message(sess["id"], "user", "Arregla autenticacion JWT")
        storage.add_message(sess["id"], "assistant", "Token JWT validado correctamente.")
        storage.create_diff(
            session_id=sess["id"],
            project_id=proj["id"],
            rel_path="mod.py",
            diff_text="-v = 1\n+v = 2\n",
            original_content="v = 1\n",
            new_content="v = 2\n",
            existed_before=True,
            status="approved",
            review_status="unreviewed",
        )
        (ws / "mod.py").write_text("v = 2\n", encoding="utf-8")

        found = client.get(f"/api/projects/{proj['id']}/sessions/search", params={"q": "JWT"}).json()
        assert len(found["results"]) == 2
        assert found["results"][0]["session_title"] == "Refactor Auth"

        exported = client.get(f"/api/sessions/{sess['id']}/export").json()
        assert "# Refactor Auth" in exported["markdown"]
        assert "Token JWT validado correctamente." in exported["markdown"]

        rev = client.post(f"/api/sessions/{sess['id']}/diffs/revert-last-turn").json()
        assert rev["ok"] is True
        assert rev["reverted_count"] == 1
        assert (ws / "mod.py").read_text(encoding="utf-8") == "v = 1\n"

        # Cancelar aprobaciones pendientes huerfanas
        storage.create_command_approval(
            session_id=sess["id"], project_id=proj["id"], command="echo hi", cwd_rel=".", status="pending"
        )
        cancelled = storage.cancel_pending_approvals_for_session(sess["id"])
        assert cancelled["commands_cancelled"] == 1


def test_editor_context_injected_into_llm_user_message_only(tmp_path: Path) -> None:
    """Verifica que editor_context llegue al LLM en el turno user sin ensuciar system ni SQLite."""
    fake = FakeLlamaClient(
        [[{"type": "done", "result": StreamResult(content="Resumen de AGENTS.md listo.")}]]
    )
    ws, app = make_test_app(tmp_path, fake)

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()

        with client.websocket_connect(f"/ws/sessions/{sess['id']}") as websocket:
            websocket.send_json(
                {
                    "action": "start_turn",
                    "content": "resume el archivo abierto",
                    "editor_context": {
                        "active_file": "AGENTS.md",
                        "cursor_line": 6,
                        "cursor_col": 188,
                        "open_files": ["AGENTS.md", "README.md"],
                    },
                }
            )
            while True:
                ev = websocket.receive_json()
                if ev["type"] == "run_finished":
                    break

        assert len(fake.calls) == 1
        sent_msgs = fake.calls[0]["messages"]
        assert "archivo activo='AGENTS.md'" not in sent_msgs[0]["content"]
        user_payload = next(m["content"] for m in reversed(sent_msgs) if m["role"] == "user")
        assert "archivo activo='AGENTS.md' (L6, C188)" in user_payload
        assert "pestanas abiertas: AGENTS.md, README.md" in user_payload

        detail = client.get(f"/api/sessions/{sess['id']}").json()
        saved_user = next(m for m in detail["messages"] if m["role"] == "user")
        assert saved_user["content"] == "resume el archivo abierto"


def test_active_turn_reasoning_preserved_and_sampling_params(tmp_path: Path) -> None:
    """Preserva reasoning_content en pasos del turno activo (y lo limpia en turnos cerrados) con temp=0.4."""
    fake = FakeLlamaClient(
        [
            # Turno 1, paso 1: razona y llama a read_file
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        content="",
                        reasoning_content="Razonamiento profundo del paso 1.",
                        tool_calls=[
                            {
                                "id": "rc_1",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": '{"path":"demo.py","start_line":1,"end_line":5}'},
                            }
                        ],
                    ),
                }
            ],
            # Turno 1, paso 2: cierra turno 1
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        content="Turno 1 completo.",
                        reasoning_content="Razonamiento interno cerrado.",
                    ),
                }
            ],
            # Turno 2: nuevo user message -> debe omitir reasoning_content de Turno 1 para ahorrar contexto
            [
                {
                    "type": "done",
                    "result": StreamResult(content="Turno 2 ok."),
                }
            ],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "demo.py").write_text("x = 1\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"reasoning_effort": "high"}).json()

        r1 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Analiza demo.py", "reasoning_effort": "high"},
        )
        assert r1.status_code == 200
        assert fake.calls[0]["temperature"] == 0.4
        step2_asst = next(m for m in fake.calls[1]["messages"] if m["role"] == "assistant")
        assert step2_asst.get("reasoning_content") == "Razonamiento profundo del paso 1."

        r2 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Siguiente pregunta", "reasoning_effort": "high"},
        )
        assert r2.status_code == 200
        turn2_assts = [m for m in fake.calls[2]["messages"] if m["role"] == "assistant"]
        assert all("reasoning_content" not in m for m in turn2_assts)


def test_execute_mode_readonly_subagent_and_kv_prefix(tmp_path: Path) -> None:
    """En modo Ejecutar, run_subagent solo permite readonly, comparte system prompt (KV Cache) y respeta reasoning_effort."""
    fake = FakeLlamaClient(
        [
            # 1. Principal en modo execute intenta run_subagent(mode='edit') -> rechazado, y run_subagent(mode='readonly') -> permitido
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "sub_ro",
                                "type": "function",
                                "function": {
                                    "name": "run_subagent",
                                    "arguments": '{"role": "Investigador", "task": "Lee README", "mode": "readonly"}',
                                },
                            }
                        ]
                    ),
                }
            ],
            # 2. Subagente responde directo con reasoning_effort='high'
            [{"type": "done", "result": StreamResult(content="Evidencia recolectada.")}],
            # 3. Principal intenta delegar edicion en modo execute -> bloqueado
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "sub_edit",
                                "type": "function",
                                "function": {
                                    "name": "run_subagent",
                                    "arguments": '{"role": "Editor", "task": "Edita", "mode": "edit"}',
                                },
                            }
                        ]
                    ),
                }
            ],
            # 4. Principal concluye
            [{"type": "done", "result": StreamResult(content="Completado en hilo principal.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        resp = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Investiga y decide", "mode": "execute", "reasoning_effort": "high"},
        )
        assert resp.status_code == 200
        assert "hilo principal" in resp.json()["message"]["content"]

        # El subagente (call 1) debe heredar reasoning_effort='high' y el mismo system prompt base
        assert fake.calls[1]["reasoning_effort"] == "high"
        assert fake.calls[1]["messages"][0]["content"] == fake.calls[0]["messages"][0]["content"]

        detail = client.get(f"/api/sessions/{sess['id']}").json()
        tool_msgs = [m for m in detail["messages"] if m["role"] == "tool"]
        assert "solo admiten mode='readonly'" in tool_msgs[1]["content"]


def test_scratch_workspace_project_and_chat_turn(tmp_path: Path) -> None:
    """GET /api/projects/scratch habilita chat libre sin carpeta local y no contamina /api/projects."""
    fake = FakeLlamaClient(
        [
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "art_scratch",
                                "type": "function",
                                "function": {
                                    "name": "save_artifact",
                                    "arguments": '{"filename": "notas.md", "title": "Notas libres", "content": "# Ideas\\nTodo bien."}',
                                },
                            }
                        ]
                    ),
                }
            ],
            [{"type": "done", "result": StreamResult(content="Listo, guardé tus notas sin carpeta.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    with TestClient(app) as client:
        s1 = client.get("/api/projects/scratch")
        assert s1.status_code == 200
        scratch = s1.json()
        assert scratch["name"] == "Sin proyecto"
        assert scratch["is_scratch"] is True
        assert scratch["git"] == {"is_git_repo": False}
        assert Path(scratch["root_path"]).is_dir()

        s2 = client.get("/api/projects/scratch")
        assert s2.status_code == 200
        assert s2.json()["id"] == scratch["id"]

        listed = client.get("/api/projects").json()
        assert all(p["id"] != scratch["id"] for p in listed)

        real_proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        assert real_proj["is_scratch"] is False
        listed_after = client.get("/api/projects").json()
        assert [p["id"] for p in listed_after] == [real_proj["id"]]

        sess = client.post(f"/api/projects/{scratch['id']}/sessions", json={"mode": "plan"}).json()
        resp = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Organiza estas ideas", "mode": "plan", "reasoning_effort": "low"},
        )
        assert resp.status_code == 200
        assert "sin carpeta" in resp.json()["message"]["content"]
        assert "[MODO SIN CARPETA DE PROYECTO" in fake.calls[0]["messages"][-1]["content"]

        detail = client.get(f"/api/sessions/{sess['id']}").json()
        assert len(detail["artifacts"]) == 1
        assert detail["artifacts"][0]["filename"] == "notas.md"


def test_multiturn_preserves_prior_image_and_inspect_image_tool(tmp_path: Path) -> None:
    """Imagenes enviadas en turnos previos permanecen visibles y inspect_image hidrata capturas locales."""
    import io
    from PIL import Image

    fake = FakeLlamaClient(
        [
            # Turno 1: usuario adjunta referencia
            [{"type": "done", "result": StreamResult(content="Referencia analizada.")}],
            # Turno 2, paso 1: usuario pregunta sin re-adjuntar; agente llama inspect_image('render.png')
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "img_chk",
                                "type": "function",
                                "function": {
                                    "name": "inspect_image",
                                    "arguments": '{"path": "render.png"}',
                                },
                            }
                        ]
                    ),
                }
            ],
            # Turno 2, paso 2: tras ver render.png en tool message, responde
            [{"type": "done", "result": StreamResult(content="Comparacion visual completada.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    ref_buf = io.BytesIO()
    Image.new("RGB", (200, 200), (240, 240, 250)).save(ref_buf, format="PNG")
    render_buf = io.BytesIO()
    Image.new("RGB", (240, 240), (20, 30, 80)).save(render_buf, format="PNG")
    (ws / "render.png").write_bytes(render_buf.getvalue())

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        up = client.post(
            "/api/uploads/media",
            data={"project_id": proj["id"]},
            files={"file": ("ref.png", ref_buf.getvalue(), "image/png")},
        )
        assert up.status_code == 200
        att_id = up.json()["id"]

        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        r1 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Crea landing como esta imagen", "attachments": [att_id], "mode": "execute"},
        )
        assert r1.status_code == 200

        # Turno 2 sin re-enviar la imagen
        r2 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Compara render.png contra la imagen original", "mode": "execute"},
        )
        assert r2.status_code == 200
        assert "Comparacion visual" in r2.json()["message"]["content"]

        # En Turno 2 (call 1 y call 2), el mensaje user del Turno 1 sigue conservando la imagen
        turn2_user1 = [m for m in fake.calls[1]["messages"] if m["role"] == "user"][0]
        assert isinstance(turn2_user1["content"], list)
        assert any(isinstance(b, dict) and b.get("type") == "image_url" for b in turn2_user1["content"])

        # En call 2, el resultado de inspect_image incluye la imagen render.png hidratada
        tool_msgs_call2 = [m for m in fake.calls[2]["messages"] if m["role"] == "tool"]
        assert len(tool_msgs_call2) == 1
        assert isinstance(tool_msgs_call2[0]["content"], list)
        assert any(isinstance(b, dict) and b.get("type") == "image_url" for b in tool_msgs_call2[0]["content"])

        # Mientras tanto en SQLite, el mensaje tool guarda solo JSON compacto (sin base64)
        detail = client.get(f"/api/sessions/{sess['id']}").json()
        persisted_tools = [m for m in detail["messages"] if m["role"] == "tool"]
        assert len(persisted_tools) == 1
        assert "data:image/" not in (persisted_tools[0]["content"] or "")
        assert '"attachment_id"' in (persisted_tools[0]["content"] or "")


def test_session_archived_attachment_recall_via_attachment_id(tmp_path: Path) -> None:
    """Adjuntos antiguos deshidratados aparecen en indice ligero del turno y se recuperan via inspect_image(attachment_id=...)."""
    import io
    from PIL import Image

    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(content="Imagen 1 recibida.")}],
            [{"type": "done", "result": StreamResult(content="Imagen 2 recibida.")}],
            [{"type": "done", "result": StreamResult(content="Imagen 3 recibida.")}],
            # Turno 4: usuario pide volver a ver shot1.png; se inyectara att1_id abajo
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "recall_1",
                                "type": "function",
                                "function": {"name": "inspect_image", "arguments": "{}"},
                            }
                        ]
                    ),
                }
            ],
            [{"type": "done", "result": StreamResult(content="Ya recupere shot1.png y lo revise.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)

    def _png(color: tuple[int, int, int]) -> bytes:
        b = io.BytesIO()
        Image.new("RGB", (64, 64), color).save(b, format="PNG")
        return b.getvalue()

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        att1 = client.post(
            "/api/uploads/media",
            data={"project_id": proj["id"]},
            files={"file": ("shot1.png", _png((200, 10, 10)), "image/png")},
        ).json()["id"]
        att2 = client.post(
            "/api/uploads/media",
            data={"project_id": proj["id"]},
            files={"file": ("shot2.png", _png((10, 200, 10)), "image/png")},
        ).json()["id"]
        att3 = client.post(
            "/api/uploads/media",
            data={"project_id": proj["id"]},
            files={"file": ("shot3.png", _png((10, 10, 200)), "image/png")},
        ).json()["id"]

        fake.script[3][0]["result"].tool_calls[0]["function"]["arguments"] = json.dumps(
            {"attachment_id": att1}
        )

        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        for label, aid in [("Primera", att1), ("Segunda", att2), ("Tercera", att3)]:
            assert (
                client.post(
                    f"/api/sessions/{sess['id']}/messages",
                    json={"content": f"{label} captura", "attachments": [aid], "mode": "execute"},
                ).status_code
                == 200
            )

        r4 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Revisa de nuevo shot1.png del inicio", "mode": "execute"},
        )
        assert r4.status_code == 200
        assert "recupere shot1.png" in r4.json()["message"]["content"]

        # En Turno 4 (call 3), shot1.png fue deshidratado pero su ID + nombre aparecen en el indice del turno activo
        turn4_users = [m for m in fake.calls[3]["messages"] if m["role"] == "user"]
        assert isinstance(turn4_users[0]["content"], str)
        assert att1 in turn4_users[0]["content"]
        assert "shot1.png" in turn4_users[0]["content"]
        last_user_text = turn4_users[-1]["content"]
        assert isinstance(last_user_text, str)
        assert att1 in last_user_text and "shot1.png" in last_user_text

        # En call 4 (tras inspect_image(attachment_id=att1)), shot1.png vuelve a llegar como image_url
        recall_tool_msgs = [m for m in fake.calls[4]["messages"] if m["role"] == "tool"]
        assert len(recall_tool_msgs) == 1
        assert isinstance(recall_tool_msgs[0]["content"], list)
        assert any(isinstance(b, dict) and b.get("type") == "image_url" for b in recall_tool_msgs[0]["content"])


def test_scratch_sessions_have_isolated_folders(tmp_path: Path) -> None:
    """En modo Sin proyecto, cada sesion tiene su propia carpeta session_<id> dentro de scratch_workspace."""
    fake = FakeLlamaClient(
        [
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "w_s1",
                                "type": "function",
                                "function": {
                                    "name": "write_file",
                                    "arguments": '{"path": "app.txt", "content": "contenido sesion 1"}',
                                },
                            }
                        ]
                    ),
                }
            ],
            [{"type": "done", "result": StreamResult(content="Escrito en sesion 1.")}],
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "w_s2",
                                "type": "function",
                                "function": {
                                    "name": "write_file",
                                    "arguments": '{"path": "app.txt", "content": "contenido sesion 2"}',
                                },
                            }
                        ]
                    ),
                }
            ],
            [{"type": "done", "result": StreamResult(content="Escrito en sesion 2.")}],
        ]
    )
    _ws, app = make_test_app(tmp_path, fake)
    with TestClient(app) as client:
        scratch = client.get("/api/projects/scratch").json()
        s1 = client.post(f"/api/projects/{scratch['id']}/sessions", json={"title": "Chat 1", "mode": "execute"}).json()
        s2 = client.post(f"/api/projects/{scratch['id']}/sessions", json={"title": "Chat 2", "mode": "execute"}).json()

        dir1 = Path(scratch["root_path"]) / f"session_{s1['id']}"
        dir2 = Path(scratch["root_path"]) / f"session_{s2['id']}"
        assert dir1.is_dir() and dir2.is_dir()

        r1 = client.post(
            f"/api/sessions/{s1['id']}/messages",
            json={"content": "Crea app.txt", "mode": "execute", "diff_policy": "auto"},
        )
        assert r1.status_code == 200
        r2 = client.post(
            f"/api/sessions/{s2['id']}/messages",
            json={"content": "Crea otro app.txt", "mode": "execute", "diff_policy": "auto"},
        )
        assert r2.status_code == 200

        f1 = client.get(f"/api/projects/{scratch['id']}/file", params={"path": "app.txt", "session_id": s1["id"]})
        f2 = client.get(f"/api/projects/{scratch['id']}/file", params={"path": "app.txt", "session_id": s2["id"]})
        assert f1.status_code == 200 and f1.json()["content"] == "contenido sesion 1"
        assert f2.status_code == 200 and f2.json()["content"] == "contenido sesion 2"

        d1 = client.delete(f"/api/sessions/{s1['id']}")
        assert d1.status_code == 200
        assert not dir1.exists()
        assert dir2.is_dir() and (dir2 / "app.txt").read_text(encoding="utf-8") == "contenido sesion 2"


def test_inspect_image_keeps_only_latest_hydrated_screenshot(tmp_path: Path) -> None:
    """Varias llamadas a inspect_image mantienen hidratada solo la mas reciente para no inflar el contexto."""
    import io
    from PIL import Image

    fake = FakeLlamaClient(
        [
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "chk_1",
                                "type": "function",
                                "function": {"name": "inspect_image", "arguments": '{"path": "v1.png"}'},
                            }
                        ]
                    ),
                }
            ],
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "chk_2",
                                "type": "function",
                                "function": {"name": "inspect_image", "arguments": '{"path": "v2.png"}'},
                            }
                        ]
                    ),
                }
            ],
            [{"type": "done", "result": StreamResult(content="Validado v2 sin acumular v1.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    for name, color in [("v1.png", (10, 10, 10)), ("v2.png", (200, 200, 200))]:
        buf = io.BytesIO()
        Image.new("RGB", (128, 128), color).save(buf, format="PNG")
        (ws / name).write_bytes(buf.getvalue())

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        resp = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Revisa v1.png y luego v2.png", "mode": "execute"},
        )
        assert resp.status_code == 200
        assert "Validado v2" in resp.json()["message"]["content"]

        tool_msgs = [m for m in fake.calls[2]["messages"] if m["role"] == "tool"]
        assert len(tool_msgs) == 2
        assert isinstance(tool_msgs[0]["content"], str)
        assert "v1.png" in tool_msgs[0]["content"]
        assert isinstance(tool_msgs[1]["content"], list)
        assert any(isinstance(b, dict) and b.get("type") == "image_url" for b in tool_msgs[1]["content"])


def test_compaction_resets_repeat_tool_counts(tmp_path: Path) -> None:
    """Al compactar el contexto, se resetea recent_tool_counts para permitir releer rangos olvidados."""
    fake = FakeLlamaClient(
        [
            # Iter 1: leer L1-20
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "r1",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": '{"path": "big.py", "start_line": 1, "end_line": 20}'},
                            }
                        ],
                        usage={"prompt_tokens": 500, "completion_tokens": 20},
                    ),
                }
            ],
            # Iter 2..4: acumular historial > 8 mensajes
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "r2",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": '{"path": "big.py", "start_line": 21, "end_line": 40}'},
                            }
                        ],
                        usage={"prompt_tokens": 900, "completion_tokens": 20},
                    ),
                }
            ],
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "r3",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": '{"path": "big.py", "start_line": 41, "end_line": 60}'},
                            }
                        ],
                        usage={"prompt_tokens": 1500, "completion_tokens": 20},
                    ),
                }
            ],
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "r4",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": '{"path": "big.py", "start_line": 61, "end_line": 80}'},
                            }
                        ],
                        usage={"prompt_tokens": 6500, "completion_tokens": 20},
                    ),
                }
            ],
            # Respuesta del resumen de compactacion
            [{"type": "done", "result": StreamResult(content="Resumen: se leyo big.py por bloques.")}],
            # Iter 5 (post-compactacion): releer L1-20 NO debe bloquearse como bucle
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "r1_again",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": '{"path": "big.py", "start_line": 1, "end_line": 20}'},
                            }
                        ],
                        usage={"prompt_tokens": 1200, "completion_tokens": 20},
                    ),
                }
            ],
            [{"type": "done", "result": StreamResult(content="Relectura completada tras compactar.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake, ctx_size=8192)
    (ws / "big.py").write_text("\n".join(f"x_{i} = {i}" for i in range(1, 120)) + "\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        resp = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Revisa big.py", "mode": "execute"},
        )
        assert resp.status_code == 200
        assert "Relectura completada" in resp.json()["message"]["content"]

        detail = client.get(f"/api/sessions/{sess['id']}").json()
        assert detail["session"]["compacted_summary"]
        reread_msg = [m for m in detail["messages"] if m.get("tool_call_id") == "r1_again"][0]
        assert json.loads(reread_msg["content"])["ok"] is True


def test_length_finish_reason_triggers_auto_continuation(tmp_path: Path) -> None:
    """Si una respuesta final de texto se corta con finish_reason='length', pide continuacion automatica."""
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(content="Parte 1 cortada ", finish_reason="length")}],
            [{"type": "done", "result": StreamResult(content="y parte 2 completada.", finish_reason="stop")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        resp = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Dame un analisis extenso", "mode": "execute"},
        )
        assert resp.status_code == 200
        assert "parte 2 completada" in resp.json()["message"]["content"]
        assert len(fake.calls) == 2
        assert "limite de tokens de salida" in fake.calls[1]["messages"][-1]["content"]


def test_truncated_empty_tool_call_on_length_drops_effort_and_guides_split(tmp_path: Path) -> None:
    """Si un write_file gigante se trunca con finish_reason='length' y content vacio, baja esfuerzo a low y pide dividir."""
    fake = FakeLlamaClient(
        [
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        content="",
                        reasoning_content="Let me write a huge 700 line single-file HTML game...",
                        finish_reason="length",
                        usage={"prompt_tokens": 6000, "completion_tokens": 4096},
                    ),
                }
            ],
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        content="Dividido en modulos pequenos y listo.",
                        finish_reason="stop",
                        usage={"prompt_tokens": 6500, "completion_tokens": 40},
                    ),
                }
            ],
        ]
    )
    ws, app = make_test_app(tmp_path, fake, ctx_size=16384)
    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(
            f"/api/projects/{proj['id']}/sessions",
            json={"mode": "execute", "reasoning_effort": "high"},
        ).json()
        resp = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Crea un juego completo", "mode": "execute", "reasoning_effort": "high"},
        )
        assert resp.status_code == 200
        assert "Dividido en modulos" in resp.json()["message"]["content"]
        assert len(fake.calls) == 2
        # En 16K con prompt pequeno, max_tokens no queda estrangulado a 4096 (permite hasta 8192)
        assert fake.calls[0]["max_tokens"] > 4096
        # Al recuperarse de un tool call truncado, baja razonamiento a 'low' y pide dividir el archivo
        assert fake.calls[1]["reasoning_effort"] == "low"
        retry_note = fake.calls[1]["messages"][-1]["content"]
        assert "NO se aplico ningun archivo" in retry_note
        assert "archivos pequenos y modulares" in retry_note


async def test_llama_client_retries_503_before_first_delta() -> None:
    """LlamaClient reintenta automaticamente un HTTP 503 inicial (p. ej. modelo cargando) sin romper el stream."""
    import asyncio
    import httpx

    attempts = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, json={"error": {"message": "Loading model"}})
        sse_body = (
            'data: {"choices":[{"delta":{"content":"Listo"},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":2}}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, text=sse_body, headers={"content-type": "text/event-stream"})

    transport = httpx.MockTransport(_handler)
    client = LlamaClient("http://127.0.0.1:8080")
    client._client = httpx.AsyncClient(transport=transport)
    client._client_loop = asyncio.get_running_loop()

    events: list[dict[str, Any]] = []
    async for ev in client.stream_chat(messages=[{"role": "user", "content": "hola"}], reasoning_effort="off"):
        events.append(ev)
    await client.aclose()

    assert attempts == 2
    assert events[-1]["type"] == "done"
    assert events[-1]["result"].content == "Listo"


def test_scratch_session_explorer_tree_fs_and_search_isolation(tmp_path: Path) -> None:
    """En modo Sin proyecto, tree/fs/search/replace/git respetan la carpeta temporal de cada sesion."""
    fake = FakeLlamaClient([])
    _ws, app = make_test_app(tmp_path, fake)
    with TestClient(app) as client:
        scratch = client.get("/api/projects/scratch").json()
        s1 = client.post(f"/api/projects/{scratch['id']}/sessions", json={"title": "Chat A", "mode": "execute"}).json()
        s2 = client.post(f"/api/projects/{scratch['id']}/sessions", json={"title": "Chat B", "mode": "execute"}).json()

        t1 = client.get(f"/api/projects/{scratch['id']}/tree", params={"path": ".", "session_id": s1["id"]}).json()
        assert t1["workspace_root"].endswith(f"session_{s1['id']}")
        assert t1["entries"] == []

        c1 = client.post(
            f"/api/projects/{scratch['id']}/fs/create",
            json={"path": "src/index.html", "is_dir": False, "session_id": s1["id"]},
        )
        assert c1.status_code == 200 and c1.json()["path"] == "src/index.html"

        w1 = client.put(
            f"/api/projects/{scratch['id']}/file",
            json={"path": "src/index.html", "content": "<h1>Hola temporal</h1>", "session_id": s1["id"]},
        )
        assert w1.status_code == 200

        tree_s1 = client.get(f"/api/projects/{scratch['id']}/tree", params={"path": ".", "session_id": s1["id"]}).json()
        tree_s2 = client.get(f"/api/projects/{scratch['id']}/tree", params={"path": ".", "session_id": s2["id"]}).json()
        assert [e["name"] for e in tree_s1["entries"]] == ["src"]
        assert tree_s2["entries"] == []

        sr1 = client.get(
            f"/api/projects/{scratch['id']}/search",
            params={"query": "temporal", "session_id": s1["id"]},
        ).json()
        sr2 = client.get(
            f"/api/projects/{scratch['id']}/search",
            params={"query": "temporal", "session_id": s2["id"]},
        ).json()
        assert len(sr1["matches"]) == 1 and sr1["matches"][0]["path"] == "src/index.html"
        assert sr2["matches"] == []

        rep = client.post(
            f"/api/projects/{scratch['id']}/replace",
            json={"query": "temporal", "replacement": "verificado", "session_id": s1["id"]},
        ).json()
        assert rep["replacements"] == 1

        cp = client.post(
            f"/api/projects/{scratch['id']}/fs/copy",
            json={"src_path": "src/index.html", "dst_path": "src/copia.html", "session_id": s1["id"]},
        )
        assert cp.status_code == 200
        rn = client.post(
            f"/api/projects/{scratch['id']}/fs/rename",
            json={"old_path": "src/copia.html", "new_path": "src/final.html", "session_id": s1["id"]},
        )
        assert rn.status_code == 200
        dl = client.delete(
            f"/api/projects/{scratch['id']}/fs",
            params={"path": "src/final.html", "session_id": s1["id"]},
        )
        assert dl.status_code == 200

        git_res = client.get(f"/api/projects/{scratch['id']}/git/status").json()
        assert git_res["is_git_repo"] is False


def test_followup_turn_preserves_previous_user_prefix_for_kv_cache(tmp_path: Path) -> None:
    """Al cambiar editor_context en el turno 2, el mensaje de usuario del turno 1 permanece inmutable para KV cache."""
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(content="Revisado turno 1.")}],
            [{"type": "done", "result": StreamResult(content="Revisado turno 2.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()

        r1 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={
                "content": "Analiza el archivo A",
                "mode": "execute",
                "editor_context": {"active_file": "a.py", "cursor_line": 10, "cursor_col": 2},
            },
        )
        assert r1.status_code == 200

        r2 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={
                "content": "Ahora revisa el archivo B",
                "mode": "execute",
                "editor_context": {"active_file": "b.py", "cursor_line": 99, "cursor_col": 1},
            },
        )
        assert r2.status_code == 200

        msgs_turn1 = fake.calls[0]["messages"]
        msgs_turn2 = fake.calls[1]["messages"]
        # Todo el prefijo enviado en el turno 1 (system + user 1) debe mantenerse byte a byte en el turno 2
        assert msgs_turn2[0] == msgs_turn1[0]
        assert msgs_turn2[1] == msgs_turn1[1]
        assert "archivo activo='a.py' (L10, C2)" in msgs_turn2[1]["content"]
        assert "archivo activo='b.py' (L99, C1)" in msgs_turn2[-1]["content"]


def test_infer_defaults_adjusts_ncmoe_for_vision_off() -> None:
    """En modo Solo Codigo (sin mmproj), UD-Q6_K_XL baja n_cpu_moe de 27 a 25 para aprovechar VRAM liberada."""
    from app.model_manager import _infer_defaults

    q6_bytes = 52 * (1024**3)
    assert _infer_defaults("Qwen4-35B-A3B-UD-Q6_K_XL", q6_bytes, enable_vision=True) == (27, 65536)
    assert _infer_defaults("Qwen4-35B-A3B-UD-Q6_K_XL", q6_bytes, enable_vision=False) == (25, 65536)


def test_restore_checkpoint_files_only_and_rewind_chat(tmp_path: Path) -> None:
    """Restaurar checkpoint revierte diffs de varios turnos en disco y opcionalmente rebobina el chat."""
    fake = FakeLlamaClient(
        [
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "tc_1",
                                "type": "function",
                                "function": {
                                    "name": "write_file",
                                    "arguments": '{"path": "app.py", "content": "v = 1\\n"}',
                                },
                            }
                        ]
                    ),
                }
            ],
            [{"type": "done", "result": StreamResult(content="Turno 1 listo.")}],
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "tc_2",
                                "type": "function",
                                "function": {
                                    "name": "edit_file",
                                    "arguments": '{"path": "app.py", "target": "v = 1\\n", "replacement": "v = 2\\n"}',
                                },
                            },
                            {
                                "id": "tc_3",
                                "type": "function",
                                "function": {
                                    "name": "write_file",
                                    "arguments": '{"path": "extra.py", "content": "extra = True\\n"}',
                                },
                            },
                        ]
                    ),
                }
            ],
            [{"type": "done", "result": StreamResult(content="Turno 2 listo.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "app.py").write_text("v = 0\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()

        r1 = client.post(f"/api/sessions/{sess['id']}/messages", json={"content": "Pon v=1", "mode": "execute", "diff_policy": "auto"})
        assert r1.status_code == 200
        r2 = client.post(f"/api/sessions/{sess['id']}/messages", json={"content": "Pon v=2 y crea extra", "mode": "execute", "diff_policy": "auto"})
        assert r2.status_code == 200
        assert (ws / "app.py").read_text(encoding="utf-8") == "v = 2\n"
        assert (ws / "extra.py").exists()

        detail_before = client.get(f"/api/sessions/{sess['id']}").json()
        user_msgs = [m for m in detail_before["messages"] if m["role"] == "user"]
        assert len(user_msgs) == 2

        # 1) Solo archivos al checkpoint del mensaje 2: vuelve a v=1 y borra extra.py, conservando el chat
        cp1 = client.post(
            f"/api/sessions/{sess['id']}/checkpoints/restore",
            json={"message_id": user_msgs[1]["id"], "restore_chat": False},
        )
        assert cp1.status_code == 200
        assert cp1.json()["reverted_count"] == 2
        assert (ws / "app.py").read_text(encoding="utf-8") == "v = 1\n"
        assert not (ws / "extra.py").exists()
        detail_mid = client.get(f"/api/sessions/{sess['id']}").json()
        assert len([m for m in detail_mid["messages"] if m["role"] == "user"]) == 2

        # 2) Archivos + rebobinar chat al checkpoint del mensaje 1: vuelve a v=0 y deja la sesion limpia
        cp2 = client.post(
            f"/api/sessions/{sess['id']}/checkpoints/restore",
            json={"message_id": user_msgs[0]["id"], "restore_chat": True},
        )
        assert cp2.status_code == 200
        assert cp2.json()["restored_prompt"] == "Pon v=1"
        assert (ws / "app.py").read_text(encoding="utf-8") == "v = 0\n"
        detail_after = client.get(f"/api/sessions/{sess['id']}").json()
        assert detail_after["messages"] == []
        assert detail_after["diffs"] == []


def test_upload_pdf_in_scratch_session_hydrates_text_and_pages(tmp_path: Path) -> None:
    """Subir un PDF en modo Sin proyecto extrae su texto + paginas, rechaza binarios invalidos con 400 y lo hidrata en el turno."""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Factura 2026-99 Total: 450 USD", fontsize=14)
    pdf_bytes = doc.tobytes()
    doc.close()

    fake = FakeLlamaClient(
        [[{"type": "done", "result": StreamResult(content="El total de la factura es 450 USD.")}]]
    )
    _ws, app = make_test_app(tmp_path, fake)
    with TestClient(app) as client:
        scratch = client.get("/api/projects/scratch").json()
        sess = client.post(f"/api/projects/{scratch['id']}/sessions", json={"mode": "execute"}).json()

        bad = client.post(
            "/api/uploads/media",
            data={"project_id": scratch["id"]},
            files={"file": ("nota.docx", b"no es imagen ni pdf", "application/octet-stream")},
        )
        assert bad.status_code == 400

        up = client.post(
            "/api/uploads/media",
            data={"project_id": scratch["id"]},
            files={"file": ("factura.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200
        att = up.json()
        assert att["kind"] == "pdf"
        assert att["metadata"]["page_count"] == 1
        assert "extracted_text" not in att["metadata"]
        assert att["preview_url"] and att["preview_url"].startswith("data:image/jpeg;base64,")

        info = client.get(f"/api/uploads/attachments/{att['id']}")
        assert info.status_code == 200 and info.json()["kind"] == "pdf"
        raw_att = client.get(f"/api/uploads/attachments/{att['id']}/raw")
        assert raw_att.status_code == 200
        assert raw_att.headers["content-type"].startswith("application/pdf")
        assert "inline" in raw_att.headers.get("content-disposition", "")

        # PDF en carpeta temporal del proyecto tambien se identifica como kind='pdf' para el visor
        pdf_disk = Path(scratch["root_path"]) / f"session_{sess['id']}" / "manual.pdf"
        pdf_disk.write_bytes(pdf_bytes)
        p_meta = client.get(
            f"/api/projects/{scratch['id']}/file",
            params={"path": "manual.pdf", "session_id": sess["id"]},
        )
        assert p_meta.status_code == 200 and p_meta.json()["kind"] == "pdf"
        p_raw = client.get(
            f"/api/projects/{scratch['id']}/raw",
            params={"path": "manual.pdf", "session_id": sess["id"]},
        )
        assert p_raw.status_code == 200 and p_raw.headers["content-type"].startswith("application/pdf")

        turn = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Cual es el total?", "mode": "execute", "attachments": [att["id"]]},
        )
        assert turn.status_code == 200
        user_blocks = fake.calls[0]["messages"][-1]["content"]
        assert isinstance(user_blocks, list)
        text_joined = "\n".join(b["text"] for b in user_blocks if b.get("type") == "text")
        assert "Factura 2026-99 Total: 450 USD" in text_joined
        assert any(b.get("type") == "image_url" for b in user_blocks)


def test_multi_session_question_does_not_block_other_project_and_hydrates_detail(
    tmp_path: Path,
) -> None:
    """Una sesion esperando ask_user_question libera el lock LLM, hidrata pending_question y etiqueta WS con session_id."""
    import json

    class RoutedFakeLlama:
        def __init__(self) -> None:
            self.step_a = 0

        async def stream_chat(
            self,
            *,
            messages,
            tools=None,
            reasoning_effort="low",
            temperature=0.4,
            max_tokens=2048,
            session_id=None,
        ):
            last_txt = str(messages[-1].get("content") or "")
            if "Sesion B" in last_txt:
                yield {"type": "done", "result": StreamResult(content="Sesion B respondio sin bloqueo.")}
                return

            if self.step_a == 0:
                self.step_a += 1
                yield {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "tc_ask_1",
                                "type": "function",
                                "function": {
                                    "name": "ask_question",
                                    "arguments": json.dumps(
                                        {
                                            "questions": [
                                                {
                                                    "question": "Que color prefieres?",
                                                    "options": ["Azul", "Verde"],
                                                }
                                            ]
                                        }
                                    ),
                                },
                            }
                        ]
                    ),
                }
                return

            assert any("Azul" in str(m.get("content") or "") for m in messages)
            yield {"type": "done", "result": StreamResult(content="Continuando con Azul.")}

    proj_a_dir = tmp_path / "proj_a"
    proj_b_dir = tmp_path / "proj_b"
    proj_a_dir.mkdir()
    proj_b_dir.mkdir()

    fake = RoutedFakeLlama()
    _ws, app = make_test_app(tmp_path, fake)  # type: ignore[arg-type]

    with TestClient(app) as client:
        pa = client.post("/api/projects", json={"root_path": str(proj_a_dir)}).json()
        pb = client.post("/api/projects", json={"root_path": str(proj_b_dir)}).json()
        sa = client.post(f"/api/projects/{pa['id']}/sessions", json={"mode": "execute"}).json()
        sb = client.post(f"/api/projects/{pb['id']}/sessions", json={"mode": "execute"}).json()

        with client.websocket_connect(f"/ws/sessions/{sa['id']}") as ws_a:
            ws_a.send_json({"action": "start_turn", "content": "Pregunta algo primero", "mode": "execute"})

            # Esperar a que llegue user_question_required con session_id explicito
            q_id = None
            for _ in range(25):
                ev = ws_a.receive_json()
                assert ev.get("session_id") == sa["id"]
                assert ev.get("type") != "error", f"Error WS inesperado: {ev}"
                if ev.get("type") == "user_question_required":
                    q_id = ev["question"]["id"]
                    break
            assert q_id is not None

            # 1) GET /api/sessions/{sa} debe hidratar pending_question e is_running para reconexiones/pestanas
            detail_a = client.get(f"/api/sessions/{sa['id']}").json()
            assert detail_a["is_running"] is True
            assert detail_a["pending_question"] is not None
            assert detail_a["pending_question"]["id"] == q_id
            assert detail_a["pending_question"]["session_id"] == sa["id"]

            # 2) Listado de sesiones muestra badges en curso + pregunta pendiente
            listed_a = client.get(f"/api/projects/{pa['id']}/sessions").json()
            assert listed_a[0]["is_running"] is True
            assert listed_a[0]["has_pending_question"] is True

            # 3) Mientras Sesion A espera respuesta humana, Sesion B (otro proyecto) NO queda bloqueada
            res_b = client.post(
                f"/api/sessions/{sb['id']}/messages",
                json={"content": "Ejecuta Sesion B", "mode": "execute"},
            )
            assert res_b.status_code == 200
            assert res_b.json()["message"]["content"] == "Sesion B respondio sin bloqueo."

            # 4) Responder pregunta en Sesion A desbloquea A y limpia pending_question
            ans = client.post(
                f"/api/questions/{q_id}/answer",
                json={"cancelled": False, "answers": [{"question": "Que color prefieres?", "selected": ["Azul"], "custom_text": ""}]},
            )
            assert ans.status_code == 200

            finished = False
            for _ in range(25):
                ev = ws_a.receive_json()
                assert ev.get("session_id") == sa["id"]
                assert ev.get("type") != "error", f"Error WS inesperado: {ev}"
                if ev.get("type") == "run_finished":
                    finished = True
                    break
            assert finished is True

            detail_after = client.get(f"/api/sessions/{sa['id']}").json()
            assert detail_after["is_running"] is False
            assert detail_after["pending_question"] is None








def test_detect_redundant_shell_read_cmd_filters_appropriately() -> None:
    """Bloquea Select-String/Get-Content/rg simples pero permite pipelines reales y colas de logs."""
    from app.agent_loop import _detect_redundant_shell_read_cmd

    assert _detect_redundant_shell_read_cmd("Select-String -Path app.py -Pattern foo") is not None
    assert _detect_redundant_shell_read_cmd("Select-String -Path a.py -Pattern x | Select-Object -First 10") is not None
    assert _detect_redundant_shell_read_cmd("Get-Content src/main.py") is not None
    assert _detect_redundant_shell_read_cmd("rg -n foo backend/") is not None

    # Permitidos
    assert _detect_redundant_shell_read_cmd("Get-Content logs/app.log -Tail 30") is None
    assert _detect_redundant_shell_read_cmd("Get-Content config.json | ConvertFrom-Json") is None
    assert _detect_redundant_shell_read_cmd("pytest -q | Select-String FAILED") is None
    assert _detect_redundant_shell_read_cmd(r"Get-Content C:\Windows\win.ini") is None


def test_exploratory_drift_guard_and_broad_search_brake(tmp_path: Path) -> None:
    """Tras 8 lecturas inyecta aviso anti-deriva; tras 14 pausa list_dir/find_files/grep_search hasta editar."""
    script: list[list[dict[str, Any]]] = []
    for idx in range(14):
        script.append(
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": f"tc_r_{idx}",
                                "type": "function",
                                "function": {
                                    "name": "read_file",
                                    "arguments": json.dumps({"path": f"f_{idx}.txt"}),
                                },
                            }
                        ]
                    ),
                }
            ]
        )
    script.append(
        [
            {
                "type": "done",
                "result": StreamResult(
                    tool_calls=[
                        {
                            "id": "tc_w_1",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": '{"path": "out.txt", "content": "hecho\\n"}',
                            },
                        }
                    ]
                ),
            }
        ]
    )
    script.append([{"type": "done", "result": StreamResult(content="Listo sin deriva.")}])

    from app.config import Settings
    from app.main import create_app

    fake = FakeLlamaClient(script)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    cfg = Settings(
        repo_root=tmp_path,
        llama_base_url="http://127.0.0.1:8080",
        db_path=tmp_path / "agent.sqlite",
        uploads_dir=tmp_path / "uploads",
        ctx_size=32768,
        compaction_threshold=0.75,
        max_iterations=25,
        default_image_max_px=1280,
        default_video_max_frames=8,
        command_timeout_s=20,
        profile={"n_cpu_moe": 28, "mtp_enabled": False},
        ui_settings_path=tmp_path / "ui_settings.json",
    )
    app = create_app(settings=cfg, llama_client=fake)  # type: ignore[arg-type]
    for idx in range(14):
        (ws / f"f_{idx}.txt").write_text(f"contenido {idx}\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        res = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Revisa todos y genera out.txt", "mode": "execute", "diff_policy": "auto"},
        )
        assert res.status_code == 200
        assert res.json()["message"]["content"] == "Listo sin deriva."

    assert len(fake.calls) == 16
    assert "[CONTROL ANTI-DERIVA:" in str(fake.calls[8]["messages"][-1]["content"])

    call_15 = fake.calls[14]
    assert "[FRENO DE EXPLORACION ACTIVO:" in str(call_15["messages"][-1]["content"])
    tool_names_15 = {t["function"]["name"] for t in (call_15["tools"] or [])}
    assert "grep_search" not in tool_names_15
    assert "find_files" not in tool_names_15
    assert "list_dir" not in tool_names_15
    assert "write_file" in tool_names_15
    assert "ask_question" in tool_names_15

    tool_names_16 = {t["function"]["name"] for t in (fake.calls[15]["tools"] or [])}
    assert {"grep_search", "find_files", "list_dir"}.issubset(tool_names_16)


def test_command_failure_streak_escalates_reasoning_to_high_and_blocks_redundant_select_string(
    tmp_path: Path,
) -> None:
    """Tres fallos seguidos de run_command escalan reasoning_effort a 'high'; comando exitoso lo restaura."""
    script = [
        [
            {
                "type": "done",
                "result": StreamResult(
                    tool_calls=[
                        {
                            "id": "tc_sls",
                            "type": "function",
                            "function": {
                                "name": "run_command",
                                "arguments": '{"command": "Select-String -Path a.txt -Pattern x"}',
                            },
                        }
                    ]
                ),
            }
        ],
        [
            {
                "type": "done",
                "result": StreamResult(
                    tool_calls=[
                        {
                            "id": "tc_c1",
                            "type": "function",
                            "function": {"name": "run_command", "arguments": '{"command": "python -c \\"import sys; sys.exit(1)\\""}'},
                        }
                    ]
                ),
            }
        ],
        [
            {
                "type": "done",
                "result": StreamResult(
                    tool_calls=[
                        {
                            "id": "tc_c2",
                            "type": "function",
                            "function": {"name": "run_command", "arguments": '{"command": "python -c \\"import sys; sys.exit(2)\\""}'},
                        }
                    ]
                ),
            }
        ],
        [
            {
                "type": "done",
                "result": StreamResult(
                    tool_calls=[
                        {
                            "id": "tc_c3",
                            "type": "function",
                            "function": {"name": "run_command", "arguments": '{"command": "python -c \\"import sys; sys.exit(3)\\""}'},
                        }
                    ]
                ),
            }
        ],
        [
            {
                "type": "done",
                "result": StreamResult(
                    tool_calls=[
                        {
                            "id": "tc_ok",
                            "type": "function",
                            "function": {"name": "run_command", "arguments": '{"command": "python -c \\"print(123)\\""}'},
                        }
                    ]
                ),
            }
        ],
        [{"type": "done", "result": StreamResult(content="Resuelto tras diagnosticar.")}],
    ]

    from app.config import Settings
    from app.main import create_app

    fake = FakeLlamaClient(script)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    cfg = Settings(
        repo_root=tmp_path,
        llama_base_url="http://127.0.0.1:8080",
        db_path=tmp_path / "agent.sqlite",
        uploads_dir=tmp_path / "uploads",
        ctx_size=32768,
        compaction_threshold=0.75,
        max_iterations=25,
        default_image_max_px=1280,
        default_video_max_frames=8,
        command_timeout_s=20,
        profile={"n_cpu_moe": 28, "mtp_enabled": False},
        ui_settings_path=tmp_path / "ui_settings.json",
    )
    app = create_app(settings=cfg, llama_client=fake)  # type: ignore[arg-type]
    (ws / "a.txt").write_text("hola\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        res = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={
                "content": "Prueba y diagnostica",
                "mode": "execute",
                "reasoning_effort": "low",
                "command_policy": "workspace_auto",
            },
        )
        assert res.status_code == 200
        assert res.json()["message"]["content"] == "Resuelto tras diagnosticar."
        detail = client.get(f"/api/sessions/{sess['id']}").json()

    tool_msgs = [m for m in detail["messages"] if m["role"] == "tool"]
    sls_out = json.loads(tool_msgs[0]["content"])
    assert sls_out["ok"] is False
    assert "grep_search" in sls_out["error"]

    assert [c["reasoning_effort"] for c in fake.calls] == ["low", "low", "low", "low", "high", "low"]
    assert "[ALERTA DE ENSAYO-Y-ERROR:" in str(fake.calls[4]["messages"][-1]["content"])


def test_context_pack_injects_map_and_outlines_only_once_preserving_kv_cache(tmp_path: Path) -> None:
    """Turno 1 inyecta mapa compacto + outline de @archivo/editor; Turno 2 no los duplica y conserva KV."""
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(content="Turno 1 analizado.")}],
            [{"type": "done", "result": StreamResult(content="Turno 2 continuado.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "README.md").write_text("# Proyecto Demo\n\n## Uso\nDetalle.\n", encoding="utf-8")
    (ws / "src").mkdir(parents=True, exist_ok=True)
    (ws / "src" / "sample.py").write_text(
        "class Worker:\n    def run(self):\n        return 1\n\ndef procesar_datos(items):\n    return len(items)\n",
        encoding="utf-8",
    )
    (ws / "ui").mkdir(parents=True, exist_ok=True)
    (ws / "ui" / "view.tsx").write_text(
        "export function PanelView() {\n  return null;\n}\n",
        encoding="utf-8",
    )

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()

        r1 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={
                "content": "Revisa @sample.py y lo que tengo abierto",
                "mode": "execute",
                "editor_context": {"active_file": "ui/view.tsx", "cursor_line": 2},
            },
        )
        assert r1.status_code == 200

        r2 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={
                "content": "Ahora dime que hace ese componente",
                "mode": "execute",
                "editor_context": {"active_file": "ui/view.tsx", "cursor_line": 2},
            },
        )
        assert r2.status_code == 200

    assert len(fake.calls) == 2
    t1_user = str(fake.calls[0]["messages"][-1]["content"])
    assert "[Mapa inicial del proyecto (3 archivos):" in t1_user
    assert "[Outline automatico: src/sample.py" in t1_user
    assert "def procesar_datos(items)" in t1_user
    assert "[Outline automatico: ui/view.tsx" in t1_user
    assert "PanelView" in t1_user

    # En Turno 2: Turno 1 sigue congelado exactamente igual, y Turno 2 no repite ni mapa ni view.tsx
    t2_msgs = fake.calls[1]["messages"]
    assert str(t2_msgs[1]["content"]) == t1_user
    t2_user = str(t2_msgs[-1]["content"])
    assert "[Mapa inicial del proyecto" not in t2_user
    assert "[Outline automatico: ui/view.tsx" not in t2_user


def test_resolve_auto_reasoning_effort_rules() -> None:
    """Verifica clasificacion low/high por complejidad, afinidad KV y sanitizacion."""
    from app.agent_loop import _resolve_auto_reasoning_effort, _sanitize_llama_effort

    assert _sanitize_llama_effort("auto") == "high"
    assert _sanitize_llama_effort("medium") == "low"
    assert _sanitize_llama_effort("off") == "off"
    assert _sanitize_llama_effort("high") == "high"

    # Prompt simple en execute -> low
    assert (
        _resolve_auto_reasoning_effort(
            requested_effort="auto",
            mode="execute",
            user_content="Lee README.md y dime el puerto",
        )
        == "low"
    )
    # Prompt de debugging / arquitectura / largo / adjuntos / plan -> high
    assert (
        _resolve_auto_reasoning_effort(
            requested_effort="auto",
            mode="execute",
            user_content="Depura el Traceback error: memory leak en agent_loop.py",
        )
        == "high"
    )
    assert (
        _resolve_auto_reasoning_effort(
            requested_effort="auto",
            mode="plan",
            user_content="Organiza tareas",
        )
        == "high"
    )
    assert (
        _resolve_auto_reasoning_effort(
            requested_effort="auto",
            mode="execute",
            user_content="Revisa esto",
            attachments_count=1,
        )
        == "high"
    )
    # KV-cache stickiness: una vez en high en ventana no compactada, un "ok" no degrada a low
    history_high = [
        {"role": "user", "content": "Analiza el bug"},
        {"role": "assistant", "content": "Diagnostico listo.", "usage": {"reasoning_effort": "high"}},
        {"role": "user", "content": "ok"},
    ]
    assert (
        _resolve_auto_reasoning_effort(
            requested_effort="auto",
            mode="execute",
            user_content="ok",
            history=history_high,
        )
        == "high"
    )
    # En low, una confirmacion simple se mantiene en low si el turno previo termino limpio
    history_low = [
        {"role": "user", "content": "Cambia el titulo"},
        {"role": "assistant", "content": "Actualizado.", "usage": {"reasoning_effort": "low"}},
        {"role": "user", "content": "gracias"},
    ]
    assert (
        _resolve_auto_reasoning_effort(
            requested_effort="auto",
            mode="execute",
            user_content="gracias",
            history=history_low,
        )
        == "low"
    )


def test_auto_reasoning_never_leaks_and_sticks_kv_cache(tmp_path: Path) -> None:
    """Modo 'auto' resuelve 'low'/'high' sin enviar 'auto' al LLM, persiste en usage y mantiene KV-sticky."""
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(content="Puerto 5173.", usage={"prompt_tokens": 20, "completion_tokens": 5})}],
            [{"type": "done", "result": StreamResult(content="Causa raiz corregida.", usage={"prompt_tokens": 60, "completion_tokens": 8})}],
            [{"type": "done", "result": StreamResult(content="Continuado en high.", usage={"prompt_tokens": 75, "completion_tokens": 6})}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        # SessionCreate por defecto usa 'auto'
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        assert sess["reasoning_effort"] == "auto"

        # Turno 1 simple -> low
        r1 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Dime el puerto del frontend", "mode": "execute", "reasoning_effort": "auto"},
        )
        assert r1.status_code == 200
        assert r1.json()["message"]["usage"]["reasoning_effort"] == "low"

        # Turno 2 de debugging -> escala a high
        r2 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Depura este traceback y explica la causa raiz", "mode": "execute", "reasoning_effort": "auto"},
        )
        assert r2.status_code == 200
        assert r2.json()["message"]["usage"]["reasoning_effort"] == "high"

        # Turno 3 corto ("ok") -> mantiene 'high' (sticky) para preservar prefijo KV
        r3 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "ok", "mode": "execute", "reasoning_effort": "auto"},
        )
        assert r3.status_code == 200
        assert r3.json()["message"]["usage"]["reasoning_effort"] == "high"

    assert [c["reasoning_effort"] for c in fake.calls] == ["low", "high", "high"]
    assert all(c["reasoning_effort"] in ("off", "low", "high", "xhigh") for c in fake.calls)


def test_auto_reasoning_subagent_readonly_low_vs_edit_high(tmp_path: Path) -> None:
    """En modo orchestrator+auto, el padre va en high, subagente readonly en low y subagente edit en high."""
    fake = FakeLlamaClient(
        [
            # 1. Padre (high) invoca subagente readonly
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "sa_ro",
                                "type": "function",
                                "function": {
                                    "name": "run_subagent",
                                    "arguments": json.dumps({"role": "Explorer", "mode": "readonly", "task": "Lee demo.txt"}),
                                },
                            }
                        ],
                        usage={"prompt_tokens": 50, "completion_tokens": 12},
                    ),
                }
            ],
            # 2. Subagente readonly (low) responde
            [{"type": "done", "result": StreamResult(content="demo.txt dice hola", usage={"prompt_tokens": 30, "completion_tokens": 6})}],
            # 3. Padre (high) invoca subagente edit
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            {
                                "id": "sa_ed",
                                "type": "function",
                                "function": {
                                    "name": "run_subagent",
                                    "arguments": json.dumps({"role": "Editor", "mode": "edit", "task": "Actualiza demo.txt"}),
                                },
                            }
                        ],
                        usage={"prompt_tokens": 70, "completion_tokens": 12},
                    ),
                }
            ],
            # 4. Subagente edit (high) responde
            [{"type": "done", "result": StreamResult(content="Edicion completa", usage={"prompt_tokens": 35, "completion_tokens": 8})}],
            # 5. Padre (high) cierra
            [{"type": "done", "result": StreamResult(content="Todo coordinado.", usage={"prompt_tokens": 90, "completion_tokens": 6})}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "demo.txt").write_text("hola\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(
            f"/api/projects/{proj['id']}/sessions",
            json={"mode": "orchestrator", "reasoning_effort": "auto"},
        ).json()
        res = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Coordina lectura y edicion", "mode": "orchestrator", "reasoning_effort": "auto"},
        )
        assert res.status_code == 200
        assert res.json()["message"]["content"] == "Todo coordinado."

    assert [c["reasoning_effort"] for c in fake.calls] == ["high", "low", "high", "high", "high"]


def test_checklist_preserved_across_stale_reminder_and_compaction(tmp_path: Path) -> None:
    """Conserva el checklist exacto tanto en compactacion como en el recordatorio tras 3 iteraciones."""
    def tc(cid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": cid,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }

    ws = tmp_path / "ws"
    ws.mkdir()
    for fname in ("a.txt", "b.txt", "c.txt", "d.txt"):
        (ws / fname).write_text(f"contenido {fname}\n", encoding="utf-8")

    fake = FakeLlamaClient(
        [
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            tc(
                                "st_1",
                                "update_steps",
                                {
                                    "steps": [
                                        {"title": "Paso A exacto", "status": "done"},
                                        {"title": "Paso B exacto", "status": "in_progress"},
                                    ]
                                },
                            ),
                            tc("r1", "read_file", {"path": "a.txt"}),
                        ],
                        usage={"prompt_tokens": 200, "completion_tokens": 15},
                    ),
                }
            ],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("r2", "read_file", {"path": "b.txt"})], usage={"prompt_tokens": 400, "completion_tokens": 10})}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("r3", "read_file", {"path": "c.txt"})], usage={"prompt_tokens": 600, "completion_tokens": 10})}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("r4", "read_file", {"path": "d.txt"})], usage={"prompt_tokens": 25000, "completion_tokens": 10})}],
            # Compactacion (_maybe_compact) en iteracion 5
            [{"type": "done", "result": StreamResult(content="Resumen tecnico.", usage={"prompt_tokens": 300, "completion_tokens": 10})}],
            # Respuesta final en iteracion 5
            [{"type": "done", "result": StreamResult(content="Completado con checklist intacto.", usage={"prompt_tokens": 700, "completion_tokens": 10})}],
        ]
    )

    cfg = Settings(
        repo_root=tmp_path,
        llama_base_url="http://127.0.0.1:8080",
        db_path=tmp_path / "agent.sqlite",
        uploads_dir=tmp_path / "uploads",
        ctx_size=32768,
        compaction_threshold=0.75,
        max_iterations=12,
        default_image_max_px=1280,
        default_video_max_frames=8,
        command_timeout_s=20,
        profile={"n_cpu_moe": 28, "mtp_enabled": False},
        ui_settings_path=tmp_path / "ui_settings.json",
    )
    app = create_app(settings=cfg, llama_client=fake)  # type: ignore[arg-type]

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        res = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Ejecuta pasos y verifica", "mode": "execute", "reasoning_effort": "auto"},
        )
        assert res.status_code == 200
        assert res.json()["message"]["content"] == "Completado con checklist intacto."
        detail = client.get(f"/api/sessions/{sess['id']}").json()

    # Llamada de compactacion (idx 4) recibio el checklist activo en su transcripcion
    compact_prompt = str(fake.calls[4]["messages"][0]["content"])
    assert "CHECKLIST ACTIVO DEL TURNO" in compact_prompt
    assert "1. [done] Paso A exacto" in compact_prompt
    assert "2. [in_progress] Paso B exacto" in compact_prompt

    # Sesion compactada conserva literalmente el checklist en compacted_summary
    saved_summary = detail["session"].get("compacted_summary") or ""
    assert "[Checklist activo del turno" in saved_summary
    assert "1. [done] Paso A exacto" in saved_summary

    # Llamada 5 (tras compactacion + 3 iters sin update_steps) recibio la lista exacta en el recordatorio
    final_call_msgs = fake.calls[5]["messages"]
    reminder_text = str(final_call_msgs[-1]["content"])
    assert "[RECORDATORIO DE CHECKLIST:" in reminder_text
    assert "1. [done] Paso A exacto" in reminder_text
    assert "2. [in_progress] Paso B exacto" in reminder_text


def test_new_turn_clears_prior_checklist_and_filters_inherited_done_steps(tmp_path: Path) -> None:
    """Una nueva peticion limpia el checklist heredado del summary compactado y filtra pasos done de turnos previos."""
    def tc(cid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": cid,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }

    old_steps = [{"title": f"Paso viejo {i}", "status": "done"} for i in range(1, 9)]
    new_steps = [
        {"title": "Nuevo paso A", "status": "in_progress"},
        {"title": "Nuevo paso B", "status": "pending"},
        {"title": "Nuevo paso C", "status": "pending"},
        {"title": "Nuevo paso D", "status": "pending"},
    ]
    fake = FakeLlamaClient(
        [
            # Turno 1: crea 8 pasos done y cierra
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[tc("t1_st", "update_steps", {"steps": old_steps})],
                        usage={"prompt_tokens": 100, "completion_tokens": 10},
                    ),
                }
            ],
            [{"type": "done", "result": StreamResult(content="Turno 1 listo.", usage={"prompt_tokens": 120, "completion_tokens": 5})}],
            # Turno 2 (nueva peticion): modelo arrastra erróneamente 8 viejos done + 4 nuevos (12 items)
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[tc("t2_st", "update_steps", {"steps": [*old_steps, *new_steps]})],
                        usage={"prompt_tokens": 140, "completion_tokens": 10},
                    ),
                }
            ],
            [{"type": "done", "result": StreamResult(content="Turno 2 con checklist limpio.", usage={"prompt_tokens": 160, "completion_tokens": 5})}],
        ]
    )

    ws, app = make_test_app(tmp_path, fake)
    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()

        r1 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Primera tarea larga", "mode": "execute"},
        )
        assert r1.status_code == 200

        # Simula compacted_summary con bloque heredado de Turno 1 en DB antes de Turno 2
        app.state.storage.update_session_settings(
            sess["id"],
            compacted_summary=(
                "Resumen previo.\n\n"
                "[Checklist activo del turno (conserva estos titulos exactos en `update_steps`)]:\n"
                "1. [done] Paso viejo 1"
            ),
        )

        r2 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Ahora haz una tarea completamente nueva sin musica", "mode": "execute"},
        )
        assert r2.status_code == 200
        assert r2.json()["message"]["content"] == "Turno 2 con checklist limpio."

        detail = client.get(f"/api/sessions/{sess['id']}").json()

    # Turno 2 no debe ver el bloque [Checklist activo del turno...] heredado en compacted_summary
    t2_msgs_text = "\n".join(str(m.get("content") or "") for m in fake.calls[2]["messages"])
    assert "[Checklist activo del turno" not in t2_msgs_text
    assert "[Checklist activo del turno" not in (detail["session"].get("compacted_summary") or "")

    # Solo deben conservarse los 4 pasos nuevos (sin truncar C y D ni mostrar los 8 viejos)
    assert detail["session"]["steps"] == new_steps




def test_detect_consultative_question_distinguishes_doubts_from_imperatives() -> None:
    from app.tools import detect_consultative_question

    # Dudas y contra-preguntas (con o sin signo de interrogacion)
    assert detect_consultative_question("¿Cuál de las dos opciones es mejor para rendimiento?") is True
    assert detect_consultative_question("Y si mejor usamos WebSocket en vez de polling, que implicaciones tiene") is True
    assert detect_consultative_question("Explicame la diferencia entre la opcion 1 y la 2") is True
    assert detect_consultative_question("Antes de implementar, ¿qué pasaría si dejamos el fallback activo?") is True
    assert detect_consultative_question("No entiendo bien la pregunta 2, dame tus recomendaciones") is True

    # Confirmaciones / ordenes directas (deben dejar avanzar sin bloqueo)
    assert detect_consultative_question("Sí, aplica la opción 1") is False
    assert detect_consultative_question("Opción 2 y usa TypeScript estricto") is False
    assert detect_consultative_question("Sí, implementa la opción 1, ¿y asegúrate de correr tests?") is False
    assert detect_consultative_question("Adelante, hazlo") is False


def test_ask_question_clarify_mode_locks_write_tools_and_injects_consultative_pause(tmp_path: Path) -> None:
    """Al responder a ask_question con mode='clarify' (botón 'Tengo una duda'), el agente pausa edición y responde primero."""
    tc_ask = {
        "id": "ask_clarify_1",
        "type": "function",
        "function": {
            "name": "ask_question",
            "arguments": json.dumps(
                {
                    "questions": [
                        {
                            "question": "¿Prefieres caché en memoria o en SQLite?",
                            "options": ["(Recomendada) SQLite", "Memoria"],
                            "is_multi_select": False,
                        }
                    ]
                }
            ),
        },
    }
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(tool_calls=[tc_ask], usage={"prompt_tokens": 100, "completion_tokens": 20})}],
            [{"type": "done", "result": StreamResult(content="Comparativa: SQLite persiste tras reinicios; memoria es más volátil. Recomiendo SQLite. ¿Confirmas?", usage={"prompt_tokens": 200, "completion_tokens": 30})}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()

        with client.websocket_connect(f"/ws/sessions/{sess['id']}") as websocket:
            websocket.send_json({"action": "start_turn", "content": "Agrega caché al servicio", "mode": "execute"})
            while True:
                ev = websocket.receive_json()
                if ev["type"] == "user_question_required":
                    q_id = ev["question"]["id"]
                    ans_resp = client.post(
                        f"/api/questions/{q_id}/answer",
                        json={
                            "cancelled": False,
                            "mode": "clarify",
                            "clarification_question": "¿Qué impacto tiene SQLite en latencia frente a memoria?",
                            "answers": [],
                        },
                    )
                    assert ans_resp.status_code == 200
                if ev["type"] == "run_finished":
                    break

    assert len(fake.calls) == 2
    second_call = fake.calls[1]
    tool_names = {t["function"]["name"] for t in (second_call["tools"] or [])}
    assert "write_file" not in tool_names
    assert "edit_file" not in tool_names
    assert "delete_file" not in tool_names
    assert "run_command" not in tool_names
    assert "ask_question" not in tool_names
    assert "read_file" in tool_names

    last_msg_text = str(second_call["messages"][-1].get("content") or "")
    assert "[PAUSA CONSULTIVA ACTIVA:" in last_msg_text
    assert "latencia" in last_msg_text


def test_ask_question_custom_text_counter_question_triggers_consultative_pause(tmp_path: Path) -> None:
    """Escribir una contra-pregunta en 'Otra respuesta...' activa automáticamente la pausa consultiva."""
    tc_ask = {
        "id": "ask_custom_q",
        "type": "function",
        "function": {
            "name": "ask_question",
            "arguments": json.dumps(
                {
                    "questions": [
                        {
                            "question": "¿Qué motor de búsqueda prefieres?",
                            "options": ["(Recomendada) Ripgrep", "Python regex"],
                            "is_multi_select": False,
                        }
                    ]
                }
            ),
        },
    }
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(tool_calls=[tc_ask])}],
            [{"type": "done", "result": StreamResult(content="Ripgrep es ~10x más rápido y respeta .gitignore. ¿Usamos Ripgrep?")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()

        with client.websocket_connect(f"/ws/sessions/{sess['id']}") as websocket:
            websocket.send_json({"action": "start_turn", "content": "Mejora el buscador", "mode": "execute"})
            while True:
                ev = websocket.receive_json()
                if ev["type"] == "user_question_required":
                    q_id = ev["question"]["id"]
                    ans_resp = client.post(
                        f"/api/questions/{q_id}/answer",
                        json={
                            "cancelled": False,
                            "answers": [
                                {
                                    "question": "¿Qué motor de búsqueda prefieres?",
                                    "selected": [],
                                    "custom_text": "¿Qué ventajas reales tiene Ripgrep aquí y cuál recomiendas?",
                                }
                            ],
                        },
                    )
                    assert ans_resp.status_code == 200
                if ev["type"] == "run_finished":
                    break

    assert len(fake.calls) == 2
    second_call = fake.calls[1]
    tool_names = {t["function"]["name"] for t in (second_call["tools"] or [])}
    assert "write_file" not in tool_names
    assert "edit_file" not in tool_names
    assert "run_command" not in tool_names
    assert "[PAUSA CONSULTIVA ACTIVA:" in str(second_call["messages"][-1].get("content") or "")


def test_chat_counter_question_reply_triggers_consultative_pause_but_confirmation_executes(tmp_path: Path) -> None:
    """En chat normal: responder a una pregunta del asistente con otra duda pausa escritura; confirmar la habilita."""
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(content="Puedo hacerlo con opción A (WebSocket) u opción B (SSE). ¿Cuál prefieres?")}],
            [{"type": "done", "result": StreamResult(content="WebSocket permite bidireccionalidad; SSE es más simple si solo recibes eventos. Recomiendo A. ¿Aplicamos A?")}],
            [{"type": "done", "result": StreamResult(content="Aplicando opción A ahora.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()

        r1 = client.post(f"/api/sessions/{sess['id']}/messages", json={"content": "Agrega streaming en tiempo real", "mode": "execute"})
        assert r1.status_code == 200

        # Turno 2: el usuario responde con otra duda -> debe pausar escritura
        r2 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "¿Cuál conviene más si luego agregamos cancelación desde el cliente?", "mode": "execute"},
        )
        assert r2.status_code == 200

        # Turno 3: el usuario confirma -> deben estar todas las herramientas de escritura disponibles
        r3 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Sí, implementa la opción A", "mode": "execute"},
        )
        assert r3.status_code == 200

    assert len(fake.calls) == 3
    t2_tools = {t["function"]["name"] for t in (fake.calls[1]["tools"] or [])}
    assert "write_file" not in t2_tools
    assert "edit_file" not in t2_tools
    assert "run_command" not in t2_tools
    assert "read_file" in t2_tools
    assert "[PAUSA CONSULTIVA ACTIVA:" in str(fake.calls[1]["messages"][-1].get("content") or "")

    t3_tools = {t["function"]["name"] for t in (fake.calls[2]["tools"] or [])}
    assert "write_file" in t3_tools
    assert "edit_file" in t3_tools
    assert "run_command" in t3_tools
    assert "[PAUSA CONSULTIVA ACTIVA:" not in str(fake.calls[2]["messages"][-1].get("content") or "")


def test_telemetry_and_models_autodetect_basalt_and_protect_gguf_activate(tmp_path: Path) -> None:
    """Si /health reporta service='basalt', telemetria y /api/models reflejan Basalt y bloquean activar GGUF."""
    class BasaltFakeLlama(FakeLlamaClient):
        async def health(self) -> dict[str, Any]:
            return {
                "online": True,
                "details": {
                    "status": "ok",
                    "service": "basalt",
                    "model": "Qwen4-35B-A3B",
                    "max_context": 65536,
                    "images": True,
                    "loaded": True,
                },
            }

        async def slots_status(self) -> dict[str, Any]:
            return {"is_processing": False, "slots": [{"id": 0, "is_processing": False}]}

    fake = BasaltFakeLlama([])
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    models_dir = tmp_path / "models"
    (models_dir / "basalt").mkdir(parents=True, exist_ok=True)
    basalt_pack = models_dir / "basalt" / "Qwen4-35B-A3B-NVFP4.basalt"
    basalt_pack.write_bytes(b"basalt-dummy" * 1024)
    gguf_file = models_dir / "Qwen4-35B-A3B-UD-Q6_K_XL.gguf"
    gguf_file.write_bytes(b"gguf-dummy" * 1024)

    from app.config import Settings
    from app.main import create_app

    cfg = Settings(
        repo_root=tmp_path,
        llama_base_url="http://127.0.0.1:8080",
        db_path=tmp_path / "agent.sqlite",
        uploads_dir=tmp_path / "uploads",
        ctx_size=32768,
        compaction_threshold=0.75,
        max_iterations=10,
        default_image_max_px=1280,
        default_video_max_frames=8,
        command_timeout_s=15,
        profile={"model_path": str(gguf_file), "n_cpu_moe": 27, "mtp_enabled": False},
        ui_settings_path=tmp_path / "ui_settings.json",
        models_dir=models_dir,
    )
    app = create_app(settings=cfg, llama_client=fake)  # type: ignore[arg-type]

    with TestClient(app) as client:
        tel = client.get("/api/telemetry").json()
        assert tel["llama_server_online"] is True
        assert tel["llm_engine"] == "basalt"
        assert tel["llm_engine_label"] == "Basalt"
        assert tel["active_model_label"] == "Qwen4-35B-A3B"
        assert tel["vision_mode"] == "dynamic"
        assert tel["drafter"] == "DFlash 2"
        assert tel["ctx_size"] == 65536
        assert tel["n_cpu_moe"] is None
        assert tel["mtp_enabled"] is None

        mods = client.get("/api/models").json()
        assert mods["active_engine"] == "basalt"
        assert len(mods["basalt_packs"]) == 1
        assert mods["basalt_packs"][0]["quant"] == "NVFP4"
        assert mods["basalt_packs"][0]["is_active"] is True
        assert all(m["is_active"] is False for m in mods["local"])

        act = client.post("/api/models/activate", json={"model_path": str(gguf_file)})
        assert act.status_code == 409
        assert "Basalt" in act.json()["detail"]


def test_dynamic_basalt_131k_context_prevents_premature_compaction_and_uses_4096_summary(
    tmp_path: Path,
) -> None:
    """Con Basalt en 131072 (aunque settings.ctx_size=65536), 52k no compacta ni recorta salida; 82k compacta con 4096 y session_id aislado."""

    class Basalt131kFakeLlama(FakeLlamaClient):
        async def health(self) -> dict[str, Any]:
            return {
                "online": True,
                "details": {
                    "status": "ok",
                    "service": "basalt",
                    "model": "Qwen4-35B-A3B",
                    "max_context": 131072,
                    "images": True,
                    "loaded": True,
                },
            }

    def tc(cid: str, path: str) -> dict[str, Any]:
        return {
            "id": cid,
            "type": "function",
            "function": {"name": "read_file", "arguments": json.dumps({"path": path})},
        }

    fake = Basalt131kFakeLlama(
        [
            # 4 llamadas de tool previas para tener >8 mensajes en el historial
            [{"type": "done", "result": StreamResult(tool_calls=[tc("b1", "f1.py")], usage={"prompt_tokens": 18000, "completion_tokens": 20})}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("b2", "f2.py")], usage={"prompt_tokens": 35000, "completion_tokens": 20})}],
            # 52,000 supera el viejo 0.75*65536=49152, pero NO debe compactar ni recortar max_tokens con Basalt 131k
            [{"type": "done", "result": StreamResult(tool_calls=[tc("b3", "f3.py")], usage={"prompt_tokens": 52000, "completion_tokens": 20})}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("b4", "f4.py")], usage={"prompt_tokens": 68000, "completion_tokens": 20})}],
            # Al alcanzar 82,000 (>= compaction_max_tokens=81920), si debe compactar con max_tokens=4096 y session_id dedicado
            [{"type": "done", "result": StreamResult(tool_calls=[tc("b5", "f5.py")], usage={"prompt_tokens": 82000, "completion_tokens": 20})}],
            [{"type": "done", "result": StreamResult(content="Resumen estructurado 131k completo.", usage={"prompt_tokens": 1200, "completion_tokens": 400})}],
            [{"type": "done", "result": StreamResult(content="Tarea terminada con Basalt 131k.", usage={"prompt_tokens": 16000, "completion_tokens": 30})}],
        ]
    )

    ws, app = make_test_app(tmp_path, fake, ctx_size=65536)
    for idx in range(1, 6):
        (ws / f"f{idx}.py").write_text(f"x = {idx}\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()
        resp = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Revisa a.py en profundidad"},
        )
        assert resp.status_code == 200
        assert resp.json()["message"]["content"] == "Tarea terminada con Basalt 131k."

        # Llamadas 3 y 4 (tras 52k y 68k) deben conservar max_tokens completo (16384), sin recorte prematuro
        assert fake.calls[3]["max_tokens"] == 16384
        assert fake.calls[4]["max_tokens"] == 16384

        # Llamada 5 es la compactacion Nivel 2: max_tokens=4096 y session_id aislado "<sid>:compact"
        compact_call = fake.calls[5]
        assert compact_call["reasoning_effort"] == "off"
        assert compact_call["max_tokens"] == 4096
        assert compact_call["session_id"] == f"{sess['id']}:compact"

        detail = client.get(f"/api/sessions/{sess['id']}").json()
        assert detail["session"]["compacted_summary"] == "Resumen estructurado 131k completo."


def test_level1_pruning_trims_old_bulky_tool_outputs_without_llm_call_and_preserves_prefix(
    tmp_path: Path,
) -> None:
    """Cuando el contexto supera 70% del umbral de compactacion con >6 tools, poda salidas viejas sin llamar al LLM y congela el prefijo."""

    def tc(cid: str, path: str) -> dict[str, Any]:
        return {
            "id": cid,
            "type": "function",
            "function": {"name": "read_file", "arguments": json.dumps({"path": path, "start_line": 1, "end_line": 200})},
        }

    # ctx_size=32768 -> compaction_trigger=24576 -> soft_prune_trigger=17203
    # 7 lecturas previas (las 2 primeras son grandes > 2200 chars), luego iter 8 supera soft_prune_trigger
    script: list[list[dict[str, Any]]] = [
        [{"type": "done", "result": StreamResult(tool_calls=[tc("t1", "big1.py")], usage={"prompt_tokens": 5000, "completion_tokens": 10})}],
        [{"type": "done", "result": StreamResult(tool_calls=[tc("t2", "big2.py")], usage={"prompt_tokens": 9000, "completion_tokens": 10})}],
        [{"type": "done", "result": StreamResult(tool_calls=[tc("t3", "s3.py")], usage={"prompt_tokens": 11000, "completion_tokens": 10})}],
        [{"type": "done", "result": StreamResult(tool_calls=[tc("t4", "s4.py")], usage={"prompt_tokens": 12000, "completion_tokens": 10})}],
        [{"type": "done", "result": StreamResult(tool_calls=[tc("t5", "s5.py")], usage={"prompt_tokens": 13000, "completion_tokens": 10})}],
        [{"type": "done", "result": StreamResult(tool_calls=[tc("t6", "s6.py")], usage={"prompt_tokens": 14000, "completion_tokens": 10})}],
        [{"type": "done", "result": StreamResult(tool_calls=[tc("t7", "s7.py")], usage={"prompt_tokens": 15000, "completion_tokens": 10})}],
        # Reporta 18,000 (> 17,203) y dispara poda Nivel 1 en la siguiente iteracion (sin compactacion LLM)
        [{"type": "done", "result": StreamResult(tool_calls=[tc("t8", "s8.py")], usage={"prompt_tokens": 18000, "completion_tokens": 10})}],
        # Iteracion 9 (ya con t1 y t2 podados) pide una lectura mas para verificar estabilidad del prefijo
        [{"type": "done", "result": StreamResult(tool_calls=[tc("t9", "s9.py")], usage={"prompt_tokens": 14000, "completion_tokens": 10})}],
        [{"type": "done", "result": StreamResult(content="Completado con poda Nivel 1 sin compactacion LLM.", usage={"prompt_tokens": 14500, "completion_tokens": 15})}],
    ]
    fake = FakeLlamaClient(script)
    ws, app = make_test_app(tmp_path, fake, ctx_size=32768)
    big_text = "\n".join(f"linea_{i} = 'contenido_extenso_para_poda_{i}_0123456789abcdef'" for i in range(120))
    (ws / "big1.py").write_text(big_text, encoding="utf-8")
    (ws / "big2.py").write_text(big_text, encoding="utf-8")
    for idx in range(3, 10):
        (ws / f"s{idx}.py").write_text(f"val = {idx}\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={}).json()
        resp = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Inspecciona los archivos big1..s9"},
        )
        assert resp.status_code == 200
        assert resp.json()["message"]["content"] == "Completado con poda Nivel 1 sin compactacion LLM."

        # No hubo compactacion Nivel 2 (0 llamadas extra al LLM)
        detail = client.get(f"/api/sessions/{sess['id']}").json()
        assert not detail["session"].get("compacted_summary")
        assert len(fake.calls) == 10

        # En la llamada 9 (idx 8), t1 y t2 deben llegar podados en JSON valido conservando metadatos
        call9_tools = {m.get("tool_call_id"): m.get("content") for m in fake.calls[8]["messages"] if m.get("role") == "tool"}
        t1_payload = json.loads(call9_tools["t1"])
        t2_payload = json.loads(call9_tools["t2"])
        assert t1_payload.get("_pruned") is True
        assert t1_payload.get("path") == "big1.py"
        assert t2_payload.get("_pruned") is True
        assert len(call9_tools["t1"]) < 1500

        # Los 6 mas recientes (t3..t8) no fueron podados
        for tid in ("t3", "t4", "t5", "t6", "t7", "t8"):
            parsed = json.loads(call9_tools[tid])
            assert "_pruned" not in parsed

        # Estabilidad KV Cache: el contenido enviado de t1 y t2 en llamada 10 es identico al de llamada 9
        call10_tools = {m.get("tool_call_id"): m.get("content") for m in fake.calls[9]["messages"] if m.get("role") == "tool"}
        assert call10_tools["t1"] == call9_tools["t1"]
        assert call10_tools["t2"] == call9_tools["t2"]

        # En SQLite la salida original de t1 permanece intacta para inspeccion en la UI
        db_t1 = next(m for m in detail["messages"] if m.get("tool_call_id") == "t1")
        assert len(db_t1["content"]) > 4000
        assert "_pruned" not in db_t1["content"]


def test_prune_tool_output_content_preserves_metadata_and_skips_media() -> None:
    """_prune_tool_output_content conserva metadatos clave, recorta campos grandes y nunca toca adjuntos visuales."""
    from app.agent_context import _prune_tool_output_content

    big_read = json.dumps(
        {
            "ok": True,
            "path": "src/app.py",
            "start_line": 1,
            "end_line": 200,
            "total_lines": 500,
            "content": "A" * 5000,
        }
    )
    pruned = _prune_tool_output_content(big_read)
    parsed = json.loads(pruned)
    assert parsed["ok"] is True
    assert parsed["path"] == "src/app.py"
    assert parsed["start_line"] == 1
    assert parsed["end_line"] == 200
    assert parsed["_pruned"] is True
    assert len(pruned) < 1200

    media_payload = json.dumps({"ok": True, "attachment_id": "att_123", "note": "B" * 3000})
    assert _prune_tool_output_content(media_payload) == media_payload


def test_verification_gate_intercepts_unresolved_syntax_warning_once(tmp_path: Path) -> None:
    """Si el modelo intenta cerrar con un syntax_warning sin corregir, la compuerta lo intercepta una vez y le exige arreglarlo."""

    def tc(cid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": cid,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }

    fake = FakeLlamaClient(
        [
            # 1) Edita broken.py dejando un NameError (UNDEFINED_VAR)
            [{"type": "done", "result": StreamResult(tool_calls=[tc("e1", "write_file", {"path": "broken.py", "content": "def f():\n    return UNDEFINED_VAR\n"})])}],
            # 2) Intenta cerrar prematuramente ignorando syntax_warning -> Verification Gate intercepta
            [{"type": "done", "result": StreamResult(content="Listo, quedo resuelto.")}],
            # 3) Tras la intercepcion, corrige el archivo
            [{"type": "done", "result": StreamResult(tool_calls=[tc("e2", "edit_file", {"path": "broken.py", "target": "return UNDEFINED_VAR", "replacement": "return 42"})])}],
            # 4) Cierra en limpio
            [{"type": "done", "result": StreamResult(content="Corregido y validado sin errores sintacticos.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        resp = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Crea broken.py"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["message"]["content"] == "Corregido y validado sin errores sintacticos."
        assert body["verification"]["unresolved_syntax_warnings"] == {}
        assert (ws / "broken.py").read_text(encoding="utf-8").strip().endswith("return 42")

        # La llamada 3 (idx 2) recibio la nota efimera de la Compuerta de Verificacion
        gate_msg = str(fake.calls[2]["messages"][-1].get("content") or "")
        assert "COMPUERTA DE VERIFICACION" in gate_msg
        assert "broken.py" in gate_msg


def test_verification_gate_intercepts_unverified_edits_in_project_with_tests_once(tmp_path: Path) -> None:
    """En proyectos con carpeta tests/, editar codigo e intentar cerrar sin verificar dispara la compuerta exactamente una vez."""

    def tc(cid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": cid,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }

    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(tool_calls=[tc("e1", "edit_file", {"path": "calc.py", "target": "return a - b", "replacement": "return a + b"})])}],
            # Intenta cerrar sin correr pruebas -> la compuerta intercepta 1 sola vez
            [{"type": "done", "result": StreamResult(content="Cambio aplicado en calc.py.")}],
            # Tras el aviso, aunque no corra comando adicional, no debe entrar en bucle infinito
            [{"type": "done", "result": StreamResult(content="No hay entorno pytest activo aqui; cambio verificado manualmente.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "tests").mkdir()
    (ws / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        resp = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Corrige la suma en calc.py"},
        )
        assert resp.status_code == 200
        assert len(fake.calls) == 3
        gate_msg = str(fake.calls[2]["messages"][-1].get("content") or "")
        assert "COMPUERTA DE VERIFICACION" in gate_msg
        assert "calc.py" in gate_msg
        assert "pytest" in gate_msg


def test_adversarial_diff_reviewer_subagent_in_execute_mode_receives_diffs_and_high_effort(
    tmp_path: Path,
) -> None:
    """run_subagent(mode='review') funciona en modo Ejecutar, inyecta los diffs reales, usa effort='high' y solo tools de lectura."""

    def tc(cid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": cid,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }

    fake = FakeLlamaClient(
        [
            # 1) Agente principal edita service.py
            [{"type": "done", "result": StreamResult(tool_calls=[tc("e1", "edit_file", {"path": "service.py", "target": "return x", "replacement": "return x * 2"})])}],
            # 2) Agente principal lanza subagente revisor adversarial
            [{"type": "done", "result": StreamResult(tool_calls=[tc("r1", "run_subagent", {"role": "Revisor de Diff", "mode": "review", "task": "Audita el cambio en service.py"})])}],
            # 3) Respuesta del subagente review (en contexto limpio con los diffs inyectados)
            [{"type": "done", "result": StreamResult(content="VEREDICTO: APROBADO\nSin defectos reales detectados.")}],
            # 4) Respuesta final del agente principal
            [{"type": "done", "result": StreamResult(content="Cambio aplicado y auditado con veredicto APROBADO.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "service.py").write_text("def double(x: int) -> int:\n    return x\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        resp = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Duplica el retorno en service.py y auditalo", "reasoning_effort": "auto"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["message"]["content"] == "Cambio aplicado y auditado con veredicto APROBADO."
        assert body["verification"]["reviewed"] is True

        # Llamada 3 (idx 2) es la del subagente review
        review_call = fake.calls[2]
        assert review_call["reasoning_effort"] == "high"
        assert review_call["session_id"] == f"{sess['id']}:review"
        review_tool_names = {t["function"]["name"] for t in (review_call["tools"] or [])}
        assert "edit_file" not in review_tool_names
        assert "write_file" not in review_tool_names
        assert "ask_question" not in review_tool_names
        assert "read_file" in review_tool_names

        review_prompt = str(review_call["messages"][1].get("content") or "")
        assert "SUBAGENTE REVISOR DE DIFF" in review_prompt
        assert "service.py" in review_prompt
        assert "return x * 2" in review_prompt


def test_persistent_project_memory_persists_across_sessions_and_preserves_kv_cache(
    tmp_path: Path,
) -> None:
    """remember_fact guarda conocimiento verificado en SQLite, search_memory lo recupera, y una sesion nueva lo inyecta solo en su turno inicial."""

    def tc(cid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": cid,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }

    fake = FakeLlamaClient(
        [
            # Sesion 1: guarda un hecho y consulta search_memory
            [
                {
                    "type": "done",
                    "result": StreamResult(
                        tool_calls=[
                            tc(
                                "m1",
                                "remember_fact",
                                {
                                    "category": "preference",
                                    "title": "Sin musica de fondo",
                                    "content": "Nunca incluir musica de fondo en prompts de escenas; solo SFX/ambiente.",
                                },
                            )
                        ]
                    ),
                }
            ],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("m2", "search_memory", {"query": "musica"})])}],
            [{"type": "done", "result": StreamResult(content="Regla guardada en la memoria del proyecto.")}],
            # Sesion 2 - Turno 1: debe recibir la memoria verificada automaticamente
            [{"type": "done", "result": StreamResult(content="Entendido, respetare la regla sin musica.")}],
            # Sesion 2 - Turno 2: NO debe re-inyectar memoria en el segundo mensaje user (preserva KV)
            [{"type": "done", "result": StreamResult(content="Continuando turno 2.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake, ctx_size=32768)
    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        s1 = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        r1 = client.post(
            f"/api/sessions/{s1['id']}/messages",
            json={"content": "Recuerda para siempre que no queremos musica de fondo en escenas."},
        )
        assert r1.status_code == 200
        # Verifica resultado de search_memory en llamada 3 (idx 2)
        search_tool_msg = next(m for m in fake.calls[2]["messages"] if m.get("tool_call_id") == "m2")
        search_payload = json.loads(search_tool_msg["content"])
        assert search_payload["ok"] is True
        assert search_payload["count"] == 1
        assert search_payload["memories"][0]["title"] == "Sin musica de fondo"

        # Nueva sesion (s2) sobre el mismo proyecto
        s2 = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        r2 = client.post(
            f"/api/sessions/{s2['id']}/messages",
            json={"content": "Genera la escena 1"},
        )
        assert r2.status_code == 200
        s2_t1_user = str(fake.calls[3]["messages"][1]["content"])
        assert "Memoria verificada del proyecto" in s2_t1_user
        assert "Sin musica de fondo" in s2_t1_user

        # Turno 2 de s2: memoria congelada en Turno 1, NO repetida en Turno 2
        r3 = client.post(
            f"/api/sessions/{s2['id']}/messages",
            json={"content": "Ahora revisa el ritmo"},
        )
        assert r3.status_code == 200
        s2_t2_last_user = str(fake.calls[4]["messages"][-1]["content"])
        assert "Memoria verificada del proyecto" not in s2_t2_last_user


def test_max_quality_profile_runs_automatic_adversarial_diff_review_and_fixes_findings(
    tmp_path: Path,
) -> None:
    """En quality_profile='max_quality', sube auto a high y ejecuta automaticamente el revisor de diff; si hay HALLAZGOS, obliga a corregir antes de cerrar."""

    def tc(cid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": cid,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }

    fake = FakeLlamaClient(
        [
            # 1) Edita math_ops.py con bug (division sin validar 0)
            [{"type": "done", "result": StreamResult(tool_calls=[tc("e1", "edit_file", {"path": "math_ops.py", "target": "return a / b", "replacement": "return a / b  # ok"})])}],
            # 2) Intenta cerrar -> max_quality dispara automaticamente el subagente revisor
            [{"type": "done", "result": StreamResult(content="Listo.")}],
            # 3) Subagente revisor detecta HALLAZGOS
            [{"type": "done", "result": StreamResult(content="VEREDICTO: HALLAZGOS\n1. [ALTO] math_ops.py:2 — Falta validar b == 0.")}],
            # 4) Agente principal recibe los hallazgos y corrige el archivo
            [{"type": "done", "result": StreamResult(tool_calls=[tc("e2", "edit_file", {"path": "math_ops.py", "target": "return a / b  # ok", "replacement": "return 0.0 if b == 0 else a / b"})])}],
            # 5) Cierra con el fix aplicado
            [{"type": "done", "result": StreamResult(content="Corregida validacion de division por cero tras auditoria.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "math_ops.py").write_text("def div(a: float, b: float) -> float:\n    return a / b\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()
        resp = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Ajusta div", "reasoning_effort": "auto", "quality_profile": "max_quality"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "division por cero" in body["message"]["content"]
        assert body["verification"]["reviewed"] is True
        assert body["verification"]["quality_profile"] == "max_quality"
        # Primera llamada subio a high por max_quality aunque el mensaje era corto
        assert fake.calls[0]["reasoning_effort"] == "high"
        # Llamada 3 (idx 2) fue el revisor automatico
        assert fake.calls[2]["session_id"] == f"{sess['id']}:review"
        assert "0.0 if b == 0" in (ws / "math_ops.py").read_text(encoding="utf-8")


def test_session_handoff_creates_fresh_session_with_clean_summary(tmp_path: Path) -> None:
    """POST /api/sessions/{id}/handoff genera un relevo limpio y abre una sesion nueva sin mensajes viejos."""
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(content="Implementamos modulo auth en auth.py.")}],
            # Llamada del generador de handoff
            [{"type": "done", "result": StreamResult(content="1. Objetivo: auth listo.\n2. Archivos: auth.py.\n3. Pendiente: tests.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        s1 = client.post(f"/api/projects/{proj['id']}/sessions", json={"title": "Auth", "mode": "execute"}).json()
        r1 = client.post(f"/api/sessions/{s1['id']}/messages", json={"content": "Revisa auth"})
        assert r1.status_code == 200

        hf = client.post(f"/api/sessions/{s1['id']}/handoff")
        assert hf.status_code == 200
        data = hf.json()
        fresh = data["session"]
        assert fresh["id"] != s1["id"]
        assert "(fresca)" in fresh["title"]
        assert "auth.py" in (fresh.get("compacted_summary") or "")

        detail = client.get(f"/api/sessions/{fresh['id']}").json()
        assert detail["messages"] == []
        assert detail["session"]["compacted_summary"] == data["handoff_summary"]


def test_max_quality_review_scopes_only_current_turn_diffs_and_anchors_final_response(
    tmp_path: Path,
) -> None:
    """En una sesion multi-turno, el revisor adversarial de Turno 2 audita SOLO diffs del Turno 2 (no archivos viejos de Turno 1) y ancla el cierre a la peticion actual."""

    def tc(cid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": cid,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }

    big_old_content = "\n".join(f"OLD_LINE_{i} = 'tarea_anterior_basalt_updater_{i}'" for i in range(600))
    fake = FakeLlamaClient(
        [
            # Turno 1: crea un archivo grande de una tarea anterior (standard para no revisar aqui)
            [{"type": "done", "result": StreamResult(tool_calls=[tc("t1_w", "write_file", {"path": "old_updater.py", "content": big_old_content})])}],
            [{"type": "done", "result": StreamResult(content="Tarea 1 de updater completada.")}],
            # Turno 2 (max_quality): edita SOLO shortcuts.py
            [{"type": "done", "result": StreamResult(tool_calls=[tc("t2_e", "edit_file", {"path": "shortcuts.py", "target": "KEY = 'a'", "replacement": "KEY = 'ctrl+k'"})])}],
            [{"type": "done", "result": StreamResult(content="Atajos agregados.")}],
            # Revisor automatico de Turno 2 -> debe recibir SOLO shortcuts.py (NO old_updater.py!)
            [{"type": "done", "result": StreamResult(content="VEREDICTO: HALLAZGOS\n1. [MEDIO] shortcuts.py:1 — Validar duplicados.")}],
            # Agente principal recibe hallazgo + ancla a la peticion original de Turno 2 y cierra
            [{"type": "done", "result": StreamResult(content="Atajos de teclado agregados en shortcuts.py y validacion aplicada.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "shortcuts.py").write_text("KEY = 'a'\n", encoding="utf-8")

    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(f"/api/projects/{proj['id']}/sessions", json={"mode": "execute"}).json()

        r1 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Implementa old_updater.py", "quality_profile": "standard"},
        )
        assert r1.status_code == 200

        r2 = client.post(
            f"/api/sessions/{sess['id']}/messages",
            json={"content": "Agrega atajos de teclado en shortcuts.py", "quality_profile": "max_quality"},
        )
        assert r2.status_code == 200

        # Llamada 5 (idx 4) es el revisor automatico de Turno 2
        review_prompt = str(fake.calls[4]["messages"][1]["content"])
        assert "shortcuts.py" in review_prompt
        assert "KEY = 'ctrl+k'" in review_prompt
        assert "old_updater.py" not in review_prompt
        assert "OLD_LINE_0" not in review_prompt

        # Llamada 6 (idx 5) recibio el recordatorio anclado a la peticion original de Turno 2
        followup_note = str(fake.calls[5]["messages"][-1]["content"])
        assert "Agrega atajos de teclado en shortcuts.py" in followup_note
        assert "respuesta final COMPLETA orientada a la peticion original" in followup_note




