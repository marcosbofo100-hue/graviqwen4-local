"""Pruebas de confinamiento del workspace, herramientas, diffs, revert y comandos."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from app.approvals import ApprovalManager
from app.storage import Storage
from app.tools import ToolExecutor, is_readonly_command, revert_diff_on_disk
from app.workspace import WorkspaceSecurityError, resolve_safe_path


def make_executor(tmp_path: Path, *, diff_policy: str = "ask", mode: str = "execute"):
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    storage = Storage(tmp_path / "test.sqlite")
    proj = storage.create_or_get_project(str(ws.resolve()), "demo")
    sess = storage.create_session(proj["id"], "t", mode, "low")
    approvals = ApprovalManager()
    events: list[dict] = []

    async def emit(ev: dict) -> None:
        events.append(ev)

    ex = ToolExecutor(
        project_id=proj["id"],
        project_root=ws,
        session_id=sess["id"],
        storage=storage,
        approvals=approvals,
        emit_event=emit,
        mode=mode,
        diff_policy=diff_policy,
        auto_approve_readonly_cmds=True,
    )
    return ws, storage, proj, sess, approvals, events, ex


def test_path_confinement_blocks_traversal_and_outside_paths(tmp_path: Path) -> None:
    ws = tmp_path / "proj"
    ws.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")

    with pytest.raises(WorkspaceSecurityError):
        resolve_safe_path(ws, "../secret.txt")

    with pytest.raises(WorkspaceSecurityError):
        resolve_safe_path(ws, str(outside))

    with pytest.raises(WorkspaceSecurityError):
        resolve_safe_path(ws, r"C:\Windows\win.ini")

    inside = resolve_safe_path(ws, "sub/a.py")
    assert inside == (ws / "sub" / "a.py").resolve()


async def test_fs_tools_and_ripgrep(tmp_path: Path) -> None:
    ws, *_rest, ex = make_executor(tmp_path)
    (ws / "src").mkdir()
    (ws / "src" / "app.py").write_text("def hello():\n    return 'QWEN4_OK'\n", encoding="utf-8")

    listed = json.loads(await ex.execute("list_dir", {"path": "."}))
    assert listed["ok"] is True
    assert any(e["name"] == "src" for e in listed["entries"])

    found = json.loads(await ex.execute("find_files", {"pattern": "*.py"}))
    assert found["ok"] is True
    assert found["files"] == ["src/app.py"]

    grep = json.loads(await ex.execute("grep_search", {"query": "QWEN4_OK"}))
    assert grep["ok"] is True
    assert grep["matches"] >= 1
    assert "src/app.py:2:" in grep["output"]

    read = json.loads(await ex.execute("read_file", {"path": "src/app.py", "start_line": 2, "end_line": 2}))
    assert read["ok"] is True
    assert "L2:     return 'QWEN4_OK'" in read["content"]


async def test_edit_write_diff_approval_and_revert(tmp_path: Path) -> None:
    ws, storage, _p, _s, approvals, events, ex = make_executor(tmp_path, diff_policy="ask")
    target = ws / "cfg.py"
    target.write_text("TIMEOUT = 10\n", encoding="utf-8")

    # Edicion ambigua falla
    (ws / "dup.py").write_text("X = 1\nX = 1\n", encoding="utf-8")
    amb = json.loads(await ex.execute("edit_file", {"path": "dup.py", "target": "X = 1", "replacement": "X = 2"}))
    assert amb["ok"] is False

    # Edicion valida espera aprobacion interactiva
    async def approve_soon() -> None:
        while not any(e["type"] == "diff_proposed" for e in events):
            await asyncio.sleep(0.01)
        diff_id = next(e["diff"]["id"] for e in events if e["type"] == "diff_proposed")
        assert approvals.resolve_diff(diff_id, True) is True

    task = asyncio.create_task(approve_soon())
    res = json.loads(
        await ex.execute("edit_file", {"path": "cfg.py", "target": "TIMEOUT = 10", "replacement": "TIMEOUT = 30"})
    )
    await task
    assert res["ok"] is True
    assert target.read_text(encoding="utf-8") == "TIMEOUT = 30\n"

    # Revertir restaura contenido original
    reverted = revert_diff_on_disk(storage, ws, res["diff_id"])
    assert reverted["status"] == "reverted"
    assert target.read_text(encoding="utf-8") == "TIMEOUT = 10\n"

    # write_file en modo auto crea archivo nuevo y revertirlo lo borra
    ex.diff_policy = "auto"
    w_res = json.loads(await ex.execute("write_file", {"path": "nuevo.txt", "content": "hola\n"}))
    assert w_res["ok"] is True
    assert (ws / "nuevo.txt").exists()
    revert_diff_on_disk(storage, ws, w_res["diff_id"])
    assert not (ws / "nuevo.txt").exists()


async def test_run_command_allowlist_and_approval(tmp_path: Path) -> None:
    assert is_readonly_command("git status") is True
    assert is_readonly_command("pytest -q") is True
    assert is_readonly_command("echo hi; whoami") is False
    assert is_readonly_command("New-Item foo.txt") is False

    ws, _st, _p, _s, approvals, events, ex = make_executor(tmp_path)

    # Allowlist: se autoaprueba
    ro = json.loads(await ex.execute("run_command", {"command": "python --version"}))
    assert ro["ok"] is True
    assert "Python" in (ro["stdout"] + ro["stderr"])

    # Comando con ; requiere aprobacion humana
    async def approve_cmd() -> None:
        while not any(e["type"] == "command_approval_required" for e in events):
            await asyncio.sleep(0.01)
        aid = next(e["approval"]["id"] for e in events if e["type"] == "command_approval_required")
        assert approvals.resolve_command(aid, True) is True

    t = asyncio.create_task(approve_cmd())
    rw = json.loads(await ex.execute("run_command", {"command": "Write-Output 'ok'; exit 0"}))
    await t
    assert rw["ok"] is True
    assert "ok" in rw["stdout"]


def test_run_command_works_on_windows_selector_event_loop(tmp_path: Path) -> None:
    """Regresion: uvicorn --reload en Windows usa SelectorEventLoop donde create_subprocess_exec falla."""
    ws, _st, _p, _s, _ap, _ev, ex = make_executor(tmp_path)
    loop = asyncio.SelectorEventLoop()
    try:
        raw = loop.run_until_complete(ex.execute("run_command", {"command": "python --version"}))
    finally:
        loop.close()
    res = json.loads(raw)
    assert res["ok"] is True
    assert "Python" in (res["stdout"] + res["stderr"])


def test_clean_child_env_strips_backend_venv_and_exposes_system_pip(tmp_path: Path) -> None:
    from app.tools import BACKEND_VENV_DIR, _clean_child_env, execute_powershell_command

    cleaned = _clean_child_env()
    venv_lower = str(BACKEND_VENV_DIR).lower()
    assert venv_lower not in cleaned.get("PATH", "").lower()
    assert cleaned.get("VIRTUAL_ENV", "").lower() != venv_lower

    code, out, err = execute_powershell_command(tmp_path, ".", "python -m pip --version", timeout_s=20)
    assert code == 0, f"pip fallo: {err}"
    assert "pip" in out.lower()


def test_execute_powershell_does_not_hang_on_background_child(tmp_path: Path) -> None:
    """Regresion: Start-Process no debe bloquear execute_powershell_command esperando pipes heredados."""
    import time
    from app.tools import execute_powershell_command

    cmd = (
        "Start-Process -FilePath 'powershell' -ArgumentList '-NoProfile','-Command','Start-Sleep -Seconds 12' "
        "-WindowStyle Hidden; Write-Output 'SPAWNED_OK'"
    )
    t0 = time.monotonic()
    code, out, err = execute_powershell_command(tmp_path, ".", cmd, timeout_s=8)
    elapsed = time.monotonic() - t0
    assert code == 0, f"Fallo inesperado: {err}"
    assert "SPAWNED_OK" in out
    assert elapsed < 6.0, f"Tardo {elapsed:.2f}s; se quedo esperando al proceso hijo"


def test_execute_powershell_enforces_timeout_cleanly(tmp_path: Path) -> None:
    from app.tools import execute_powershell_command

    code, _out, err = execute_powershell_command(tmp_path, ".", "Start-Sleep -Seconds 10", timeout_s=1)
    assert code == -1
    assert "Timeout" in err


def test_tool_diff_stats_and_command_summary(tmp_path: Path) -> None:
    """Verifica metadatos existed_before/additions/deletions y summary de run_command."""
    _ws, st, proj, sess, _ap, events, _ex = make_executor(tmp_path)
    from app.tools import ToolExecutor

    ex_auto = ToolExecutor(
        project_root=tmp_path,
        project_id=proj["id"],
        session_id=sess["id"],
        storage=st,
        approvals=_ap,
        emit_event=lambda ev: _collect(events, ev),
        diff_policy="auto",
    )

    async def _collect(lst: list[dict], ev: dict) -> None:
        lst.append(ev)

    created = json.loads(
        asyncio.run(ex_auto.execute("write_file", {"path": "nuevo.ts", "content": "a\nb\nc\n"}))
    )
    assert created["ok"] is True
    assert created["existed_before"] is False
    assert created["additions"] == 3
    assert created["deletions"] == 0

    edited = json.loads(
        asyncio.run(ex_auto.execute("edit_file", {"path": "nuevo.ts", "target": "b\n", "replacement": "B1\nB2\n"}))
    )
    assert edited["ok"] is True
    assert edited["existed_before"] is True
    assert edited["additions"] == 2
    assert edited["deletions"] == 1

    cmd_res = json.loads(
        asyncio.run(
            ex_auto.execute(
                "run_command",
                {"command": "python --version", "summary": "Consultar version de Python"},
            )
        )
    )
    assert cmd_res["ok"] is True
    assert cmd_res["command"] == "python --version"
    assert cmd_res["summary"] == "Consultar version de Python"


def test_git_single_subprocess_status_and_list_all_files(tmp_path: Path) -> None:
    """Verifica git_status_summary, git_changes_summary y list_all_files."""
    import subprocess
    from app.workspace import git_changes_summary, git_status_summary, list_all_files

    assert git_status_summary(tmp_path)["is_git_repo"] is False
    assert git_changes_summary(tmp_path)["changes"] == []

    subprocess.run(["git", "-C", str(tmp_path), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Test"], check=True)

    (tmp_path / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("print(1)\n", encoding="utf-8")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "ignored.py").write_text("x = 1\n", encoding="utf-8")

    st_summary = git_status_summary(tmp_path)
    assert st_summary["is_git_repo"] is True
    assert st_summary["dirty_count"] == 2

    ch_summary = git_changes_summary(tmp_path)
    assert ch_summary["is_git_repo"] is True
    assert ch_summary["changes"] == [
        {"path": ".gitignore", "status": "U"},
        {"path": "app.py", "status": "U"},
    ]

    listed = list_all_files(tmp_path)
    assert listed == [".gitignore", "app.py"]


def test_edit_file_multi_edits_and_find_files_skips_ignored(tmp_path: Path) -> None:
    """Verifica edits multiples atomicos en edit_file y poda de IGNORED_DIRS en find_files."""
    _ws, st, proj, sess, ap, events, _ex = make_executor(tmp_path)
    from app.tools import ToolExecutor

    async def _collect(lst: list[dict], ev: dict) -> None:
        lst.append(ev)

    ex_auto = ToolExecutor(
        project_root=tmp_path,
        project_id=proj["id"],
        session_id=sess["id"],
        storage=st,
        approvals=ap,
        emit_event=lambda ev: _collect(events, ev),
        diff_policy="auto",
    )

    (tmp_path / "demo.py").write_text("alpha = 1\nbeta = 2\ngamma = 3\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "pkg.py").write_text("x = 1\n", encoding="utf-8")

    found = json.loads(asyncio.run(ex_auto.execute("find_files", {"pattern": "*.py"})))
    assert found["ok"] is True
    assert found["files"] == ["demo.py"]

    multi = json.loads(
        asyncio.run(
            ex_auto.execute(
                "edit_file",
                {
                    "path": "demo.py",
                    "edits": [
                        {"target": "alpha = 1", "replacement": "alpha = 10"},
                        {"target": "gamma = 3", "replacement": "gamma = 30"},
                    ],
                },
            )
        )
    )
    assert multi["ok"] is True
    assert multi["additions"] == 2
    assert multi["deletions"] == 2
    assert (tmp_path / "demo.py").read_text(encoding="utf-8") == "alpha = 10\nbeta = 2\ngamma = 30\n"


def test_list_children_scandir_and_rules_mtime_cache(tmp_path: Path) -> None:
    """Verifica has_children con scandir (ignorando .venv), find_matching_file y cache de AGENTS.md."""
    from app.workspace import find_matching_file, list_directory_children, read_project_rules

    (tmp_path / "only_ignored").mkdir()
    (tmp_path / "only_ignored" / ".venv").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "widget.tsx").write_text("export const W = 1;\n", encoding="utf-8")

    children = list_directory_children(tmp_path, ".")
    by_name = {c["name"]: c for c in children}
    assert by_name["only_ignored"]["has_children"] is False
    assert by_name["src"]["has_children"] is True
    assert find_matching_file(tmp_path, "widget.tsx") == "src/widget.tsx"

    agents = tmp_path / "AGENTS.md"
    assert read_project_rules(tmp_path) == ""
    agents.write_text("Regla v1", encoding="utf-8")
    assert read_project_rules(tmp_path) == "Regla v1"
    agents.write_text("Regla v2 actualizada", encoding="utf-8")
    assert read_project_rules(tmp_path) == "Regla v2 actualizada"


def test_execute_powershell_streams_output_live(tmp_path: Path) -> None:
    """execute_powershell_command debe entregar fragmentos por on_output conforme aparecen."""
    from app.tools import execute_powershell_command

    streamed: list[tuple[str, str]] = []
    code, out, _err = execute_powershell_command(
        tmp_path,
        ".",
        "Write-Output 'LINE_ONE'; Start-Sleep -Milliseconds 350; Write-Output 'LINE_TWO'",
        timeout_s=10,
        on_output=lambda s, chunk: streamed.append((s, chunk)),
    )
    assert code == 0
    assert "LINE_ONE" in out and "LINE_TWO" in out
    combined = "".join(c for s, c in streamed if s == "stdout")
    assert "LINE_ONE" in combined and "LINE_TWO" in combined
    assert len(streamed) >= 2


def test_syntax_warning_and_git_internal_guard(tmp_path: Path) -> None:
    """Verifica syntax_warning tras editar .py/.json y bloqueo de escrituras dentro de .git."""
    _ws, st, proj, sess, ap, events, _ex = make_executor(tmp_path)
    from app.tools import ToolExecutor

    async def _collect(lst: list[dict], ev: dict) -> None:
        lst.append(ev)

    ex_auto = ToolExecutor(
        project_root=tmp_path,
        project_id=proj["id"],
        session_id=sess["id"],
        storage=st,
        approvals=ap,
        emit_event=lambda ev: _collect(events, ev),
        diff_policy="auto",
    )

    bad_py = json.loads(
        asyncio.run(ex_auto.execute("write_file", {"path": "broken.py", "content": "def f(:\n    pass\n"}))
    )
    assert bad_py["ok"] is True
    assert "Error de sintaxis Python" in bad_py["syntax_warning"]

    good_py = json.loads(
        asyncio.run(ex_auto.execute("write_file", {"path": "ok.py", "content": "def f():\n    return 1\n"}))
    )
    assert good_py["ok"] is True
    assert "syntax_warning" not in good_py

    bad_json = json.loads(
        asyncio.run(ex_auto.execute("write_file", {"path": "cfg.json", "content": "{bad"}))
    )
    assert "JSON invalido" in bad_json["syntax_warning"]

    (tmp_path / ".git").mkdir()
    git_block = json.loads(
        asyncio.run(ex_auto.execute("write_file", {"path": ".git/config", "content": "hack"}))
    )
    assert git_block["ok"] is False
    assert ".git" in git_block["error"]


async def test_ask_question_tool_resolves_and_cancels(tmp_path: Path) -> None:
    """Verifica pausa interactiva de ask_question, resolucion con respuestas y cancelacion."""
    _ws, st, proj, sess, ap, events, _ex = make_executor(tmp_path)
    from app.tools import ToolExecutor

    ex_plan = ToolExecutor(
        project_root=tmp_path,
        project_id=proj["id"],
        session_id=sess["id"],
        storage=st,
        approvals=ap,
        emit_event=lambda ev: _collect(events, ev),
        mode="plan",
    )

    async def _collect(lst: list[dict], ev: dict) -> None:
        lst.append(ev)

    args = {
        "questions": [
            {
                "question": "Como prefieres validar el campo?",
                "options": ["(Recomendada) Estricto", "Flexible"],
                "is_multi_select": False,
            }
        ]
    }
    task = asyncio.create_task(ex_plan.execute("ask_question", args))
    await asyncio.sleep(0.02)

    req_ev = next((e for e in events if e.get("type") == "user_question_required"), None)
    assert req_ev is not None
    q_id = req_ev["question"]["id"]
    assert len(req_ev["question"]["questions"]) == 1

    ok = ap.resolve_question(
        q_id,
        {
            "cancelled": False,
            "answers": [
                {
                    "question": "Como prefieres validar el campo?",
                    "selected": ["(Recomendada) Estricto"],
                    "custom_text": "",
                }
            ],
        },
    )
    assert ok is True

    res = json.loads(await task)
    assert res["ok"] is True
    assert res["answers"][0]["selected"] == ["(Recomendada) Estricto"]
    assert any(e.get("type") == "user_question_resolved" and e.get("question_id") == q_id for e in events)

    # Cancelacion via cancel_all debe desbloquear limpiamente
    events.clear()
    task_cancel = asyncio.create_task(ex_plan.execute("ask_question", args))
    await asyncio.sleep(0.02)
    ap.cancel_all()
    res_cancel = json.loads(await task_cancel)
    assert res_cancel["ok"] is False
    assert res_cancel["cancelled"] is True


def test_tools_preserve_lf_and_crlf_line_endings(tmp_path: Path) -> None:
    """Verifica preservacion exacta de saltos LF y CRLF en Windows."""
    _ws, st, proj, sess, ap, events, _ex = make_executor(tmp_path)
    from app.tools import ToolExecutor

    async def _collect(lst: list[dict], ev: dict) -> None:
        lst.append(ev)

    ex_auto = ToolExecutor(
        project_root=tmp_path,
        project_id=proj["id"],
        session_id=sess["id"],
        storage=st,
        approvals=ap,
        emit_event=lambda ev: _collect(events, ev),
        diff_policy="auto",
    )

    lf_file = tmp_path / "unix.ts"
    lf_file.write_bytes(b"const a = 1;\nconst b = 2;\n")
    r1 = json.loads(
        asyncio.run(
            ex_auto.execute(
                "edit_file",
                {"path": "unix.ts", "target": "const b = 2;\n", "replacement": "const b = 99;\n"},
            )
        )
    )
    assert r1["ok"] is True
    raw_lf = lf_file.read_bytes()
    assert b"\r\n" not in raw_lf
    assert raw_lf == b"const a = 1;\nconst b = 99;\n"

    crlf_file = tmp_path / "win.ps1"
    crlf_file.write_bytes(b"$a = 1\r\n$b = 2\r\n")
    r2 = json.loads(
        asyncio.run(
            ex_auto.execute(
                "edit_file",
                {"path": "win.ps1", "target": "$a = 1\n$b = 2\n", "replacement": "$a = 1\n$b = 3\n"},
            )
        )
    )
    assert r2["ok"] is True
    assert crlf_file.read_bytes() == b"$a = 1\r\n$b = 3\r\n"


def test_read_file_rejects_binary_and_listing_reports_truncated(tmp_path: Path) -> None:
    """Verifica rechazo de binarios en read_file y flag truncated en list_dir/find_files."""
    ws, _st, _proj, _sess, _ap, _events, ex = make_executor(tmp_path)

    (ws / "img.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02")
    res_bin = json.loads(asyncio.run(ex.execute("read_file", {"path": "img.bin"})))
    assert res_bin["ok"] is False
    assert "binario" in res_bin["error"]

    many_dir = ws / "many"
    many_dir.mkdir()
    for i in range(205):
        (many_dir / f"f_{i:03d}.txt").write_text("x", encoding="utf-8")

    listed = json.loads(asyncio.run(ex.execute("list_dir", {"path": "many"})))
    assert listed["ok"] is True
    assert len(listed["entries"]) == 200
    assert listed["truncated"] is True

    found = json.loads(asyncio.run(ex.execute("find_files", {"pattern": "*.txt", "path": "many"})))
    assert found["ok"] is True
    assert found["count"] == 200
    assert found["truncated"] is True


def test_grep_filters_edit_hint_and_reversible_delete_file(tmp_path: Path) -> None:
    """Verifica filtros en grep_search, pista en edit_file y delete_file reversible."""
    _ws, st, proj, sess, ap, events, _ex = make_executor(tmp_path)
    from app.tools import ToolExecutor, revert_diff_on_disk

    async def _collect(lst: list[dict], ev: dict) -> None:
        lst.append(ev)

    ex_auto = ToolExecutor(
        project_root=tmp_path,
        project_id=proj["id"],
        session_id=sess["id"],
        storage=st,
        approvals=ap,
        emit_event=lambda ev: _collect(events, ev),
        diff_policy="auto",
    )

    py_file = tmp_path / "mod.py"
    py_file.write_bytes(b"def demo():\n    call_fn(arg)\n")
    (tmp_path / "notes.txt").write_text("CALL_FN(arg)\n", encoding="utf-8")

    g_res = json.loads(
        asyncio.run(
            ex_auto.execute(
                "grep_search",
                {"query": "CALL_FN(arg)", "glob": "*.py", "case_sensitive": False, "fixed_strings": True},
            )
        )
    )
    assert g_res["ok"] is True
    assert g_res["matches"] == 1
    assert "mod.py:2:" in g_res["output"]

    bad_edit = json.loads(
        asyncio.run(
            ex_auto.execute(
                "edit_file",
                {"path": "mod.py", "target": "call_fn(arg)  # typo", "replacement": "x"},
            )
        )
    )
    assert bad_edit["ok"] is False
    assert "L2" in bad_edit["error"]

    del_res = json.loads(asyncio.run(ex_auto.execute("delete_file", {"path": "mod.py"})))
    assert del_res["ok"] is True
    assert del_res["deleted"] is True
    assert not py_file.exists()

    revert_diff_on_disk(st, tmp_path, del_res["diff_id"])
    assert py_file.exists()
    assert py_file.read_bytes() == b"def demo():\n    call_fn(arg)\n"


def test_qwen4_artifacts_visible_and_openable(tmp_path: Path) -> None:
    """Verifica visibilidad de .qwen4/artifacts en arbol/listado y resolucion desde SQLite."""
    from app.workspace import find_matching_file, list_all_files, list_directory_children

    ws, st, proj, sess, _ap, _events, _ex = make_executor(tmp_path)
    art_dir = ws / ".qwen4" / "artifacts"
    art_dir.mkdir(parents=True, exist_ok=True)
    (art_dir / "plan.md").write_text("# Plan\nPaso 1\n", encoding="utf-8")

    root_entries = list_directory_children(ws, ".")
    assert any(e["name"] == ".qwen4" and e["is_dir"] for e in root_entries)
    assert ".qwen4/artifacts/plan.md" in list_all_files(ws)
    assert find_matching_file(ws, ".qwen4/artifacts/plan.md") == ".qwen4/artifacts/plan.md"
    assert find_matching_file(ws, "plan.md") == ".qwen4/artifacts/plan.md"

    st.save_artifact(
        session_id=sess["id"],
        project_id=proj["id"],
        filename="solo_db.md",
        title="Solo DB",
        content="# Guardado en SQLite",
    )
    found_art = st.find_artifact_by_filename(proj["id"], ".qwen4/artifacts/solo_db.md")
    assert found_art is not None
    assert found_art["content"] == "# Guardado en SQLite"


def test_pty_bridge_session_and_shell_resolution(tmp_path: Path) -> None:
    """Verifica resolucion de shell, ciclo de vida ConPTY real y redimensionado."""
    import time
    from app.pty_bridge import PtySession, _resolve_shell_cmd

    ps_cmd = _resolve_shell_cmd("powershell")
    assert len(ps_cmd) >= 1 and "powershell" in ps_cmd[0].lower()
    cmd_exe = _resolve_shell_cmd("cmd")
    assert len(cmd_exe) == 1 and "cmd" in cmd_exe[0].lower()

    session = PtySession(shell="cmd", cwd=str(tmp_path), cols=100, rows=28)
    session.start()
    try:
        session.resize(110, 32)
        session.write_input("echo PTY_TEST_OK\r\n")
        collected = ""
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and "PTY_TEST_OK" not in collected:
            chunk = session.read_chunk()
            if chunk:
                collected += chunk
            else:
                time.sleep(0.05)
        assert "PTY_TEST_OK" in collected
    finally:
        session.stop()


def test_smart_command_guard_and_policies(tmp_path: Path) -> None:
    """Verifica clasificador de riesgo estilo Antigravity, prefijos permitidos y limites de proyecto."""
    from app.command_guard import classify_command, should_auto_approve

    ws = tmp_path / "proj"
    ws.mkdir()

    # 1. Comandos de verificacion y compilacion encadenados dentro del proyecto
    c_tsc = classify_command("Set-Location frontend; npx tsc --noEmit", ws, ws)
    assert c_tsc.risk_level == "workspace_check"
    assert should_auto_approve(c_tsc, command_policy="smart") is True
    assert should_auto_approve(c_tsc, command_policy="strict") is False

    c_pipe = classify_command("Get-ChildItem | Select-Object Name", ws, ws)
    assert c_pipe.risk_level == "workspace_check"
    assert should_auto_approve(c_pipe, command_policy="smart") is True

    c_ff = classify_command("ffprobe -v quiet -show_streams clip.mp4", ws, ws)
    assert c_ff.risk_level == "workspace_check"
    assert should_auto_approve(c_ff, command_policy="smart") is True

    # 2. Destructivos: nunca auto-aprobados en strict/smart; en Turbo (workspace_auto) si corren sin pausa
    for bad_cmd in ("Remove-Item -Recurse src", "git reset --hard", "git push --force"):
        c_bad = classify_command(bad_cmd, ws, ws, allowed_prefixes=["Remove-Item", "git"])
        assert c_bad.risk_level == "destructive"
        assert c_bad.suggested_prefix is None
        assert should_auto_approve(c_bad, command_policy="strict") is False
        assert should_auto_approve(c_bad, command_policy="smart") is False
        assert should_auto_approve(c_bad, command_policy="workspace_auto") is True

    # 3. Fuera del proyecto: bloqueados en strict/smart; auto-aprobados en Turbo (workspace_auto)
    for ext_cmd in (
        r"Get-Content C:\Windows\win.ini",
        r'python -c "open(r\"C:\Windows\win.ini\").read()"',
    ):
        c_ext = classify_command(ext_cmd, ws, ws, allowed_prefixes=["Get-Content", "python"])
        assert c_ext.risk_level == "outside_project"
        assert c_ext.suggested_prefix is None
        assert should_auto_approve(c_ext, command_policy="strict") is False
        assert should_auto_approve(c_ext, command_policy="smart") is False
        assert should_auto_approve(c_ext, command_policy="workspace_auto") is True

    # 3b. La navegacion pura (cd / set-location / pushd) NO es outside_project:
    #     es un segmento seguro de solo-navegacion y se auto-aprueba en smart.
    for nav_cmd in (r"Set-Location ..\..", "cd ..", "cd frontend; npx tsc --noEmit; cd .."):
        c_nav = classify_command(nav_cmd, ws, ws)
        assert c_nav.risk_level != "outside_project"
        assert should_auto_approve(c_nav, command_policy="smart") is True

    # 4. Sensibles dentro del proyecto: bajo smart se auto-ejecutan (regla del usuario:
    #    todo lo de dentro del proyecto corre salvo lo verdaderamente peligroso).
    c_py = classify_command('python -X utf8 -c "print(123)"', ws, ws)
    assert c_py.risk_level == "sensitive"
    assert c_py.suggested_prefix == "python"
    assert should_auto_approve(c_py, command_policy="smart") is True
    assert should_auto_approve(c_py, command_policy="workspace_auto") is True
    # En strict si se pide confirmacion (solo readonly/allowlist se auto-ejecutan)
    assert should_auto_approve(c_py, command_policy="strict") is False

    c_py_allow = classify_command('python -X utf8 -c "print(123)"', ws, ws, allowed_prefixes=["python"])
    assert c_py_allow.risk_level == "allowlisted"
    assert should_auto_approve(c_py_allow, command_policy="smart") is True


def test_protected_process_kill_shield_and_url_not_outside(tmp_path: Path) -> None:
    """Verifica escudo contra cierre del backend/LLM y evita falso positivo de URLs http:// en outside_project."""
    from app.command_guard import check_protected_process_kill, classify_command

    ws = tmp_path / "proj"
    ws.mkdir()

    # 1. PID del propio backend o protegido (unico o en lista separada por comas / array) -> bloqueado inmediatamente
    my_pid = os.getpid()
    block_self = check_protected_process_kill(f"Get-Content a.log; Stop-Process -Id {my_pid} -Force")
    assert block_self is not None and str(my_pid) in block_self
    block_comma = check_protected_process_kill(f"Stop-Process -Id 21540,{my_pid} -Force")
    assert block_comma is not None and str(my_pid) in block_comma
    block_arr = check_protected_process_kill(f"Stop-Process -Id @(21540, {my_pid}) -Force")
    assert block_arr is not None and str(my_pid) in block_arr

    # 2. Nombre generico python / llama-server o pipe Get-Process | Stop-Process sin CommandLine -> bloqueado
    assert check_protected_process_kill("Stop-Process -Name python -Force") is not None
    assert check_protected_process_kill("taskkill /IM python.exe /F") is not None
    assert check_protected_process_kill("Get-Process python | Stop-Process -Force") is not None

    # 3. PID ajeno no protegido -> permitido para flujo de aprobacion normal (no bloqueado por escudo)
    assert check_protected_process_kill("Stop-Process -Id 99999991 -Force", protected_pids={my_pid}) is None

    # 4. URL localhost http://127.0.0.1:8188 NO debe marcarse como ruta de disco fuera del proyecto
    c_url = classify_command("(Invoke-RestMethod http://127.0.0.1:8188/queue).queue_running.Count", ws, ws)
    assert c_url.risk_level == "sensitive"
    assert "p://" not in c_url.reason


def test_file_outline_and_large_write_file_guard(tmp_path: Path) -> None:
    """file_outline extrae simbolos con lineas y write_file protege archivos existentes grandes (>200 lineas)."""
    ws, st, proj, sess, ap, events, _ex = make_executor(tmp_path)
    from app.tools import ToolExecutor

    async def _collect(lst: list[dict], ev: dict) -> None:
        lst.append(ev)

    ex_auto = ToolExecutor(
        project_root=ws,
        project_id=proj["id"],
        session_id=sess["id"],
        storage=st,
        approvals=ap,
        emit_event=lambda ev: _collect(events, ev),
        diff_policy="auto",
    )

    py_src = "\n".join(
        [
            "class Service:",
            "    async def run(self):",
            "        return 1",
            "",
            "def helper():",
            "    return 2",
        ]
    )
    (ws / "service.py").write_text(py_src + "\n", encoding="utf-8")

    tsx_src = "\n".join(
        [
            "export interface Props { title: string }",
            "export const HeroSection = memo(function HeroSection() {",
            "  return <div />;",
            "});",
        ]
    )
    (ws / "Hero.tsx").write_text(tsx_src + "\n", encoding="utf-8")

    big_lines = "\n".join(f"line_{i} = {i}" for i in range(1, 240))
    (ws / "large_mod.py").write_text(big_lines + "\n", encoding="utf-8")

    out_py = json.loads(asyncio.run(ex_auto.execute("file_outline", {"path": "service.py"})))
    assert out_py["ok"] is True
    assert "class Service" in out_py["outline"]
    assert "async def Service.run(self)" in out_py["outline"]
    assert "def helper()" in out_py["outline"]

    out_tsx = json.loads(asyncio.run(ex_auto.execute("file_outline", {"path": "Hero.tsx"})))
    assert out_tsx["ok"] is True
    assert "L1: export interface Props" in out_tsx["outline"]
    assert "L2: export const HeroSection" in out_tsx["outline"]

    blocked = json.loads(
        asyncio.run(ex_auto.execute("write_file", {"path": "large_mod.py", "content": "solo = 1\n"}))
    )
    assert blocked["ok"] is False
    assert "edit_file" in blocked["error"]
    assert (ws / "large_mod.py").read_text(encoding="utf-8").count("\n") >= 239

    allowed_small = json.loads(
        asyncio.run(ex_auto.execute("write_file", {"path": "Hero.tsx", "content": "export const A = 1;\n"}))
    )
    assert allowed_small["ok"] is True


async def test_approval_manager_cancel_session_isolated_and_compact_large_diff(tmp_path: Path) -> None:
    """cancel_session solo cancela futures de su sesion y _apply_or_ask_diff compacta diffs largos al LLM."""
    from app.approvals import ApprovalManager

    ap = ApprovalManager()
    t1 = asyncio.create_task(ap.wait_for_command("c1", timeout_s=10.0, session_id="s1"))
    t2 = asyncio.create_task(ap.wait_for_command("c2", timeout_s=10.0, session_id="s2"))
    await asyncio.sleep(0.02)

    ap.cancel_session("s1")
    assert await t1 is False
    assert ap.resolve_command("c2", True) is True
    assert await t2 is True

    ws, st, proj, sess, _ap2, _ev, _ex = make_executor(tmp_path, diff_policy="auto")
    big_new = "\n".join(f"const row_{i} = 'valor_{i}_relleno';" for i in range(1, 90)) + "\n"
    res = json.loads(await _ex.execute("write_file", {"path": "many_lines.ts", "content": big_new}))
    assert res["ok"] is True
    assert "diff" not in res
    assert "diff_summary" in res
    # El diff completo sigue guardado en SQLite para el UI
    stored_diffs = st.list_diffs(sess["id"])
    assert len(stored_diffs) == 1
    assert "row_80" in stored_diffs[0]["diff_text"]


def test_check_syntax_light_detects_undefined_python_names_without_false_positives(tmp_path: Path) -> None:
    """Detecta NameError por imports faltantes en edit_file/write_file sin falsos positivos en closures/anotaciones."""
    from app.tools import ToolExecutor
    from app.tools_diff import _check_syntax_light

    valid_code = (
        "from __future__ import annotations\n"
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from some_pkg import HeavyType\n"
        "\n"
        "CONST = 10\n"
        "class Box:\n"
        "    val: HeavyType | None = None\n"
        "    def run(self, items: list[int]) -> list[int]:\n"
        "        outer = CONST\n"
        "        def inner(x: int) -> int:\n"
        "            return x + outer\n"
        "        return [inner(i) for i in items if (j := i + 1) > 0 and j]\n"
    )
    assert _check_syntax_light("valid.py", valid_code) is None

    broken_code = (
        "def check_step(words):\n"
        "    return set(words).issubset(_AUTO_SIMPLE_CONTINUATIONS)\n"
    )
    warn = _check_syntax_light("broken.py", broken_code)
    assert warn is not None
    assert "_AUTO_SIMPLE_CONTINUATIONS" in warn
    assert "NameError" in warn

    # Verificar que edit_file propaga syntax_warning inmediatamente al LLM
    _ws, st, proj, sess, ap, events, _ex = make_executor(tmp_path)

    async def _collect(lst: list[dict], ev: dict) -> None:
        lst.append(ev)

    ex_auto = ToolExecutor(
        project_root=tmp_path,
        project_id=proj["id"],
        session_id=sess["id"],
        storage=st,
        approvals=ap,
        emit_event=lambda ev: _collect(events, ev),
        diff_policy="auto",
    )
    (tmp_path / "mod.py").write_text("ALLOWED = {'a'}\ndef f(x):\n    return x in ALLOWED\n", encoding="utf-8")
    res = json.loads(
        asyncio.run(
            ex_auto.execute(
                "edit_file",
                {"path": "mod.py", "target": "ALLOWED = {'a'}\n", "replacement": ""},
            )
        )
    )
    assert res["ok"] is True
    assert "syntax_warning" in res
    assert "ALLOWED" in res["syntax_warning"]


def test_multilanguage_syntax_light_checks_py_imports_ts_css_ps1_html(tmp_path: Path) -> None:
    """Valida deteccion ligera de imports locales Python rotos y errores sintacticos en TS/JSX, CSS, PS1 y HTML."""
    from app.tools_diff import _check_syntax_light

    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "helper.py").write_text("VALID_CONST = 42\ndef run_ok():\n    return 1\n", encoding="utf-8")

    # Python: import relativo valido vs simbolo inexistente vs modulo inexistente
    assert _check_syntax_light("pkg/main.py", "from .helper import VALID_CONST\nx = VALID_CONST\n", tmp_path) is None
    warn_sym = _check_syntax_light("pkg/main.py", "from .helper import MISSING_SYM\nx = MISSING_SYM\n", tmp_path)
    assert warn_sym is not None and "MISSING_SYM" in warn_sym
    warn_mod = _check_syntax_light("pkg/main.py", "from .ghost_mod import foo\nx = foo\n", tmp_path)
    assert warn_mod is not None and ".ghost_mod" in warn_mod

    # TypeScript / TSX: valido (con JSX, template literal y regex) vs llave sin cerrar vs template sin cerrar
    valid_tsx = (
        "export function Card({ name }: { name: string }) {\n"
        "  const rx = /foo\\/[0-9]+/gi;\n"
        "  const msg = `Hola ${name.toUpperCase()}`;\n"
        "  return <div className='box'>{rx.test(msg) ? msg : 'ok'}</div>;\n"
        "}\n"
    )
    assert _check_syntax_light("src/Card.tsx", valid_tsx) is None
    bad_ts = "export function broken(x: number) {\n  if (x > 0) {\n    return x;\n}\n"
    warn_ts = _check_syntax_light("src/broken.ts", bad_ts)
    assert warn_ts is not None and "sin cerrar" in warn_ts
    bad_tpl = "const s = `hola ${name;\n"
    assert _check_syntax_light("src/tpl.ts", bad_tpl) is not None

    # CSS: valido vs llave sin cerrar vs comentario sin cerrar
    assert _check_syntax_light("styles.css", ".a { color: red; /* ok */ }\n") is None
    assert _check_syntax_light("styles.css", ".a { color: red;\n") is not None
    assert _check_syntax_light("styles.css", "/* sin cierre\n.a { color: red; }\n") is not None

    # PowerShell: valido (con here-string y escape backtick) vs bloque/comentario sin cerrar
    valid_ps1 = (
        "<# bloque ok #>\n"
        "$txt = @'\n"
        "linea con { no importa dentro de here-string\n"
        "'@\n"
        "if ($true) { Write-Host \"hola `\"mundo`\"\" }\n"
    )
    assert _check_syntax_light("scripts/ok.ps1", valid_ps1) is None
    assert _check_syntax_light("scripts/bad.ps1", "if ($true) {\n  Write-Host 'falta cierre'\n") is not None
    assert _check_syntax_light("scripts/bad2.ps1", "<# sin cierre\nWrite-Host 'x'\n") is not None

    # HTML: valido vs <script> sin cerrar vs comentario sin cerrar
    assert _check_syntax_light("index.html", "<!doctype html><html><body><script>console.log(1)</script></body></html>") is None
    assert _check_syntax_light("index.html", "<html><body><script>console.log(1)</body></html>") is not None
    assert _check_syntax_light("index.html", "<html><!-- sin cierre <body></body></html>") is not None


def test_edit_file_flexible_indentation_and_ambiguous_guard(tmp_path: Path) -> None:
    """edit_file tolera espacios finales y desplazamiento uniforme de indentacion (match unico), pero rechaza bloques ambiguos."""
    _ws, st, proj, sess, _ap, events, _ex = make_executor(tmp_path)
    from app.tools import ToolExecutor

    async def _collect(lst: list[dict], ev: dict) -> None:
        lst.append(ev)

    ex = ToolExecutor(
        project_root=tmp_path,
        project_id=proj["id"],
        session_id=sess["id"],
        storage=st,
        approvals=_ap,
        emit_event=lambda ev: _collect(events, ev),
        diff_policy="auto",
    )

    sample = (
        "class Worker:\n"
        "    def run(self):\n"
        "        if True:   \n"
        "            val = 1\n"
        "            return val\n"
        "\n"
        "def dup():\n"
        "    x = 10\n"
        "    x = 10\n"
    )
    (tmp_path / "worker.py").write_text(sample, encoding="utf-8")

    # 1) Bloque enviado con 4 espacios menos de indentacion (y sin trailing spaces) -> debe coincidir y re-indentar a 8/12 espacios
    res = json.loads(
        asyncio.run(
            ex.execute(
                "edit_file",
                {
                    "path": "worker.py",
                    "target": "    if True:\n        val = 1\n        return val",
                    "replacement": "    if True:\n        val = 99\n        return val",
                },
            )
        )
    )
    assert res["ok"] is True
    updated = (tmp_path / "worker.py").read_text(encoding="utf-8")
    assert "        if True:\n            val = 99\n            return val\n" in updated

    # 2) Bloque duplicado (ambiguo) -> NO debe adivinar
    amb = json.loads(
        asyncio.run(
            ex.execute(
                "edit_file",
                {"path": "worker.py", "target": "x = 10", "replacement": "x = 20"},
            )
        )
    )
    assert amb["ok"] is False


def test_file_outline_includes_exact_python_and_ts_signatures(tmp_path: Path) -> None:
    """file_outline incluye firmas exactas (parametros, defaults, retorno y herencia) en Python y TS/TSX."""
    from app.tools_diff import extract_file_outline_sync

    py_src = (
        "class Base:\n    pass\n\n"
        "class Service(Base):\n"
        "    async def compute(self, x: int, *, label: str = 'ok') -> dict[str, int]:\n"
        "        return {label: x}\n"
    )
    (tmp_path / "svc.py").write_text(py_src, encoding="utf-8")
    py_out = extract_file_outline_sync(tmp_path, "svc.py")
    assert py_out["ok"] is True
    assert "class Service(Base)" in py_out["outline"]
    assert "async def Service.compute(self, x: int, *, label: str='ok') -> dict[str, int]" in py_out["outline"]

    ts_src = (
        "export async function fetchSession(\n"
        "  sessionId: string,\n"
        "  includeDiffs: boolean = false,\n"
        "): Promise<void> {\n"
        "  return;\n"
        "}\n"
    )
    (tmp_path / "api.ts").write_text(ts_src, encoding="utf-8")
    ts_out = extract_file_outline_sync(tmp_path, "api.ts")
    assert ts_out["ok"] is True
    assert "sessionId: string" in ts_out["outline"]
    assert "includeDiffs: boolean = false" in ts_out["outline"]


def test_render_preview_target_validation_and_attachment_creation(tmp_path: Path, monkeypatch) -> None:
    """render_preview bloquea URLs externas, acepta HTML local/localhost y guarda captura como adjunto visual."""
    from io import BytesIO
    from PIL import Image
    from app import tools_preview
    from app.workspace import WorkspaceSecurityError

    _ws, st, proj, _sess, _ap, _events, _ex = make_executor(tmp_path)
    (tmp_path / "landing.html").write_text("<html><body><h1>Hola</h1></body></html>", encoding="utf-8")

    # Bloqueo de dominios externos
    try:
        tools_preview._resolve_preview_target(tmp_path, "https://example.com")
        assert False, "Debio bloquear URL externa"
    except WorkspaceSecurityError:
        pass

    # Localhost permitido
    url, label = tools_preview._resolve_preview_target(tmp_path, "http://127.0.0.1:5173/")
    assert url == "http://127.0.0.1:5173/" and label == "http://127.0.0.1:5173/"

    # Captura simulada -> verifica procesamiento multimodal y guardado como attachment_id
    def fake_pw_capture(url: str, out_png: Path, **kwargs):
        buf = BytesIO()
        Image.new("RGB", (640, 480), color=(30, 60, 120)).save(buf, format="PNG")
        out_png.write_bytes(buf.getvalue())
        return {"engine": "playwright", "doc_height": 480, "console_errors": ["[error] boom"], "failed_requests": []}

    monkeypatch.setattr(tools_preview, "_capture_with_playwright", fake_pw_capture)
    res = tools_preview.render_preview_sync(
        project_root=tmp_path,
        storage=st,
        project_id=proj["id"],
        target="landing.html",
        viewport="1280x720",
    )
    assert res["ok"] is True
    assert res["attachment_id"]
    assert res["engine"] == "playwright"
    assert res["viewport"] == "1280x720"
    assert res["console_errors"] == ["[error] boom"]
    assert st.get_attachment(res["attachment_id"]) is not None




def test_present_preview_validates_files_and_emits_gallery_event(tmp_path: Path) -> None:
    """present_preview valida HTML/SVG en el workspace, rechaza rutas invalidas y emite preview_ready."""
    ws, _st, _proj, _sess, _ap, events, ex = make_executor(tmp_path)
    designs = ws / "disenos"
    designs.mkdir(parents=True, exist_ok=True)
    (designs / "opcion1.html").write_text("<!doctype html><html><body><h1>Minimal</h1></body></html>", encoding="utf-8")
    (designs / "logo.svg").write_text("<svg viewBox='0 0 10 10'><circle cx='5' cy='5' r='4'/></svg>", encoding="utf-8")
    (designs / "notes.txt").write_text("no es html", encoding="utf-8")

    raw = asyncio.run(
        ex.execute(
            "present_preview",
            {
                "title": "Alternativas de diseño",
                "items": [
                    {"path": "disenos/opcion1.html", "title": "Minimalista", "description": "Limpio y editorial"},
                    {"path": "disenos/logo.svg", "title": "Logo SVG"},
                    {"path": "disenos/notes.txt", "title": "No soportado"},
                ],
                "active_index": 1,
            },
        )
    )
    res = json.loads(raw)
    assert res["ok"] is True
    assert res["count"] == 2
    assert len(res.get("warnings") or []) == 1
    gallery = res["preview_gallery"]
    assert gallery["title"] == "Alternativas de diseño"
    assert gallery["active_index"] == 1
    assert [it["kind"] for it in gallery["items"]] == ["html", "svg"]
    assert [it["path"] for it in gallery["items"]] == ["disenos/opcion1.html", "disenos/logo.svg"]

    preview_events = [ev for ev in events if ev.get("type") == "preview_ready"]
    assert len(preview_events) == 1
    assert preview_events[0]["preview_gallery"]["id"] == gallery["id"]

    # Rechazo de path traversal fuera del workspace
    bad = json.loads(
        asyncio.run(
            ex.execute("present_preview", {"items": [{"path": "../fuera.html"}]})
        )
    )
    assert bad["ok"] is False


def test_project_preview_endpoint_and_svg_as_text(tmp_path: Path) -> None:
    """GET /api/projects/{id}/preview/{path} sirve HTML/SVG inline y /file devuelve .svg como texto editable."""
    from fastapi.testclient import TestClient
    from app.config import Settings
    from app.main import create_app

    ws = tmp_path / "webproj"
    ws.mkdir()
    (ws / "index.html").write_text("<!doctype html><html><body>OK</body></html>", encoding="utf-8")
    (ws / "icon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")

    cfg = Settings(
        repo_root=tmp_path,
        llama_base_url="http://127.0.0.1:8080",
        db_path=tmp_path / "test.db",
        uploads_dir=tmp_path / "uploads",
        ctx_size=32768,
        compaction_threshold=0.75,
        max_iterations=25,
        default_image_max_px=1280,
        default_video_max_frames=8,
        command_timeout_s=20,
        profile={},
        ui_settings_path=tmp_path / "ui_settings.json",
    )
    app = create_app(settings=cfg)
    with TestClient(app) as client:
        r_proj = client.post("/api/projects", json={"root_path": str(ws)})
        assert r_proj.status_code == 200
        pid = r_proj.json()["id"]

        r_html = client.get(f"/api/projects/{pid}/preview/index.html")
        assert r_html.status_code == 200
        assert "text/html" in r_html.headers["content-type"]
        assert "OK" in r_html.text

        r_svg = client.get(f"/api/projects/{pid}/preview/icon.svg")
        assert r_svg.status_code == 200
        assert "image/svg+xml" in r_svg.headers["content-type"]

        r_file = client.get(f"/api/projects/{pid}/file", params={"path": "icon.svg"})
        assert r_file.status_code == 200
        assert r_file.json()["kind"] == "text"
        assert "<svg" in r_file.json()["content"]
