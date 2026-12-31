"""Capa de persistencia SQLite en modo WAL para proyectos, sesiones, diffs y aprobaciones."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator


_TS_LOCK = threading.Lock()
_LAST_TS_US = 0


def utc_now() -> str:
    """Devuelve timestamp ISO UTC estrictamente monotono con microsegundos fijos."""
    global _LAST_TS_US
    now_us = time.time_ns() // 1_000
    with _TS_LOCK:
        if now_us <= _LAST_TS_US:
            now_us = _LAST_TS_US + 1
        _LAST_TS_US = now_us
    sec, rem = divmod(now_us, 1_000_000)
    return datetime.fromtimestamp(sec, tz=timezone.utc).replace(microsecond=rem).isoformat(timespec="microseconds")


def new_id() -> str:
    return uuid.uuid4().hex


class Storage:
    """Almacenamiento SQLite seguro frente a concurrencia asyncio + hilos."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._init_schema()

    def _ensure_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=15.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute("PRAGMA cache_size=-16384")
            conn.execute("PRAGMA mmap_size=67108864")
            self._conn = conn
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.execute("PRAGMA optimize")
                except sqlite3.Error:
                    pass
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._ensure_conn()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    root_path TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    reasoning_effort TEXT NOT NULL,
                    total_prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    total_completion_tokens INTEGER NOT NULL DEFAULT 0,
                    compacted_summary TEXT,
                    compacted_before_rowid INTEGER NOT NULL DEFAULT 0,
                    frozen_system_prefix TEXT,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    archived INTEGER NOT NULL DEFAULT 0,
                    forked_from_session_id TEXT,
                    forked_from_message_id TEXT,
                    steps_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    content TEXT,
                    reasoning_content TEXT,
                    tool_calls_json TEXT,
                    tool_call_id TEXT,
                    attachments_json TEXT NOT NULL DEFAULT '[]',
                    usage_json TEXT,
                    context_note TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS diffs (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    rel_path TEXT NOT NULL,
                    diff_text TEXT NOT NULL,
                    original_content TEXT NOT NULL,
                    new_content TEXT NOT NULL,
                    existed_before INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    review_status TEXT NOT NULL DEFAULT 'accepted',
                    created_at TEXT NOT NULL,
                    resolved_at TEXT
                );
                CREATE TABLE IF NOT EXISTS command_approvals (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    command TEXT NOT NULL,
                    cwd_rel TEXT NOT NULL,
                    status TEXT NOT NULL,
                    exit_code INTEGER,
                    stdout TEXT,
                    stderr TEXT,
                    created_at TEXT NOT NULL,
                    resolved_at TEXT
                );
                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    filename TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS attachments (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL,
                    original_filename TEXT NOT NULL,
                    stored_path TEXT NOT NULL,
                    processed_frames_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_sessions_project_updated
                    ON sessions (project_id, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_messages_session_order
                    ON messages (session_id, created_at ASC);
                CREATE INDEX IF NOT EXISTS idx_diffs_session_order
                    ON diffs (session_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_approvals_session_order
                    ON command_approvals (session_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_artifacts_session_order
                    ON artifacts (session_id, created_at DESC);
                """
            )
            proj_cols = {r["name"] for r in conn.execute("PRAGMA table_info(projects)").fetchall()}
            if "is_scratch" not in proj_cols:
                conn.execute(
                    "ALTER TABLE projects ADD COLUMN is_scratch INTEGER NOT NULL DEFAULT 0"
                )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
            if "compacted_before_rowid" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN compacted_before_rowid INTEGER NOT NULL DEFAULT 0"
                )
            if "steps_json" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN steps_json TEXT NOT NULL DEFAULT '[]'"
                )
            if "frozen_system_prefix" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN frozen_system_prefix TEXT"
                )
            if "pinned" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0"
                )
            if "archived" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN archived INTEGER NOT NULL DEFAULT 0"
                )
            if "forked_from_session_id" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN forked_from_session_id TEXT"
                )
            if "forked_from_message_id" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN forked_from_message_id TEXT"
                )
            if "turns_since_memory_review" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN turns_since_memory_review INTEGER NOT NULL DEFAULT 0"
                )
            if "memory_review_owed" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN memory_review_owed INTEGER NOT NULL DEFAULT 0"
                )
            if "iters_since_skill_review" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN iters_since_skill_review INTEGER NOT NULL DEFAULT 0"
                )
            if "skill_review_owed" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN skill_review_owed INTEGER NOT NULL DEFAULT 0"
                )
            diff_cols = {r["name"] for r in conn.execute("PRAGMA table_info(diffs)").fetchall()}
            if "review_status" not in diff_cols:
                conn.execute(
                    "ALTER TABLE diffs ADD COLUMN review_status TEXT NOT NULL DEFAULT 'accepted'"
                )
            cmd_cols = {r["name"] for r in conn.execute("PRAGMA table_info(command_approvals)").fetchall()}
            if "risk_level" not in cmd_cols:
                conn.execute("ALTER TABLE command_approvals ADD COLUMN risk_level TEXT")
            if "risk_reason" not in cmd_cols:
                conn.execute("ALTER TABLE command_approvals ADD COLUMN risk_reason TEXT")
            if "suggested_prefix" not in cmd_cols:
                conn.execute("ALTER TABLE command_approvals ADD COLUMN suggested_prefix TEXT")
            if "summary" not in cmd_cols:
                conn.execute("ALTER TABLE command_approvals ADD COLUMN summary TEXT")
            msg_cols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
            if "context_note" not in msg_cols:
                conn.execute("ALTER TABLE messages ADD COLUMN context_note TEXT")

            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS project_memories (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    category TEXT NOT NULL DEFAULT 'fact',
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    source_session_id TEXT,
                    verified INTEGER NOT NULL DEFAULT 1,
                    auto_learned INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_project_memories_project
                    ON project_memories (project_id, updated_at DESC);
                CREATE TABLE IF NOT EXISTS user_memories (
                    id TEXT PRIMARY KEY,
                    category TEXT NOT NULL DEFAULT 'preference',
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    source_session_id TEXT,
                    auto_learned INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_user_memories_updated
                    ON user_memories (updated_at DESC);
                """
            )
            pm_cols = {r["name"] for r in conn.execute("PRAGMA table_info(project_memories)").fetchall()}
            if "auto_learned" not in pm_cols:
                conn.execute(
                    "ALTER TABLE project_memories ADD COLUMN auto_learned INTEGER NOT NULL DEFAULT 0"
                )

            # Indice FTS5 episodico sobre mensajes (busqueda instantanea entre sesiones sin coste LLM).
            try:
                conn.executescript(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                        content,
                        content='messages',
                        content_rowid='rowid',
                        tokenize='unicode61 remove_diacritics 2'
                    );
                    CREATE TRIGGER IF NOT EXISTS messages_fts_ai AFTER INSERT ON messages BEGIN
                        INSERT INTO messages_fts(rowid, content) VALUES (new.rowid, coalesce(new.content, ''));
                    END;
                    CREATE TRIGGER IF NOT EXISTS messages_fts_ad AFTER DELETE ON messages BEGIN
                        INSERT INTO messages_fts(messages_fts, rowid, content) VALUES('delete', old.rowid, coalesce(old.content, ''));
                    END;
                    CREATE TRIGGER IF NOT EXISTS messages_fts_au AFTER UPDATE OF content ON messages BEGIN
                        INSERT INTO messages_fts(messages_fts, rowid, content) VALUES('delete', old.rowid, coalesce(old.content, ''));
                        INSERT INTO messages_fts(rowid, content) VALUES (new.rowid, coalesce(new.content, ''));
                    END;
                    """
                )
                msg_count = int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
                fts_count = int(conn.execute("SELECT COUNT(*) FROM messages_fts").fetchone()[0])
                if msg_count > 0 and fts_count == 0:
                    conn.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
                self._fts5_enabled = True
            except sqlite3.OperationalError:
                self._fts5_enabled = False

    # --- Projects ---
    @staticmethod
    def _decode_project(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["is_scratch"] = bool(data.get("is_scratch", 0))
        return data

    def create_or_get_project(
        self,
        root_path: str,
        name: str | None = None,
        is_scratch: bool = False,
    ) -> dict[str, Any]:
        now = utc_now()
        scratch_flag = 1 if is_scratch else 0
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM projects WHERE root_path = ?", (root_path,)).fetchone()
            if row:
                conn.execute(
                    "UPDATE projects SET updated_at = ?, is_scratch = CASE WHEN ? = 1 THEN 1 ELSE is_scratch END WHERE id = ?",
                    (now, scratch_flag, row["id"]),
                )
                updated = conn.execute("SELECT * FROM projects WHERE id = ?", (row["id"],)).fetchone()
                return self._decode_project(updated)
            pid = new_id()
            proj_name = name or Path(root_path).name or root_path
            conn.execute(
                "INSERT INTO projects (id, name, root_path, is_scratch, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (pid, proj_name, root_path, scratch_flag, now, now),
            )
            return self._decode_project(conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone())

    def list_projects(self, include_scratch: bool = False) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if include_scratch:
                rows = conn.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM projects WHERE COALESCE(is_scratch, 0) = 0 ORDER BY updated_at DESC"
                ).fetchall()
            return [self._decode_project(r) for r in rows]

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            return self._decode_project(row) if row else None

    def delete_project(self, project_id: str) -> bool:
        """Quita un proyecto de la lista (nunca el scratch).

        Las sesiones, mensajes y diffs asociados se eliminan en cascada
        (PRAGMA foreign_keys=ON + ON DELETE CASCADE). Devuelve True si se borro.
        """
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, is_scratch FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
            if not row or row["is_scratch"]:
                return False
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            return True

    def resolve_workspace_root(self, project: dict[str, Any], session_id: str | None = None) -> Path:
        """Devuelve la raiz de trabajo real; en modo 'Sin proyecto' aisla cada sesion en session_<id>."""
        base = Path(project["root_path"]).resolve()
        if project.get("is_scratch") and session_id:
            clean_sid = "".join(ch for ch in str(session_id) if ch.isalnum() or ch in ("-", "_"))
            if clean_sid:
                target = (base / f"session_{clean_sid}").resolve()
                if target == base or base in target.parents:
                    target.mkdir(parents=True, exist_ok=True)
                    return target
        return base

    # --- Sessions ---
    @staticmethod
    def _decode_session(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        raw_steps = data.pop("steps_json", "[]")
        try:
            parsed = json.loads(raw_steps) if raw_steps else []
            data["steps"] = parsed if isinstance(parsed, list) else []
        except (TypeError, json.JSONDecodeError):
            data["steps"] = []
        data.setdefault("frozen_system_prefix", None)
        data["pinned"] = bool(data.get("pinned", 0))
        data["archived"] = bool(data.get("archived", 0))
        data.setdefault("forked_from_session_id", None)
        data.setdefault("forked_from_message_id", None)
        return data

    def create_session(self, project_id: str, title: str, mode: str, reasoning_effort: str) -> dict[str, Any]:
        sid = new_id()
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO sessions
                   (id, project_id, title, mode, reasoning_effort, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (sid, project_id, title, mode, reasoning_effort, now, now),
            )
            return self._decode_session(conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone())

    def list_sessions(self, project_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sessions WHERE project_id = ? ORDER BY archived ASC, pinned DESC, updated_at DESC",
                (project_id,),
            ).fetchall()
            return [self._decode_session(r) for r in rows]

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            return self._decode_session(row) if row else None

    def update_session_steps(self, session_id: str, steps: list[dict[str, str]]) -> None:
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                "UPDATE sessions SET steps_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(steps, ensure_ascii=False), now, session_id),
            )

    def delete_session(self, session_id: str) -> bool:
        """Elimina una sesion y todo lo asociado (mensajes, diffs, aprobaciones, artefactos).

        Las claves foraneas de messages/diffs/command_approvals/artifacts usan
        ON DELETE CASCADE, por lo que basta con borrar la fila de sessions.
        Devuelve True si se elimino alguna fila, False si la sesion no existia.
        """
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            return cur.rowcount > 0

    def update_session_meta(
        self,
        session_id: str,
        *,
        title: str | None = None,
        pinned: bool | None = None,
        archived: bool | None = None,
    ) -> dict[str, Any] | None:
        sets: list[str] = []
        params: list[Any] = []
        if title is not None:
            clean = title.strip()[:120]
            if clean:
                sets.append("title = ?")
                params.append(clean)
                sets.append("updated_at = ?")
                params.append(utc_now())
        if pinned is not None:
            sets.append("pinned = ?")
            params.append(1 if pinned else 0)
        if archived is not None:
            sets.append("archived = ?")
            params.append(1 if archived else 0)
        if not sets:
            return self.get_session(session_id)
        params.append(session_id)
        with self._connect() as conn:
            cur = conn.execute(
                f"UPDATE sessions SET {', '.join(sets)} WHERE id = ?",
                tuple(params),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            return self._decode_session(row) if row else None

    def rename_session(self, session_id: str, title: str) -> dict[str, Any] | None:
        return self.update_session_meta(session_id, title=title)

    def fork_session(
        self,
        source_session_id: str,
        *,
        up_to_message_id: str | None = None,
        title: str | None = None,
    ) -> tuple[dict[str, Any], int]:
        """Crea una sesion independiente copiando el historial hasta `up_to_message_id` inclusive."""
        now = utc_now()
        with self._connect() as conn:
            src_row = conn.execute(
                "SELECT * FROM sessions WHERE id = ?",
                (source_session_id,),
            ).fetchone()
            if not src_row:
                raise KeyError(f"Sesion no encontrada: {source_session_id}")
            src = dict(src_row)
            msg_rows = conn.execute(
                "SELECT rowid AS _rowid, * FROM messages WHERE session_id = ? ORDER BY rowid ASC",
                (source_session_id,),
            ).fetchall()

            if up_to_message_id:
                cutoff_rowid: int | None = None
                for mr in msg_rows:
                    if str(mr["id"]) == up_to_message_id:
                        cutoff_rowid = int(mr["_rowid"])
                        break
                if cutoff_rowid is None:
                    raise KeyError(
                        f"Mensaje no encontrado en la sesion: {up_to_message_id}"
                    )
                selected_rows = [mr for mr in msg_rows if int(mr["_rowid"]) <= cutoff_rowid]
            else:
                selected_rows = list(msg_rows)

            clean_custom = (title or "").strip()[:120]
            if clean_custom:
                new_title = clean_custom
            else:
                base_title = str(src.get("title") or "Sesion").strip()
                if base_title.endswith(" (rama)"):
                    base_title = base_title[: -len(" (rama)")].strip()
                new_title = f"{base_title[:110]} (rama)"

            new_sid = new_id()
            src_compact_cutoff = int(src.get("compacted_before_rowid") or 0)
            src_compact_summary = src.get("compacted_summary")
            new_compact_summary: str | None = None
            new_compact_cutoff = 0

            conn.execute(
                """INSERT INTO sessions
                   (id, project_id, title, mode, reasoning_effort,
                    compacted_summary, compacted_before_rowid, frozen_system_prefix,
                    pinned, archived, forked_from_session_id, forked_from_message_id,
                    steps_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, '[]', ?, ?)""",
                (
                    new_sid,
                    src["project_id"],
                    new_title,
                    src["mode"],
                    src["reasoning_effort"],
                    None,
                    0,
                    src.get("frozen_system_prefix"),
                    source_session_id,
                    up_to_message_id,
                    now,
                    now,
                ),
            )

            for mr in selected_rows:
                cur = conn.execute(
                    """INSERT INTO messages
                       (id, session_id, role, content, reasoning_content, tool_calls_json,
                        tool_call_id, attachments_json, usage_json, context_note, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        new_id(),
                        new_sid,
                        mr["role"],
                        mr["content"],
                        mr["reasoning_content"],
                        mr["tool_calls_json"],
                        mr["tool_call_id"],
                        mr["attachments_json"],
                        mr["usage_json"],
                        mr["context_note"],
                        mr["created_at"],
                    ),
                )
                if (
                    src_compact_summary
                    and src_compact_cutoff > 0
                    and new_compact_cutoff == 0
                    and int(mr["_rowid"]) >= src_compact_cutoff
                ):
                    new_compact_cutoff = int(cur.lastrowid or 0)
                    new_compact_summary = str(src_compact_summary)

            if src_compact_summary and new_compact_summary is not None and new_compact_cutoff > 0:
                conn.execute(
                    "UPDATE sessions SET compacted_summary = ?, compacted_before_rowid = ? WHERE id = ?",
                    (new_compact_summary, new_compact_cutoff, new_sid),
                )
            elif src_compact_summary and not up_to_message_id and src_compact_cutoff == 0:
                conn.execute(
                    "UPDATE sessions SET compacted_summary = ?, compacted_before_rowid = 0 WHERE id = ?",
                    (str(src_compact_summary), new_sid),
                )

            created_row = conn.execute("SELECT * FROM sessions WHERE id = ?", (new_sid,)).fetchone()
            return self._decode_session(created_row), len(selected_rows)

    @staticmethod
    def _build_fts5_match_expr(query: str, *, mode: str = "and") -> str:
        """Convierte texto libre en una consulta FTS5 segura (sin errores con simbolos C#, --flag, etc.)."""
        tokens = [t for t in re.findall(r"[^\s\"'()*:^]+", (query or "").strip()) if len(t) >= 2][:8]
        if not tokens:
            return ""
        escaped = ['"' + t.replace('"', '""') + '"' for t in tokens]
        joiner = " AND " if (mode == "and" and len(escaped) <= 3) else " OR "
        return joiner.join(escaped)

    def search_sessions_fts(
        self,
        query: str,
        *,
        project_id: str | None = None,
        exclude_session_id: str | None = None,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        """Busqueda episodica FTS5 entre sesiones pasadas (deduplicada por sesion, 0 coste LLM)."""
        clean_q = (query or "").strip()
        if not clean_q:
            return []
        safe_limit = max(1, min(int(limit or 8), 25))
        scan_limit = max(safe_limit * 6, 40)

        rows: list[sqlite3.Row] = []
        with self._connect() as conn:
            if getattr(self, "_fts5_enabled", False):
                for match_mode in ("and", "or"):
                    fts_expr = self._build_fts5_match_expr(clean_q, mode=match_mode)
                    if not fts_expr:
                        continue
                    clauses = ["messages_fts MATCH ?", "m.role IN ('user', 'assistant')"]
                    params: list[Any] = [fts_expr]
                    if project_id:
                        clauses.append("s.project_id = ?")
                        params.append(project_id)
                    if exclude_session_id:
                        clauses.append("m.session_id != ?")
                        params.append(exclude_session_id)
                    params.append(scan_limit)
                    try:
                        rows = conn.execute(
                            f"""
                            SELECT m.id AS message_id, m.session_id, s.title AS session_title,
                                   s.project_id, p.name AS project_name,
                                   m.role, m.content, m.created_at,
                                   bm25(messages_fts) AS rank_score
                            FROM messages_fts
                            JOIN messages m ON m.rowid = messages_fts.rowid
                            JOIN sessions s ON s.id = m.session_id
                            JOIN projects p ON p.id = s.project_id
                            WHERE {' AND '.join(clauses)}
                            ORDER BY rank_score ASC, m.created_at DESC
                            LIMIT ?
                            """,
                            tuple(params),
                        ).fetchall()
                    except sqlite3.OperationalError:
                        rows = []
                    if rows:
                        break

            if not rows:
                # Fallback LIKE (tambien cubre simbolos cortos o queries exactas con puntuacion)
                terms = [t for t in clean_q.lower().split() if len(t) >= 2][:4] or [clean_q.lower()]
                clauses = ["m.role IN ('user', 'assistant')"]
                params = []
                if project_id:
                    clauses.append("s.project_id = ?")
                    params.append(project_id)
                if exclude_session_id:
                    clauses.append("m.session_id != ?")
                    params.append(exclude_session_id)
                like_clauses = []
                for t in terms:
                    like_clauses.append("lower(coalesce(m.content, '')) LIKE ?")
                    params.append(f"%{t}%")
                clauses.append("(" + " OR ".join(like_clauses) + ")")
                params.append(scan_limit)
                rows = conn.execute(
                    f"""
                    SELECT m.id AS message_id, m.session_id, s.title AS session_title,
                           s.project_id, p.name AS project_name,
                           m.role, m.content, m.created_at
                    FROM messages m
                    JOIN sessions s ON s.id = m.session_id
                    JOIN projects p ON p.id = s.project_id
                    WHERE {' AND '.join(clauses)}
                    ORDER BY m.created_at DESC
                    LIMIT ?
                    """,
                    tuple(params),
                ).fetchall()

        seen_sessions: set[str] = set()
        results: list[dict[str, Any]] = []
        q_terms = [t.lower() for t in re.findall(r"[^\s]+", clean_q) if len(t) >= 2] or [clean_q.lower()]
        for r in rows:
            sid = str(r["session_id"])
            if sid in seen_sessions:
                continue
            seen_sessions.add(sid)
            text = str(r["content"] or "")
            low = text.lower()
            pos = -1
            for qt in q_terms:
                pos = low.find(qt)
                if pos >= 0:
                    break
            if pos >= 0:
                start = max(0, pos - 90)
                end = min(len(text), pos + 180)
                snippet = ("..." if start > 0 else "") + text[start:end].strip() + ("..." if end < len(text) else "")
            else:
                snippet = text[:240].strip() + ("..." if len(text) > 240 else "")
            results.append(
                {
                    "session_id": sid,
                    "session_title": r["session_title"],
                    "project_id": r["project_id"],
                    "project_name": r["project_name"],
                    "message_id": r["message_id"],
                    "role": r["role"],
                    "created_at": r["created_at"],
                    "snippet": snippet,
                }
            )
            if len(results) >= safe_limit:
                break
        return results

    def read_session_window(
        self,
        session_id: str,
        *,
        around_message_id: str | None = None,
        window: int = 4,
        max_chars_per_msg: int = 1200,
    ) -> dict[str, Any] | None:
        """Lee una ventana acotada (+/- window) de mensajes user/assistant de una sesion pasada."""
        sess = self.get_session(session_id)
        if not sess:
            return None
        eff_window = max(1, min(int(window or 4), 10))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT rowid AS _rowid, id, role, content, created_at
                FROM messages
                WHERE session_id = ? AND role IN ('user', 'assistant')
                ORDER BY created_at ASC, rowid ASC
                """,
                (session_id,),
            ).fetchall()
        total = len(rows)
        if total == 0:
            return {
                "session_id": session_id,
                "session_title": sess["title"],
                "total_messages": 0,
                "messages": [],
            }
        if around_message_id:
            anchor_idx = next((i for i, r in enumerate(rows) if str(r["id"]) == around_message_id), total - 1)
            start = max(0, anchor_idx - eff_window)
            end = min(total, anchor_idx + eff_window + 1)
        else:
            start = max(0, total - (eff_window * 2))
            end = total
        sliced = rows[start:end]
        out_msgs: list[dict[str, Any]] = []
        for r in sliced:
            txt = str(r["content"] or "").strip()
            if len(txt) > max_chars_per_msg:
                half = max_chars_per_msg // 2
                txt = txt[:half] + "\n...[truncado]...\n" + txt[-half:]
            out_msgs.append(
                {
                    "message_id": r["id"],
                    "role": r["role"],
                    "created_at": r["created_at"],
                    "content": txt,
                }
            )
        return {
            "session_id": session_id,
            "session_title": sess["title"],
            "total_messages": total,
            "range": [start + 1, end],
            "messages": out_msgs,
        }

    def search_project_messages(
        self,
        project_id: str,
        query: str,
        *,
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        clean_q = (query or "").strip()
        if not clean_q:
            return []
        like_pat = f"%{clean_q}%"
        safe_limit = max(1, min(int(limit), 100))
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT m.id AS message_id, m.session_id, s.title AS session_title,
                          m.role, m.content, m.created_at
                   FROM messages m
                   JOIN sessions s ON s.id = m.session_id
                   WHERE s.project_id = ? AND m.role IN ('user', 'assistant') AND m.content LIKE ?
                   ORDER BY m.created_at DESC
                   LIMIT ?""",
                (project_id, like_pat, safe_limit),
            ).fetchall()
            out: list[dict[str, Any]] = []
            q_lower = clean_q.lower()
            for r in rows:
                text = str(r["content"] or "")
                idx = text.lower().find(q_lower)
                if idx >= 0:
                    start = max(0, idx - 60)
                    end = min(len(text), idx + len(clean_q) + 90)
                    snippet = ("..." if start > 0 else "") + text[start:end] + ("..." if end < len(text) else "")
                else:
                    snippet = text[:150]
                out.append(
                    {
                        "message_id": r["message_id"],
                        "session_id": r["session_id"],
                        "session_title": r["session_title"],
                        "role": r["role"],
                        "snippet": snippet,
                        "created_at": r["created_at"],
                    }
                )
            return out

    def cancel_pending_approvals_for_session(self, session_id: str) -> dict[str, int]:
        """Marca como rechazadas aprobaciones/diffs pendientes si un turno termina o se cancela."""
        now = utc_now()
        with self._connect() as conn:
            c1 = conn.execute(
                "UPDATE command_approvals SET status = 'rejected', resolved_at = ? WHERE session_id = ? AND status = 'pending'",
                (now, session_id),
            )
            c2 = conn.execute(
                "UPDATE diffs SET status = 'rejected', review_status = 'rejected', resolved_at = ? WHERE session_id = ? AND status = 'pending'",
                (now, session_id),
            )
            return {"commands_cancelled": int(c1.rowcount or 0), "diffs_cancelled": int(c2.rowcount or 0)}

    def update_session_settings(
        self,
        session_id: str,
        *,
        mode: str | None = None,
        reasoning_effort: str | None = None,
        compacted_summary: str | None = None,
        compacted_before_rowid: int | None = None,
        frozen_system_prefix: str | None = None,
        clear_frozen_system_prefix: bool = False,
        add_prompt_tokens: int = 0,
        add_completion_tokens: int = 0,
    ) -> None:
        now = utc_now()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if not row:
                return
            next_frozen_prefix = (
                None
                if clear_frozen_system_prefix
                else (
                    frozen_system_prefix
                    if frozen_system_prefix is not None
                    else (row["frozen_system_prefix"] if "frozen_system_prefix" in row.keys() else None)
                )
            )
            conn.execute(
                """UPDATE sessions
                   SET mode = ?,
                       reasoning_effort = ?,
                       compacted_summary = ?,
                       compacted_before_rowid = ?,
                       frozen_system_prefix = ?,
                       total_prompt_tokens = total_prompt_tokens + ?,
                       total_completion_tokens = total_completion_tokens + ?,
                       updated_at = ?
                   WHERE id = ?""",
                (
                    mode or row["mode"],
                    reasoning_effort or row["reasoning_effort"],
                    compacted_summary if compacted_summary is not None else row["compacted_summary"],
                    compacted_before_rowid if compacted_before_rowid is not None else row["compacted_before_rowid"],
                    next_frozen_prefix,
                    add_prompt_tokens,
                    add_completion_tokens,
                    now,
                    session_id,
                ),
            )

    # --- Messages ---
    def add_message(
        self,
        session_id: str,
        role: str,
        content: str | None = None,
        *,
        reasoning_content: str | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        tool_call_id: str | None = None,
        attachments: list[str] | None = None,
        usage: dict[str, Any] | None = None,
        context_note: str | None = None,
    ) -> dict[str, Any]:
        mid = new_id()
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO messages
                   (id, session_id, role, content, reasoning_content, tool_calls_json, tool_call_id, attachments_json, usage_json, context_note, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    mid,
                    session_id,
                    role,
                    content,
                    reasoning_content,
                    json.dumps(tool_calls, ensure_ascii=False) if tool_calls is not None else None,
                    tool_call_id,
                    json.dumps(attachments or [], ensure_ascii=False),
                    json.dumps(usage, ensure_ascii=False) if usage is not None else None,
                    context_note,
                    now,
                ),
            )
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
        return self._decode_message(dict(row))

    def list_messages(self, session_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT rowid AS _rowid, * FROM messages WHERE session_id = ? ORDER BY created_at ASC, rowid ASC",
                (session_id,),
            ).fetchall()
            return [self._decode_message(dict(r)) for r in rows]

    def list_messages_page(
        self,
        session_id: str,
        limit: int,
        before_rowid: int | None = None,
    ) -> tuple[list[dict[str, Any]], bool, int | None]:
        """Paginacion inversa del historial: devuelve las ultimas `limit`
        filas (en orden ascendente), si quedan mas anteriores y el rowid
        del mensaje mas antiguo devuelto (cursor para la pagina previa).
        """
        limit = max(1, min(int(limit), 500))
        with self._connect() as conn:
            if before_rowid:
                rows = conn.execute(
                    "SELECT rowid AS _rowid, * FROM messages WHERE session_id = ? AND rowid < ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (session_id, int(before_rowid), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT rowid AS _rowid, * FROM messages WHERE session_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
            rows = list(rows)
            oldest_rowid = int(rows[-1]["_rowid"]) if rows else None
            has_more = False
            if rows and oldest_rowid is not None:
                prev = conn.execute(
                    "SELECT 1 FROM messages WHERE session_id = ? AND rowid < ? LIMIT 1",
                    (session_id, oldest_rowid),
                ).fetchone()
                has_more = prev is not None
            rows.reverse()
            decoded = [self._decode_message(dict(r)) for r in rows]
        return decoded, has_more, oldest_rowid

    def list_recent_llm_messages(self, session_id: str, cutoff_rowid: int = 0) -> list[dict[str, Any]]:
        """Devuelve solo mensajes desde cutoff_rowid (mas ultimo user activo si quedo atras) para LLM."""
        if cutoff_rowid <= 0:
            return self.list_messages(session_id)
        with self._connect() as conn:
            effective_from = cutoff_rowid
            first_row = conn.execute(
                "SELECT rowid AS _rowid, role FROM messages WHERE session_id = ? AND rowid >= ? ORDER BY rowid ASC LIMIT 1",
                (session_id, cutoff_rowid),
            ).fetchone()
            if first_row and first_row["role"] == "tool":
                prev_non_tool = conn.execute(
                    "SELECT rowid AS _rowid FROM messages WHERE session_id = ? AND rowid < ? AND role != 'tool' ORDER BY rowid DESC LIMIT 1",
                    (session_id, first_row["_rowid"]),
                ).fetchone()
                if prev_non_tool:
                    effective_from = int(prev_non_tool["_rowid"])

            rows = conn.execute(
                "SELECT rowid AS _rowid, * FROM messages WHERE session_id = ? AND rowid >= ? ORDER BY rowid ASC",
                (session_id, effective_from),
            ).fetchall()
            decoded = [self._decode_message(dict(r)) for r in rows]

            if not any(m["role"] == "user" for m in decoded):
                active_user = conn.execute(
                    "SELECT rowid AS _rowid, * FROM messages WHERE session_id = ? AND role = 'user' AND rowid < ? ORDER BY rowid DESC LIMIT 1",
                    (session_id, effective_from),
                ).fetchone()
                if active_user:
                    decoded.insert(0, self._decode_message(dict(active_user)))
            return decoded

    def get_message_with_rowid(self, session_id: str, message_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT rowid AS _rowid, * FROM messages WHERE id = ? AND session_id = ?",
                (message_id, session_id),
            ).fetchone()
            return self._decode_message(dict(row)) if row else None

    def rewind_session_from_message(
        self,
        session_id: str,
        target_rowid: int,
        cutoff_ts: str,
    ) -> dict[str, int]:
        """Elimina mensajes desde target_rowid y artefactos/aprobaciones/diffs posteriores a cutoff_ts."""
        now = utc_now()
        with self._connect() as conn:
            cur_msg = conn.execute(
                "DELETE FROM messages WHERE session_id = ? AND rowid >= ?",
                (session_id, target_rowid),
            )
            cur_diff = conn.execute(
                "DELETE FROM diffs WHERE session_id = ? AND created_at >= ?",
                (session_id, cutoff_ts),
            )
            cur_cmd = conn.execute(
                "DELETE FROM command_approvals WHERE session_id = ? AND created_at >= ?",
                (session_id, cutoff_ts),
            )
            cur_art = conn.execute(
                "DELETE FROM artifacts WHERE session_id = ? AND created_at >= ?",
                (session_id, cutoff_ts),
            )
            conn.execute(
                "UPDATE sessions SET steps_json = '[]', updated_at = ? WHERE id = ?",
                (now, session_id),
            )
        return {
            "deleted_messages": cur_msg.rowcount,
            "deleted_diffs": cur_diff.rowcount,
            "deleted_commands": cur_cmd.rowcount,
            "deleted_artifacts": cur_art.rowcount,
        }

    @staticmethod
    def _decode_message(row: dict[str, Any]) -> dict[str, Any]:
        row["tool_calls"] = json.loads(row.pop("tool_calls_json")) if row.get("tool_calls_json") else None
        row["attachments"] = json.loads(row.pop("attachments_json") or "[]")
        row["usage"] = json.loads(row.pop("usage_json")) if row.get("usage_json") else None
        return row

    # --- Attachments ---
    def add_attachment(
        self,
        project_id: str,
        kind: str,
        original_filename: str,
        stored_path: str,
        processed_frames: list[dict[str, Any]],
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        aid = new_id()
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO attachments
                   (id, project_id, kind, original_filename, stored_path, processed_frames_json, metadata_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    aid,
                    project_id,
                    kind,
                    original_filename,
                    stored_path,
                    json.dumps(processed_frames, ensure_ascii=False),
                    json.dumps(metadata, ensure_ascii=False),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM attachments WHERE id = ?", (aid,)).fetchone()
        return self._decode_attachment(dict(row))

    def get_attachment(self, attachment_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
            return self._decode_attachment(dict(row)) if row else None

    def get_attachment_previews(self, attachment_ids: list[str]) -> dict[str, str]:
        """Obtiene solo la primera miniatura data_url de multiples adjuntos en una consulta."""
        clean_ids = list(dict.fromkeys(aid for aid in attachment_ids if aid))
        if not clean_ids:
            return {}
        placeholders = ",".join("?" for _ in clean_ids)
        previews: dict[str, str] = {}
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT id, json_extract(processed_frames_json, '$[0].data_url') AS preview_url "
                f"FROM attachments WHERE id IN ({placeholders})",
                tuple(clean_ids),
            ).fetchall()
            for r in rows:
                url = r["preview_url"]
                if isinstance(url, str) and url:
                    previews[r["id"]] = url
        return previews

    def get_attachments_metadata(self, attachment_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Obtiene metadatos ligeros de adjuntos (sin base64) en una sola consulta."""
        clean_ids = list(dict.fromkeys(aid for aid in attachment_ids if aid))
        if not clean_ids:
            return {}
        placeholders = ",".join("?" for _ in clean_ids)
        out: dict[str, dict[str, Any]] = {}
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT id, kind, original_filename, metadata_json, created_at "
                f"FROM attachments WHERE id IN ({placeholders})",
                tuple(clean_ids),
            ).fetchall()
            for r in rows:
                try:
                    meta = json.loads(r["metadata_json"] or "{}")
                except (TypeError, json.JSONDecodeError):
                    meta = {}
                out[r["id"]] = {
                    "id": r["id"],
                    "kind": r["kind"],
                    "original_filename": r["original_filename"],
                    "metadata": meta if isinstance(meta, dict) else {},
                    "created_at": r["created_at"],
                }
        return out

    def list_session_attachment_refs(self, session_id: str) -> list[dict[str, Any]]:
        """Lista cronologicamente los adjuntos enviados por el usuario en toda la sesion (sin base64)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT attachments_json FROM messages WHERE session_id = ? AND role = 'user' ORDER BY rowid ASC",
                (session_id,),
            ).fetchall()
        ordered_ids: list[str] = []
        turn_hint: dict[str, int] = {}
        user_turn = 0
        for r in rows:
            user_turn += 1
            try:
                aids = json.loads(r["attachments_json"] or "[]")
            except (TypeError, json.JSONDecodeError):
                aids = []
            if not isinstance(aids, list):
                continue
            for aid in aids:
                if isinstance(aid, str) and aid and aid not in turn_hint:
                    ordered_ids.append(aid)
                    turn_hint[aid] = user_turn
        if not ordered_ids:
            return []
        meta_map = self.get_attachments_metadata(ordered_ids)
        refs: list[dict[str, Any]] = []
        for aid in ordered_ids:
            info = meta_map.get(aid)
            if info:
                refs.append({**info, "user_turn": turn_hint[aid]})
        return refs

    @staticmethod
    def _decode_attachment(row: dict[str, Any]) -> dict[str, Any]:
        row["frames"] = json.loads(row.pop("processed_frames_json"))
        row["metadata"] = json.loads(row.pop("metadata_json"))
        row["frame_count"] = len(row["frames"])
        return row

    # --- Diffs ---
    def create_diff(
        self,
        *,
        session_id: str,
        project_id: str,
        rel_path: str,
        diff_text: str,
        original_content: str,
        new_content: str,
        existed_before: bool,
        status: str = "pending",
        review_status: str = "unreviewed",
    ) -> dict[str, Any]:
        did = new_id()
        now = utc_now()
        resolved = now if status != "pending" else None
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO diffs
                   (id, session_id, project_id, rel_path, diff_text, original_content, new_content, existed_before, status, review_status, created_at, resolved_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    did,
                    session_id,
                    project_id,
                    rel_path,
                    diff_text,
                    original_content,
                    new_content,
                    1 if existed_before else 0,
                    status,
                    review_status,
                    now,
                    resolved,
                ),
            )
            row = dict(conn.execute("SELECT * FROM diffs WHERE id = ?", (did,)).fetchone())
        row["existed_before"] = bool(row["existed_before"])
        return row

    def get_diff(self, diff_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM diffs WHERE id = ?", (diff_id,)).fetchone()
            if not row:
                return None
            data = dict(row)
            data["existed_before"] = bool(data["existed_before"])
            return data

    def list_diffs(self, session_id: str, include_contents: bool = False) -> list[dict[str, Any]]:
        cols = (
            "*"
            if include_contents
            else "id, session_id, project_id, rel_path, diff_text, existed_before, status, review_status, created_at, resolved_at"
        )
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {cols} FROM diffs WHERE session_id = ? ORDER BY created_at DESC, rowid DESC",
                (session_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["existed_before"] = bool(d["existed_before"])
                out.append(d)
            return out

    def update_diff_status(
        self,
        diff_id: str,
        status: str,
        *,
        review_status: str | None = None,
    ) -> dict[str, Any] | None:
        now = utc_now()
        with self._connect() as conn:
            if review_status is not None:
                conn.execute(
                    "UPDATE diffs SET status = ?, review_status = ?, resolved_at = ? WHERE id = ?",
                    (status, review_status, now, diff_id),
                )
            else:
                conn.execute(
                    "UPDATE diffs SET status = ?, resolved_at = ? WHERE id = ?",
                    (status, now, diff_id),
                )
        return self.get_diff(diff_id)

    def update_diff_review_status(self, diff_id: str, review_status: str) -> dict[str, Any] | None:
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                "UPDATE diffs SET review_status = ?, resolved_at = COALESCE(resolved_at, ?) WHERE id = ?",
                (review_status, now, diff_id),
            )
        return self.get_diff(diff_id)

    # --- Command Approvals ---
    def create_command_approval(
        self,
        *,
        session_id: str,
        project_id: str,
        command: str,
        cwd_rel: str,
        status: str = "pending",
        risk_level: str | None = None,
        risk_reason: str | None = None,
        suggested_prefix: str | None = None,
        summary: str | None = None,
    ) -> dict[str, Any]:
        cid = new_id()
        now = utc_now()
        resolved = now if status != "pending" else None
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO command_approvals
                   (id, session_id, project_id, command, cwd_rel, status, risk_level, risk_reason, suggested_prefix, summary, created_at, resolved_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (cid, session_id, project_id, command, cwd_rel, status, risk_level, risk_reason, suggested_prefix, summary, now, resolved),
            )
            return dict(conn.execute("SELECT * FROM command_approvals WHERE id = ?", (cid,)).fetchone())

    def get_command_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM command_approvals WHERE id = ?", (approval_id,)).fetchone()
            return dict(row) if row else None

    def list_command_approvals(self, session_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM command_approvals WHERE session_id = ? ORDER BY created_at DESC",
                (session_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_command_approval(
        self,
        approval_id: str,
        *,
        status: str,
        exit_code: int | None = None,
        stdout: str | None = None,
        stderr: str | None = None,
    ) -> dict[str, Any] | None:
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                """UPDATE command_approvals
                   SET status = ?, exit_code = ?, stdout = ?, stderr = ?, resolved_at = ?
                   WHERE id = ?""",
                (status, exit_code, stdout, stderr, now, approval_id),
            )
        return self.get_command_approval(approval_id)

    # --- Artifacts ---
    def save_artifact(
        self,
        *,
        session_id: str,
        project_id: str,
        filename: str,
        title: str,
        content: str,
    ) -> dict[str, Any]:
        aid = new_id()
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO artifacts (id, session_id, project_id, filename, title, content, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (aid, session_id, project_id, filename, title, content, now),
            )
            return dict(conn.execute("SELECT * FROM artifacts WHERE id = ?", (aid,)).fetchone())

    def list_artifacts(self, session_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE session_id = ? ORDER BY created_at DESC",
                (session_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def find_artifact_by_filename(self, project_id: str, filename: str) -> dict[str, Any] | None:
        target = Path(filename).name.lower()
        if not target:
            return None
        with self._connect() as conn:
            row = conn.execute(
                """SELECT * FROM artifacts
                   WHERE project_id = ? AND lower(filename) = ?
                   ORDER BY created_at DESC LIMIT 1""",
                (project_id, target),
            ).fetchone()
            return dict(row) if row else None

    def prune_orphan_attachments(
        self,
        uploads_dir: Path | None = None,
        *,
        min_age_seconds: int = 600,
    ) -> dict[str, int]:
        """Elimina adjuntos sin referencias en mensajes (respetando min_age_seconds) y sus archivos en disco."""
        cutoff_iso = (
            datetime.now(timezone.utc) - timedelta(seconds=max(0, min_age_seconds))
        ).isoformat()
        removed_paths: list[str] = []
        removed_rows = 0

        with self._connect() as conn:
            referenced: set[str] = set()
            for r in conn.execute(
                "SELECT attachments_json FROM messages WHERE attachments_json != '[]'"
            ).fetchall():
                try:
                    ids = json.loads(r["attachments_json"] or "[]")
                    if isinstance(ids, list):
                        referenced.update(str(x) for x in ids if x)
                except json.JSONDecodeError:
                    continue

            rows = conn.execute("SELECT id, stored_path, created_at FROM attachments").fetchall()
            orphan_ids: list[str] = []
            for row in rows:
                aid = str(row["id"])
                if aid in referenced:
                    continue
                if min_age_seconds > 0 and str(row["created_at"] or "") > cutoff_iso:
                    continue
                orphan_ids.append(aid)
                if row["stored_path"]:
                    removed_paths.append(str(row["stored_path"]))

            if orphan_ids:
                placeholders = ",".join("?" for _ in orphan_ids)
                cur = conn.execute(f"DELETE FROM attachments WHERE id IN ({placeholders})", tuple(orphan_ids))
                removed_rows = int(cur.rowcount or 0)

        removed_files = 0
        if uploads_dir is not None and removed_paths:
            try:
                uploads_res = uploads_dir.resolve()
                for raw_p in removed_paths:
                    try:
                        fpath = Path(raw_p).resolve()
                        if fpath.is_relative_to(uploads_res) and fpath.is_file():
                            fpath.unlink()
                            removed_files += 1
                    except OSError:
                        continue
            except OSError:
                pass

        return {"removed_rows": removed_rows, "removed_files": removed_files}

    # --- Project Memories (persistent verified knowledge per project) ---
    @staticmethod
    def _decode_project_memory(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["scope"] = "project"
        item["verified"] = bool(item.get("verified", 1))
        item["auto_learned"] = bool(item.get("auto_learned", 0))
        return item

    @staticmethod
    def _decode_user_memory(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["scope"] = "user"
        item["auto_learned"] = bool(item.get("auto_learned", 0))
        return item

    def get_project_memory_by_title(self, project_id: str, title: str) -> dict[str, Any] | None:
        clean_title = " ".join(str(title or "").split()).strip()[:120]
        if not clean_title:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM project_memories WHERE project_id = ? AND lower(trim(title)) = lower(trim(?)) LIMIT 1",
                (project_id, clean_title),
            ).fetchone()
        return self._decode_project_memory(row) if row is not None else None

    def get_project_memory(self, project_id: str, memory_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM project_memories WHERE project_id = ? AND id = ? LIMIT 1",
                (project_id, memory_id),
            ).fetchone()
        return self._decode_project_memory(row) if row is not None else None

    def upsert_project_memory(
        self,
        project_id: str,
        *,
        title: str,
        content: str,
        category: str = "fact",
        source_session_id: str | None = None,
        verified: bool = True,
        auto_learned: bool = False,
        max_per_project: int = 50,
    ) -> dict[str, Any]:
        """Guarda o actualiza un hecho verificado persistente asociado al proyecto."""
        clean_title = " ".join(str(title or "").split()).strip()[:120]
        clean_content = str(content or "").strip()[:1200]
        clean_cat = str(category or "fact").strip().lower()[:32] or "fact"
        if not clean_title or not clean_content:
            raise ValueError("title y content son obligatorios para guardar memoria del proyecto.")
        now = utc_now()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM project_memories WHERE project_id = ? AND lower(trim(title)) = lower(trim(?)) LIMIT 1",
                (project_id, clean_title),
            ).fetchone()
            if existing is not None:
                mem_id = str(existing["id"])
                conn.execute(
                    """
                    UPDATE project_memories
                    SET category = ?, title = ?, content = ?, source_session_id = ?, verified = ?, auto_learned = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (clean_cat, clean_title, clean_content, source_session_id, 1 if verified else 0, 1 if auto_learned else 0, now, mem_id),
                )
            else:
                mem_id = new_id()
                conn.execute(
                    """
                    INSERT INTO project_memories (
                        id, project_id, category, title, content, source_session_id, verified, auto_learned, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (mem_id, project_id, clean_cat, clean_title, clean_content, source_session_id, 1 if verified else 0, 1 if auto_learned else 0, now, now),
                )
                if max_per_project > 0:
                    conn.execute(
                        """
                        DELETE FROM project_memories
                        WHERE project_id = ? AND id NOT IN (
                            SELECT id FROM project_memories
                            WHERE project_id = ?
                            ORDER BY updated_at DESC, rowid DESC
                            LIMIT ?
                        )
                        """,
                        (project_id, project_id, max_per_project),
                    )
            row = conn.execute("SELECT * FROM project_memories WHERE id = ?", (mem_id,)).fetchone()
        assert row is not None
        return self._decode_project_memory(row)

    def list_project_memories(
        self,
        project_id: str,
        *,
        query: str | None = None,
        category: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Lista o busca memorias verificadas de un proyecto ordenadas por mas recientes."""
        eff_limit = max(1, min(50, int(limit or 20)))
        clauses = ["project_id = ?"]
        params: list[Any] = [project_id]
        if category and str(category).strip():
            clauses.append("lower(category) = lower(?)")
            params.append(str(category).strip())
        if query and str(query).strip():
            terms = [t for t in str(query).strip().lower().split() if len(t) >= 2][:6]
            if terms:
                term_sql = []
                for term in terms:
                    like = f"%{term}%"
                    term_sql.append("(lower(title) LIKE ? OR lower(content) LIKE ? OR lower(category) LIKE ?)")
                    params.extend([like, like, like])
                clauses.append("(" + " OR ".join(term_sql) + ")")
        where_sql = " AND ".join(clauses)
        params.append(eff_limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM project_memories WHERE {where_sql} ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                tuple(params),
            ).fetchall()
        return [self._decode_project_memory(r) for r in rows]

    def delete_project_memory(self, project_id: str, memory_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM project_memories WHERE project_id = ? AND id = ?",
                (project_id, memory_id),
            )
            return int(cur.rowcount or 0) > 0

    # --- Global User Memories (persistent profile/preferences across ALL projects) ---
    def get_user_memory_by_title(self, title: str) -> dict[str, Any] | None:
        clean_title = " ".join(str(title or "").split()).strip()[:120]
        if not clean_title:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM user_memories WHERE lower(trim(title)) = lower(trim(?)) LIMIT 1",
                (clean_title,),
            ).fetchone()
        return self._decode_user_memory(row) if row is not None else None

    def get_user_memory(self, memory_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM user_memories WHERE id = ? LIMIT 1",
                (memory_id,),
            ).fetchone()
        return self._decode_user_memory(row) if row is not None else None

    def upsert_user_memory(
        self,
        *,
        title: str,
        content: str,
        category: str = "preference",
        source_session_id: str | None = None,
        auto_learned: bool = False,
        max_entries: int = 40,
    ) -> dict[str, Any]:
        """Guarda o actualiza una preferencia o dato global del usuario valido en todos los proyectos."""
        clean_title = " ".join(str(title or "").split()).strip()[:120]
        clean_content = str(content or "").strip()[:1200]
        clean_cat = str(category or "preference").strip().lower()[:32] or "preference"
        if not clean_title or not clean_content:
            raise ValueError("title y content son obligatorios para guardar memoria de usuario.")
        now = utc_now()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM user_memories WHERE lower(trim(title)) = lower(trim(?)) LIMIT 1",
                (clean_title,),
            ).fetchone()
            if existing is not None:
                mem_id = str(existing["id"])
                conn.execute(
                    """
                    UPDATE user_memories
                    SET category = ?, title = ?, content = ?, source_session_id = ?, auto_learned = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (clean_cat, clean_title, clean_content, source_session_id, 1 if auto_learned else 0, now, mem_id),
                )
            else:
                mem_id = new_id()
                conn.execute(
                    """
                    INSERT INTO user_memories (
                        id, category, title, content, source_session_id, auto_learned, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (mem_id, clean_cat, clean_title, clean_content, source_session_id, 1 if auto_learned else 0, now, now),
                )
                if max_entries > 0:
                    conn.execute(
                        """
                        DELETE FROM user_memories
                        WHERE id NOT IN (
                            SELECT id FROM user_memories
                            ORDER BY updated_at DESC, rowid DESC
                            LIMIT ?
                        )
                        """,
                        (max_entries,),
                    )
            row = conn.execute("SELECT * FROM user_memories WHERE id = ?", (mem_id,)).fetchone()
        assert row is not None
        return self._decode_user_memory(row)

    def list_user_memories(
        self,
        *,
        query: str | None = None,
        category: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Lista o busca memorias globales del usuario ordenadas por mas recientes."""
        eff_limit = max(1, min(50, int(limit or 20)))
        clauses: list[str] = ["1 = 1"]
        params: list[Any] = []
        if category and str(category).strip():
            clauses.append("lower(category) = lower(?)")
            params.append(str(category).strip())
        if query and str(query).strip():
            terms = [t for t in str(query).strip().lower().split() if len(t) >= 2][:6]
            if terms:
                term_sql = []
                for term in terms:
                    like = f"%{term}%"
                    term_sql.append("(lower(title) LIKE ? OR lower(content) LIKE ? OR lower(category) LIKE ?)")
                    params.extend([like, like, like])
                clauses.append("(" + " OR ".join(term_sql) + ")")
        where_sql = " AND ".join(clauses)
        params.append(eff_limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM user_memories WHERE {where_sql} ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                tuple(params),
            ).fetchall()
        return [self._decode_user_memory(r) for r in rows]

    def delete_user_memory(self, memory_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM user_memories WHERE id = ?", (memory_id,))
            return int(cur.rowcount or 0) > 0

    def update_session_memory_review_state(
        self,
        session_id: str,
        *,
        turns_since: int | None = None,
        owed: bool | None = None,
        iters_since_skill: int | None = None,
        skill_owed: bool | None = None,
    ) -> None:
        sets: list[str] = []
        params: list[Any] = []
        if turns_since is not None:
            sets.append("turns_since_memory_review = ?")
            params.append(max(0, int(turns_since)))
        if owed is not None:
            sets.append("memory_review_owed = ?")
            params.append(1 if owed else 0)
        if iters_since_skill is not None:
            sets.append("iters_since_skill_review = ?")
            params.append(max(0, int(iters_since_skill)))
        if skill_owed is not None:
            sets.append("skill_review_owed = ?")
            params.append(1 if skill_owed else 0)
        if not sets:
            return
        params.append(session_id)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE sessions SET {', '.join(sets)} WHERE id = ?",
                tuple(params),
            )

    def maintain(self, *, run_vacuum: bool = False) -> None:
        """Ejecuta optimizacion y checkpoint WAL sobre SQLite (y VACUUM opcional)."""
        with self._lock:
            conn = self._ensure_conn()
            conn.commit()
            conn.execute("PRAGMA optimize")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            if run_vacuum:
                conn.execute("VACUUM")
