"""Tests for Phase 3 UI settings: send_shortcut and chat_content_width."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import DEFAULT_UI_SETTINGS, load_ui_settings, save_ui_settings
from app.models import UiSettingsIn


def test_default_ui_settings_include_phase3_keys() -> None:
    assert DEFAULT_UI_SETTINGS["send_shortcut"] == "enter"
    assert DEFAULT_UI_SETTINGS["chat_content_width"] == "normal"
    assert DEFAULT_UI_SETTINGS["chat_width"] == 440


def test_ui_settings_persistence_does_not_alter_chat_width(tmp_path: Path) -> None:
    settings_path = tmp_path / "ui_settings.json"
    saved = save_ui_settings(
        {"send_shortcut": "ctrl_enter", "chat_content_width": "wide"},
        settings_path=settings_path,
    )
    assert saved["send_shortcut"] == "ctrl_enter"
    assert saved["chat_content_width"] == "wide"
    assert saved["chat_width"] == 440

    loaded = load_ui_settings(settings_path=settings_path)
    assert loaded["send_shortcut"] == "ctrl_enter"
    assert loaded["chat_content_width"] == "wide"
    assert loaded["chat_width"] == 440


def test_ui_settings_pydantic_validation() -> None:
    ok = UiSettingsIn(send_shortcut="ctrl_enter", chat_content_width="compact")
    assert ok.send_shortcut == "ctrl_enter"
    assert ok.chat_content_width == "compact"

    with pytest.raises(ValidationError):
        UiSettingsIn(send_shortcut="shift_enter")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        UiSettingsIn(chat_content_width="huge")  # type: ignore[arg-type]
