"""Tests unitarios del clasificador de riesgo de comandos (command_guard.py).

Cubren las rutas de decisión críticas de seguridad:
- normalización de ejecutables y división de segmentos de shell
- clasificación de riesgo (readonly, allowlist, destructivo, fuera de proyecto, global)
- sugerencia de prefijo para "Permitir siempre"
- bloqueo de cierre de procesos protegidos (backend/llama-server)
- política de auto-aprobación por modo (strict / smart / workspace_auto)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.command_guard import (
    CommandClassification,
    _normalize_exe_name,
    _split_shell_segments,
    check_protected_process_kill,
    classify_command,
    is_readonly_command,
    should_auto_approve,
    suggest_command_prefix,
)


@pytest.fixture()
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "proyecto"
    root.mkdir()
    return root


# ---------------------------------------------------------------------------
# _normalize_exe_name
# ---------------------------------------------------------------------------

def test_normalize_exe_name_paths_and_extensions():
    assert _normalize_exe_name(r"C:\Windows\System32\git.exe") == "git"
    assert _normalize_exe_name("python3.exe") == "python"
    assert _normalize_exe_name("py") == "python"
    assert _normalize_exe_name('"npx.cmd"') == "npx"
    assert _normalize_exe_name("rg.exe") == "rg"
    # .exe solo se normaliza para herramientas conocidas; el resto conserva el sufijo
    assert _normalize_exe_name("llama-server.exe") == "llama-server.exe"


# ---------------------------------------------------------------------------
# _split_shell_segments
# ---------------------------------------------------------------------------

def test_split_shell_segments_basic_chain():
    segments, meta = _split_shell_segments("git status; npm run build")
    texts = [seg for seg, _ in segments]
    assert texts == ["git status", "npm run build"]
    assert meta == []


def test_split_shell_segments_pipe_flags_rhs():
    segments, _ = _split_shell_segments("Get-ChildItem | Where-Object Name")
    assert len(segments) == 2
    assert segments[0][1] is False  # lhs
    assert segments[1][1] is True   # rhs de pipe


def test_split_shell_segments_detects_meta_flags():
    _, meta = _split_shell_segments("echo $(whoami)")
    assert "subexpr" in meta
    _, meta = _split_shell_segments("cmd1 & cmd2")
    assert "ampersand" in meta


def test_split_shell_segments_quoted_separators_not_split():
    segments, _ = _split_shell_segments("Write-Output 'a;b'")
    assert len(segments) == 1


# ---------------------------------------------------------------------------
# classify_command
# ---------------------------------------------------------------------------

def test_classify_empty_command_is_sensitive(project_root: Path):
    cls = classify_command("   ", project_root, project_root)
    assert cls.risk_level == "sensitive"


def test_classify_readonly_git_status(project_root: Path):
    cls = classify_command("git status", project_root, project_root)
    assert cls.risk_level == "safe_readonly"


def test_classify_pytest_is_safe_readonly(project_root: Path):
    cls = classify_command("python -m pytest -q", project_root, project_root)
    assert cls.risk_level == "safe_readonly"


def test_classify_outside_project(project_root: Path):
    # La detección exige un token de ruta explícita fuera de la raíz del proyecto
    cls = classify_command("dir C:\\Windows", project_root, project_root)
    assert cls.risk_level == "outside_project"
    assert "fuera del proyecto" in cls.reason.lower()


def test_classify_registry_access_is_outside_project(project_root: Path):
    cls = classify_command("Get-Item HKLM:\\SOFTWARE", project_root, project_root)
    assert cls.risk_level == "outside_project"


def test_classify_complex_shell_operator_is_sensitive(project_root: Path):
    cls = classify_command("echo $(Get-Date)", project_root, project_root)
    assert cls.risk_level == "sensitive"
    assert "$()" in cls.reason or "complejo" in cls.reason.lower()


def test_classify_allowlisted_prefix_wins(project_root: Path):
    cls = classify_command(
        "npm run deploy",
        project_root,
        project_root,
        allowed_prefixes=["npm run"],
    )
    assert cls.risk_level == "allowlisted"


def test_classify_destructive_never_auto(project_root: Path):
    cls = classify_command("Remove-Item -Recurse -Force C:\\Windows", project_root, project_root)
    assert cls.risk_level in ("destructive", "outside_project", "sensitive")
    assert should_auto_approve(cls) is False


# ---------------------------------------------------------------------------
# suggest_command_prefix
# ---------------------------------------------------------------------------

def test_suggest_prefix_git_subcommand():
    assert suggest_command_prefix("git status --short") == "git status"


def test_suggest_prefix_none_for_system_destructive():
    # stop-process/shutdown/taskkill son destructivos de sistema: sin prefijo sugerido
    assert suggest_command_prefix("Stop-Process -Name notepad") is None
    assert suggest_command_prefix("shutdown /s /t 0") is None


def test_suggest_prefix_file_destructive_still_suggests():
    # remove-item es destructivo-de-archivo (regla git), no de-sistema
    assert suggest_command_prefix("Remove-Item -Recurse .") == "Remove-Item"


def test_suggest_prefix_skips_setup_only():
    assert suggest_command_prefix("cd backend; pytest -q") == "pytest -q" or suggest_command_prefix("cd backend; pytest -q") == "pytest"


# ---------------------------------------------------------------------------
# check_protected_process_kill
# ---------------------------------------------------------------------------

def test_kill_by_generic_name_is_blocked():
    reason = check_protected_process_kill("Stop-Process -Name python", protected_pids=set())
    assert reason is not None
    assert "python" in reason.lower()


def test_kill_by_name_taskkill_blocked():
    reason = check_protected_process_kill("taskkill /IM python.exe /F", protected_pids=set())
    assert reason is not None


def test_kill_explicit_protected_pid_blocked():
    reason = check_protected_process_kill("Stop-Process -Id 4242", protected_pids={4242})
    assert reason is not None
    assert "4242" in reason


def test_kill_unprotected_pid_allowed():
    reason = check_protected_process_kill("Stop-Process -Id 999999", protected_pids={4242})
    assert reason is None


def test_kill_non_kill_command_allowed():
    assert check_protected_process_kill("Get-Process python", protected_pids=set()) is None


# ---------------------------------------------------------------------------
# is_readonly_command / should_auto_approve
# ---------------------------------------------------------------------------

def test_is_readonly_command_simple():
    assert is_readonly_command("git status") is True


def test_is_readonly_command_with_meta_is_false():
    assert is_readonly_command("git status; Remove-Item x") is False


@pytest.mark.parametrize(
    ("risk", "policy", "expected"),
    [
        ("safe_readonly", "strict", True),
        ("allowlisted", "strict", True),
        ("workspace_check", "strict", False),
        ("destructive", "strict", False),
        ("destructive", "smart", False),
        ("outside_project", "smart", False),
        ("system_global", "smart", False),
        ("workspace_check", "smart", True),
        ("sensitive", "smart", True),
        ("destructive", "workspace_auto", True),
        ("outside_project", "workspace_auto", True),
        ("system_global", "workspace_auto", True),
        ("sensitive", "workspace_auto", True),
    ],
)
def test_should_auto_approve_matrix(risk, policy, expected):
    cls = CommandClassification(risk, "test")
    assert should_auto_approve(cls, command_policy=policy) is expected


def test_should_auto_approve_readonly_disabled():
    cls = CommandClassification("safe_readonly", "test")
    assert should_auto_approve(cls, command_policy="strict", auto_approve_readonly_cmds=False) is False
    assert should_auto_approve(CommandClassification("allowlisted", "t"), command_policy="strict", auto_approve_readonly_cmds=False) is True
    # En Turbo ("workspace_auto") siempre auto-aprueba incluso con auto_approve_readonly_cmds=False
    assert should_auto_approve(CommandClassification("outside_project", "t"), command_policy="workspace_auto", auto_approve_readonly_cmds=False) is True