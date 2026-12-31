"""Deteccion determinista de stack, recetas de verificacion y guardias de pipeline PS 5.1.

Inspirado en `agent/coding_context.py`, `agent/verify/recipes.py` y `agent/verification_stop.py`
de Hermes Agent: inspecciona manifiestos del proyecto en milisegundos (sin ejecutar subprocesos)
para inyectar hechos byte-estables en el prefijo congelado y detectar pipelines que ocultan
fallos de compilacion/tests en PowerShell 5.1.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_JS_LOCKFILES: tuple[tuple[str, str], ...] = (
    ("pnpm-lock.yaml", "pnpm"),
    ("bun.lockb", "bun"),
    ("bun.lock", "bun"),
    ("yarn.lock", "yarn"),
    ("package-lock.json", "npm"),
)

_VERIFY_SCRIPT_KEYS: tuple[str, ...] = ("test", "typecheck", "lint", "check", "build")

_PS_MASKING_PIPE_RE = re.compile(
    r"(?i)\|\s*(?:select-object|select|format-table|ft|format-list|fl|out-string|"
    r"out-host|measure-object|measure|where-object|where|findstr|select-string|sls|more)\b"
)


def _read_json_safe(path: Path, *, max_bytes: int = 256 * 1024) -> dict[str, Any] | None:
    try:
        if not path.is_file() or path.stat().st_size > max_bytes:
            return None
        parsed = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError):
        return None


def _detect_js_pm(dir_path: Path) -> str:
    for lock_name, pm in _JS_LOCKFILES:
        if (dir_path / lock_name).is_file():
            return pm
    return "npm"


def _js_run_cmd(pm: str, script: str, *, subdir: str = "") -> str:
    base = f"{pm} {script}" if (pm in ("pnpm", "yarn", "bun") or script == "test") else f"{pm} run {script}"
    if subdir:
        return f"{base} (en {subdir}/)"
    return base


def detect_project_recipe(project_root: Path) -> dict[str, Any]:
    """Inspecciona manifiestos del repo y devuelve stacks + comandos reales de verificacion."""
    empty: dict[str, Any] = {
        "stacks": [],
        "verify_commands": [],
        "by_lang": {},
    }
    if not project_root.exists() or not project_root.is_dir():
        return empty

    stacks: list[str] = []
    verify_cmds: list[str] = []
    by_lang: dict[str, list[str]] = {}

    def _add_cmd(lang: str, cmd: str) -> None:
        if cmd not in verify_cmds and len(verify_cmds) < 8:
            verify_cmds.append(cmd)
        bucket = by_lang.setdefault(lang, [])
        if cmd not in bucket and len(bucket) < 3:
            bucket.append(cmd)

    # 1) Python (raiz o backend/)
    has_py = any(
        (project_root / m).exists()
        for m in ("pyproject.toml", "pytest.ini", "requirements.txt", "setup.py", "backend/pyproject.toml")
    )
    if has_py:
        py_mgr = "uv" if (project_root / "uv.lock").is_file() else ("poetry" if (project_root / "poetry.lock").is_file() else "python")
        stacks.append(f"Python ({py_mgr})" if py_mgr != "python" else "Python")
        if (project_root / "backend" / "tests").is_dir():
            _add_cmd("python", "pytest backend/tests -q")
        elif (project_root / "tests").is_dir() or (project_root / "pytest.ini").is_file():
            _add_cmd("python", "uv run pytest -q" if py_mgr == "uv" else "pytest -q")

    # 2) JS / TS (raiz y/o frontend/)
    for rel_sub in ("", "frontend"):
        js_dir = (project_root / rel_sub) if rel_sub else project_root
        pkg = _read_json_safe(js_dir / "package.json")
        if not pkg:
            continue
        pm = _detect_js_pm(js_dir)
        has_ts = (js_dir / "tsconfig.json").is_file()
        label = ("TypeScript" if has_ts else "Node/JS") + (f" ({pm}, {rel_sub}/)" if rel_sub else f" ({pm})")
        if label not in stacks:
            stacks.append(label)
        scripts = pkg.get("scripts")
        if isinstance(scripts, dict):
            for key in _VERIFY_SCRIPT_KEYS:
                if key in scripts and isinstance(scripts[key], str) and scripts[key].strip():
                    _add_cmd("js", _js_run_cmd(pm, key, subdir=rel_sub))
        elif has_ts:
            _add_cmd("js", "npx tsc --noEmit" + (f" (en {rel_sub}/)" if rel_sub else ""))

    # 3) C# / .NET
    try:
        has_dotnet = any(project_root.glob("*.sln")) or any(project_root.glob("*.csproj")) or any(
            (project_root / "src").glob("*/*.csproj") if (project_root / "src").is_dir() else ()
        )
    except OSError:
        has_dotnet = False
    if has_dotnet:
        stacks.append("C#/.NET")
        _add_cmd("csharp", "dotnet build")
        _add_cmd("csharp", "dotnet test")

    # 4) PHP / Composer
    composer = _read_json_safe(project_root / "composer.json")
    has_php_files = False
    if composer is None:
        try:
            has_php_files = any(project_root.glob("*.php"))
        except OSError:
            has_php_files = False
    if composer is not None or has_php_files:
        stacks.append("PHP")
        if composer and isinstance(composer.get("scripts"), dict) and "test" in composer["scripts"]:
            _add_cmd("php", "composer test")
        elif (project_root / "phpunit.xml").is_file() or (project_root / "phpunit.xml.dist").is_file():
            _add_cmd("php", "vendor/bin/phpunit")
        _add_cmd("php", "php -l <archivo.php>")

    # 5) Rust / Go / CMake
    if (project_root / "Cargo.toml").is_file():
        stacks.append("Rust")
        _add_cmd("rust", "cargo check")
        _add_cmd("rust", "cargo test")
    if (project_root / "go.mod").is_file():
        stacks.append("Go")
        _add_cmd("go", "go test ./...")
    if (project_root / "CMakeLists.txt").is_file():
        stacks.append("C/C++ (CMake)")
        _add_cmd("cpp", "cmake --build build")

    return {
        "stacks": stacks,
        "verify_commands": verify_cmds,
        "by_lang": by_lang,
    }


def format_project_facts_block(project_root: Path) -> str:
    """Devuelve 1 linea compacta y determinista de stack + comandos de verificacion para el prefijo."""
    recipe = detect_project_recipe(project_root)
    stacks: list[str] = recipe.get("stacks") or []
    cmds: list[str] = recipe.get("verify_commands") or []
    if not stacks and not cmds:
        return ""
    parts: list[str] = []
    if stacks:
        parts.append("Stack: " + ", ".join(stacks[:4]))
    if cmds:
        parts.append("Verificacion detectada: " + " | ".join(cmds[:5]))
    return "[Entorno del proyecto: " + " ; ".join(parts) + "]"


def build_verification_hint_for_files(project_root: Path, edited_files: list[str]) -> str | None:
    """Devuelve comandos concretos de verificacion aplicables a los archivos editados."""
    if not edited_files or not project_root.exists():
        return None
    exts = {Path(p).suffix.lower() for p in edited_files}
    recipe = detect_project_recipe(project_root)
    by_lang: dict[str, list[str]] = recipe.get("by_lang") or {}
    hints: list[str] = []

    if ".py" in exts:
        py_cmds = by_lang.get("python") or []
        if py_cmds:
            hints.append(f"`{py_cmds[0]}`")
        elif any((project_root / m).exists() for m in ("tests", "backend/tests", "pytest.ini", "pyproject.toml")):
            hints.append("`pytest` (o compilacion/tests de los modulos Python modificados)")

    if exts & {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}:
        js_cmds = by_lang.get("js") or []
        if js_cmds:
            hints.append(" / ".join(f"`{c}`" for c in js_cmds[:2]))
        elif any((project_root / m).exists() for m in ("package.json", "frontend/package.json", "tsconfig.json")):
            hints.append("`npm run build` / `tsc --noEmit`")

    if ".cs" in exts and by_lang.get("csharp"):
        hints.append(" / ".join(f"`{c}`" for c in by_lang["csharp"][:2]))
    if ".php" in exts:
        php_cmds = by_lang.get("php") or ["php -l <archivo.php>"]
        hints.append(" / ".join(f"`{c}`" for c in php_cmds[:2]))
    if ".rs" in exts and by_lang.get("rust"):
        hints.append(" / ".join(f"`{c}`" for c in by_lang["rust"][:2]))
    if ".go" in exts and by_lang.get("go"):
        hints.append(f"`{by_lang['go'][0]}`")
    if (exts & {".c", ".cpp", ".h", ".hpp"}) and by_lang.get("cpp"):
        hints.append(f"`{by_lang['cpp'][0]}`")
    if (exts & {".ps1", ".psm1"}) and any((project_root / m).exists() for m in ("tests", "backend/tests")):
        hints.append("validacion sintactica AST de PowerShell")

    return " y ".join(hints) if hints else None


def detect_unattributed_verification_pipeline(command: str) -> str | None:
    """Detecta pipelines en PowerShell 5.1 donde un cmdlet final puede enmascarar el exit code de tests/build.

    En PowerShell 5.1, `pytest | Select-Object -Last 20` devuelve exit_code=0 incluso si pytest fallo,
    salvo que el comando compruebe explicitamente `$LASTEXITCODE`.
    """
    raw = (command or "").strip()
    if not raw or "|" not in raw:
        return None
    if "$lastexitcode" in raw.lower():
        return None
    if _PS_MASKING_PIPE_RE.search(raw):
        return (
            "Tu comando de verificacion uso un pipe hacia un filtro/formateador (`| Select-Object`/`Out-String`/"
            "`Select-String`) sin comprobar `$LASTEXITCODE`, lo cual oculta el codigo de salida real en PowerShell 5.1. "
            "Ejecuta el comando de prueba/compilacion directamente (run_command ya trunca salidas largas y guarda el log completo)."
        )
    return None
