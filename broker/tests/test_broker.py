"""Tests unitarios del broker: lock con TTL y construccion de argv de llama-server."""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

BROKER_DIR = Path(__file__).resolve().parent.parent
if str(BROKER_DIR) not in sys.path:
    sys.path.insert(0, str(BROKER_DIR))

from lock import LockConflict, LockManager  # noqa: E402


# -- LockManager --------------------------------------------------------------
def test_acquire_and_release(tmp_path):
    mgr = LockManager(tmp_path / "broker_lock.json")
    assert mgr.get() is None
    info = mgr.acquire("canal-infantil", ttl=60)
    assert info.owner == "canal-infantil"
    assert info.remaining_seconds > 0
    # mismo owner puede renovar
    info2 = mgr.renew("canal-infantil", ttl=120)
    assert info2.acquired_at == info.acquired_at
    mgr.release("canal-infantil")
    assert mgr.get() is None


def test_acquire_conflict_other_owner(tmp_path):
    mgr = LockManager(tmp_path / "broker_lock.json")
    mgr.acquire("qwen4", ttl=60)
    with pytest.raises(LockConflict):
        mgr.acquire("canal-infantil", ttl=60)
    with pytest.raises(LockConflict):
        mgr.release("canal-infantil")


def test_lock_expires(tmp_path):
    mgr = LockManager(tmp_path / "broker_lock.json")
    mgr.acquire("qwen4", ttl=5)
    # simula expiracion retrotrayendo expires_at en el fichero persistido
    import json

    path = tmp_path / "broker_lock.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["expires_at"] = time.time() - 1
    path.write_text(json.dumps(data), encoding="utf-8")
    assert mgr.get() is None
    # tras expirar, otro owner puede adquirir
    mgr.acquire("canal-infantil", ttl=60)
    assert mgr.get().owner == "canal-infantil"


def test_acquire_requires_owner(tmp_path):
    mgr = LockManager(tmp_path / "broker_lock.json")
    with pytest.raises(ValueError):
        mgr.acquire("   ", ttl=60)


def test_ttl_clamped(tmp_path):
    mgr = LockManager(tmp_path / "broker_lock.json")
    info = mgr.acquire("x", ttl=0.001)
    assert info.ttl_seconds >= 5.0  # MIN_TTL
    info = mgr.acquire("x", ttl=99999)
    assert info.ttl_seconds <= 3600.0  # MAX_TTL


# -- build_llama_cmd ----------------------------------------------------------
def _make_profile(tmp_path, monkeypatch) -> dict:
    import controls

    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"")
    model = tmp_path / "modelo.gguf"
    model.write_bytes(b"")
    monkeypatch.setattr(controls, "REPO_ROOT", tmp_path)
    return {
        "llama_server_exe": str(exe),
        "model_path": str(model),
        "ctx_size": 32768,
        "threads": 6,
        "n_cpu_moe": 0,
        "load_mode": "none",
        "cache_type_k": "q8_0",
        "cache_type_v": "q8_0",
        "enable_vision": False,
    }


def test_build_llama_cmd_basic(tmp_path, monkeypatch):
    import controls

    profile = _make_profile(tmp_path, monkeypatch)
    cmd = controls.build_llama_cmd(profile)
    assert cmd[0] == profile["llama_server_exe"]
    assert "-m" in cmd and profile["model_path"] in cmd
    assert "--port" in cmd and cmd[cmd.index("--port") + 1] == "8080"
    assert "--cache-reuse" in cmd  # sin vision -> cache-reuse
    assert "--mmproj" not in cmd


def test_build_llama_cmd_missing_model(tmp_path, monkeypatch):
    import controls

    profile = _make_profile(tmp_path, monkeypatch)
    profile["model_path"] = str(tmp_path / "no-existe.gguf")
    with pytest.raises(controls.ServiceControlError):
        controls.build_llama_cmd(profile)


def test_basalt_status_and_unload_load_controls(monkeypatch):
    import controls
    import services

    basalt_state = {"loaded": True}

    def _fake_detect(port=8080):
        return "basalt", {"service": "basalt", "loaded": basalt_state["loaded"], "loading": False}

    monkeypatch.setattr(services, "detect_llm_engine", _fake_detect)
    monkeypatch.setattr(services, "find_basalt_processes", lambda port=8080: [])
    monkeypatch.setattr(services, "_llama_busy", lambda: False)

    st_loaded = services.llama_status()
    assert st_loaded.state == "ready"
    assert st_loaded.extra.get("engine") == "basalt"

    basalt_state["loaded"] = False
    st_unloaded = services.llama_status()
    assert st_unloaded.state == "stopped"
    assert st_unloaded.extra.get("loaded") is False

    monkeypatch.setattr(controls, "detect_llm_engine", _fake_detect)
    monkeypatch.setattr(controls, "find_basalt_processes", lambda port=8080: [])
    monkeypatch.setattr(controls, "wait_vram_clear", lambda **kw: {"gpu_available": False})
    called = []
    monkeypatch.setattr(controls, "_basalt_unload", lambda: called.append("unload") or True)
    monkeypatch.setattr(controls, "_basalt_load", lambda: called.append("load") or True)

    controls.stop_llama_server()
    controls.start_llama_server()
    assert called == ["unload", "load"]