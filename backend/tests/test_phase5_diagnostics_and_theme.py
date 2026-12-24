"""Tests for Phase 5: system theme, sanitization, and diagnostics.zip export."""

from __future__ import annotations

import dataclasses
import io
import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import load_ui_settings, save_ui_settings
from app.diagnostics import build_diagnostics_zip_bytes, sanitize_obj, sanitize_text
from app.models import UiSettingsIn
from test_agent_loop_mock import FakeLlamaClient, make_test_app


def test_system_theme_accepted_and_persisted(tmp_path: Path) -> None:
    parsed = UiSettingsIn(theme="system")
    assert parsed.theme == "system"
    settings_path = tmp_path / "ui_settings.json"
    saved = save_ui_settings({"theme": "system"}, settings_path=settings_path)
    assert saved["theme"] == "system"
    assert load_ui_settings(settings_path=settings_path)["theme"] == "system"


def test_sanitize_text_and_obj_preserve_token_metrics_but_redact_secrets() -> None:
    raw = (
        "Authorization: Bearer super_secret_bearer_token\n"
        "key=gq4_abc123456789 hf_1234567890abcdef sk-abcdefghijklmnop\n"
        "api_key=MY_PRIVATE_VALUE\n"
        r"path=C:\Users\Alice\Documents\project"
        "\n"
        r'{"path": "C:\\Users\\Carol\\x.py"}'
    )
    cleaned = sanitize_text(raw)
    assert "super_secret_bearer_token" not in cleaned
    assert "gq4_abc123456789" not in cleaned
    assert "hf_1234567890abcdef" not in cleaned
    assert "sk-abcdefghijklmnop" not in cleaned
    assert "MY_PRIVATE_VALUE" not in cleaned
    assert "Alice" not in cleaned
    assert "Carol" not in cleaned
    assert "<USER>" in cleaned

    obj = sanitize_obj(
        {
            "prompt_tokens": 1234,
            "completion_tokens": 56,
            "max_output_tokens": 8192,
            "api_key": "SHOULD_NOT_APPEAR",
            "nested": {"auth_token": "ALSO_HIDDEN", "note": "Bearer xyz987654321"},
        }
    )
    assert obj["prompt_tokens"] == 1234
    assert obj["completion_tokens"] == 56
    assert obj["max_output_tokens"] == 8192
    assert obj["api_key"] == "[REDACTED]"
    assert obj["nested"]["auth_token"] == "[REDACTED]"
    assert "xyz987654321" not in obj["nested"]["note"]


def test_diagnostics_zip_endpoint_and_sanitized_logs(tmp_path: Path) -> None:
    ws, app = make_test_app(tmp_path, FakeLlamaClient([]))
    app.state.settings = dataclasses.replace(app.state.settings, llama_api_key="gq4_TOPSECRETKEY999")
    storage = app.state.storage

    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    (logs_dir / "backend.log").write_text(
        r"ok line; token=SECRET_LOG_TOKEN; C:\Users\Bob\file.py",
        encoding="utf-8",
    )
    (logs_dir / "api_key.txt").write_text("MUST_SKIP_THIS_FILE", encoding="utf-8")

    raw_zip = build_diagnostics_zip_bytes(
        cfg=app.state.settings,
        storage=storage,
        telemetry_data={"llm_engine": "basalt", "api_key": "NO_LEAK_HERE"},
        logs_dir=logs_dir,
    )
    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
        names = set(zf.namelist())
        assert {"system_info.json", "telemetry.json", "ui_settings.json", "llama_profile.json"} <= names
        assert "logs/backend.log" in names
        assert "logs/api_key.txt" not in names
        joined = "\n".join(zf.read(n).decode("utf-8", errors="replace") for n in names)
        assert "gq4_TOPSECRETKEY999" not in joined
        assert "NO_LEAK_HERE" not in joined
        assert "SECRET_LOG_TOKEN" not in joined
        assert "Bob" not in joined
        sys_info = json.loads(zf.read("system_info.json").decode("utf-8"))
        assert sys_info["config"]["has_api_key"] is True

    with TestClient(app) as client:
        resp = client.get("/api/system/diagnostics.zip")
        assert resp.status_code == 200
        assert "application/zip" in resp.headers.get("content-type", "")
        assert "graviqwen4-diagnostics.zip" in resp.headers.get("content-disposition", "")
        with zipfile.ZipFile(io.BytesIO(resp.content), "r") as zf:
            assert "system_info.json" in zf.namelist()
            assert "gq4_TOPSECRETKEY999" not in zf.read("system_info.json").decode("utf-8")
