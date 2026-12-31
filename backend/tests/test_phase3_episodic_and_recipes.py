"""Tests para Fase 3: Busqueda episodica FTS5, recetas de verificacion, pipelines PS5.1 y spill de logs."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from app.agent_context import build_system_prefix
from app.approvals import ApprovalManager
from app.project_recipes import (
    build_verification_hint_for_files,
    detect_project_recipe,
    detect_unattributed_verification_pipeline,
    format_project_facts_block,
)
from app.storage import Storage
from app.tools import ToolExecutor
from app.tools_exec import spill_large_output


def test_fts5_episodic_search_cross_project_and_window_read(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "agent.sqlite")
    p1_dir = tmp_path / "repo_comfy"
    p2_dir = tmp_path / "repo_web"
    p1_dir.mkdir()
    p2_dir.mkdir()
    p1 = storage.create_or_get_project(str(p1_dir), name="CanalInfantil")
    p2 = storage.create_or_get_project(str(p2_dir), name="LandingWeb")

    s1 = storage.create_session(p1["id"], "Fix CUDA OOM ComfyUI", "execute", "auto")
    storage.add_message(s1["id"], "user", "El render de ComfyUI dio CUDA out of memory al usar Flux")
    m_fix = storage.add_message(
        s1["id"],
        "assistant",
        "Solucionado: llamamos a POST http://127.0.0.1:8188/free para liberar VRAM antes de recargar Basalt.",
    )
    storage.add_message(s1["id"], "user", "Excelente, ya funciona sin OOM.")

    s2 = storage.create_session(p2["id"], "Hero Landing", "execute", "auto")
    storage.add_message(s2["id"], "user", "Ajusta el contraste del boton en Tailwind")
    storage.add_message(s2["id"], "assistant", "Actualizado el contraste a WCAG AA.")

    # Busqueda FTS5 global desde p2 encuentra la solucion de p1 (deduplicada por sesion)
    hits_all = storage.search_sessions_fts("ComfyUI VRAM Basalt", project_id=None, exclude_session_id=s2["id"])
    assert len(hits_all) == 1
    assert hits_all[0]["session_id"] == s1["id"]
    assert hits_all[0]["project_name"] == "CanalInfantil"
    assert "8188/free" in hits_all[0]["snippet"]

    # Busqueda con simbolos especiales (C#, --flags, rutas) no rompe la sintaxis FTS5
    hits_sym = storage.search_sessions_fts("C# --kv-resident http://127.0.0.1:8188/free", project_id=None)
    assert isinstance(hits_sym, list)

    # Lectura de ventana acotada alrededor del mensaje ancla
    win = storage.read_session_window(s1["id"], around_message_id=m_fix["id"], window=1)
    assert win is not None
    assert win["total_messages"] == 3
    assert len(win["messages"]) == 3
    assert any("8188/free" in m["content"] for m in win["messages"])

    # Via ToolExecutor.execute('search_sessions')
    async def noop(_ev: dict) -> None:
        return None

    exe = ToolExecutor(
        project_id=p2["id"],
        project_root=p2_dir,
        session_id=s2["id"],
        storage=storage,
        approvals=ApprovalManager(),
        emit_event=noop,
    )
    raw_search = asyncio.run(exe.execute("search_sessions", {"query": "ComfyUI VRAM", "scope": "all"}))
    parsed = json.loads(raw_search)
    assert parsed["ok"] is True
    assert parsed["count"] == 1
    assert parsed["results"][0]["session_id"] == s1["id"]

    raw_win = asyncio.run(
        exe.execute(
            "search_sessions",
            {"session_id": s1["id"], "around_message_id": m_fix["id"], "window": 1},
        )
    )
    parsed_win = json.loads(raw_win)
    assert parsed_win["ok"] is True
    assert parsed_win["mode"] == "read_window"
    assert len(parsed_win["messages"]) == 3

    # Borrar sesion debe limpiar tambien el indice FTS5 via trigger ON DELETE CASCADE
    assert storage.delete_session(s1["id"]) is True
    assert storage.search_sessions_fts("ComfyUI VRAM Basalt", project_id=None) == []


def test_project_recipes_detects_python_ts_csharp_php_and_ps51_pipes(tmp_path: Path) -> None:
    repo = tmp_path / "polyglot"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "uv.lock").write_text("", encoding="utf-8")
    fe = repo / "frontend"
    fe.mkdir()
    (fe / "package.json").write_text(
        json.dumps({"scripts": {"build": "vite build", "typecheck": "tsc --noEmit"}}),
        encoding="utf-8",
    )
    (fe / "tsconfig.json").write_text("{}", encoding="utf-8")
    (fe / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    (repo / "App.csproj").write_text("<Project />", encoding="utf-8")
    (repo / "composer.json").write_text(json.dumps({"scripts": {"test": "phpunit"}}), encoding="utf-8")

    recipe = detect_project_recipe(repo)
    assert any("Python (uv)" in s for s in recipe["stacks"])
    assert any("TypeScript (pnpm, frontend/)" in s for s in recipe["stacks"])
    assert "C#/.NET" in recipe["stacks"]
    assert "PHP" in recipe["stacks"]

    facts = format_project_facts_block(repo)
    assert "uv run pytest -q" in facts
    assert "pnpm typecheck (en frontend/)" in facts
    assert "dotnet build" in facts

    # El prefijo congelado incluye los hechos deterministicos del entorno
    prefix = build_system_prefix(repo)
    assert "[Entorno del proyecto:" in prefix

    # Hints concretos por archivo editado
    hint_cs = build_verification_hint_for_files(repo, ["Controllers/Home.cs"])
    assert hint_cs is not None and "dotnet build" in hint_cs
    hint_php = build_verification_hint_for_files(repo, ["index.php"])
    assert hint_php is not None and "composer test" in hint_php

    # Guardia de pipelines en PowerShell 5.1 que enmascaran exit_code
    assert detect_unattributed_verification_pipeline("pytest -q | Select-Object -Last 20") is not None
    assert detect_unattributed_verification_pipeline("npm run build | Out-String") is not None
    assert detect_unattributed_verification_pipeline("pytest -q; if ($LASTEXITCODE -ne 0) { exit 1 }") is None
    assert detect_unattributed_verification_pipeline("pytest -q") is None


def test_spill_large_output_saves_full_log_and_prunes_old_files(tmp_path: Path) -> None:
    repo = tmp_path / "spill_repo"
    repo.mkdir()

    small, small_log = spill_large_output(repo, "ok corto", stream="stdout", max_inline_chars=200)
    assert small == "ok corto"
    assert small_log is None

    big_text = ("HEADER_START\n" + ("linea de log repetida 1234567890\n" * 400) + "ERROR_FINAL_LINE\n")
    inline, rel_path = spill_large_output(repo, big_text, stream="stdout", max_inline_chars=600)
    assert rel_path is not None
    assert rel_path.startswith(".qwen4/tool_logs/")
    assert "HEADER_START" in inline
    assert "ERROR_FINAL_LINE" in inline
    assert rel_path in inline

    saved_file = repo / rel_path
    assert saved_file.is_file()
    assert saved_file.read_text(encoding="utf-8") == big_text

    # Verificar poda automatica de logs viejos
    for _ in range(5):
        spill_large_output(repo, big_text, stream="stderr", max_inline_chars=600, max_kept_logs=3)
    kept = list((repo / ".qwen4" / "tool_logs").glob("*.log"))
    assert len(kept) <= 3
