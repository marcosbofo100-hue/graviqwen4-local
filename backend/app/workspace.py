"""Gestion confinada del workspace unico: validacion de rutas, arbol, Git y reglas."""

from __future__ import annotations

import difflib
import fnmatch
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from .config import resolve_rg_binary


IGNORED_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "target",
    ".next",
    ".qwen4",
    ".pytest_cache",
    ".mypy_cache",
}

# En explorador y Quick Open permitimos inspeccionar/abrir .qwen4/artifacts
EXPLORER_IGNORED_DIRS = IGNORED_DIRS - {".qwen4"}


class WorkspaceSecurityError(ValueError):
    """Error lanzado cuando una operacion intenta salir de la carpeta raiz del proyecto."""


def resolve_safe_path(root: Path, rel_or_subpath: str) -> Path:
    """Valida que una ruta relativa o subruta permanezca estrictamente confinada en `root`."""
    raw = (rel_or_subpath or ".").strip()
    candidate = Path(raw)
    if candidate.is_absolute():
        # Solo permitir rutas absolutas si ya apuntan estrictamente dentro de root
        resolved_root = root.resolve()
        resolved_cand = candidate.resolve()
        if not resolved_cand.is_relative_to(resolved_root):
            raise WorkspaceSecurityError(f"Acceso denegado fuera del proyecto: {raw}")
        return resolved_cand

    resolved_root = root.resolve()
    # Verificar tanto la ruta normalizada como la resuelta (symlinks / junctions)
    joined = Path(os.path.normpath(str(resolved_root / candidate)))
    if not joined.is_relative_to(resolved_root):
        raise WorkspaceSecurityError(f"Path traversal detectado: {raw}")

    resolved_target = joined.resolve()
    if not resolved_target.is_relative_to(resolved_root):
        raise WorkspaceSecurityError(f"Symlink fuera del proyecto detectado: {raw}")
    return resolved_target


def get_file_tree(root: Path, max_depth: int = 4, max_entries: int = 400) -> list[dict[str, Any]]:
    """Devuelve un arbol ligero de archivos y carpetas filtrando directorios ruidosos."""
    resolved_root = root.resolve()
    entries: list[dict[str, Any]] = []

    def walk(current: Path, depth: int) -> None:
        if depth > max_depth or len(entries) >= max_entries:
            return
        try:
            children = sorted(current.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        for child in children:
            if len(entries) >= max_entries:
                return
            if child.name in IGNORED_DIRS:
                continue
            rel = child.relative_to(resolved_root).as_posix()
            is_dir = child.is_dir()
            entries.append(
                {
                    "path": rel,
                    "name": child.name,
                    "is_dir": is_dir,
                    "depth": depth,
                    "size": None if is_dir else child.stat().st_size,
                }
            )
            if is_dir:
                walk(child, depth + 1)

    walk(resolved_root, 0)
    return entries


_ALL_FILES_CACHE: dict[tuple[str, int], tuple[float, list[str]]] = {}
_ALL_FILES_CACHE_TTL_S = 2.5


def list_all_files(root: Path, max_files: int = 5000) -> list[str]:
    """Lista rutas relativas de TODOS los archivos del proyecto (recursivo) para Quick Open.

    Usa os.scandir y cache TTL breve; filtra IGNORED_DIRS y aplica un tope de seguridad.
    """
    resolved_root = root.resolve()
    cache_key = (str(resolved_root), max_files)
    now = time.monotonic()
    cached = _ALL_FILES_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _ALL_FILES_CACHE_TTL_S:
        return list(cached[1])

    files: list[str] = []

    def walk(current: Path, rel_prefix: str) -> None:
        if len(files) >= max_files:
            return
        try:
            with os.scandir(current) as it:
                entries = sorted(
                    it,
                    key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
                )
        except OSError:
            return
        for entry in entries:
            if len(files) >= max_files:
                return
            if entry.name in EXPLORER_IGNORED_DIRS:
                continue
            rel = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
            try:
                if entry.is_dir(follow_symlinks=False):
                    walk(Path(entry.path), rel)
                elif entry.is_file(follow_symlinks=False):
                    files.append(rel)
            except OSError:
                continue

    walk(resolved_root, "")
    _ALL_FILES_CACHE[cache_key] = (now, files)
    if len(_ALL_FILES_CACHE) > 16:
        for k in [key for key, (ts, _) in _ALL_FILES_CACHE.items() if (now - ts) >= _ALL_FILES_CACHE_TTL_S]:
            _ALL_FILES_CACHE.pop(k, None)
    return list(files)


def list_directory_children(
    root: Path,
    rel_path: str = ".",
    max_entries: int = 2000,
) -> list[dict[str, Any]]:
    """Lista los hijos directos de una carpeta confinada usando os.scandir sin truncar otras ramas."""
    resolved_root = root.resolve()
    target = resolve_safe_path(resolved_root, rel_path)
    if not target.exists() or not target.is_dir():
        raise FileNotFoundError(f"Carpeta no encontrada: {rel_path}")

    rel_target = "" if target == resolved_root else target.relative_to(resolved_root).as_posix()
    depth = 0 if not rel_target else len(target.relative_to(resolved_root).parts)
    try:
        with os.scandir(target) as it:
            children = sorted(
                it,
                key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
            )
    except OSError:
        return []

    entries: list[dict[str, Any]] = []
    for child in children:
        if child.name in EXPLORER_IGNORED_DIRS:
            continue
        if len(entries) >= max_entries:
            break
        try:
            is_dir = child.is_dir(follow_symlinks=False)
            size = None if is_dir else child.stat(follow_symlinks=False).st_size
            has_children = False
            if is_dir:
                try:
                    with os.scandir(child.path) as sub_it:
                        has_children = any(sub.name not in EXPLORER_IGNORED_DIRS for sub in sub_it)
                except OSError:
                    has_children = False
        except OSError:
            continue
        rel_entry = f"{rel_target}/{child.name}" if rel_target else child.name
        entries.append(
            {
                "path": rel_entry,
                "name": child.name,
                "is_dir": is_dir,
                "depth": depth,
                "size": size,
                "has_children": has_children,
            }
        )
    return entries


def find_matching_file(root: Path, ref: str) -> str | None:
    """Resuelve una referencia de archivo reutilizando el listado cacheado con os.scandir."""
    cleaned = (ref or "").strip().replace("\\", "/").lstrip("./")
    if not cleaned:
        return None
    resolved_root = root.resolve()
    try:
        direct = resolve_safe_path(resolved_root, cleaned)
        if direct.exists() and direct.is_file():
            return direct.relative_to(resolved_root).as_posix()
    except WorkspaceSecurityError:
        return None

    cleaned_lower = cleaned.lower()
    target_name = Path(cleaned).name.lower()
    suffix_posix = "/" + cleaned_lower
    matches: list[str] = []
    for rel in list_all_files(resolved_root, max_files=10000):
        rel_lower = rel.lower()
        name_lower = rel_lower.rsplit("/", 1)[-1]
        if rel_lower == cleaned_lower or rel_lower.endswith(suffix_posix) or name_lower == target_name:
            matches.append(rel)
    if not matches:
        # Fallback: buscar recursivamente en .qwen4/ si no estaba indexado
        qwen_dir = resolved_root / ".qwen4"
        if qwen_dir.is_dir():
            try:
                qwen_hits: list[str] = []
                for entry in qwen_dir.rglob("*"):
                    if not entry.is_file():
                        continue
                    rel_q = entry.relative_to(resolved_root).as_posix()
                    rel_q_lower = rel_q.lower()
                    if (
                        rel_q_lower == cleaned_lower
                        or rel_q_lower.endswith(suffix_posix)
                        or entry.name.lower() == target_name
                    ):
                        qwen_hits.append(rel_q)
                if qwen_hits:
                    qwen_hits.sort(key=lambda p: (not p.lower().endswith(suffix_posix), len(p)))
                    return qwen_hits[0]
            except OSError:
                pass
        return None
    # Priorizar coincidencia exacta de sufijo y rutas mas cortas
    matches.sort(key=lambda p: (not p.lower().endswith(suffix_posix), len(p)))
    return matches[0]


_RULES_CACHE: dict[tuple[str, int], tuple[tuple[tuple[str, int, int], ...], dict[str, Any]]] = {}
_RULE_TRIGGERS_VALID = frozenset({"always_on", "model_decision", "manual"})
_CUSTOMIZATION_RULE_DIRS = ((".agents", "rules"), (".qwen4", "rules"))
_CUSTOMIZATION_SKILL_DIRS = ((".agents", "skills"), (".qwen4", "skills"))
_MAX_DISCOVERED_SKILLS = 30
_MAX_ON_DEMAND_CATALOG_CHARS = 2500


def _parse_markdown_frontmatter(raw_text: str) -> tuple[dict[str, str], str]:
    """Extrae frontmatter YAML plano (clave: valor) al inicio de un archivo Markdown."""
    normalized = (raw_text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.startswith("---\n"):
        return {}, normalized.strip()
    end_idx = normalized.find("\n---\n", 4)
    if end_idx == -1:
        if normalized.endswith("\n---"):
            end_idx = len(normalized) - 4
            body = ""
        else:
            return {}, normalized.strip()
    else:
        body = normalized[end_idx + 5 :]
    meta: dict[str, str] = {}
    for line in normalized[4:end_idx].split("\n"):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, val = stripped.split(":", 1)
        clean_key = key.strip().lower()
        clean_val = val.strip()
        if len(clean_val) >= 2 and clean_val[0] == clean_val[-1] and clean_val[0] in ("'", '"'):
            clean_val = clean_val[1:-1].strip()
        if clean_key:
            meta[clean_key] = clean_val
    return meta, body.strip()


def _first_summary_line(body: str, max_len: int = 160) -> str:
    """Devuelve una descripcion breve usando el primer encabezado o linea no vacia."""
    for line in (body or "").splitlines():
        clean = line.strip()
        if not clean:
            continue
        clean = re.sub(r"^#+\s*", "", clean).strip()
        clean = re.sub(r"^[-*]\s+", "", clean).strip()
        if clean:
            if len(clean) > max_len:
                return clean[: max_len - 3].rstrip() + "..."
            return clean
    return ""


def _collect_customization_candidates(
    root: Path,
) -> tuple[Path | None, list[Path], list[Path]]:
    """Lista AGENTS.md, reglas modulares y SKILL.md candidatos en orden de prioridad."""
    agents_file = root / "AGENTS.md"
    agents_path = agents_file if agents_file.is_file() else None

    rule_paths: list[Path] = []
    seen_rules: set[str] = set()
    for rel_parts in _CUSTOMIZATION_RULE_DIRS:
        rules_dir = root.joinpath(*rel_parts)
        if not rules_dir.is_dir():
            continue
        try:
            entries = sorted(
                (p for p in rules_dir.glob("*.md") if p.is_file()),
                key=lambda p: p.name.lower(),
            )
        except OSError:
            continue
        for p in entries:
            try:
                key = str(p.resolve()).lower()
            except OSError:
                continue
            if key in seen_rules:
                continue
            seen_rules.add(key)
            rule_paths.append(p)

    skill_paths: list[Path] = []
    seen_skills: set[str] = set()
    for rel_parts in _CUSTOMIZATION_SKILL_DIRS:
        skills_dir = root.joinpath(*rel_parts)
        if not skills_dir.is_dir():
            continue
        try:
            subdirs = sorted(
                (d for d in skills_dir.iterdir() if d.is_dir()),
                key=lambda d: d.name.lower(),
            )
        except OSError:
            continue
        for d in subdirs:
            skill_file = d / "SKILL.md"
            if not skill_file.is_file():
                continue
            try:
                key = str(skill_file.resolve()).lower()
            except OSError:
                continue
            if key in seen_skills:
                continue
            seen_skills.add(key)
            skill_paths.append(skill_file)

    return agents_path, rule_paths, skill_paths


def discover_project_customizations(root: Path, max_always_on_chars: int = 8000) -> dict[str, Any]:
    """Descubre AGENTS.md, reglas (.agents/.qwen4/rules) y skills con progressive disclosure."""
    empty: dict[str, Any] = {
        "agents_md": "",
        "always_on": [],
        "on_demand_rules": [],
        "skills": [],
    }
    try:
        resolved_root = root.resolve()
    except OSError:
        return empty

    agents_path, rule_paths, skill_paths = _collect_customization_candidates(resolved_root)
    if agents_path is None and not rule_paths and not skill_paths:
        return empty

    fp_items: list[tuple[str, int, int]] = []
    all_files: list[Path] = []
    if agents_path is not None:
        all_files.append(agents_path)
    all_files.extend(rule_paths)
    all_files.extend(skill_paths)

    for p in all_files:
        try:
            st = p.stat()
            fp_items.append((str(p.resolve()).lower(), st.st_mtime_ns, st.st_size))
        except OSError:
            continue
    fingerprint = tuple(fp_items)

    cache_key = (str(resolved_root).lower(), max_always_on_chars)
    cached = _RULES_CACHE.get(cache_key)
    if cached and cached[0] == fingerprint:
        return cached[1]

    agents_md_text = ""
    always_on: list[dict[str, str]] = []
    on_demand_rules: list[dict[str, str]] = []
    skills: list[dict[str, str]] = []
    used_chars = 0

    if agents_path is not None:
        try:
            agents_limit = min(6000, max_always_on_chars)
            raw_agents = agents_path.read_text(encoding="utf-8-sig", errors="replace").strip()
            if len(raw_agents) > agents_limit:
                raw_agents = raw_agents[:agents_limit] + "\n...[AGENTS.md truncado]"
            agents_md_text = raw_agents
            used_chars += len(agents_md_text)
        except OSError:
            agents_md_text = ""

    for rule_file in rule_paths:
        try:
            raw = rule_file.read_text(encoding="utf-8-sig", errors="replace")
            rel_posix = rule_file.relative_to(resolved_root).as_posix()
        except (OSError, ValueError):
            continue
        meta, body = _parse_markdown_frontmatter(raw)
        if not body:
            continue
        raw_trigger = meta.get("trigger", "always_on").strip().lower()
        trigger = raw_trigger if raw_trigger in _RULE_TRIGGERS_VALID else "always_on"
        if trigger == "manual":
            continue
        desc = meta.get("description") or _first_summary_line(body) or f"Regla en {rel_posix}"
        if trigger == "model_decision":
            on_demand_rules.append({"rel_path": rel_posix, "description": desc})
        elif used_chars + len(body) <= max_always_on_chars:
            always_on.append({"rel_path": rel_posix, "content": body})
            used_chars += len(body)
        else:
            on_demand_rules.append({"rel_path": rel_posix, "description": desc})

    seen_skill_names: set[str] = set()
    for skill_file in skill_paths:
        if len(skills) >= _MAX_DISCOVERED_SKILLS:
            break
        try:
            raw = skill_file.read_text(encoding="utf-8-sig", errors="replace")
            rel_posix = skill_file.relative_to(resolved_root).as_posix()
        except (OSError, ValueError):
            continue
        meta, body = _parse_markdown_frontmatter(raw)
        skill_name = (meta.get("name") or skill_file.parent.name).strip()
        if not skill_name:
            continue
        name_key = skill_name.lower()
        if name_key in seen_skill_names:
            continue
        seen_skill_names.add(name_key)
        desc = meta.get("description") or _first_summary_line(body) or f"Skill en {rel_posix}"
        skills.append({"name": skill_name, "rel_path": rel_posix, "description": desc})

    result: dict[str, Any] = {
        "agents_md": agents_md_text,
        "always_on": always_on,
        "on_demand_rules": on_demand_rules,
        "skills": skills,
    }
    _RULES_CACHE[cache_key] = (fingerprint, result)
    return result


def read_project_rules(root: Path, max_chars: int = 8000) -> str:
    """Lee AGENTS.md y reglas/skills del proyecto con progressive disclosure y cache."""
    custom = discover_project_customizations(root, max_always_on_chars=max_chars)
    agents_md: str = custom["agents_md"]
    always_on: list[dict[str, str]] = custom["always_on"]
    on_demand_rules: list[dict[str, str]] = custom["on_demand_rules"]
    skills: list[dict[str, str]] = custom["skills"]

    if not always_on and not on_demand_rules and not skills:
        return agents_md

    sections: list[str] = []
    if agents_md:
        sections.append(agents_md)

    for rule in always_on:
        sections.append(f"### Regla activa ({rule['rel_path']}):\n{rule['content']}")

    if on_demand_rules or skills:
        catalog_lines: list[str] = [
            "Reglas condicionales y Skills disponibles bajo demanda "
            "(lee el archivo con `read_file` SOLO cuando la tarea actual aplique):"
        ]
        used_catalog = len(catalog_lines[0])
        for rule in on_demand_rules:
            line = f"- [regla] `{rule['rel_path']}`: {rule['description']}"
            if used_catalog + len(line) + 1 > _MAX_ON_DEMAND_CATALOG_CHARS and len(catalog_lines) > 1:
                catalog_lines.append("- ...(mas reglas/skills omitidas por presupuesto)")
                break
            catalog_lines.append(line)
            used_catalog += len(line) + 1
        else:
            for skill in skills:
                line = f"- [skill] `{skill['name']}` (`{skill['rel_path']}`): {skill['description']}"
                if used_catalog + len(line) + 1 > _MAX_ON_DEMAND_CATALOG_CHARS and len(catalog_lines) > 1:
                    catalog_lines.append("- ...(mas reglas/skills omitidas por presupuesto)")
                    break
                catalog_lines.append(line)
                used_catalog += len(line) + 1
        sections.append("\n".join(catalog_lines))

    return "\n\n".join(sections)


def _parse_git_branch_header(header: str) -> str:
    """Extrae el nombre de rama de la linea '## ...' emitida por `git status --porcelain -b`."""
    body = header[3:].strip() if header.startswith("## ") else header.strip()
    if body.startswith("No commits yet on "):
        return body[len("No commits yet on ") :].strip() or "HEAD"
    if body.startswith("Initial commit on "):
        return body[len("Initial commit on ") :].strip() or "HEAD"
    if body.startswith("HEAD ("):
        return "HEAD"
    branch = body.split("...", 1)[0].strip()
    return branch or "HEAD"


def _run_git_status_porcelain(root: Path, *, include_untracked_files: bool = False) -> tuple[bool, str | None, list[str]]:
    """Consulta estado y rama de Git en un unico subproceso `git status --porcelain=v1 -b`."""
    cmd = ["git", "-C", str(root), "status", "--porcelain=v1", "-b"]
    if include_untracked_files:
        cmd.append("-uall")
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8 if include_untracked_files else 5,
        )
        if proc.returncode != 0:
            return False, None, []
        lines = proc.stdout.splitlines()
        branch = "HEAD"
        entry_lines: list[str] = []
        for idx, line in enumerate(lines):
            if idx == 0 and line.startswith("## "):
                branch = _parse_git_branch_header(line)
            elif line.strip():
                entry_lines.append(line)
        return True, branch, entry_lines
    except (OSError, subprocess.SubprocessError):
        return False, None, []


def git_status_summary(root: Path) -> dict[str, Any]:
    """Resumen ligero de estado Git del proyecto activo."""
    is_repo, branch, entries = _run_git_status_porcelain(root, include_untracked_files=False)
    if not is_repo:
        return {"is_git_repo": False, "branch": None, "dirty_count": 0}
    return {"is_git_repo": True, "branch": branch, "dirty_count": len(entries)}


def git_changes_summary(root: Path) -> dict[str, Any]:
    """Devuelve rama y listado de archivos modificados/sin seguimiento en Git."""
    is_repo, branch, entries = _run_git_status_porcelain(root, include_untracked_files=True)
    if not is_repo:
        return {"is_git_repo": False, "branch": None, "changes": []}

    changes: list[dict[str, str]] = []
    for line in entries:
        if len(line) < 4:
            continue
        code = line[:2]
        raw_path = line[3:].strip()
        if " -> " in raw_path:
            raw_path = raw_path.split(" -> ", 1)[1].strip()
        raw_path = raw_path.strip('"').replace("\\", "/")
        if code == "??":
            st = "U"
        elif "D" in code:
            st = "D"
        elif "A" in code:
            st = "A"
        elif "R" in code:
            st = "R"
        else:
            st = "M"
        changes.append({"path": raw_path, "status": st})
    return {"is_git_repo": True, "branch": branch, "changes": changes}


def git_file_diff(root: Path, rel_path: str) -> dict[str, str]:
    """Devuelve diff unificado de un archivo en Git (incluyendo archivos nuevos untracked)."""
    resolved_root = root.resolve()
    target = resolve_safe_path(resolved_root, rel_path)
    rel = target.relative_to(resolved_root).as_posix()

    proc = subprocess.run(
        ["git", "-C", str(resolved_root), "diff", "HEAD", "--", rel],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=8,
    )
    diff_text = proc.stdout or ""
    status = "M"
    if not diff_text.strip():
        # Verificar si esta untracked o recien anadido
        st_proc = subprocess.run(
            ["git", "-C", str(resolved_root), "status", "--porcelain", "--", rel],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        st_line = (st_proc.stdout or "").strip()
        if st_line.startswith("??"):
            status = "U"
        elif st_line.startswith("A"):
            status = "A"

        if target.exists() and target.is_file():
            raw = target.read_bytes()
            if b"\x00" in raw[:4096]:
                diff_text = f"Archivo binario nuevo/modificado: {rel} ({len(raw) / 1024:.1f} KB)"
            else:
                lines = raw[:256 * 1024].decode("utf-8", errors="replace").splitlines(keepends=True)
                diff_text = "".join(
                    difflib.unified_diff([], lines, fromfile="/dev/null", tofile=f"b/{rel}")
                )
    return {"path": rel, "status": status, "diff_text": diff_text or "(sin cambios en diff)"}


def _split_glob_patterns(raw: str) -> list[str]:
    """Divide una cadena de patrones separados por coma o punto y coma."""
    return [p.strip().replace("\\", "/") for p in re.split(r"[,;]", raw or "") if p.strip()]


def _expand_glob_for_rg(pattern: str) -> list[str]:
    """Si el patron parece carpeta sin comodin, incluye su subarbol para ripgrep."""
    cleaned = pattern.rstrip("/")
    if not cleaned:
        return []
    if any(ch in cleaned for ch in "*?["):
        return [cleaned]
    if "." in Path(cleaned).name:
        return [cleaned]
    return [cleaned, f"{cleaned}/**"]


def _matches_user_globs(rel_posix: str, include_patterns: list[str], exclude_patterns: list[str]) -> bool:
    """Evalua filtros include/exclude sobre una ruta relativa POSIX."""
    rel_norm = rel_posix.lstrip("./")
    name = Path(rel_norm).name

    def _hit(pat: str) -> bool:
        p = pat.rstrip("/")
        if not p:
            return False
        if any(ch in p for ch in "*?["):
            target = rel_norm if "/" in p else name
            return fnmatch.fnmatch(target, p) or fnmatch.fnmatch(rel_norm, p)
        return rel_norm == p or rel_norm.startswith(f"{p}/") or name == p

    if include_patterns and not any(_hit(p) for p in include_patterns):
        return False
    if exclude_patterns and any(_hit(p) for p in exclude_patterns):
        return False
    return True


def _compile_search_regex(
    query: str,
    *,
    case_sensitive: bool = False,
    whole_word: bool = False,
    use_regex: bool = False,
) -> re.Pattern[str]:
    expr = query if use_regex else re.escape(query)
    if whole_word:
        expr = rf"\b(?:{expr})\b"
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(expr, flags)


def _build_match_entry(rel: str, line_no: int, line_text: str, pattern: re.Pattern[str]) -> dict[str, Any]:
    """Construye un resultado de busqueda con offsets de resaltado alineados."""
    line_clean = line_text.rstrip("\r\n")
    found = list(pattern.finditer(line_clean))
    stripped = line_clean.lstrip()
    lead = len(line_clean) - len(stripped)

    if found and found[0].end() - lead > 205:
        base = max(lead, found[0].start() - 40)
    else:
        base = lead

    truncated_prefix = base > lead
    snippet = ("..." if truncated_prefix else "") + line_clean[base : base + 220]
    prefix_len = 3 if truncated_prefix else 0

    highlights: list[list[int]] = []
    for m in found:
        s = max(prefix_len, m.start() - base + prefix_len)
        e = min(len(snippet), m.end() - base + prefix_len)
        if e > s:
            highlights.append([s, e])

    return {"path": rel, "line": line_no, "text": snippet, "highlights": highlights}


def _strip_root_prefix(raw_path: str, resolved_root: Path) -> str:
    """Convierte ruta absoluta reportada por rg en relativa POSIX tolerando mayusculas en Windows."""
    try:
        rel = Path(raw_path).resolve().relative_to(resolved_root)
        return rel.as_posix()
    except ValueError:
        root_str = str(resolved_root).replace("\\", "/").rstrip("/") + "/"
        cand = raw_path.replace("\\", "/")
        if cand.lower().startswith(root_str.lower()):
            return cand[len(root_str) :]
        return cand


def search_project_text(
    root: Path,
    query: str,
    rel_scope: str = ".",
    max_results: int = 200,
    include_ignored: bool = False,
    case_sensitive: bool = False,
    whole_word: bool = False,
    use_regex: bool = False,
    include_glob: str = "",
    exclude_glob: str = "",
) -> dict[str, Any]:
    """Busca coincidencias de texto o regex en el proyecto usando ripgrep con fallback Python."""
    q = query if use_regex else (query or "")
    if not q or not q.strip():
        return {"matches": [], "truncated": False}

    try:
        pattern = _compile_search_regex(
            q,
            case_sensitive=case_sensitive,
            whole_word=whole_word,
            use_regex=use_regex,
        )
    except re.error as exc:
        return {"matches": [], "truncated": False, "error": f"Expresion regular invalida: {exc}"}

    resolved_root = root.resolve()
    scope_path = resolve_safe_path(resolved_root, rel_scope or ".")
    if not scope_path.exists():
        return {"matches": [], "truncated": False}

    include_patterns = _split_glob_patterns(include_glob)
    exclude_patterns = _split_glob_patterns(exclude_glob)

    matches: list[dict[str, Any]] = []
    truncated = False
    rg_bin = resolve_rg_binary()
    if rg_bin:
        cmd = [
            rg_bin,
            "--line-number",
            "--no-heading",
            "--color",
            "never",
            "--max-count",
            "40",
        ]
        if case_sensitive:
            cmd.append("--case-sensitive")
        else:
            cmd.append("--ignore-case")
        if whole_word:
            cmd.append("--word-regexp")
        if not use_regex:
            cmd.append("--fixed-strings")

        if include_ignored:
            cmd.extend(["--no-ignore", "--hidden", "--max-filesize", "2M"])
        else:
            for ig in sorted(IGNORED_DIRS):
                cmd.extend(["--glob", f"!{ig}"])

        for pat in include_patterns:
            for exp in _expand_glob_for_rg(pat):
                cmd.extend(["--glob", exp])
        for pat in exclude_patterns:
            for exp in _expand_glob_for_rg(pat):
                cmd.extend(["--glob", f"!{exp}"])

        cmd.extend([q, str(scope_path)])
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if proc.returncode == 2:
            err_msg = (proc.stderr or "").strip() or "Patron de busqueda invalido."
            return {"matches": [], "truncated": False, "error": err_msg}

        for raw_line in proc.stdout.splitlines():
            m_line = re.match(r"^(.+?):(\d+):(.*)$", raw_line)
            if not m_line:
                continue
            raw_fpath, line_str, line_text = m_line.groups()
            line_no = int(line_str)
            rel = _strip_root_prefix(raw_fpath, resolved_root)
            matches.append(_build_match_entry(rel, line_no, line_text, pattern))
            if len(matches) >= max_results:
                truncated = True
                break
        return {"matches": matches, "truncated": truncated}

    def _iter_fallback_files():
        if scope_path.is_file():
            yield scope_path
            return
        for dirpath, dirs, filenames in os.walk(scope_path):
            if not include_ignored:
                dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS)
            else:
                dirs.sort()
            for fname in sorted(filenames):
                yield Path(dirpath) / fname

    for fpath in _iter_fallback_files():
        rel = fpath.relative_to(resolved_root).as_posix()
        if not _matches_user_globs(rel, include_patterns, exclude_patterns):
            continue
        try:
            raw = fpath.read_bytes()
            if b"\x00" in raw[:2048] or len(raw) > 1024 * 1024:
                continue
            content = raw.decode("utf-8", errors="replace")
        except OSError:
            continue
        for idx, line in enumerate(content.splitlines(), start=1):
            if pattern.search(line):
                matches.append(_build_match_entry(rel, idx, line, pattern))
                if len(matches) >= max_results:
                    return {"matches": matches, "truncated": True}
    return {"matches": matches, "truncated": truncated}


def _apply_preserve_case(matched: str, replacement: str) -> str:
    if not replacement:
        return replacement
    if matched.isupper():
        return replacement.upper()
    if matched.islower():
        return replacement.lower()
    if matched[:1].isupper() and matched[1:].islower():
        return replacement[:1].upper() + replacement[1:].lower()
    return replacement


def replace_project_text(
    root: Path,
    *,
    query: str,
    replacement: str,
    rel_scope: str = ".",
    case_sensitive: bool = False,
    whole_word: bool = False,
    use_regex: bool = False,
    preserve_case: bool = False,
    include_glob: str = "",
    exclude_glob: str = "",
    include_ignored: bool = False,
    target_path: str | None = None,
    target_line: int | None = None,
) -> dict[str, Any]:
    """Reemplaza coincidencias en uno o varios archivos dentro del workspace confinado."""
    if not query or not query.strip():
        raise ValueError("El texto a buscar no puede estar vacio.")

    pattern = _compile_search_regex(
        query,
        case_sensitive=case_sensitive,
        whole_word=whole_word,
        use_regex=use_regex,
    )
    resolved_root = root.resolve()

    if target_path:
        rel_list = [resolve_safe_path(resolved_root, target_path).relative_to(resolved_root).as_posix()]
    else:
        found = search_project_text(
            resolved_root,
            query,
            rel_scope=rel_scope,
            max_results=5000,
            include_ignored=include_ignored,
            case_sensitive=case_sensitive,
            whole_word=whole_word,
            use_regex=use_regex,
            include_glob=include_glob,
            exclude_glob=exclude_glob,
        )
        if found.get("error"):
            raise ValueError(str(found["error"]))
        rel_list = list(dict.fromkeys(m["path"] for m in found["matches"]))

    def _sub_fn(m: re.Match[str]) -> str:
        expanded = m.expand(replacement) if use_regex else replacement
        return _apply_preserve_case(m.group(0), expanded) if preserve_case else expanded

    files_modified = 0
    total_replacements = 0
    modified_paths: list[str] = []

    for rel in rel_list:
        fpath = resolve_safe_path(resolved_root, rel)
        if not fpath.exists() or not fpath.is_file():
            continue
        try:
            content = fpath.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        if target_line is not None:
            lines = content.splitlines(keepends=True)
            if not (1 <= target_line <= len(lines)):
                continue
            line_raw = lines[target_line - 1]
            eol = ""
            if line_raw.endswith("\r\n"):
                body, eol = line_raw[:-2], "\r\n"
            elif line_raw.endswith("\n"):
                body, eol = line_raw[:-1], "\n"
            else:
                body = line_raw
            new_body, count = pattern.subn(_sub_fn, body)
            if count == 0:
                continue
            lines[target_line - 1] = new_body + eol
            new_content = "".join(lines)
        else:
            new_content, count = pattern.subn(_sub_fn, content)

        if count > 0 and new_content != content:
            fpath.write_text(new_content, encoding="utf-8")
            files_modified += 1
            total_replacements += count
            modified_paths.append(rel)

    return {
        "ok": True,
        "files_modified": files_modified,
        "replacements": total_replacements,
        "modified_paths": modified_paths,
    }
