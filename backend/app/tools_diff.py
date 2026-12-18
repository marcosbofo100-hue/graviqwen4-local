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


def _collect_top_level_python_exports(tree: ast.Module) -> set[str] | None:
    """Recolecta simbolos definidos/exportados a nivel de modulo; None si es dinamico (import *, __getattr__)."""
    exports: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if stmt.name == "__getattr__":
                return None
            exports.add(stmt.name)
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                exports.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(stmt, ast.ImportFrom):
            for alias in stmt.names:
                if alias.name == "*":
                    return None
                exports.add(alias.asname or alias.name)
        elif isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                names: set[str] = set()
                _collect_target_names(tgt, names)
                for n in names:
                    exports.add(n)
                    if n == "__all__" and isinstance(stmt.value, (ast.List, ast.Tuple, ast.Set)):
                        for elt in stmt.value.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                exports.add(elt.value)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            exports.add(stmt.target.id)
        elif isinstance(stmt, (ast.If, ast.Try)):
            # Recolectar definiciones condicionales a nivel de modulo (p. ej. try/except ImportError)
            for sub in ast.walk(stmt):
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    exports.add(sub.name)
                elif isinstance(sub, ast.Import):
                    for alias in sub.names:
                        exports.add(alias.asname or alias.name.split(".")[0])
                elif isinstance(sub, ast.ImportFrom):
                    for alias in sub.names:
                        if alias.name == "*":
                            return None
                        exports.add(alias.asname or alias.name)
                elif isinstance(sub, ast.Assign):
                    for tgt in sub.targets:
                        _collect_target_names(tgt, exports)
                elif isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name):
                    exports.add(sub.target.id)
    return exports


def _check_broken_local_python_imports(
    tree: ast.Module,
    rel_path: str,
    project_root: Path | None,
) -> str | None:
    """Detecta imports relativos rotos o simbolos inexistentes en modulos locales del proyecto."""
    if project_root is None:
        return None
    try:
        file_dir = (project_root / rel_path).resolve().parent
    except OSError:
        return None
    if not file_dir.exists():
        return None

    missing_mods: list[str] = []
    missing_syms: list[str] = []
    parsed_cache: dict[Path, set[str] | None] = {}

    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.level:
            continue
        base = file_dir
        for _ in range(node.level - 1):
            base = base.parent
        if not base.exists():
            continue

        if node.module:
            parts = node.module.split(".")
            cand_py = base.joinpath(*parts).with_suffix(".py")
            cand_pkg = base.joinpath(*parts) / "__init__.py"
            target_file = cand_py if cand_py.is_file() else (cand_pkg if cand_pkg.is_file() else None)
            if target_file is None:
                dots = "." * node.level
                missing_mods.append(f"`{dots}{node.module}` (L{node.lineno})")
                continue
        else:
            cand_pkg = base / "__init__.py"
            target_file = cand_pkg if cand_pkg.is_file() else None

        if target_file is None:
            continue
        if target_file not in parsed_cache:
            try:
                src = _read_text_raw(target_file)
                mod_tree = ast.parse(src, filename=str(target_file))
                parsed_cache[target_file] = _collect_top_level_python_exports(mod_tree)
            except (OSError, SyntaxError):
                parsed_cache[target_file] = None
        exports = parsed_cache[target_file]
        if exports is None:
            continue
        for alias in node.names:
            if alias.name == "*":
                continue
            if alias.name in exports:
                continue
            if target_file.name == "__init__.py":
                sub_py = target_file.parent / f"{alias.name}.py"
                sub_pkg = target_file.parent / alias.name / "__init__.py"
                if sub_py.is_file() or sub_pkg.is_file():
                    continue
            mod_label = ("." * node.level) + (node.module or "")
            missing_syms.append(f"`{alias.name}` de `{mod_label}` (L{node.lineno})")

    parts_msg: list[str] = []
    if missing_mods:
        parts_msg.append(f"modulos relativos no encontrados: {', '.join(missing_mods[:5])}")
    if missing_syms:
        parts_msg.append(f"simbolos no exportados: {', '.join(missing_syms[:6])}")
    if parts_msg:
        return (
            f"Imports locales rotos en '{rel_path}': {'; '.join(parts_msg)}. "
            "Verifica las rutas o nombres exportados antes de continuar."
        )
    return None


def _check_js_ts_syntax_light(rel_path: str, content: str) -> str | None:
    """Valida balance lexico de delimitadores, comentarios y template literals en JS/TS/JSX/TSX."""
    n = len(content)
    i = 0
    line = 1
    in_line_comment = False
    in_block_comment = False
    block_start_line = 1
    in_str: str | None = None
    str_start_line = 1
    # Stack de contexto: '{', '(', '[', '${' (expresion dentro de template) o '`' (template activo)
    stack: list[tuple[str, int]] = []
    in_template = False
    last_sig_ch = ""

    open_to_close = {"{": "}", "(": ")", "[": "]", "${": "}"}
    close_to_open = {"}": "{", ")": "(", "]": "["}
    regex_prev_chars = set("([{:;,=!&|?+-*%^~")

    while i < n:
        ch = content[i]
        nxt = content[i + 1] if i + 1 < n else ""

        if ch == "\n":
            if in_str is not None:
                return f"Cadena {in_str} sin cerrar en '{rel_path}' (L{str_start_line})."
            in_line_comment = False
            line += 1
            i += 1
            continue

        if in_line_comment:
            i += 1
            continue

        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue

        if in_str is not None:
            if ch == "\\":
                if nxt == "\n":
                    line += 1
                i += 2
                continue
            if ch == in_str:
                in_str = None
                last_sig_ch = '"'
            i += 1
            continue

        if in_template:
            if ch == "\\":
                if nxt == "\n":
                    line += 1
                i += 2
                continue
            if ch == "`":
                if stack and stack[-1][0] == "`":
                    stack.pop()
                in_template = False
                last_sig_ch = "`"
                i += 1
                continue
            if ch == "$" and nxt == "{":
                stack.append(("${", line))
                in_template = False
                last_sig_ch = "{"
                i += 2
                continue
            i += 1
            continue

        # Codigo normal
        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            block_start_line = line
            i += 2
            continue
        if ch == "/" and (not last_sig_ch or last_sig_ch in regex_prev_chars):
            # Intentar consumir regex literal en la misma linea (conservador para no romper </div>)
            j = i + 1
            in_char_class = False
            found_end = -1
            while j < n and content[j] != "\n":
                c2 = content[j]
                if c2 == "\\":
                    j += 2
                    continue
                if c2 == "[":
                    in_char_class = True
                elif c2 == "]":
                    in_char_class = False
                elif c2 == "/" and not in_char_class:
                    found_end = j
                    break
                j += 1
            if found_end != -1:
                i = found_end + 1
                while i < n and content[i].isalpha():
                    i += 1
                last_sig_ch = "/"
                continue

        if ch in ("'", '"'):
            in_str = ch
            str_start_line = line
            i += 1
            continue
        if ch == "`":
            stack.append(("`", line))
            in_template = True
            i += 1
            continue

        if ch in ("{", "(", "["):
            stack.append((ch, line))
            last_sig_ch = ch
            i += 1
            continue
        if ch in ("}", ")", "]"):
            if not stack:
                return f"Delimitador '{ch}' sin apertura en '{rel_path}' (L{line})."
            top_tok, top_line = stack[-1]
            if ch == "}" and top_tok == "${":
                stack.pop()
                in_template = True
                last_sig_ch = "}"
                i += 1
                continue
            expected_open = close_to_open[ch]
            if top_tok != expected_open:
                exp_close = open_to_close.get(top_tok, top_tok)
                return (
                    f"Delimitador desbalanceado en '{rel_path}' (L{line}): "
                    f"se encontro '{ch}' pero se esperaba '{exp_close}' (abierto en L{top_line})."
                )
            stack.pop()
            last_sig_ch = ch
            i += 1
            continue

        if not ch.isspace():
            last_sig_ch = ch
        i += 1

    if in_block_comment:
        return f"Comentario de bloque /* sin cerrar en '{rel_path}' (abierto en L{block_start_line})."
    if in_str is not None:
        return f"Cadena {in_str} sin cerrar en '{rel_path}' (abierta en L{str_start_line})."
    if stack:
        top_tok, top_line = stack[-1]
        if top_tok == "`":
            return f"Template literal (`) sin cerrar en '{rel_path}' (abierto en L{top_line})."
        return f"Delimitador '{top_tok}' sin cerrar en '{rel_path}' (abierto en L{top_line})."
    return None


def _check_css_syntax_light(rel_path: str, content: str) -> str | None:
    """Valida balance de llaves, parentesis, comentarios y cadenas en CSS/SCSS."""
    n = len(content)
    i = 0
    line = 1
    in_block_comment = False
    block_start = 1
    in_str: str | None = None
    str_start = 1
    stack: list[tuple[str, int]] = []
    close_to_open = {"}": "{", ")": "("}
    open_to_close = {"{": "}", "(": ")"}

    while i < n:
        ch = content[i]
        nxt = content[i + 1] if i + 1 < n else ""
        if ch == "\n":
            line += 1
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue
        if in_str is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            block_start = line
            i += 2
            continue
        if ch == "/" and nxt == "/" and rel_path.lower().endswith(".scss"):
            nl = content.find("\n", i + 2)
            if nl == -1:
                break
            line += 1
            i = nl + 1
            continue
        if ch in ("'", '"'):
            in_str = ch
            str_start = line
            i += 1
            continue
        if ch in ("{", "("):
            stack.append((ch, line))
            i += 1
            continue
        if ch in ("}", ")"):
            if not stack:
                return f"Delimitador CSS '{ch}' sin apertura en '{rel_path}' (L{line})."
            top_tok, top_line = stack[-1]
            if top_tok != close_to_open[ch]:
                return (
                    f"Delimitador CSS desbalanceado en '{rel_path}' (L{line}): "
                    f"se encontro '{ch}' pero se esperaba '{open_to_close[top_tok]}' (abierto en L{top_line})."
                )
            stack.pop()
            i += 1
            continue
        i += 1

    if in_block_comment:
        return f"Comentario CSS /* sin cerrar en '{rel_path}' (abierto en L{block_start})."
    if in_str is not None:
        return f"Cadena CSS {in_str} sin cerrar en '{rel_path}' (abierta en L{str_start})."
    if stack:
        top_tok, top_line = stack[-1]
        return f"Delimitador CSS '{top_tok}' sin cerrar en '{rel_path}' (abierto en L{top_line})."
    return None


def _check_ps1_syntax_light(rel_path: str, content: str) -> str | None:
    """Valida balance de bloques, comentarios <# #>, here-strings y cadenas en PowerShell (.ps1/.psm1)."""
    n = len(content)
    i = 0
    line = 1
    in_line_comment = False
    in_block_comment = False
    block_start = 1
    in_here: str | None = None  # "'" o '"'
    here_start = 1
    in_str: str | None = None
    str_start = 1
    stack: list[tuple[str, int]] = []
    close_to_open = {"}": "{", ")": "(", "]": "["}
    open_to_close = {"{": "}", "(": ")", "[": "]"}

    while i < n:
        ch = content[i]
        nxt = content[i + 1] if i + 1 < n else ""

        if in_here is not None:
            # Cierre de here-string: inicio de linea con '@ o "@
            at_bol = i == 0 or content[i - 1] == "\n"
            if at_bol and ch == in_here and nxt == "@":
                in_here = None
                i += 2
                continue
            if ch == "\n":
                line += 1
            i += 1
            continue

        if ch == "\n":
            in_line_comment = False
            line += 1
            i += 1
            continue

        if in_line_comment:
            i += 1
            continue

        if in_block_comment:
            if ch == "#" and nxt == ">":
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue

        if in_str is not None:
            if in_str == '"' and ch == "`":
                if nxt == "\n":
                    line += 1
                i += 2
                continue
            if ch == in_str:
                if nxt == in_str:
                    i += 2
                    continue
                in_str = None
            i += 1
            continue

        if ch == "<" and nxt == "#":
            in_block_comment = True
            block_start = line
            i += 2
            continue
        if ch == "#":
            in_line_comment = True
            i += 1
            continue
        if ch == "@" and nxt in ("'", '"'):
            # Here-string valido si le sigue fin de linea (con posibles espacios)
            j = i + 2
            while j < n and content[j] in (" ", "\t", "\r"):
                j += 1
            if j < n and content[j] == "\n":
                in_here = nxt
                here_start = line
                line += 1
                i = j + 1
                continue
        if ch in ("'", '"'):
            in_str = ch
            str_start = line
            i += 1
            continue
        if ch in ("{", "(", "["):
            stack.append((ch, line))
            i += 1
            continue
        if ch in ("}", ")", "]"):
            if not stack:
                return f"Delimitador PowerShell '{ch}' sin apertura en '{rel_path}' (L{line})."
            top_tok, top_line = stack[-1]
            if top_tok != close_to_open[ch]:
                return (
                    f"Delimitador PowerShell desbalanceado en '{rel_path}' (L{line}): "
                    f"se encontro '{ch}' pero se esperaba '{open_to_close[top_tok]}' (abierto en L{top_line})."
                )
            stack.pop()
            i += 1
            continue
        i += 1

    if in_block_comment:
        return f"Comentario PowerShell <# sin cerrar en '{rel_path}' (abierto en L{block_start})."
    if in_here is not None:
        return f"Here-string PowerShell @{in_here} sin cerrar en '{rel_path}' (abierto en L{here_start})."
    if in_str is not None:
        return f"Cadena PowerShell {in_str} sin cerrar en '{rel_path}' (abierta en L{str_start})."
    if stack:
        top_tok, top_line = stack[-1]
        return f"Delimitador PowerShell '{top_tok}' sin cerrar en '{rel_path}' (abierto en L{top_line})."
    return None


def _check_html_syntax_light(rel_path: str, content: str) -> str | None:
    """Valida comentarios HTML y cierre de bloques criticos <script> y <style>."""
    # Comprobar comentarios HTML sin cerrar
    pos = 0
    while True:
        start = content.find("<!--", pos)
        if start == -1:
            break
        end = content.find("-->", start + 4)
        if end == -1:
            ln = content.count("\n", 0, start) + 1
            return f"Comentario HTML <!-- sin cerrar en '{rel_path}' (abierto en L{ln})."
        pos = end + 3

    cleaned = re.sub(r"<!--.*?-->", "", content, flags=re.DOTALL)
    for tag in ("script", "style"):
        opens = len(re.findall(rf"<{tag}\b[^>]*?(?<!/)>", cleaned, flags=re.IGNORECASE))
        closes = len(re.findall(rf"</{tag}\s*>", cleaned, flags=re.IGNORECASE))
        if opens != closes:
            return (
                f"Etiquetas <{tag}> desbalanceadas en '{rel_path}': "
                f"{opens} apertura(s) vs {closes} cierre(s)."
            )
    return None


def _check_syntax_light(
    rel_path: str,
    content: str,
    project_root: Path | None = None,
) -> str | None:
    """Validacion ligera (<20 ms) de sintaxis y nombres/imports para .py, .json, .ts/.tsx/.js/.jsx, .css, .ps1 y .html."""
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
        return _check_broken_local_python_imports(tree, rel_path, project_root)
    if lower.endswith(".json"):
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            return f"JSON invalido en L{exc.lineno}:C{exc.colno}: {exc.msg}"
        return None
    if lower.endswith((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")):
        return _check_js_ts_syntax_light(rel_path, content)
    if lower.endswith((".css", ".scss")):
        return _check_css_syntax_light(rel_path, content)
    if lower.endswith((".ps1", ".psm1")):
        return _check_ps1_syntax_light(rel_path, content)
    if lower.endswith((".html", ".htm")):
        return _check_html_syntax_light(rel_path, content)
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


def _format_python_signature(node: ast.FunctionDef | ast.AsyncFunctionDef, max_chars: int = 120) -> str:
    """Formatea la firma exacta de parametros y retorno de una funcion/metodo Python via ast.unparse."""
    try:
        args_src = ast.unparse(node.args)
    except Exception:
        args_src = ""
    ret_src = ""
    if node.returns is not None:
        try:
            ret_src = f" -> {ast.unparse(node.returns)}"
        except Exception:
            ret_src = ""
    sig = f"({args_src}){ret_src}"
    sig = re.sub(r"\s+", " ", sig).strip()
    if len(sig) > max_chars:
        sig = sig[: max_chars - 3].rstrip() + "..."
    return sig


def _extract_jsts_signature_line(lines: list[str], start_idx: int, max_chars: int = 130) -> str:
    """Extrae la firma compacta de una declaracion JS/TS aunque sus parametros ocupen varias lineas."""
    first = lines[start_idx].strip()
    if "(" not in first:
        return first[:max_chars]
    buf = [first]
    paren_balance = first.count("(") - first.count(")")
    j = start_idx + 1
    while paren_balance > 0 and j < len(lines) and (j - start_idx) <= 8:
        seg = lines[j].strip()
        if seg:
            buf.append(seg)
            paren_balance += seg.count("(") - seg.count(")")
        j += 1
    joined = re.sub(r"\s+", " ", " ".join(buf)).strip()
    # Recortar cuerpo si aparece '{' tras cerrar los parametros
    close_pos = joined.rfind(")")
    if close_pos != -1:
        brace_pos = joined.find("{", close_pos)
        if brace_pos != -1:
            joined = joined[:brace_pos].rstrip()
    if len(joined) > max_chars:
        joined = joined[: max_chars - 3].rstrip() + "..."
    return joined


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
                        bases = ""
                        if child.bases:
                            try:
                                base_str = ", ".join(ast.unparse(b) for b in child.bases)
                                bases = f"({base_str[:60]})"
                            except Exception:
                                bases = ""
                        items.append(f"L{child.lineno}-L{end_ln}: class {prefix}{child.name}{bases}")
                        _walk(child, f"{prefix}{child.name}.")
                    elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        kind = "async def" if isinstance(child, ast.AsyncFunctionDef) else "def"
                        end_ln = getattr(child, "end_lineno", child.lineno)
                        sig = _format_python_signature(child)
                        items.append(f"L{child.lineno}-L{end_ln}: {kind} {prefix}{child.name}{sig}")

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
                sig_line = _extract_jsts_signature_line(lines, idx - 1)
                items.append(f"L{idx}: {sig_line}")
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


def _leading_ws(line: str) -> str:
    i = 0
    while i < len(line) and line[i] in (" ", "\t"):
        i += 1
    return line[:i]


def _reindent_replacement(replacement: str, target_lead: str, actual_lead: str, *, eol: str, keep_trailing_eol: bool) -> str:
    """Ajusta la indentacion de `replacement` segun el desplazamiento uniforme entre `target` y el archivo real."""
    if not replacement:
        return ""
    repl_lines = replacement.splitlines(keepends=False)
    had_trailing_nl = replacement.endswith(("\n", "\r"))
    out_lines: list[str] = []
    if actual_lead.startswith(target_lead):
        add_prefix = actual_lead[len(target_lead) :]
        for ln in repl_lines:
            out_lines.append((add_prefix + ln) if ln.strip() else ln)
    elif target_lead.startswith(actual_lead):
        strip_prefix = target_lead[len(actual_lead) :]
        for ln in repl_lines:
            if ln.strip() and ln.startswith(strip_prefix):
                out_lines.append(ln[len(strip_prefix) :])
            else:
                out_lines.append(ln)
    else:
        # Diferente mezcla tabs/espacios: ajustar por longitud numerica solo cuando todos usan espacios
        diff = len(actual_lead) - len(target_lead)
        for ln in repl_lines:
            if not ln.strip():
                out_lines.append(ln)
            elif diff > 0:
                out_lines.append((" " * diff) + ln)
            elif diff < 0:
                cut = min(-diff, len(_leading_ws(ln)))
                out_lines.append(ln[cut:])
            else:
                out_lines.append(ln)
    joined = eol.join(out_lines)
    if keep_trailing_eol or had_trailing_nl:
        joined += eol
    return joined


def _find_flexible_line_span(
    original: str,
    target: str,
    replacement: str,
) -> tuple[int, int, str] | None:
    """Fallback seguro de edit_file tolerante a espacios finales o desplazamiento uniforme de indentacion.

    Solo aplica si el bloque coincide EXACTAMENTE 1 vez en el archivo y conserva la estructura
    relativa de indentacion entre lineas no vacias (cero ediciones ambiguas).
    """
    t_lines = target.splitlines(keepends=False)
    if not t_lines or not any(ln.strip() for ln in t_lines):
        return None

    orig_lines = original.splitlines(keepends=True)
    m = len(t_lines)
    if m > len(orig_lines):
        return None

    offsets: list[int] = []
    pos = 0
    for ln in orig_lines:
        offsets.append(pos)
        pos += len(ln)
    offsets.append(pos)

    eol = "\r\n" if "\r\n" in original else "\n"
    target_ended_nl = target.endswith(("\n", "\r"))

    def _span_for_window(start_idx: int) -> tuple[int, int, bool]:
        s_off = offsets[start_idx]
        last_line = orig_lines[start_idx + m - 1]
        e_off = offsets[start_idx + m]
        last_had_nl = last_line.endswith(("\n", "\r"))
        if not target_ended_nl and last_had_nl:
            # No consumir el salto de linea final si el target no lo incluia
            trim = 2 if last_line.endswith("\r\n") else 1
            return s_off, e_off - trim, False
        return s_off, e_off, last_had_nl

    # Paso 1: coincidencia exacta ignorando solo espacios al final de linea
    t_rstripped = [ln.rstrip(" \t\r\n") for ln in t_lines]
    pass1_hits: list[int] = []
    for i in range(len(orig_lines) - m + 1):
        if all(orig_lines[i + k].rstrip(" \t\r\n") == t_rstripped[k] for k in range(m)):
            pass1_hits.append(i)
    if len(pass1_hits) == 1:
        s_off, e_off, keep_nl = _span_for_window(pass1_hits[0])
        adapted_r = _match_eol(replacement, original)
        if keep_nl and adapted_r and not adapted_r.endswith(("\n", "\r")):
            adapted_r += eol
        return (s_off, e_off, adapted_r)
    if len(pass1_hits) > 1:
        return None

    # Paso 2: coincidencia por contenido stripped con desplazamiento UNIFORME de indentacion
    t_stripped = [ln.strip() for ln in t_lines]
    t_leads = [_leading_ws(ln) for ln in t_lines]
    first_ne = next(k for k, s in enumerate(t_stripped) if s)
    pass2_hits: list[tuple[int, str, str]] = []

    for i in range(len(orig_lines) - m + 1):
        if not all(orig_lines[i + k].strip() == t_stripped[k] for k in range(m)):
            continue
        actual_lead_0 = _leading_ws(orig_lines[i + first_ne])
        target_lead_0 = t_leads[first_ne]
        delta_len = len(actual_lead_0) - len(target_lead_0)
        consistent = True
        for k in range(m):
            if not t_stripped[k]:
                continue
            a_lead = _leading_ws(orig_lines[i + k])
            t_lead = t_leads[k]
            if (len(a_lead) - len(t_lead)) != delta_len:
                consistent = False
                break
        if consistent:
            pass2_hits.append((i, target_lead_0, actual_lead_0))

    if len(pass2_hits) != 1:
        return None

    hit_idx, t_lead_0, a_lead_0 = pass2_hits[0]
    s_off, e_off, keep_nl = _span_for_window(hit_idx)
    reindented = _reindent_replacement(
        replacement,
        t_lead_0,
        a_lead_0,
        eol=eol,
        keep_trailing_eol=keep_nl,
    )
    return (s_off, e_off, reindented)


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