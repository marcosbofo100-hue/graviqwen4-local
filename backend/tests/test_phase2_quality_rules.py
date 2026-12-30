"""Tests for Phase 2: progressive disclosure, /grill-me, /learn, per-model effort, and cascading cancellation."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.agent_context import _extract_slash_directive
from app.agent_messages import MessageBuildingMixin
from app.llm_client import LlamaClient, StreamResult, detect_model_family
from app.tools_exec import execute_powershell_command
from app.workspace import discover_project_customizations, read_project_rules
from test_agent_loop_mock import FakeLlamaClient, make_test_app


def _done_event(
    content: str,
    *,
    tool_calls: list[dict[str, Any]] | None = None,
    prompt_tokens: int = 120,
    completion_tokens: int = 24,
) -> list[dict[str, Any]]:
    return [
        {
            "type": "done",
            "result": StreamResult(
                content=content,
                reasoning_content="",
                tool_calls=tool_calls or [],
                finish_reason="tool_calls" if tool_calls else "stop",
                usage={
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                },
            ),
        }
    ]


def test_progressive_disclosure_rules_only_agents_md_backward_compatible(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("SOLO_AGENTS: usa pytest.", encoding="utf-8")
    result = read_project_rules(tmp_path)
    assert result == "SOLO_AGENTS: usa pytest."


def test_progressive_disclosure_rules_skills_budget_and_dedup(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("BASE_RULE: mantener limpio.", encoding="utf-8")

    agents_rules = tmp_path / ".agents" / "rules"
    qwen_rules = tmp_path / ".qwen4" / "rules"
    agents_rules.mkdir(parents=True)
    qwen_rules.mkdir(parents=True)

    (agents_rules / "01_always.md").write_text(
        "---\ntrigger: always_on\ndescription: Regla siempre activa\n---\nCUERPO_ALWAYS_OK",
        encoding="utf-8",
    )
    (agents_rules / "02_model.md").write_text(
        "---\ntrigger: model_decision\ndescription: Usar al tocar auth\n---\nCUERPO_SECRETO_MODEL_DECISION",
        encoding="utf-8",
    )
    (agents_rules / "03_manual.md").write_text(
        "---\ntrigger: manual\ndescription: Solo manual\n---\nCUERPO_MANUAL_OMITIDO",
        encoding="utf-8",
    )
    (agents_rules / "04_no_fm.md").write_text(
        "# Sin frontmatter\nCUERPO_SIN_FM_ALWAYS",
        encoding="utf-8",
    )
    (agents_rules / "05_overflow.md").write_text(
        "---\ntrigger: always_on\ndescription: Regla grande degradada\n---\n" + ("X" * 500),
        encoding="utf-8",
    )

    skill_a = tmp_path / ".agents" / "skills" / "deploy-check"
    skill_a.mkdir(parents=True)
    (skill_a / "SKILL.md").write_text(
        "---\nname: deploy-check\ndescription: Checklist de despliegue\n---\nCUERPO_SKILL_NO_INYECTAR",
        encoding="utf-8",
    )

    # Duplicate skill name in .qwen4/skills must be deduplicated cleanly.
    skill_b = tmp_path / ".qwen4" / "skills" / "deploy-check"
    skill_b.mkdir(parents=True)
    (skill_b / "SKILL.md").write_text(
        "---\nname: deploy-check\ndescription: Duplicado qwen4\n---\nCUERPO_DUP_SKILL",
        encoding="utf-8",
    )

    custom = discover_project_customizations(tmp_path, max_always_on_chars=260)
    always_paths = [r["rel_path"] for r in custom["always_on"]]
    on_demand_paths = [r["rel_path"] for r in custom["on_demand_rules"]]
    assert ".agents/rules/01_always.md" in always_paths
    assert ".agents/rules/04_no_fm.md" in always_paths
    assert ".agents/rules/02_model.md" in on_demand_paths
    assert ".agents/rules/05_overflow.md" in on_demand_paths
    assert ".agents/rules/03_manual.md" not in always_paths
    assert ".agents/rules/03_manual.md" not in on_demand_paths
    assert len(custom["skills"]) == 1
    assert custom["skills"][0]["description"] == "Checklist de despliegue"

    rendered = read_project_rules(tmp_path, max_chars=260)
    assert "BASE_RULE: mantener limpio." in rendered
    assert "CUERPO_ALWAYS_OK" in rendered
    assert "CUERPO_SIN_FM_ALWAYS" in rendered
    assert "CUERPO_SECRETO_MODEL_DECISION" not in rendered
    assert "CUERPO_MANUAL_OMITIDO" not in rendered
    assert "CUERPO_SKILL_NO_INYECTAR" not in rendered
    assert "CUERPO_DUP_SKILL" not in rendered
    assert "Reglas condicionales y Skills disponibles bajo demanda" in rendered
    assert ".agents/rules/02_model.md" in rendered
    assert ".agents/rules/05_overflow.md" in rendered
    assert "deploy-check" in rendered

    # Cache invalidation on modification of rule file.
    (agents_rules / "01_always.md").write_text(
        "---\ntrigger: always_on\ndescription: Regla siempre activa\n---\nCUERPO_ALWAYS_V2",
        encoding="utf-8",
    )
    rendered_v2 = read_project_rules(tmp_path, max_chars=260)
    assert "CUERPO_ALWAYS_V2" in rendered_v2


def test_extract_slash_directive_and_turn_notes() -> None:
    assert _extract_slash_directive("/grill-me Quiero una API") == ("grill_me", "Quiero una API")
    assert _extract_slash_directive("/plan /grill-me Diseña cache") == ("grill_me", "Diseña cache")
    assert _extract_slash_directive("/grill-me /plan Diseña auth") == ("grill_me", "Diseña auth")
    assert _extract_slash_directive("/learn recordar regla") == ("learn", "recordar regla")
    assert _extract_slash_directive("/learn") == ("learn", "")
    assert _extract_slash_directive("hola mundo") == (None, "hola mundo")

    grill_note = MessageBuildingMixin._build_turn_context_note(
        mode="plan",
        is_scratch=False,
        user_text="/grill-me Quiero una app",
    )
    assert "MODO ENTREVISTA /GRILL-ME ACTIVO" in grill_note
    assert "UNA SOLA pregunta" in grill_note

    learn_note = MessageBuildingMixin._build_turn_context_note(
        mode="execute",
        is_scratch=False,
        user_text="/learn",
    )
    assert "MODO APRENDIZAJE /LEARN ACTIVO" in learn_note
    assert ".agents/rules/" in learn_note


def test_grill_me_blocks_edits_even_in_execute_mode(tmp_path: Path) -> None:
    edit_tc = [
        {
            "id": "call_edit_1",
            "type": "function",
            "function": {
                "name": "write_file",
                "arguments": json.dumps({"path": "hack.txt", "content": "nope"}),
            },
        }
    ]
    fake = FakeLlamaClient(
        [
            _done_event("", tool_calls=edit_tc),
            _done_event("Entendido, solo entrevista."),
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(
            f"/api/projects/{proj['id']}/sessions",
            json={"title": "Grill Test", "mode": "execute", "reasoning_effort": "low"},
        ).json()
        sid = sess["id"]

        res = client.post(
            f"/api/sessions/{sid}/messages",
            json={"content": "/grill-me Quiero crear un modulo", "mode": "execute", "diff_policy": "auto"},
        )
        assert res.status_code == 200
        assert not (ws / "hack.txt").exists()
        # Check tool output blocked write_file in plan mode.
        tool_msgs = [m for m in fake.calls[1]["messages"] if m.get("role") == "tool"]
        assert tool_msgs and "bloqueada en modo 'plan'" in tool_msgs[0]["content"]


def test_learn_clears_frozen_system_prefix_when_rule_created(tmp_path: Path) -> None:
    rule_tc = [
        {
            "id": "call_rule_1",
            "type": "function",
            "function": {
                "name": "write_file",
                "arguments": json.dumps(
                    {
                        "path": ".agents/rules/testing.md",
                        "content": "---\ntrigger: model_decision\ndescription: Al ejecutar pytest\n---\nUsa venv local.",
                    }
                ),
            },
        }
    ]
    fake = FakeLlamaClient(
        [
            _done_event("Listo inicio."),
            _done_event("", tool_calls=rule_tc),
            _done_event("Regla guardada."),
            _done_event("Siguiente turno."),
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    with TestClient(app) as client:
        proj = client.post("/api/projects", json={"root_path": str(ws)}).json()
        sess = client.post(
            f"/api/projects/{proj['id']}/sessions",
            json={"title": "Learn Test", "mode": "execute", "reasoning_effort": "low"},
        ).json()
        sid = sess["id"]

        r1 = client.post(f"/api/sessions/{sid}/messages", json={"content": "hola", "mode": "execute"})
        assert r1.status_code == 200
        assert ".agents/rules/testing.md" not in fake.calls[0]["messages"][0]["content"]

        r2 = client.post(
            f"/api/sessions/{sid}/messages",
            json={"content": "/learn guarda la regla de testing", "mode": "execute", "diff_policy": "auto"},
        )
        assert r2.status_code == 200
        assert (ws / ".agents" / "rules" / "testing.md").exists()

        # Next turn must rebuild frozen_system_prefix and see the newly saved rule.
        r3 = client.post(f"/api/sessions/{sid}/messages", json={"content": "que reglas tienes?", "mode": "execute"})
        assert r3.status_code == 200
        assert ".agents/rules/testing.md" in fake.calls[3]["messages"][0]["content"]
        assert "Al ejecutar pytest" in fake.calls[3]["messages"][0]["content"]


def test_detect_model_family_and_effort_mapping() -> None:
    assert detect_model_family("Mistral-5-Nano-Preview-MXFP4.basalt") == "mistral5"
    assert detect_model_family("Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50") == "museglimmer"
    assert detect_model_family("Qwen4-35B-A3B-NVFP4.basalt") == "qwen4"
    assert detect_model_family("custom-llama") == "generic"

    assert LlamaClient.build_chat_template_kwargs("xhigh", "mistral5") == {
        "enable_thinking": True,
        "reasoning_effort": "max",
    }
    assert LlamaClient.build_chat_template_kwargs("off", "mistral5") == {
        "enable_thinking": True,
        "reasoning_effort": "low",
    }
    assert LlamaClient.build_chat_template_kwargs("high", "mistral5") == {
        "enable_thinking": True,
        "reasoning_effort": "high",
    }
    assert LlamaClient.build_chat_template_kwargs("off", "museglimmer") == {
        "enable_thinking": False,
        "reasoning_effort": "low",
    }
    assert LlamaClient.build_chat_template_kwargs("high", "museglimmer") == {
        "enable_thinking": True,
        "reasoning_effort": "high",
    }
    # Backward-compatible 1-arg call.
    assert LlamaClient.build_chat_template_kwargs("off") == {"enable_thinking": False}
    assert LlamaClient.build_chat_template_kwargs("high", "qwen4") == {
        "enable_thinking": True,
        "reasoning_effort": "high",
    }
    # Dynamic effort mapping from /props chat_template_caps for future models.
    assert LlamaClient.build_chat_template_kwargs(
        "xhigh",
        "generic",
        supported_effort_levels=["low", "high", "max"],
    ) == {"enable_thinking": True, "reasoning_effort": "max"}
    assert LlamaClient.build_chat_template_kwargs(
        "medium",
        "museglimmer",
    ) == {"enable_thinking": True, "reasoning_effort": "medium"}


def test_dynamic_sampling_params_per_model_and_props() -> None:
    # 1) Fallbacks por familia sin /props
    muse_s = LlamaClient.build_sampling_params(
        model_family="museglimmer",
        reasoning_effort="high",
        temperature=0.4,
        has_tools=True,
    )
    assert muse_s == {"temperature": 0.4, "top_p": 0.95, "top_k": 64, "min_p": 0.0}

    qwen_s = LlamaClient.build_sampling_params(
        model_family="qwen4",
        reasoning_effort="high",
        temperature=0.4,
        has_tools=True,
    )
    assert qwen_s == {"temperature": 0.4, "top_p": 0.95, "top_k": 20, "min_p": 0.0}

    mistral_s = LlamaClient.build_sampling_params(
        model_family="mistral5",
        reasoning_effort="high",
        temperature=0.4,
        has_tools=True,
    )
    assert mistral_s == {"temperature": 0.4, "top_p": 0.95, "min_p": 0.005}
    assert "top_k" not in mistral_s

    # Modelo generico sin /props: no inyecta top_k/top_p para respetar defaults del motor
    gen_s = LlamaClient.build_sampling_params(
        model_family="generic",
        reasoning_effort="high",
        temperature=0.6,
        has_tools=False,
    )
    assert gen_s == {"temperature": 0.6}

    # 2) Defaults dinamicos leidos desde /props del pack activo (cualquier modelo nuevo)
    pack_defaults = {"temperature": 1.0, "top_p": 0.92, "top_k": 40, "min_p": 0.02}
    chat_s = LlamaClient.build_sampling_params(
        model_family="generic",
        reasoning_effort="high",
        temperature=0.6,
        has_tools=False,
        model_defaults=pack_defaults,
    )
    assert chat_s == {"temperature": 1.0, "top_p": 0.92, "top_k": 40, "min_p": 0.02}

    # Con tools activos mantiene temperatura calibrada (0.4) pero respeta top_p/top_k/min_p del pack
    tools_s = LlamaClient.build_sampling_params(
        model_family="museglimmer",
        reasoning_effort="high",
        temperature=0.4,
        has_tools=True,
        model_defaults={"temperature": 1.0, "top_p": 0.95, "top_k": 64},
    )
    assert tools_s == {"temperature": 0.4, "top_p": 0.95, "top_k": 64}

    # En effort='off' fuerza temperatura determinista baja
    off_s = LlamaClient.build_sampling_params(
        model_family="museglimmer",
        reasoning_effort="off",
        temperature=0.4,
        has_tools=True,
        model_defaults={"temperature": 1.0, "top_p": 0.95, "top_k": 64},
    )
    assert off_s == {"temperature": 0.1}


def test_execute_powershell_command_cancels_quickly(tmp_path: Path) -> None:
    cancel_ev = threading.Event()
    timer = threading.Timer(0.3, cancel_ev.set)
    timer.start()
    t0 = time.monotonic()
    try:
        rc, _stdout, stderr = execute_powershell_command(
            tmp_path,
            ".",
            "Start-Sleep -Seconds 15",
            timeout_s=20,
            cancel_event=cancel_ev,
        )
    finally:
        timer.cancel()
    elapsed = time.monotonic() - t0
    assert rc == -2
    assert "cancelado" in stderr.lower()
    assert elapsed < 4.0


def test_orchestrator_cancel_session_sets_both_events(tmp_path: Path) -> None:
    fake = FakeLlamaClient([])
    _ws, app = make_test_app(tmp_path, fake)
    orch = app.state.orchestrator
    a_ev = asyncio.Event()
    t_ev = threading.Event()
    orch._cancel_events["sess_cancel_1"] = a_ev
    orch._thread_cancel_events["sess_cancel_1"] = t_ev
    try:
        assert orch.cancel_session("sess_cancel_1") is True
        assert a_ev.is_set()
        assert t_ev.is_set()
    finally:
        orch._cancel_events.pop("sess_cancel_1", None)
        orch._thread_cancel_events.pop("sess_cancel_1", None)


def test_progressive_disclosure_handles_utf8_bom_frontmatter(tmp_path: Path) -> None:
    rules_dir = tmp_path / ".agents" / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "bom.md").write_text(
        "---\ntrigger: model_decision\ndescription: Regla con BOM\n---\nCUERPO_BOM_NO_ALWAYS",
        encoding="utf-8-sig",
    )
    custom = discover_project_customizations(tmp_path)
    assert custom["always_on"] == []
    assert [r["rel_path"] for r in custom["on_demand_rules"]] == [".agents/rules/bom.md"]
    assert custom["on_demand_rules"][0]["description"] == "Regla con BOM"
    rendered = read_project_rules(tmp_path)
    assert "CUERPO_BOM_NO_ALWAYS" not in rendered
    assert "Regla con BOM" in rendered


def test_execute_powershell_command_timeout_kills_process_without_callbacks(tmp_path: Path) -> None:
    t0 = time.monotonic()
    rc, _stdout, stderr = execute_powershell_command(
        tmp_path,
        ".",
        "Start-Sleep -Seconds 15",
        timeout_s=1,
    )
    elapsed = time.monotonic() - t0
    assert rc == -1
    assert "timeout" in stderr.lower()
    assert elapsed < 5.0


def test_anti_loop_repeated_edit_failure_warns_then_aborts(tmp_path: Path) -> None:
    """3 fallos identicos de edit_file: advierte en el 2o y aborta limpiamente en el 3o."""
    def tc(cid: str, name: str, args: dict) -> dict:
        return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}

    bad_edit = {"path": "mod.py", "target": "NO_EXISTE_ESTO", "replacement": "X = 2"}
    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(tool_calls=[tc("e1", "edit_file", bad_edit)])}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("e2", "edit_file", bad_edit)])}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("e3", "edit_file", bad_edit)])}],
            [{"type": "done", "result": StreamResult(content="Resumen tras detectar bucle de error.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "mod.py").write_text("X = 1\n", encoding="utf-8")

    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"root_path": str(ws)}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "LoopErr"}).json()["id"]
        resp = client.post(
            f"/api/sessions/{sid}/messages",
            json={"content": "Edita mod.py", "mode": "execute", "diff_policy": "auto", "quality_profile": "standard"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "loop_detected"
        # En la 3a llamada (indice 2) debe haber inyectado la alerta de bucle de error repetido
        assert any(
            "[BUCLE DE ERROR REPETIDO:" in str(m.get("content") or "")
            for m in fake.calls[2]["messages"]
        )


def test_anti_loop_file_oscillation_ping_pong_detects_and_aborts(tmp_path: Path) -> None:
    """Oscilacion A->B->A->B->A en el mismo archivo: alerta en 1a reversion y aborta en la 2a."""
    def tc(cid: str, name: str, args: dict) -> dict:
        return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}

    fake = FakeLlamaClient(
        [
            [{"type": "done", "result": StreamResult(tool_calls=[tc("w1", "write_file", {"path": "ping.py", "content": "V = 'A'\n"})])}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("w2", "write_file", {"path": "ping.py", "content": "V = 'B'\n"})])}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("w3", "write_file", {"path": "ping.py", "content": "V = 'A'\n"})])}],
            [{"type": "done", "result": StreamResult(tool_calls=[tc("w4", "write_file", {"path": "ping.py", "content": "V = 'B'\n"})])}],
            [{"type": "done", "result": StreamResult(content="Resumen tras oscilacion ping-pong.")}],
        ]
    )
    ws, app = make_test_app(tmp_path, fake)
    (ws / "ping.py").write_text("V = 'INIT'\n", encoding="utf-8")

    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"root_path": str(ws)}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "PingPong"}).json()["id"]
        resp = client.post(
            f"/api/sessions/{sid}/messages",
            json={"content": "Ajusta ping.py", "mode": "execute", "diff_policy": "auto", "quality_profile": "standard"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "loop_detected"
        # Tras w3 (A->B->A) la llamada 4 (indice 3) debe llevar ALERTA PING-PONG
        assert any(
            "[ALERTA PING-PONG:" in str(m.get("content") or "")
            for m in fake.calls[3]["messages"]
        )


def test_read_file_800_line_window_handles_4000_line_file(tmp_path: Path) -> None:
    """Un archivo de 4000 lineas se lee en 5 bloques de 800 lineas con has_more y hint."""
    from app.approvals import ApprovalManager
    from app.storage import Storage
    from app.tools import ToolExecutor

    big = tmp_path / "huge_module.py"
    big.write_text("\n".join(f"line_{i} = {i}" for i in range(1, 4001)) + "\n", encoding="utf-8")

    storage = Storage(tmp_path / "t.sqlite")
    proj = storage.create_or_get_project(str(tmp_path), "BigProj")
    sess = storage.create_session(proj["id"], "S1", "execute", "high")

    async def _emit(_ev: dict) -> None:
        return None

    executor = ToolExecutor(
        project_id=proj["id"],
        project_root=tmp_path,
        session_id=sess["id"],
        storage=storage,
        approvals=ApprovalManager(),
        emit_event=_emit,
    )
    res1 = json.loads(asyncio.run(executor.execute("read_file", {"path": "huge_module.py", "start_line": 1, "end_line": 1000})))
    assert res1["ok"] is True
    assert res1["total_lines"] == 4000
    assert res1["start_line"] == 1
    assert res1["end_line"] == 800
    assert res1["has_more"] is True
    assert "file_outline" in res1.get("hint", "")

    res5 = json.loads(asyncio.run(executor.execute("read_file", {"path": "huge_module.py", "start_line": 3201, "end_line": 4000})))
    assert res5["ok"] is True
    assert res5["end_line"] == 4000
    assert res5["has_more"] is False
    storage.close()
