"""Utilidades de diff, escritura atómica y esquema de archivos (extraído de tools.py).

Funciones puras de texto/disco y las operaciones apply/revert de diffs
sobre SQLite. No depende de la clase ToolExecutor.
"""

from __future__ import annotations

import ast
import builtins
import difflib
import json
import re
from pathlib import Path
from typing import Any

from .storage import Storage
from .workspace import WorkspaceSecurityError, resolve_safe_path


MAX_TOOL_OUTPUT_CHARS = 12_000


def _is_git_internal_path(rel_path: str) -> bool:
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    return ".git" in parts


_PY_BUILTINS = frozenset(dir(builtins)) | {
    "__name__",
    "__file__",
    "__doc__",
    "__package__",
    "__spec__",
    "__annotations__",
    "__builtins__",
    "__cached__",
    "__loader__",
    "__debug__",
}


def _collect_target_names(node: ast.AST, dest: set[str]) -> None:
    """Recoge todos los identificadores enlazados por un destino de asignacion/for/with/match."""
    if isinstance(node, ast.Name):
        dest.add(node.id)
    elif isinstance(node, (ast.Tuple, ast.List, ast.Starred)):
        elts = getattr(node, "elts", None)
        if elts is not None:
            for e in elts:
                _collect_target_names(e, dest)
        elif hasattr(node, "value"):
            _collect_target_names(node.value, dest)
    elif isinstance(node, ast.MatchAs):
        if node.name:
            dest.add(node.name)
        if node.pattern is not None:
            _collect_target_names(node.pattern, dest)
    elif isinstance(node, ast.MatchStar) and node.name:
        dest.add(node.name)
    elif isinstance(node, ast.MatchMapping):
        if node.rest:
            dest.add(node.rest)
        for p in node.patterns:
            _collect_target_names(p, dest)
    elif isinstance(node, (ast.MatchSequence, ast.MatchOr)):
        for p in node.patterns:
            _collect_target_names(p, dest)
    elif isinstance(node, ast.MatchClass):
        for p in node.patterns:
            _collect_target_names(p, dest)
        for p in node.kwd_patterns:
            _collect_target_names(p, dest)


def _collect_scope_bindings(stmts: list[ast.stmt], dest: set[str]) -> bool:
    """Recoge los nombres definidos directamente en un bloque (sin descender a def/class internos).

    Devuelve True si encuentra un `from ... import *` (en cuyo caso conviene omitir el chequeo).
    """
    has_star_import = False
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            dest.add(stmt.name)
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                dest.add(alias.asname or alias.name.split(".", 1)[0])
        elif isinstance(stmt, ast.ImportFrom):
            for alias in stmt.names:
                if alias.name == "*":
                    has_star_import = True
                else:
                    dest.add(alias.asname or alias.name)
        elif isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                _collect_target_names(t, dest)
        elif isinstance(stmt, ast.AnnAssign):
            _collect_target_names(stmt.target, dest)
        elif isinstance(stmt, ast.AugAssign):
            _collect_target_names(stmt.target, dest)
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            _collect_target_names(stmt.target, dest)
            has_star_import |= _collect_scope_bindings(stmt.body, dest)
            has_star_import |= _collect_scope_bindings(stmt.orelse, dest)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                if item.optional_vars is not None:
                    _collect_target_names(item.optional_vars, dest)
            has_star_import |= _collect_scope_bindings(stmt.body, dest)
        elif isinstance(stmt, ast.If):
            has_star_import |= _collect_scope_bindings(stmt.body, dest)
            has_star_import |= _collect_scope_bindings(stmt.orelse, dest)
        elif isinstance(stmt, ast.While):
            has_star_import |= _collect_scope_bindings(stmt.body, dest)
            has_star_import |= _collect_scope_bindings(stmt.orelse, dest)
        elif isinstance(stmt, ast.Try) or (hasattr(ast, "TryStar") and isinstance(stmt, ast.TryStar)):
            has_star_import |= _collect_scope_bindings(stmt.body, dest)
            for h in stmt.handlers:
                if h.name:
                    dest.add(h.name)
                has_star_import |= _collect_scope_bindings(h.body, dest)
            has_star_import |= _collect_scope_bindings(stmt.orelse, dest)
            has_star_import |= _collect_scope_bindings(stmt.finalbody, dest)
        elif isinstance(stmt, ast.Match):
            for case in stmt.cases:
                _collect_target_names(case.pattern, dest)
                has_star_import |= _collect_scope_bindings(case.body, dest)
        elif isinstance(stmt, (ast.Global, ast.Nonlocal)):
            dest.update(stmt.names)
        # Recoge operadores walrus (:=) dentro de expresiones de este mismo scope
        for sub in ast.iter_child_nodes(stmt):
            if not isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                for inner in ast.walk(sub):
                    if isinstance(inner, ast.NamedExpr) and isinstance(inner.target, ast.Name):
                        dest.add(inner.target.id)
    return has_star_import


def _find_undefined_python_names(tree: ast.Module) -> list[tuple[str, int]]:
    """Detecta referencias a nombres no definidos (posibles NameError) respetando scopes lexicos."""
    mod_bindings: set[str] = set(_PY_BUILTINS)
    if _collect_scope_bindings(tree.body, mod_bindings):
        return []

    future_annotations = any(
        isinstance(s, ast.ImportFrom)
        and s.module == "__future__"
        and any(a.name == "annotations" for a in s.names)
        for s in tree.body
    )

    found: dict[str, int] = {}

    def _visit_expr(node: ast.AST | None, env: set[str], *, in_annotation: bool = False) -> None:
        if node is None:
            return
        if in_annotation and future_annotations:
            return
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load) and node.id not in env and node.id not in found:
                found[node.id] = int(getattr(node, "lineno", 0) or 0)
            return
        if isinstance(node, ast.Lambda):
            l_env = set(env)
            for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                l_env.add(a.arg)
            if node.args.vararg:
                l_env.add(node.args.vararg.arg)
            if node.args.kwarg:
                l_env.add(node.args.kwarg.arg)
            for d in list(node.args.defaults) + [x for x in node.args.kw_defaults if x is not None]:
                _visit_expr(d, env)
            _visit_expr(node.body, l_env)
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            c_env = set(env)
            for gen in node.generators:
                _visit_expr(gen.iter, c_env)
                _collect_target_names(gen.target, c_env)
                for cond in gen.ifs:
                    _visit_expr(cond, c_env)
            if isinstance(node, ast.DictComp):
                _visit_expr(node.key, c_env)
                _visit_expr(node.value, c_env)
            else:
                _visit_expr(node.elt, c_env)
            return
        if isinstance(node, ast.NamedExpr):
            _visit_expr(node.value, env)
            return
        for child in ast.iter_child_nodes(node):
            _visit_expr(child, env, in_annotation=in_annotation)

    def _visit_stmts(stmts: list[ast.stmt], env: set[str], *, is_class_body: bool = False) -> None:
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in stmt.decorator_list:
                    _visit_expr(dec, env)
                for d in list(stmt.args.defaults) + [x for x in stmt.args.kw_defaults if x is not None]:
                    _visit_expr(d, env)
                for a in stmt.args.posonlyargs + stmt.args.args + stmt.args.kwonlyargs:
                    _visit_expr(a.annotation, env, in_annotation=True)
                if stmt.args.vararg:
                    _visit_expr(stmt.args.vararg.annotation, env, in_annotation=True)
                if stmt.args.kwarg:
                    _visit_expr(stmt.args.kwarg.annotation, env, in_annotation=True)
                _visit_expr(stmt.returns, env, in_annotation=True)

                fn_env = set(env)
                for a in stmt.args.posonlyargs + stmt.args.args + stmt.args.kwonlyargs:
                    fn_env.add(a.arg)
                if stmt.args.vararg:
                    fn_env.add(stmt.args.vararg.arg)
                if stmt.args.kwarg:
                    fn_env.add(stmt.args.kwarg.arg)
                if _collect_scope_bindings(stmt.body, fn_env):
                    continue
                _visit_stmts(stmt.body, fn_env)
            elif isinstance(stmt, ast.ClassDef):
                for dec in stmt.decorator_list:
                    _visit_expr(dec, env)
                for b in stmt.bases:
                    _visit_expr(b, env)
                for kw in stmt.keywords:
                    _visit_expr(kw.value, env)
                cls_local: set[str] = set()
                if _collect_scope_bindings(stmt.body, cls_local):
                    continue
                # Los metodos de clase ven el scope externo (no los atributos de la clase sin self.)
                cls_body_env = set(env) | cls_local
                for cstmt in stmt.body:
                    if isinstance(cstmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        _visit_stmts([cstmt], env)
                    else:
                        _visit_stmts([cstmt], cls_body_env, is_class_body=True)
            elif isinstance(stmt, ast.AnnAssign):
                _visit_expr(stmt.annotation, env, in_annotation=True)
                _visit_expr(stmt.value, env)
            elif isinstance(stmt, ast.If):
                # No reportar nombres dentro de ramas `if TYPE_CHECKING:`
                is_tc = (
                    (isinstance(stmt.test, ast.Name) and stmt.test.id == "TYPE_CHECKING")
                    or (isinstance(stmt.test, ast.Attribute) and stmt.test.attr == "TYPE_CHECKING")
                )
                _visit_expr(stmt.test, env)
                if not is_tc:
                    _visit_stmts(stmt.body, env, is_class_body=is_class_body)
                _visit_stmts(stmt.orelse, env, is_class_body=is_class_body)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                _visit_expr(stmt.iter, env)
                _visit_stmts(stmt.body, env, is_class_body=is_class_body)
                _visit_stmts(stmt.orelse, env, is_class_body=is_class_body)
            elif isinstance(stmt, ast.While):
                _visit_expr(stmt.test, env)
                _visit_stmts(stmt.body, env, is_class_body=is_class_body)
                _visit_stmts(stmt.orelse, env, is_class_body=is_class_body)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    _visit_expr(item.context_expr, env)
                _visit_stmts(stmt.body, env, is_class_body=is_class_body)
            elif isinstance(stmt, ast.Try) or (hasattr(ast, "TryStar") and isinstance(stmt, ast.TryStar)):
                _visit_stmts(stmt.body, env, is_class_body=is_class_body)
                for h in stmt.handlers:
                    _visit_expr(h.type, env)
                    _visit_stmts(h.body, env, is_class_body=is_class_body)
                _visit_stmts(stmt.orelse, env, is_class_body=is_class_body)
                _visit_stmts(stmt.finalbody, env, is_class_body=is_class_body)
            elif isinstance(stmt, ast.Match):
                _visit_expr(stmt.subject, env)
                for case in stmt.cases:
                    _visit_expr(case.guard, env)
                    _visit_stmts(case.body, env, is_class_body=is_class_body)
            elif isinstance(stmt, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.Pass, ast.Break, ast.Continue)):
                continue
            else:
                for child in ast.iter_child_nodes(stmt):
                    _visit_expr(child, env)

    _visit_stmts(tree.body, mod_bindings)
    return sorted(found.items(), key=lambda x: x[1])


def _check_syntax_light(rel_path: str, content: str) -> str | None:
    """Validacion ligera (<10 ms) de sintaxis y nombres no definidos para .py y .json tras editar."""
    lower = rel_path.lower()
    if lower.endswith(".py"):
        try:
            tree = ast.parse(content, filename=rel_path)
        except SyntaxError as exc:
            return f"Error de sintaxis Python en L{exc.lineno or '?'}: {exc.msg}"
        undef = _find_undefined_python_names(tree)
        if undef:
            sample = ", ".join(f"`{name}` (L{ln})" for name, ln in undef[:8])
            extra = f" (+{len(undef) - 8} mas)" if len(undef) > 8 else ""
            return (
                f"Posibles nombres sin definir (NameError) en '{rel_path}': {sample}{extra}. "
                "Verifica imports o definiciones faltantes antes de continuar."
            )
    elif lower.endswith(".json"):
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            return f"JSON invalido en L{exc.lineno}:C{exc.colno}: {exc.msg}"
    return None


def _truncate(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[salida truncada a {limit} caracteres]"


def _read_text_raw(target_path: Path) -> str:
    """Lee UTF-8 preservando exactamente los saltos de linea originales (sin traduccion CRLF)."""
    with target_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        return f.read()


def _write_text_raw(target_path: Path, content: str) -> None:
    """Escribe UTF-8 preservando exactamente los saltos de linea de `content`."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    with target_path.open("w", encoding="utf-8", newline="") as f:
        f.write(content)


def _read_head_bytes(target_path: Path, limit: int = 4096) -> bytes:
    with target_path.open("rb") as f:
        return f.read(limit)


def extract_file_outline_sync(
    project_root: Path,
    rel_path: str,
    *,
    max_items: int = 200,
    max_output_chars: int = MAX_TOOL_OUTPUT_CHARS,
) -> dict[str, Any]:
    """Extrae simbolos, funciones o secciones clave con rangos de linea (reusable en tools y Context Pack)."""
    try:
        target = resolve_safe_path(project_root, rel_path)
    except WorkspaceSecurityError as exc:
        return {"ok": False, "error": str(exc)}
    if not target.exists() or not target.is_file():
        return {"ok": False, "error": f"Archivo no encontrado: {rel_path}"}
    try:
        if target.stat().st_size > 2_000_000:
            return {"ok": False, "error": f"Archivo demasiado grande para esquema automatico: {rel_path}"}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}

    head = _read_head_bytes(target, 4096)
    if b"\x00" in head:
        return {"ok": False, "error": f"El archivo '{rel_path}' parece binario."}

    text = _read_text_raw(target)
    lines = text.splitlines()
    total_lines = len(lines)
    rel = target.relative_to(project_root).as_posix()
    ext = target.suffix.lower()

    items: list[str] = []
    if ext == ".py":
        try:
            tree = ast.parse(text)

            def _walk(node: ast.AST, prefix: str = "") -> None:
                for child in ast.iter_child_nodes(node):
                    if isinstance(child, ast.ClassDef):
                        end_ln = getattr(child, "end_lineno", child.lineno)
                        items.append(f"L{child.lineno}-L{end_ln}: class {prefix}{child.name}")
                        _walk(child, f"{prefix}{child.name}.")
                    elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        kind = "async def" if isinstance(child, ast.AsyncFunctionDef) else "def"
                        end_ln = getattr(child, "end_lineno", child.lineno)
                        items.append(f"L{child.lineno}-L{end_ln}: {kind} {prefix}{child.name}()")

            _walk(tree)
        except SyntaxError:
            items = []

    if not items and ext in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".py"}:
        pat = re.compile(
            r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function\*?|class|interface|type|enum|def)\s+([A-Za-z_][\w$]*)"
            r"|^\s*(?:export\s+)?const\s+([A-Za-z_][\w$]*)\s*=\s*(?:memo\(|forwardRef\(|async\s*\(|\(|[A-Za-z_][\w$]*\s*=>)"
        )
        for idx, ln in enumerate(lines, start=1):
            if pat.match(ln):
                items.append(f"L{idx}: {ln.strip()[:100]}")
    elif not items and ext in {".css", ".scss", ".less"}:
        sec_pat = re.compile(
            r"^\s*/\*\s*[=\-]{3,}\s*(.+?)\s*[=\-]*\s*\*/|^\s*(@media|@keyframes|[.#][A-Za-z_][\w\-]*[^{]*)\{"
        )
        for idx, ln in enumerate(lines, start=1):
            if sec_pat.match(ln):
                items.append(f"L{idx}: {ln.strip()[:100]}")
    elif not items and ext in {".md", ".mdx"}:
        for idx, ln in enumerate(lines, start=1):
            if re.match(r"^\s{0,3}#{1,4}\s+\S", ln):
                items.append(f"L{idx}: {ln.strip()[:100]}")
    elif not items and ext in {".html", ".htm", ".vue", ".svelte"}:
        tag_pat = re.compile(
            r"^\s*<(header|nav|main|section|footer|article|aside|script|style)\b[^>]*>|id=[\"']([^\"']+)[\"']",
            re.IGNORECASE,
        )
        for idx, ln in enumerate(lines, start=1):
            if tag_pat.search(ln):
                items.append(f"L{idx}: {ln.strip()[:100]}")
    elif not items and ext == ".json":
        for idx, ln in enumerate(lines, start=1):
            if re.match(r'^\s{2}"[^"]+"\s*:', ln):
                items.append(f"L{idx}: {ln.strip()[:100]}")

    truncated = len(items) > max_items
    shown = items[:max_items]
    return {
        "ok": True,
        "path": rel,
        "total_lines": total_lines,
        "symbol_count": len(items),
        "truncated": truncated,
        "outline": (
            _truncate("\n".join(shown), max_output_chars)
            if shown
            else "(sin simbolos estructurales detectados; usa read_file por tramos de lineas)"
        ),
    }


def _match_eol(text: str, reference: str) -> str:
    """Si `reference` usa CRLF y `text` solo usa LF, adapta `text` a CRLF."""
    if "\r\n" in reference and "\r\n" not in text and "\n" in text:
        return text.replace("\n", "\r\n")
    return text


def _find_closest_line_hint(original: str, target: str) -> str:
    """Devuelve pista con numero de linea aproximado cuando falla un bloque target."""
    probe = next((ln.strip() for ln in target.splitlines() if ln.strip()), "")
    if not probe:
        return ""
    lines = original.splitlines()
    for idx, ln in enumerate(lines, start=1):
        if ln.strip() == probe:
            return f" Hay una linea coincidente cerca de L{idx}; revisa indentacion/saltos."
    probe_lower = probe.lower()
    for idx, ln in enumerate(lines, start=1):
        if probe_lower in ln.lower():
            return f" Posible coincidencia parcial cerca de L{idx}; lee ese rango con read_file."
    best_ratio = 0.0
    best_line = 0
    for idx, ln in enumerate(lines[:2000], start=1):
        stripped = ln.strip().lower()
        if not stripped:
            continue
        ratio = difflib.SequenceMatcher(None, probe_lower, stripped).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_line = idx
    if best_ratio >= 0.55 and best_line > 0:
        return f" Linea similar detectada cerca de L{best_line}; usa read_file para verificar."
    return ""


def _unified_diff(rel_path: str, old: str, new: str, *, is_delete: bool = False) -> str:
    diff_lines = difflib.unified_diff(
        old.splitlines(keepends=True),
        [] if is_delete else new.splitlines(keepends=True),
        fromfile=f"a/{rel_path}",
        tofile="/dev/null" if is_delete else f"b/{rel_path}",
    )
    text = "".join(diff_lines)
    return text if text else "(sin cambios)"


def _is_delete_diff_row(diff: dict[str, Any]) -> bool:
    return (
        bool(diff.get("existed_before"))
        and diff.get("new_content") == ""
        and "\n+++ /dev/null" in str(diff.get("diff_text") or "")
    )


def _diff_line_stats(diff_text: str) -> tuple[int, int]:
    """Cuenta lineas agregadas y eliminadas en un diff unificado."""
    if not diff_text or diff_text == "(sin cambios)":
        return 0, 0
    added = 0
    removed = 0
    for line in diff_text.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return added, removed


def apply_diff_on_disk(storage: Storage, project_root: Path, diff_id: str) -> dict[str, Any]:
    """Aplica en disco un diff pendiente y actualiza su estado en SQLite."""
    diff = storage.get_diff(diff_id)
    if not diff:
        raise KeyError(f"Diff no encontrado: {diff_id}")
    if diff["status"] != "pending":
        raise ValueError(f"Solo se pueden aplicar diffs en estado 'pending' (actual: {diff['status']})")

    target_path = resolve_safe_path(project_root, diff["rel_path"])
    if _is_delete_diff_row(diff):
        if target_path.exists():
            target_path.unlink()
    else:
        _write_text_raw(target_path, diff["new_content"])

    updated = storage.update_diff_status(diff_id, "approved", review_status="accepted")
    assert updated is not None
    return updated


def revert_diff_on_disk(storage: Storage, project_root: Path, diff_id: str) -> dict[str, Any]:
    """Revierte en disco un diff previamente aplicado."""
    diff = storage.get_diff(diff_id)
    if not diff:
        raise KeyError(f"Diff no encontrado: {diff_id}")
    if diff["status"] != "approved":
        raise ValueError(f"Solo se pueden revertir diffs en estado 'approved' (actual: {diff['status']})")

    target_path = resolve_safe_path(project_root, diff["rel_path"])
    if diff["existed_before"]:
        _write_text_raw(target_path, diff["original_content"])
    else:
        if target_path.exists():
            target_path.unlink()

    updated = storage.update_diff_status(diff_id, "reverted", review_status="reverted")
    assert updated is not None
    return updated