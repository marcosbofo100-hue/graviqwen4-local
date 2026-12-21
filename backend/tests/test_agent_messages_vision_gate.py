"""Regresion: gate de media por capacidad de vision en _build_llm_messages."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.agent_messages import MessageBuildingMixin


class _FakeStorage:
    def __init__(self, attachments: dict[str, dict[str, Any]]) -> None:
        self._attachments = attachments

    def get_attachment(self, aid: str) -> dict[str, Any] | None:
        return self._attachments.get(aid)

    def get_attachments_metadata(self, aids: list[str]) -> dict[str, dict[str, Any]]:
        return {
            aid: {"id": aid, "original_filename": f"{aid}.png", "kind": "image"}
            for aid in aids
            if aid in self._attachments
        }

    def list_session_attachment_refs(self, session_id: str) -> list[dict[str, Any]]:
        return []


class _Builder(MessageBuildingMixin):
    def __init__(self, storage: _FakeStorage) -> None:
        self.storage = storage


def _att(aid: str) -> dict[str, Any]:
    return {
        "id": aid,
        "kind": "image",
        "original_filename": f"{aid}.png",
        "frames": [{"data_url": f"data:image/png;base64,{aid}"}],
        "metadata": {},
    }


def _has_image_url(messages: list[dict[str, Any]]) -> bool:
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list) and any(b.get("type") == "image_url" for b in content):
            return True
    return False


def _build(builder: _Builder, history: list[dict[str, Any]], *, include_media: bool) -> list[dict[str, Any]]:
    return builder._build_llm_messages(
        project_root=Path("."), session={"id": "s1"}, history=history, mode="agent",
        include_media=include_media,
    )


def test_no_vision_degrades_user_and_tool_media_to_text() -> None:
    builder = _Builder(_FakeStorage({"a1": _att("a1"), "t1": _att("t1")}))
    history = [
        {"role": "user", "content": "mira esto", "attachments": ["a1"]},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "inspect_image", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"ok": True, "attachment_id": "t1"})},
    ]
    msgs = _build(builder, history, include_media=False)
    assert not _has_image_url(msgs)
    user_msg = next(m for m in msgs if m["role"] == "user")
    assert isinstance(user_msg["content"], str) and "attachment_id='a1'" in user_msg["content"]
    tool_msg = next(m for m in msgs if m["role"] == "tool")
    assert isinstance(tool_msg["content"], str) and '"attachment_id": "t1"' in tool_msg["content"]


def test_vision_keeps_only_last_two_user_media() -> None:
    builder = _Builder(_FakeStorage({f"a{i}": _att(f"a{i}") for i in range(3)}))
    history = [
        {"role": "user", "content": f"msg{i}", "attachments": [f"a{i}"]} for i in range(3)
    ]
    msgs = _build(builder, history, include_media=True)
    assert _has_image_url(msgs)
    user_msgs = [m for m in msgs if m["role"] == "user"]
    assert isinstance(user_msgs[0]["content"], str)  # el mas antiguo: degradado
    assert isinstance(user_msgs[1]["content"], list)
    assert isinstance(user_msgs[2]["content"], list)


def test_vision_keeps_only_latest_tool_capture() -> None:
    builder = _Builder(_FakeStorage({"t1": _att("t1"), "t2": _att("t2")}))
    history = [
        {"role": "user", "content": "captura"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "inspect_image", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"ok": True, "attachment_id": "t1"})},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "inspect_image", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c2", "content": json.dumps({"ok": True, "attachment_id": "t2"})},
    ]
    msgs = _build(builder, history, include_media=True)
    tool_msgs = [m for m in msgs if m["role"] == "tool"]
    assert isinstance(tool_msgs[0]["content"], str)
    assert isinstance(tool_msgs[1]["content"], list)
