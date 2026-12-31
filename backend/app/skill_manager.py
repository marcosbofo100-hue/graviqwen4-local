"""Gestor de habilidades auto-evolutivas (Skills) y curador determinista de higiene.

Soporta dos ambitos:
- `global`: habilidades personales del usuario en `<data>/skills/<slug>/SKILL.md` (aplican en TODOS los proyectos).
- `project`: habilidades del repositorio activo en `<project_root>/.agents/skills/<slug>/SKILL.md`.

Incluye validacion estricta de nombre/frontmatter, escaneo anti-inyeccion y redaccion de secretos,
registro de uso (`.skill_usage.json`), bloqueo por el usuario (`locked`), snapshots reversibles
para Deshacer y curador determinista (inactivos >= 14d -> stale, >= 30d -> archivados sin borrar).
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .memory_guard import detect_memory_threat, sanitize_memory_text

VALID_SKILL_SCOPES = frozenset({"global", "project"})
VALID_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
MAX_SKILL_DESC_CHARS = 240
MAX_SKILL_BODY_CHARS = 32_000
STALE_AFTER_DAYS = 14
ARCHIVE_AFTER_DAYS = 30
USAGE_LEDGER_FILENAME = ".skill_usage.json"
ARCHIVED_DIRNAME = ".archived"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def normalize_skill_scope(scope: str | None, *, default: str = "global") -> str:
    clean = str(scope or "").strip().lower()
    if clean in ("global", "user"):
        return "global"
    if clean in ("project", "repo", "workspace"):
        return "project"
    return default


def validate_skill_name(name: str) -> str | None:
    clean = str(name or "").strip().lower()
    if not clean:
        return "El nombre del skill es obligatorio."
    if not VALID_SKILL_NAME_RE.match(clean):
        return (
            f"Nombre de skill invalido '{name}'. Usa 2-64 caracteres: minusculas, "
            "numeros, guiones, puntos o guiones bajos (empezando por letra o digito)."
        )
    if clean.startswith(".") or ".." in clean or "/" in clean or "\\" in clean:
        return f"Nombre de skill invalido '{name}'."
    return None


def parse_skill_markdown(raw_text: str) -> tuple[dict[str, str], str]:
    """Extrae frontmatter YAML simple y cuerpo de un SKILL.md."""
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
        k, v = stripped.split(":", 1)
        clean_k = k.strip().lower()
        clean_v = v.strip()
        if len(clean_v) >= 2 and clean_v[0] == clean_v[-1] and clean_v[0] in ("'", '"'):
            clean_v = clean_v[1:-1].strip()
        if clean_k:
            meta[clean_k] = clean_v
    return meta, body.strip()


def render_skill_markdown(name: str, description: str, body: str) -> str:
    """Serializa un SKILL.md estandar agentskills.io con frontmatter YAML limpio."""
    safe_desc = " ".join(str(description or "").split()).strip()[:MAX_SKILL_DESC_CHARS]
    safe_desc_yaml = safe_desc.replace("\\", "\\\\").replace('"', '\\"')
    clean_body = str(body or "").replace("\r\n", "\n").strip()
    return f'---\nname: {name}\ndescription: "{safe_desc_yaml}"\n---\n\n{clean_body}\n'


def _skills_root_for(scope: str, *, global_skills_dir: Path, project_root: Path | None) -> Path:
    if scope == "project":
        if project_root is None:
            raise ValueError("No hay proyecto abierto para gestionar skills de proyecto.")
        return (project_root / ".agents" / "skills").resolve()
    return global_skills_dir.resolve()


def _load_usage_ledger(root: Path) -> dict[str, dict[str, Any]]:
    ledger_path = root / USAGE_LEDGER_FILENAME
    if not ledger_path.is_file():
        return {}
    try:
        raw = json.loads(ledger_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def _save_usage_ledger(root: Path, ledger: dict[str, dict[str, Any]]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    ledger_path = root / USAGE_LEDGER_FILENAME
    tmp_path = root / f"{USAGE_LEDGER_FILENAME}.tmp"
    payload = json.dumps(ledger, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    tmp_path.write_text(payload, encoding="utf-8")
    tmp_path.replace(ledger_path)


def _skill_dir_safe(root: Path, name: str, *, archived: bool = False) -> Path:
    err = validate_skill_name(name)
    if err:
        raise ValueError(err)
    base = (root / ARCHIVED_DIRNAME) if archived else root
    candidate = (base / name.strip().lower()).resolve()
    if base.resolve() not in candidate.parents:
        raise ValueError("Ruta de skill fuera del directorio permitido.")
    return candidate


def _read_skill_entry(
    skill_md: Path,
    *,
    scope: str,
    archived: bool,
    ledger_entry: dict[str, Any] | None,
    include_body: bool = False,
) -> dict[str, Any] | None:
    try:
        raw = skill_md.read_text(encoding="utf-8-sig", errors="replace")
        st = skill_md.stat()
    except OSError:
        return None
    meta, body = parse_skill_markdown(raw)
    slug = skill_md.parent.name.lower()
    name = (meta.get("name") or slug).strip().lower()
    desc = (meta.get("description") or "").strip()
    if not desc:
        for line in body.splitlines():
            cl = re.sub(r"^#+\s*", "", line.strip()).strip()
            if cl:
                desc = cl[:MAX_SKILL_DESC_CHARS]
                break
    le = ledger_entry or {}
    state = "archived" if archived else str(le.get("state") or "active")
    if state not in ("active", "stale", "archived"):
        state = "active"
    out: dict[str, Any] = {
        "id": f"{scope}:{slug}",
        "name": name,
        "slug": slug,
        "scope": scope,
        "description": desc,
        "state": state,
        "archived": archived,
        "locked": bool(le.get("locked", False)),
        "auto_learned": bool(le.get("auto_learned", False)),
        "uses": int(le.get("uses") or 0),
        "last_used_at": le.get("last_used_at"),
        "updated_at": le.get("updated_at")
        or datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
        "path": str(skill_md),
    }
    if include_body:
        out["body"] = body
        out["raw_markdown"] = raw
    return out


def list_skills(
    *,
    global_skills_dir: Path,
    project_root: Path | None = None,
    scope: str = "all",
    include_archived: bool = False,
    include_body: bool = False,
) -> list[dict[str, Any]]:
    """Lista skills globales y/o del proyecto con estado de uso y curador."""
    results: list[dict[str, Any]] = []
    targets: list[tuple[str, Path]] = []
    if scope in ("all", "global"):
        targets.append(("global", global_skills_dir.resolve()))
    if scope in ("all", "project") and project_root is not None:
        targets.append(("project", (project_root / ".agents" / "skills").resolve()))

    for sc, root in targets:
        if not root.is_dir():
            continue
        ledger = _load_usage_ledger(root)
        try:
            subdirs = sorted((d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")), key=lambda d: d.name.lower())
        except OSError:
            subdirs = []
        for d in subdirs:
            sm = d / "SKILL.md"
            if not sm.is_file():
                continue
            entry = _read_skill_entry(
                sm,
                scope=sc,
                archived=False,
                ledger_entry=ledger.get(d.name.lower()),
                include_body=include_body,
            )
            if entry is not None:
                results.append(entry)

        if include_archived:
            arch_dir = root / ARCHIVED_DIRNAME
            if arch_dir.is_dir():
                try:
                    arch_subdirs = sorted((d for d in arch_dir.iterdir() if d.is_dir()), key=lambda d: d.name.lower())
                except OSError:
                    arch_subdirs = []
                for d in arch_subdirs:
                    sm = d / "SKILL.md"
                    if not sm.is_file():
                        continue
                    entry = _read_skill_entry(
                        sm,
                        scope=sc,
                        archived=True,
                        ledger_entry=ledger.get(d.name.lower()),
                        include_body=include_body,
                    )
                    if entry is not None:
                        results.append(entry)
    return results


def discover_global_skills_catalog(global_skills_dir: Path, *, max_items: int = 20) -> list[dict[str, str]]:
    """Lista compacta de skills globales activos para progressive disclosure en el system prompt."""
    items = list_skills(
        global_skills_dir=global_skills_dir,
        project_root=None,
        scope="global",
        include_archived=False,
        include_body=False,
    )
    out: list[dict[str, str]] = []
    for it in items[:max_items]:
        out.append({"name": it["slug"], "description": it["description"]})
    return out


def view_skill(
    *,
    name: str,
    global_skills_dir: Path,
    project_root: Path | None = None,
    scope: str | None = None,
    record_use: bool = True,
) -> dict[str, Any]:
    """Lee un SKILL.md (buscando en proyecto primero si scope no se especifica) y registra su uso."""
    slug = str(name or "").strip().lower()
    err = validate_skill_name(slug)
    if err:
        return {"ok": False, "error": err}

    search_order: list[tuple[str, Path]] = []
    if scope:
        norm = normalize_skill_scope(scope)
        if norm == "project" and project_root is not None:
            search_order.append(("project", (project_root / ".agents" / "skills").resolve()))
        elif norm == "global":
            search_order.append(("global", global_skills_dir.resolve()))
    else:
        if project_root is not None:
            search_order.append(("project", (project_root / ".agents" / "skills").resolve()))
        search_order.append(("global", global_skills_dir.resolve()))

    for sc, root in search_order:
        skill_md = root / slug / "SKILL.md"
        if not skill_md.is_file():
            continue
        ledger = _load_usage_ledger(root)
        le = dict(ledger.get(slug) or {})
        if record_use:
            now = _utc_now_iso()
            le["uses"] = int(le.get("uses") or 0) + 1
            le["last_used_at"] = now
            le["state"] = "active"
            le.setdefault("created_at", now)
            ledger[slug] = le
            try:
                _save_usage_ledger(root, ledger)
            except OSError:
                pass
        entry = _read_skill_entry(
            skill_md,
            scope=sc,
            archived=False,
            ledger_entry=le,
            include_body=True,
        )
        if entry is not None:
            return {"ok": True, "skill": entry}

    return {"ok": False, "error": f"Skill '{slug}' no encontrado."}


def upsert_skill(
    *,
    scope: str,
    name: str,
    description: str,
    body: str,
    global_skills_dir: Path,
    project_root: Path | None = None,
    project_id: str | None = None,
    auto_learned: bool = False,
    respect_lock: bool = True,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Crea o actualiza un skill completo con validacion de seguridad y snapshot Undo."""
    norm_scope = normalize_skill_scope(scope, default="global")
    slug = str(name or "").strip().lower()
    name_err = validate_skill_name(slug)
    if name_err:
        return {"ok": False, "error": name_err}, None

    raw_desc = " ".join(str(description or "").split()).strip()
    raw_body = str(body or "").strip()
    if not raw_desc:
        return {"ok": False, "error": "'description' es obligatoria (una frase corta de cuando aplicar el skill)."}, None
    if not raw_body:
        return {"ok": False, "error": "'body' es obligatorio (pasos concretos y trampas verificadas)."}, None
    if len(raw_body) > MAX_SKILL_BODY_CHARS:
        return {"ok": False, "error": f"El cuerpo del skill excede {MAX_SKILL_BODY_CHARS} caracteres."}, None

    threat = detect_memory_threat(raw_desc) or detect_memory_threat(raw_body)
    if threat:
        return {"ok": False, "error": f"Skill rechazado por seguridad: {threat}."}, None

    clean_desc, red_d = sanitize_memory_text(raw_desc)
    clean_body, red_b = sanitize_memory_text(raw_body)
    if not clean_desc or not clean_body:
        return {"ok": False, "error": "El contenido del skill quedo vacio tras sanitizar."}, None

    try:
        root = _skills_root_for(norm_scope, global_skills_dir=global_skills_dir, project_root=project_root)
        skill_dir = _skill_dir_safe(root, slug, archived=False)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, None

    ledger = _load_usage_ledger(root)
    le = dict(ledger.get(slug) or {})
    if respect_lock and le.get("locked"):
        return {
            "ok": False,
            "error": f"El skill '{slug}' esta bloqueado (fijado) por el usuario y no puede modificarse automaticamente.",
        }, None

    skill_md = skill_dir / "SKILL.md"
    previous_raw: str | None = None
    if skill_md.is_file():
        try:
            previous_raw = skill_md.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            previous_raw = None

    rendered = render_skill_markdown(slug, clean_desc, clean_body)
    if previous_raw is not None and previous_raw.strip() == rendered.strip():
        return {"ok": True, "unchanged": True, "scope": norm_scope, "name": slug, "message": "Sin cambios."}, None

    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_md.write_text(rendered, encoding="utf-8")

    now = _utc_now_iso()
    le.setdefault("created_at", now)
    le.setdefault("uses", 0)
    le["updated_at"] = now
    le["state"] = "active"
    le["auto_learned"] = bool(auto_learned)
    ledger[slug] = le
    try:
        _save_usage_ledger(root, ledger)
    except OSError:
        pass

    action = "updated" if previous_raw is not None else "created"
    redacted = sorted(set(red_d + red_b))
    tool_res: dict[str, Any] = {
        "ok": True,
        "scope": norm_scope,
        "name": slug,
        "action": action,
        "description": clean_desc[:MAX_SKILL_DESC_CHARS],
    }
    if redacted:
        tool_res["secrets_redacted"] = redacted

    undo_record: dict[str, Any] = {
        "kind": "skill",
        "id": f"{norm_scope}:{slug}",
        "scope": norm_scope,
        "project_id": project_id if norm_scope == "project" else None,
        "name": slug,
        "category": "skill",
        "title": slug,
        "content": clean_desc[:MAX_SKILL_DESC_CHARS],
        "action": action,
        "previous_content": previous_raw,
    }
    return tool_res, undo_record


def patch_skill(
    *,
    scope: str,
    name: str,
    old_string: str,
    new_string: str,
    global_skills_dir: Path,
    project_root: Path | None = None,
    project_id: str | None = None,
    auto_learned: bool = False,
    respect_lock: bool = True,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Parchea quirurgicamente una seccion de un SKILL.md existente."""
    norm_scope = normalize_skill_scope(scope, default="global")
    slug = str(name or "").strip().lower()
    if not old_string or not new_string:
        return {"ok": False, "error": "'old_string' y 'new_string' son obligatorios para patch."}, None

    threat = detect_memory_threat(new_string)
    if threat:
        return {"ok": False, "error": f"Parche de skill rechazado por seguridad: {threat}."}, None
    clean_new, _ = sanitize_memory_text(new_string)

    try:
        root = _skills_root_for(norm_scope, global_skills_dir=global_skills_dir, project_root=project_root)
        skill_dir = _skill_dir_safe(root, slug, archived=False)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, None

    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return {"ok": False, "error": f"Skill '{slug}' no existe en ambito '{norm_scope}'."}, None

    ledger = _load_usage_ledger(root)
    le = dict(ledger.get(slug) or {})
    if respect_lock and le.get("locked"):
        return {
            "ok": False,
            "error": f"El skill '{slug}' esta bloqueado (fijado) por el usuario y no puede parchearse automaticamente.",
        }, None

    previous_raw = skill_md.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n")
    norm_old = old_string.replace("\r\n", "\n")
    count = previous_raw.count(norm_old)
    if count == 0:
        return {
            "ok": False,
            "error": f"No se encontro 'old_string' en '{slug}/SKILL.md'. Llama primero a skill_manage(action='view', name='{slug}').",
        }, None
    if count > 1:
        return {
            "ok": False,
            "error": f"'old_string' aparece {count} veces en '{slug}/SKILL.md'. Incluye mas contexto unico.",
        }, None

    updated_raw = previous_raw.replace(norm_old, clean_new, 1)
    if len(updated_raw) > MAX_SKILL_BODY_CHARS + 512:
        return {"ok": False, "error": "El skill resultante excede el limite de tamano."}, None

    meta, body = parse_skill_markdown(updated_raw)
    if not meta.get("description") or not body:
        return {"ok": False, "error": "El parche dejaria un SKILL.md sin frontmatter o cuerpo valido."}, None

    skill_md.write_text(updated_raw, encoding="utf-8")
    now = _utc_now_iso()
    le["updated_at"] = now
    le["state"] = "active"
    if auto_learned:
        le["auto_learned"] = True
    ledger[slug] = le
    try:
        _save_usage_ledger(root, ledger)
    except OSError:
        pass

    desc = meta.get("description", "")[:MAX_SKILL_DESC_CHARS]
    undo_record: dict[str, Any] = {
        "kind": "skill",
        "id": f"{norm_scope}:{slug}",
        "scope": norm_scope,
        "project_id": project_id if norm_scope == "project" else None,
        "name": slug,
        "category": "skill",
        "title": slug,
        "content": desc,
        "action": "updated",
        "previous_content": previous_raw,
    }
    return {"ok": True, "scope": norm_scope, "name": slug, "action": "updated", "description": desc}, undo_record


def set_skill_lock(
    *,
    scope: str,
    name: str,
    locked: bool,
    global_skills_dir: Path,
    project_root: Path | None = None,
) -> dict[str, Any]:
    norm_scope = normalize_skill_scope(scope, default="global")
    slug = str(name or "").strip().lower()
    root = _skills_root_for(norm_scope, global_skills_dir=global_skills_dir, project_root=project_root)
    skill_dir = _skill_dir_safe(root, slug, archived=False)
    if not (skill_dir / "SKILL.md").is_file():
        raise FileNotFoundError(f"Skill '{slug}' no encontrado.")
    ledger = _load_usage_ledger(root)
    le = dict(ledger.get(slug) or {})
    le["locked"] = bool(locked)
    le["updated_at"] = _utc_now_iso()
    ledger[slug] = le
    _save_usage_ledger(root, ledger)
    return {"ok": True, "scope": norm_scope, "name": slug, "locked": bool(locked)}


def delete_skill(
    *,
    scope: str,
    name: str,
    global_skills_dir: Path,
    project_root: Path | None = None,
) -> bool:
    norm_scope = normalize_skill_scope(scope, default="global")
    slug = str(name or "").strip().lower()
    root = _skills_root_for(norm_scope, global_skills_dir=global_skills_dir, project_root=project_root)
    removed = False
    for arch in (False, True):
        try:
            sdir = _skill_dir_safe(root, slug, archived=arch)
        except ValueError:
            continue
        if sdir.is_dir():
            shutil.rmtree(sdir, ignore_errors=True)
            removed = True
    if removed:
        ledger = _load_usage_ledger(root)
        if slug in ledger:
            ledger.pop(slug, None)
            try:
                _save_usage_ledger(root, ledger)
            except OSError:
                pass
    return removed


def restore_archived_skill(
    *,
    scope: str,
    name: str,
    global_skills_dir: Path,
    project_root: Path | None = None,
) -> dict[str, Any]:
    norm_scope = normalize_skill_scope(scope, default="global")
    slug = str(name or "").strip().lower()
    root = _skills_root_for(norm_scope, global_skills_dir=global_skills_dir, project_root=project_root)
    arch_dir = _skill_dir_safe(root, slug, archived=True)
    active_dir = _skill_dir_safe(root, slug, archived=False)
    if not (arch_dir / "SKILL.md").is_file():
        raise FileNotFoundError(f"Skill archivado '{slug}' no encontrado.")
    if active_dir.exists():
        shutil.rmtree(active_dir, ignore_errors=True)
    shutil.move(str(arch_dir), str(active_dir))
    ledger = _load_usage_ledger(root)
    le = dict(ledger.get(slug) or {})
    now = _utc_now_iso()
    le["state"] = "active"
    le["last_used_at"] = now
    le["updated_at"] = now
    ledger[slug] = le
    _save_usage_ledger(root, ledger)
    return {"ok": True, "scope": norm_scope, "name": slug, "state": "active"}


def undo_skill_change(
    *,
    scope: str,
    name: str,
    action: str,
    previous_content: str | None,
    global_skills_dir: Path,
    project_root: Path | None = None,
) -> dict[str, Any]:
    """Revierte una creacion o actualizacion automatica de skill."""
    norm_scope = normalize_skill_scope(scope, default="global")
    slug = str(name or "").strip().lower()
    root = _skills_root_for(norm_scope, global_skills_dir=global_skills_dir, project_root=project_root)
    if action == "updated" and isinstance(previous_content, str) and previous_content.strip():
        skill_dir = _skill_dir_safe(root, slug, archived=False)
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(previous_content, encoding="utf-8")
        return {"ok": True, "reverted": "restored", "scope": norm_scope, "name": slug}
    deleted = delete_skill(
        scope=norm_scope,
        name=slug,
        global_skills_dir=global_skills_dir,
        project_root=project_root,
    )
    return {"ok": True, "reverted": "deleted" if deleted else "already_absent", "scope": norm_scope, "name": slug}


def run_skill_curator(
    *,
    global_skills_dir: Path,
    project_root: Path | None = None,
    stale_after_days: int = STALE_AFTER_DAYS,
    archive_after_days: int = ARCHIVE_AFTER_DAYS,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Curador determinista (sin coste LLM): marca skills inactivos como stale y archiva obsoletos.

    Invariantes (inspiradas en Hermes agent/curator.py):
    - Nunca toca skills con `locked=True`.
    - Nunca borra archivos: solo mueve a `.archived/<slug>/` (100% recuperable).
    """
    ref_now = now or datetime.now(timezone.utc)
    stale_cutoff = ref_now - timedelta(days=max(1, int(stale_after_days)))
    archive_cutoff = ref_now - timedelta(days=max(2, int(archive_after_days)))
    marked_stale: list[str] = []
    archived_list: list[str] = []

    targets: list[tuple[str, Path]] = [("global", global_skills_dir.resolve())]
    if project_root is not None:
        targets.append(("project", (project_root / ".agents" / "skills").resolve()))

    for sc, root in targets:
        if not root.is_dir():
            continue
        ledger = _load_usage_ledger(root)
        changed = False
        try:
            subdirs = sorted((d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")), key=lambda d: d.name.lower())
        except OSError:
            continue

        for d in subdirs:
            sm = d / "SKILL.md"
            if not sm.is_file():
                continue
            slug = d.name.lower()
            le = dict(ledger.get(slug) or {})
            if le.get("locked"):
                continue

            # Fecha de ultima actividad: max(last_used_at, updated_at, mtime)
            try:
                mtime_dt = datetime.fromtimestamp(sm.stat().st_mtime, tz=timezone.utc)
            except OSError:
                mtime_dt = ref_now
            activity_dt = _parse_iso(le.get("last_used_at")) or _parse_iso(le.get("updated_at")) or mtime_dt

            if activity_dt <= archive_cutoff:
                arch_base = root / ARCHIVED_DIRNAME
                arch_base.mkdir(parents=True, exist_ok=True)
                dest = arch_base / slug
                if dest.exists():
                    shutil.rmtree(dest, ignore_errors=True)
                shutil.move(str(d), str(dest))
                le["state"] = "archived"
                le["archived_at"] = ref_now.isoformat(timespec="seconds")
                ledger[slug] = le
                archived_list.append(f"{sc}:{slug}")
                changed = True
            elif activity_dt <= stale_cutoff and le.get("state") != "stale":
                le["state"] = "stale"
                ledger[slug] = le
                marked_stale.append(f"{sc}:{slug}")
                changed = True

        if changed:
            try:
                _save_usage_ledger(root, ledger)
            except OSError:
                pass

    return {
        "ok": True,
        "marked_stale": marked_stale,
        "archived": archived_list,
    }
