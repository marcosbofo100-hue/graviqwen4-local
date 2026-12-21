"""Tests unitarios de la capa de persistencia SQLite (storage.py).

Cubren el ciclo de vida de proyectos y sesiones sobre una base de datos
temporal aislada: idempotencia de create_or_get_project, aislamiento de
sesiones 'Sin proyecto' (scratch), renombrado, borrado en cascada y
persistencia de pasos del checklist.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.storage import Storage


@pytest.fixture()
def storage(tmp_path: Path) -> Storage:
    store = Storage(tmp_path / "test.sqlite")
    yield store
    store.close()


@pytest.fixture()
def project(storage: Storage, tmp_path: Path) -> dict:
    return storage.create_or_get_project(str(tmp_path / "mi_proyecto"), name="Mi Proyecto")


# ---------------------------------------------------------------------------
# Proyectos
# ---------------------------------------------------------------------------

def test_create_or_get_project_is_idempotent(storage: Storage, tmp_path: Path):
    root = str(tmp_path / "proy")
    first = storage.create_or_get_project(root, name="Proy")
    second = storage.create_or_get_project(root, name="Otro nombre")
    assert first["id"] == second["id"]
    assert first["name"] == "Proy"  # no re-nombra un proyecto existente


def test_list_projects_excludes_scratch_by_default(storage: Storage, tmp_path: Path):
    storage.create_or_get_project(str(tmp_path / "normal"))
    storage.create_or_get_project(str(tmp_path / "scratch"), is_scratch=True)
    visible = storage.list_projects()
    assert len(visible) == 1
    assert visible[0]["is_scratch"] is False
    assert len(storage.list_projects(include_scratch=True)) == 2


def test_get_project_missing_returns_none(storage: Storage):
    assert storage.get_project("no-existe") is None


# ---------------------------------------------------------------------------
# Workspace scratch
# ---------------------------------------------------------------------------

def test_resolve_workspace_root_scratch_isolates_session(storage: Storage, tmp_path: Path):
    proj = storage.create_or_get_project(str(tmp_path / "scratch_root"), is_scratch=True)
    root = storage.resolve_workspace_root(proj, session_id="abc-123")
    assert root.name == "session_abc-123"
    assert root.parent == Path(tmp_path / "scratch_root").resolve()


def test_resolve_workspace_root_normal_project(storage: Storage, tmp_path: Path):
    proj = storage.create_or_get_project(str(tmp_path / "normal"))
    root = storage.resolve_workspace_root(proj, session_id="abc")
    assert root == Path(tmp_path / "normal").resolve()


# ---------------------------------------------------------------------------
# Sesiones
# ---------------------------------------------------------------------------

def test_create_and_get_session(storage: Storage, project: dict):
    session = storage.create_session(project["id"], "Sesion 1", "execute", "medium")
    assert session["title"] == "Sesion 1"
    assert session["steps"] == []
    fetched = storage.get_session(session["id"])
    assert fetched is not None
    assert fetched["id"] == session["id"]


def test_list_sessions_scoped_to_project(storage: Storage, project: dict):
    storage.create_session(project["id"], "A", "execute", "medium")
    storage.create_session(project["id"], "B", "execute", "medium")
    other = storage.create_or_get_project(str(Path(project["root_path"]).parent / "otro"))
    storage.create_session(other["id"], "C", "execute", "medium")
    assert len(storage.list_sessions(project["id"])) == 2


def test_update_session_steps_roundtrip(storage: Storage, project: dict):
    session = storage.create_session(project["id"], "S", "execute", "medium")
    steps = [{"title": "Paso 1", "status": "done"}, {"title": "Paso 2", "status": "pending"}]
    storage.update_session_steps(session["id"], steps)
    fetched = storage.get_session(session["id"])
    assert fetched["steps"] == steps


def test_rename_session_trims_and_truncates(storage: Storage, project: dict):
    session = storage.create_session(project["id"], "Viejo", "execute", "medium")
    renamed = storage.rename_session(session["id"], "  Nuevo titulo  ")
    assert renamed["title"] == "Nuevo titulo"
    long_rename = storage.rename_session(session["id"], "x" * 300)
    assert len(long_rename["title"]) == 120


def test_rename_session_empty_title_is_noop(storage: Storage, project: dict):
    session = storage.create_session(project["id"], "Original", "execute", "medium")
    result = storage.rename_session(session["id"], "   ")
    assert result["title"] == "Original"


def test_delete_session_returns_false_when_missing(storage: Storage):
    assert storage.delete_session("no-existe") is False


def test_delete_session_removes_row(storage: Storage, project: dict):
    session = storage.create_session(project["id"], "Borrar", "execute", "medium")
    assert storage.delete_session(session["id"]) is True
    assert storage.get_session(session["id"]) is None



def test_get_project_and_delete_project_preserves_scratch(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "test_del.sqlite")
    proj_dir = tmp_path / "demo_proj"
    proj_dir.mkdir()
    scratch_dir = tmp_path / "scratch"
    scratch_dir.mkdir()

    proj = storage.create_or_get_project(str(proj_dir), "Demo")
    scratch = storage.create_or_get_project(str(scratch_dir), "Sin proyecto", is_scratch=True)

    assert storage.get_project(proj["id"]) is not None
    assert storage.get_project(proj["id"])["name"] == "Demo"
    assert storage.get_project(scratch["id"])["is_scratch"] is True
    assert storage.get_project("nonexistent") is None

    # Nunca borra el proyecto scratch
    assert storage.delete_project(scratch["id"]) is False
    assert storage.get_project(scratch["id"]) is not None

    # Borra proyecto normal y en cascada sus sesiones
    sess = storage.create_session(proj["id"], "S1", "execute", "auto")
    assert storage.delete_project(proj["id"]) is True
    assert storage.get_project(proj["id"]) is None
    assert storage.get_session(sess["id"]) is None
    storage.close()
