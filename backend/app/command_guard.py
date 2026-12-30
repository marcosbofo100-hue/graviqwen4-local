"""Clasificador inteligente de riesgo para comandos PowerShell estilo Antigravity."""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass
import subprocess
from pathlib import Path
from typing import Literal

import psutil


CommandRiskLevel = Literal[
    "safe_readonly",
    "workspace_check",
    "allowlisted",
    "sensitive",
    "destructive",
    "outside_project",
    "system_global",
]
CommandPolicyMode = Literal["strict", "smart", "workspace_auto"]

SHELL_META_RE = re.compile(r"[;|&><`\r\n]|\$\(")

READONLY_COMMAND_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("git", "status"),
    ("git", "diff"),
    ("git", "log"),
    ("git", "branch"),
    ("git", "show"),
    ("pytest",),
    ("python", "--version"),
    ("rg",),
    ("get-childitem",),
    ("get-content",),
    ("select-string",),
    ("get-location",),
    ("dir",),
    ("ls",),
    ("pwd",),
)

_SAFE_READ_OR_CHECK_PREFIXES: tuple[tuple[str, ...], ...] = (
    *READONLY_COMMAND_PREFIXES,
    ("git", "rev-parse"),
    ("git", "ls-files"),
    ("git", "describe"),
    ("git", "remote", "-v"),
    ("python", "-v"),
    ("python", "-m", "pytest"),
    ("python", "-m", "unittest"),
    ("python", "-m", "py_compile"),
    ("python", "-m", "compileall"),
    ("python", "-m", "pip", "list"),
    ("python", "-m", "pip", "show"),
    ("python", "-m", "pip", "--version"),
    ("uv", "run", "pytest"),
    ("uv", "--version"),
    ("pytest.exe",),
    ("npx", "tsc"),
    ("npx", "vitest"),
    ("npx", "jest"),
    ("npx", "eslint"),
    ("tsc",),
    ("npm", "run", "build"),
    ("npm", "run", "test"),
    ("npm", "run", "lint"),
    ("npm", "run", "typecheck"),
    ("npm", "run", "check"),
    ("npm", "test"),
    ("npm", "-v"),
    ("npm", "--version"),
    ("pnpm", "test"),
    ("pnpm", "run", "build"),
    ("pnpm", "run", "test"),
    ("pnpm", "run", "lint"),
    ("pnpm", "exec", "tsc"),
    ("node", "-v"),
    ("node", "--version"),
    ("ruff", "check"),
    ("ruff", "format", "--check"),
    ("mypy",),
    ("flake8",),
    ("black", "--check"),
    ("cargo", "check"),
    ("cargo", "test"),
    ("go", "test"),
    ("go", "vet"),
    ("ffprobe",),
    ("ffmpeg", "-version"),
    ("get-item",),
    ("test-path",),
    ("measure-object",),
    ("where-object",),
    ("select-object",),
    ("sort-object",),
    ("format-table",),
    ("format-list",),
    ("out-string",),
    ("findstr",),
    ("where.exe",),
)

_SETUP_ONLY_CMDLETS = {
    "set-location",
    "cd",
    "push-location",
    "pop-location",
    "write-host",
    "write-output",
    "echo",
}

_PIPE_FILTER_CMDLETS = {
    "select-object",
    "select-string",
    "where-object",
    "sort-object",
    "measure-object",
    "format-table",
    "format-list",
    "out-string",
    "findstr",
}

# Destructivos DENTRO del proyecto: solo se auto-ejecutan si el archivo objetivo
# esta versionado con git (recuperable). Si no, piden confirmacion.
_DESTRUCTIVE_FILE_CMDLETS = {
    "rm",
    "rmdir",
    "rd",
    "del",
    "erase",
    "remove-item",
    "ri",
    "clear-content",
    "clc",
    "move-item",
    "mv",
    "mi",
    "rename-item",
    "rni",
    "copy-item",
    "cp",
    "ci",
}

# Cambios GLOBALES del sistema operativo: siempre requieren confirmacion,
# aunque el comando se ejecute desde la carpeta del proyecto.
_SYSTEM_GLOBAL_CMDLETS = {
    "set-service",
    "start-service",
    "stop-service",
    "restart-service",
    "new-service",
    "remove-service",
    "sc",
    "schtasks",
    "setx",
    "reg",
    "regedit",
    "regsvr32",
    "net",
    "icacls",
    "takeown",
    "shutdown",
    "restart-computer",
    "stop-computer",
    "format-volume",
    "diskpart",
    "bcdedit",
    "enable-computerrestore",
    "disable-computerrestore",
    "new-scheduledjob",
    "set-executionpolicy",
    "unblock-file",
    "unblock-webfile",
}

# Destructivos de sistema/procesos: nunca auto-ejecutar (ademas de la regla git).
_DESTRUCTIVE_CMDLETS = {
    "format-volume",
    "diskpart",
    "bcdedit",
    "reg",
    "regedit",
    "setx",
    "net",
    "sc",
    "schtasks",
    "icacls",
    "takeown",
    "shutdown",
    "restart-computer",
    "stop-process",
    "spps",
    "taskkill",
    "kill",
    "pkill",
    "tskill",
    "invoke-expression",
    "iex",
}

_SENSITIVE_WRITE_CMDLETS = {
    "set-content",
    "sc",
    "add-content",
    "ac",
    "out-file",
    "new-item",
    "ni",
    "move-item",
    "mv",
    "mi",
    "copy-item",
    "cp",
    "ci",
    "rename-item",
    "rni",
    "start-process",
    "saps",
    "set-itemproperty",
    "spp",
    "clear-itemproperty",
    "cip",
}

_NETWORK_OR_INSTALL_CMDS = {
    "curl",
    "curl.exe",
    "wget",
    "invoke-webrequest",
    "iwr",
    "invoke-restmethod",
    "irm",
    "ssh",
    "scp",
    "sftp",
    "docker",
    "gh",
    "msiexec",
    "choco",
    "winget",
    "servicecontrol",
}

_SAFE_SYSTEM_TOOL_DIRS = (
    "c:\\program files\\nodejs",
    "c:\\program files\\git",
    "c:\\windows\\system32\\windowspowershell",
)


@dataclass(frozen=True)
class CommandClassification:
    risk_level: CommandRiskLevel
    reason: str
    suggested_prefix: str | None = None


def _normalize_exe_name(token: str) -> str:
    clean = token.strip("\"'").replace("/", "\\").lower()
    if "\\" in clean:
        clean = clean.rsplit("\\", 1)[-1]
    if clean.endswith(".cmd") or clean.endswith(".bat"):
        clean = clean[:-4]
    if clean in {"python.exe", "python3.exe", "python3", "py.exe", "py"}:
        return "python"
    if clean in {"pytest.exe"}:
        return "pytest"
    if clean in {"rg.exe"}:
        return "rg"
    if clean in {"git.exe"}:
        return "git"
    if clean in {"ffprobe.exe"}:
        return "ffprobe"
    if clean in {"ffmpeg.exe"}:
        return "ffmpeg"
    if clean in {"node.exe"}:
        return "node"
    if clean in {"npm.exe"}:
        return "npm"
    if clean in {"npx.exe"}:
        return "npx"
    if clean in {"pnpm.exe"}:
        return "pnpm"
    if clean in {"uv.exe"}:
        return "uv"
    if clean in {"ruff.exe"}:
        return "ruff"
    if clean in {"mypy.exe"}:
        return "mypy"
    return clean


def _split_shell_segments(command: str) -> tuple[list[tuple[str, bool]], list[str]]:
    """Divide un comando PowerShell en segmentos [(texto, es_pipe_rhs)], detectando metacaracteres."""
    segments: list[tuple[str, bool]] = []
    meta_flags: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    is_pipe_rhs = False
    i = 0
    n = len(command)

    while i < n:
        ch = command[i]
        nxt = command[i + 1] if i + 1 < n else ""

        if in_double and ch == "`" and i + 1 < n:
            buf.append(ch)
            buf.append(nxt)
            i += 2
            continue

        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
            i += 1
            continue

        if ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
            i += 1
            continue

        if not in_single and not in_double:
            if ch == "$" and nxt == "(":
                meta_flags.append("subexpr")
            if ch in (";", "\r", "\n"):
                seg = "".join(buf).strip()
                if seg:
                    segments.append((seg, is_pipe_rhs))
                buf = []
                is_pipe_rhs = False
                i += 1
                continue
            if ch == "|" and nxt == "|":
                seg = "".join(buf).strip()
                if seg:
                    segments.append((seg, is_pipe_rhs))
                buf = []
                is_pipe_rhs = False
                i += 2
                continue
            if ch == "&" and nxt == "&":
                seg = "".join(buf).strip()
                if seg:
                    segments.append((seg, is_pipe_rhs))
                buf = []
                is_pipe_rhs = False
                i += 2
                continue
            if ch == "|":
                seg = "".join(buf).strip()
                if seg:
                    segments.append((seg, is_pipe_rhs))
                buf = []
                is_pipe_rhs = True
                i += 1
                continue
            if ch == "&" and not "".join(buf[-2:]).endswith("2>"):
                meta_flags.append("ampersand")
            if ch == ">" or (ch in ("1", "2") and nxt == ">"):
                rest = command[i : i + 6].lower().replace(" ", "")
                if rest.startswith("2>&1"):
                    buf.append("2>&1")
                    i += 4
                    continue
                if rest.startswith("2>$null"):
                    buf.append("2>$null")
                    i += 7
                    continue
                meta_flags.append("redirection")
            if ch == "`":
                meta_flags.append("backtick")

        buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        segments.append((tail, is_pipe_rhs))
    return segments, meta_flags


def _tokenize(text: str) -> list[str]:
    try:
        return shlex.split(text, posix=False)
    except ValueError:
        return text.split()


# Segmentos de navegacion pura: solo cambian el directorio de trabajo del shell,
# no leen ni escriben el sistema de archivos. Sus rutas (incluido "..") no
# implican acceso fuera del proyecto.
_CD_NAV_CMDLETS = {
    "cd",
    "chdir",
    "sl",
    "set-location",
    "push-location",
    "pop-location",
    "pushd",
    "popd",
}


def _segment_is_nav(seg: str) -> bool:
    """True si el segmento es navegacion pura (cd/pushd/popd y aliases)."""
    raw_tokens = _tokenize(seg)
    if not raw_tokens:
        return False
    return _normalize_exe_name(raw_tokens[0]) in _CD_NAV_CMDLETS


def _detect_outside_project(command: str, project_root: Path, cwd_path: Path) -> str | None:
    resolved_root = project_root.resolve()
    segments, _meta = _split_shell_segments(command)

    # Excluir segmentos de navegacion pura del escaneo de rutas: `cd ..` o
    # `cd C:\OtraCarpeta` no tocan archivos, solo mueven el cwd del shell.
    scan_command = command
    for seg, _ in segments:
        if _segment_is_nav(seg):
            scan_command = scan_command.replace(seg, " ")

    for seg, _ in segments:
        if _segment_is_nav(seg):
            continue
        raw_tokens = _tokenize(seg)
        for idx, raw_tok in enumerate(raw_tokens):
            tok = raw_tok.strip("\"'")
            if not tok:
                continue
            low = tok.lower()
            if low.startswith(("http://", "https://", "ws://", "wss://", "file://")):
                continue
            if any(drv in low for drv in ("hklm:", "hkcu:", "hkcr:", "registry::", "wsman:", "cert:")):
                return "Acceso al Registro de Windows / fuera del proyecto"
            if tok.startswith("\\\\"):
                return f"Ruta UNC fuera del proyecto: {tok}"
            if tok.startswith(("~/", "~\\")):
                return f"Ruta fuera del proyecto: {tok}"

            # Permitir ajuste de $env:PATH agregando carpetas de toolchain conocidas
            if "nodejs" in low and "$env:path" in command.lower():
                continue

            has_drive = bool(re.match(r"^[A-Za-z]:[\\/]", tok))
            has_parent = tok == ".." or tok.startswith(("../", "..\\")) or "/../" in tok or "\\..\\" in tok
            if has_drive or has_parent:
                if any(low.startswith(safe_dir) for safe_dir in _SAFE_SYSTEM_TOOL_DIRS) and idx == 0:
                    continue
                try:
                    candidate = Path(tok) if has_drive else (cwd_path / tok)
                    resolved_cand = candidate.resolve()
                    if not resolved_cand.is_relative_to(resolved_root):
                        return f"Ruta fuera del proyecto: {tok}"
                except OSError:
                    return f"Ruta fuera del proyecto: {tok}"

    # Escanear tambien rutas con unidad incrustadas en cadenas (ej. python -c "open('C:/...')"), ignorando URLs
    cmd_no_urls = re.sub(r"(?:https?|wss?|file)://[^\s\"';|&><`]+", " ", scan_command, flags=re.IGNORECASE)
    for m in re.finditer(r"(?<![A-Za-z0-9+.-])([A-Za-z]:[\\/][^\s\"';|&><`]+)", cmd_no_urls):
        raw_path = m.group(1).rstrip("),.;")
        low_path = raw_path.lower().replace("/", "\\")
        if any(low_path.startswith(safe_dir) for safe_dir in _SAFE_SYSTEM_TOOL_DIRS):
            continue
        try:
            if not Path(raw_path).resolve().is_relative_to(resolved_root):
                return f"Ruta fuera del proyecto: {raw_path}"
        except OSError:
            return f"Ruta fuera del proyecto: {raw_path}"

    return None


def _is_system_global_segment(norm_tokens: tuple[str, ...], raw_tokens: list[str]) -> str | None:
    """Detecta cambios globales del SO (servicios, programador de tareas, registro,
    apagado, instaladores globales) que afectan al sistema, no al proyecto."""
    if not norm_tokens:
        return None
    head = norm_tokens[0]
    if head in _SYSTEM_GLOBAL_CMDLETS:
        return f"Cambio global del sistema operativo: {raw_tokens[0]}"
    if head in {"npm", "pnpm", "yarn"} and "-g" in norm_tokens[1:]:
        return f"Instalacion global de paquetes ({head} -g)"
    if head in {"pip", "pip3"} and "--user" in norm_tokens[1:]:
        return "Instalacion global de paquetes (pip --user)"
    return None


def _is_destructive_segment(norm_tokens: tuple[str, ...], raw_tokens: list[str]) -> str | None:
    if not norm_tokens:
        return None
    head = norm_tokens[0]
    if head in _DESTRUCTIVE_CMDLETS:
        return f"Comando destructivo o de sistema: {raw_tokens[0]}"
    if head in _DESTRUCTIVE_FILE_CMDLETS:
        return f"Eliminacion o modificacion destructiva de archivos: {raw_tokens[0]}"
    if head == "git" and len(norm_tokens) >= 2:
        sub = norm_tokens[1]
        joined = " ".join(norm_tokens[1:])
        if sub == "reset" and ("--hard" in norm_tokens or "--merge" in norm_tokens):
            return "Comando Git destructivo: git reset"
        if sub == "clean" and any(flag.startswith("-") and "f" in flag for flag in norm_tokens[2:]):
            return "Comando Git destructivo: git clean"
        if sub == "push" and any(f in norm_tokens[2:] for f in ("-f", "--force", "--force-with-lease")):
            return "Comando Git destructivo: git push --force"
        if sub == "branch" and "-D" in raw_tokens:
            return "Comando Git destructivo: git branch -D"
        if sub in {"rebase", "filter-branch"} or "checkout --" in joined:
            return f"Comando Git sensible: git {sub}"
    if head in {"powershell", "powershell.exe", "pwsh", "pwsh.exe"}:
        if any(t.startswith("-enc") for t in norm_tokens[1:]):
            return "PowerShell con comando codificado (-EncodedCommand)"
    return None


def _is_sensitive_segment(norm_tokens: tuple[str, ...], raw_tokens: list[str]) -> str | None:
    if not norm_tokens:
        return None
    head = norm_tokens[0]
    if head in _SENSITIVE_WRITE_CMDLETS:
        # move-item/rename-item destructivos se reportan como destructivos (regla git)
        if head in _DESTRUCTIVE_FILE_CMDLETS:
            return None
        return f"Escritura o modificacion en shell ({raw_tokens[0]})"
    if head in _NETWORK_OR_INSTALL_CMDS:
        return f"Acceso de red o herramienta externa ({raw_tokens[0]})"
    if head == "git" and len(norm_tokens) >= 2:
        sub = norm_tokens[1]
        if sub in {"push", "pull", "fetch", "clone", "commit", "add", "merge", "stash", "tag", "restore", "checkout"}:
            return f"Operacion Git con cambios/red (git {sub})"
    if head == "python":
        if "-c" in norm_tokens[1:]:
            return "Ejecucion Python inline (-c)"
        if len(norm_tokens) >= 4 and norm_tokens[1] == "-m" and norm_tokens[2] == "pip" and norm_tokens[3] in {"install", "uninstall"}:
            return "Instalacion o desinstalacion de paquetes (pip)"
    if head in {"pip", "pip3"} and len(norm_tokens) >= 2 and norm_tokens[1] in {"install", "uninstall"}:
        return "Instalacion o desinstalacion de paquetes (pip)"
    if head in {"npm", "pnpm", "yarn", "uv"}:
        if len(norm_tokens) >= 2 and norm_tokens[1] in {"install", "i", "ci", "add", "remove", "uninstall", "update", "upgrade", "sync", "publish", "create", "dlx"}:
            return f"Instalacion o cambio de dependencias ({head} {norm_tokens[1]})"
        if head == "npm" and len(norm_tokens) >= 3 and norm_tokens[1] == "run" and norm_tokens[2] in {"dev", "start", "serve"}:
            return f"Ejecucion de script interactivo ({head} run {norm_tokens[2]})"
    if head == "node" and ("-e" in norm_tokens[1:] or "--eval" in norm_tokens[1:]):
        return "Ejecucion Node.js inline (-e)"
    return None


def _is_env_assignment_segment(seg: str) -> bool:
    return bool(re.match(r"^\$env:[A-Za-z_][A-Za-z0-9_]*\s*=\s*.+$", seg.strip()))


def _is_lastexitcode_check(seg: str) -> bool:
    low = seg.strip().lower()
    return "$lastexitcode" in low and (
        low.startswith(("write-host", "write-output", "echo", "if"))
        or re.match(r"^\$lastexitcode\b", low) is not None
    )


def _is_workspace_safe_segment(seg: str, is_pipe_rhs: bool, norm_tokens: tuple[str, ...]) -> bool:
    if _is_env_assignment_segment(seg) or _is_lastexitcode_check(seg):
        return True
    if not norm_tokens:
        return False
    head = norm_tokens[0]
    if is_pipe_rhs and head in _PIPE_FILTER_CMDLETS:
        return True
    if head in _SETUP_ONLY_CMDLETS:
        return True
    for prefix in _SAFE_READ_OR_CHECK_PREFIXES:
        if len(norm_tokens) >= len(prefix) and norm_tokens[: len(prefix)] == prefix:
            return True
    return False


def _extract_file_targets(seg: str, norm_tokens: tuple[str, ...]) -> list[str]:
    """Extrae rutas de archivo/carpeta mencionadas en un segmento destructivo."""
    targets: list[str] = []
    for tok in _tokenize(seg):
        clean = tok.strip("\"'")
        if not clean or clean.startswith("-"):
            continue
        if _normalize_exe_name(tok) == norm_tokens[0]:
            continue  # el propio ejecutable
        if re.match(r"^[A-Za-z]:[\\/]", clean) or clean.startswith("\\\\"):
            targets.append(clean)
        elif re.search(r"[\\/]", clean) or re.search(r"\.[A-Za-z0-9]{1,8}$", clean):
            targets.append(clean)
    return targets


def _is_tracked_by_git(project_root: Path, target: str) -> bool:
    """True si el objetivo esta versionado con git (recuperable), de modo que el
    destructivo puede auto-ejecutarse. Ante cualquier duda devuelve False."""
    try:
        rel = Path(target)
        if rel.is_absolute():
            rel = rel.resolve().relative_to(project_root.resolve())
        rel_str = rel.as_posix()
        proc = subprocess.run(
            ["git", "-C", str(project_root), "ls-files", "--error-unmatch", "--", rel_str],
            capture_output=True,
            timeout=5,
        )
        return proc.returncode == 0
    except Exception:
        return False


def classify_destructive_file_command(
    command: str,
    project_root: Path,
    cwd_path: Path,
    allowed_prefixes: list[str] | None = None,
) -> CommandClassification | None:
    """Regla git para destructivos DENTRO del proyecto: si todos los archivos
    objetivo estan versionados (recuperables), se auto-ejecutan; si no, piden
    confirmacion. Devuelve None si el comando no es destructivo de archivos."""
    stripped = (command or "").strip()
    if not stripped:
        return None
    if _detect_outside_project(stripped, project_root, cwd_path):
        return None  # fuera del proyecto: lo maneja classify_command
    segments, _ = _split_shell_segments(stripped)
    if not segments:
        return None
    if _matches_allowed_prefix(stripped, segments, allowed_prefixes):
        return None  # allowlist explicita del usuario tiene prioridad

    suggested = suggest_command_prefix(stripped)
    all_tracked = True
    found_target = False
    for seg, _ in segments:
        raw_tokens = _tokenize(seg)
        norm_tokens = tuple(_normalize_exe_name(tok) for tok in raw_tokens)
        if not norm_tokens or norm_tokens[0] not in _DESTRUCTIVE_FILE_CMDLETS:
            continue
        targets = _extract_file_targets(seg, norm_tokens)
        if not targets:
            all_tracked = False  # sin objetivos claros: confirmar
            continue
        for target in targets:
            found_target = True
            if not _is_tracked_by_git(project_root, target):
                all_tracked = False
    if not found_target:
        return None
    if all_tracked:
        return CommandClassification(
            "workspace_check",
            "Destructivo recuperable (archivos versionados con git)",
            suggested,
        )
    return CommandClassification(
        "destructive",
        "Eliminacion de archivos no versionados (no recuperables)",
        suggested,
    )


def suggest_command_prefix(command: str) -> str | None:
    """Extrae un prefijo corto representativo del comando principal para 'Permitir siempre'."""
    segments, _ = _split_shell_segments(command.strip())
    for seg, _is_rhs in segments:
        if _is_env_assignment_segment(seg) or _is_lastexitcode_check(seg):
            continue
        tokens = _tokenize(seg)
        if not tokens:
            continue
        first_norm = _normalize_exe_name(tokens[0])
        if first_norm in _SETUP_ONLY_CMDLETS:
            continue
        if first_norm in _DESTRUCTIVE_CMDLETS:
            return None
        first_raw = tokens[0].strip("\"'")
        if len(tokens) >= 2 and not tokens[1].startswith("-") and first_norm in {"git", "npm", "npx", "pnpm", "uv", "cargo", "go"}:
            second_raw = tokens[1].strip("\"'")
            return f"{first_raw} {second_raw}"
        return first_raw
    return None


def _matches_allowed_prefix(command: str, segments: list[tuple[str, bool]], allowed_prefixes: list[str] | None) -> bool:
    if not allowed_prefixes:
        return False
    normalized_prefixes = [p.strip().replace("/", "\\").lower() for p in allowed_prefixes if p and p.strip()]
    if not normalized_prefixes:
        return False

    candidates = [command.strip().replace("/", "\\").lower()]
    for seg, _ in segments:
        if _is_env_assignment_segment(seg) or _is_lastexitcode_check(seg):
            continue
        toks = _tokenize(seg)
        if toks and _normalize_exe_name(toks[0]) in _SETUP_ONLY_CMDLETS:
            continue
        candidates.append(seg.strip().replace("/", "\\").lower())

    for cand in candidates:
        for pref in normalized_prefixes:
            if cand == pref or cand.startswith(pref + " ") or cand.startswith(pref + "\t"):
                return True
    return False


def get_protected_pids() -> set[int]:
    """Devuelve PIDs criticos que el agente nunca debe cerrar (backend GraviQwen 4, padres Python/uvicorn y llama-server)."""
    protected: set[int] = {os.getpid()}
    try:
        cur = psutil.Process(os.getpid())
        for parent in cur.parents():
            pname = (parent.name() or "").lower()
            if any(k in pname for k in ("python", "uvicorn", "uv.exe", "uv")):
                protected.add(parent.pid)
    except (psutil.Error, OSError):
        pass

    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if "llama-server" in pname or "uvicorn" in pname:
                protected.add(int(proc.info["pid"]))
            elif "app.main:app" in cmd or "uvicorn" in cmd or "comfyui\\main.py" in cmd:
                protected.add(int(proc.info["pid"]))
        except (psutil.Error, OSError, TypeError, ValueError):
            continue
    return protected


_KILL_INTENT_RE = re.compile(
    r"\b(?:stop-process|spps|taskkill(?:\.exe)?|kill|pkill|tskill|os\.kill)\b|\bwmic\s+process\b[^\r\n;]*\bdelete\b",
    re.IGNORECASE,
)
_GENERIC_PROTECTED_NAMES_RE = re.compile(
    r"\b(?:python(?:\d+)?(?:\.exe)?|uvicorn(?:\.exe)?|llama-server(?:\.exe)?|node(?:\.exe)?)\b",
    re.IGNORECASE,
)


def check_protected_process_kill(
    command: str,
    protected_pids: set[int] | None = None,
) -> str | None:
    """Bloquea cualquier intento de cerrar procesos protegidos (backend/LLM) o matar python/node por nombre."""
    stripped = (command or "").strip()
    if not stripped or not _KILL_INTENT_RE.search(stripped):
        return None

    pids = protected_pids if protected_pids is not None else get_protected_pids()
    segments, _ = _split_shell_segments(stripped)

    # 1. Bloquear pipe directo tipo Get-Process python | Stop-Process (sin filtrar CommandLine)
    has_cmdline_filter = bool(re.search(r"win32_process|commandline", stripped, re.IGNORECASE))
    if "|" in stripped and _GENERIC_PROTECTED_NAMES_RE.search(stripped) and not has_cmdline_filter:
        return (
            "Bloqueado por seguridad: intentar cerrar procesos 'python'/'llama-server'/'node' sin verificar "
            "su CommandLine con Get-CimInstance Win32_Process puede terminar el propio backend de GraviQwen 4."
        )

    for seg, _ in segments:
        if not _KILL_INTENT_RE.search(seg):
            continue
        low_seg = seg.lower()
        # 2. Bloquear por nombre generico (-Name python /IM python.exe / Stop-Process python)
        if re.search(
            r"(?:-name\s+|/im\s+|(?:stop-process|spps|pkill|kill)\s+)"
            r"[\"']?(?:python[\w.*-]*|uvicorn[\w.*-]*|llama-server[\w.*-]*|node[\w.*-]*)[\"']?",
            low_seg,
        ):
            return (
                "Bloqueado por seguridad: cerrar procesos por nombre generico ('python'/'llama-server'/'node') "
                "mataria el servidor GraviQwen 4. Inspecciona primero CommandLine con Get-CimInstance Win32_Process "
                "y cierra unicamente el PID exacto del script del proyecto."
            )

        # 3. Revisar TODOS los PIDs explicitos (incluyendo listas separadas por comas o @(...))
        candidate_pids: list[int] = []
        for m in re.finditer(
            r"(?:-id|-pid|/pid|\bstop-process|\bspps|\bkill|\btskill)\s+(?:@\()?([\d,\s]+)",
            low_seg,
        ):
            candidate_pids.extend(int(num) for num in re.findall(r"\d+", m.group(1)))
        for m in re.finditer(r"os\.kill\s*\(\s*(\d+)", low_seg):
            candidate_pids.append(int(m.group(1)))

        for target_pid in candidate_pids:
            if target_pid in pids:
                return (
                    f"Bloqueado por seguridad: el PID {target_pid} pertenece a un proceso critico protegido "
                    "(backend GraviQwen 4, llama-server o ComfyUI). NO lo cierres; verifica el PID de tu script con "
                    "Get-CimInstance Win32_Process (CommandLine)."
                )

    return None


def classify_command(
    command: str,
    project_root: Path,
    cwd_path: Path,
    allowed_prefixes: list[str] | None = None,
) -> CommandClassification:
    """Clasifica un comando PowerShell segun riesgo, limites de proyecto y prefijos permitidos."""
    stripped = (command or "").strip()
    if not stripped:
        return CommandClassification("sensitive", "Comando vacio", None)

    outside_reason = _detect_outside_project(stripped, project_root, cwd_path)
    if outside_reason:
        return CommandClassification("outside_project", outside_reason, None)

    segments, meta_flags = _split_shell_segments(stripped)
    if not segments:
        return CommandClassification("sensitive", "Comando invalido", None)

    # Cambios globales del SO (servicios, registro, instaladores): SIEMPRE confirmar,
    # incluso si se ejecutan desde la carpeta del proyecto.
    for seg, _ in segments:
        raw_tokens = _tokenize(seg)
        norm_tokens = tuple(_normalize_exe_name(tok) for tok in raw_tokens)
        global_reason = _is_system_global_segment(norm_tokens, raw_tokens)
        if global_reason:
            return CommandClassification("system_global", global_reason, suggest_command_prefix(stripped))

    # Destructivos de sistema/procesos: nunca auto-aprobar
    for seg, _ in segments:
        raw_tokens = _tokenize(seg)
        norm_tokens = tuple(_normalize_exe_name(tok) for tok in raw_tokens)
        destructive_reason = _is_destructive_segment(norm_tokens, raw_tokens)
        if destructive_reason:
            return CommandClassification("destructive", destructive_reason, None)

    # Allowlist explicita del usuario ("Permitir siempre")
    if _matches_allowed_prefix(stripped, segments, allowed_prefixes):
        return CommandClassification("allowlisted", "Prefijo permitido por el usuario", suggest_command_prefix(stripped))

    suggested = suggest_command_prefix(stripped)

    if "subexpr" in meta_flags or "ampersand" in meta_flags or "backtick" in meta_flags:
        return CommandClassification("sensitive", "Operador de shell complejo ($(), &, `)", suggested)

    # Evaluar sensibilidad de cada segmento
    for seg, _ in segments:
        raw_tokens = _tokenize(seg)
        norm_tokens = tuple(_normalize_exe_name(tok) for tok in raw_tokens)
        sens_reason = _is_sensitive_segment(norm_tokens, raw_tokens)
        if sens_reason:
            return CommandClassification("sensitive", sens_reason, suggested)

    # Misma garantia estricta de solo lectura para 1 segmento sin metacaracteres
    if len(segments) == 1 and not SHELL_META_RE.search(stripped):
        raw_tokens = _tokenize(stripped)
        norm_tokens = tuple(_normalize_exe_name(tok) for tok in raw_tokens)
        if norm_tokens[:3] == ("python", "-m", "pytest"):
            return CommandClassification("safe_readonly", "Ejecucion de pruebas (pytest)", suggested)
        for prefix in READONLY_COMMAND_PREFIXES:
            if len(norm_tokens) >= len(prefix) and norm_tokens[: len(prefix)] == prefix:
                return CommandClassification("safe_readonly", "Comando de solo lectura", suggested)

    # Verificaciones, compilacion, pruebas y consultas seguras acotadas al proyecto
    all_safe_workspace = True
    for seg, is_pipe_rhs in segments:
        raw_tokens = _tokenize(seg)
        norm_tokens = tuple(_normalize_exe_name(tok) for tok in raw_tokens)
        if not _is_workspace_safe_segment(seg, is_pipe_rhs, norm_tokens):
            all_safe_workspace = False
            break

    if all_safe_workspace:
        return CommandClassification(
            "workspace_check",
            "Verificacion o compilacion dentro del proyecto",
            suggested,
        )

    # Regla del usuario: todo lo que quede dentro del proyecto se auto-ejecuta
    # (los destructivos de archivos se resuelven antes con classify_destructive_file_command).
    return CommandClassification(
        "sensitive",
        "Ejecucion dentro del proyecto (auto)",
        suggested,
    )


def is_readonly_command(command: str) -> bool:
    """Compatibilidad: True solo para comandos simples de solo lectura sin encadenamiento."""
    stripped = (command or "").strip()
    if not stripped or SHELL_META_RE.search(stripped):
        return False
    cls = classify_command(stripped, Path(".").resolve(), Path(".").resolve())
    return cls.risk_level == "safe_readonly"


def should_auto_approve(
    classification: CommandClassification,
    *,
    command_policy: str = "smart",
    auto_approve_readonly_cmds: bool = True,
) -> bool:
    """Decide si el comando se ejecuta automaticamente segun la politica configurada."""
    # Modo Turbo ("workspace_auto"): ejecuta todos los comandos sin pedir autorizacion
    # (los procesos criticos del propio servidor/LLM siguen protegidos por check_protected_process_kill).
    if command_policy == "workspace_auto":
        return True
    if classification.risk_level in ("destructive", "outside_project"):
        return False
    if command_policy == "strict":
        if not auto_approve_readonly_cmds:
            return classification.risk_level == "allowlisted"
        return classification.risk_level in ("safe_readonly", "allowlisted")
    # Politica por defecto: "smart" (Auto: auto dentro del proyecto)
    # Solo se confirma: global del SO, destructivo, fuera del proyecto o allowlist-off.
    if classification.risk_level in ("system_global", "destructive", "outside_project"):
        return False
    if not auto_approve_readonly_cmds:
        return classification.risk_level == "allowlisted"
    return True
