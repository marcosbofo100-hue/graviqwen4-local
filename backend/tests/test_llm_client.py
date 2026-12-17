"""Tests unitarios del cliente LLM (llm_client.py).

Cubren la lógica pura sin red: reparación de argumentos JSON de tool calls,
mapeo de errores de llama-server a excepciones tipadas (incluido el caso
especial de contexto excedido) y la forma del resultado de streaming.
"""

from __future__ import annotations

import pytest

from app.llm_client import (
    ContextSizeExceededError,
    LlamaServerError,
    StreamResult,
    _parse_llama_error,
    repair_json_args,
)


# ---------------------------------------------------------------------------
# repair_json_args
# ---------------------------------------------------------------------------

def test_repair_json_args_valid_object():
    assert repair_json_args('{"path": "a.txt"}') == {"path": "a.txt"}


def test_repair_json_args_empty_returns_empty_dict():
    assert repair_json_args("") == {}
    assert repair_json_args("   ") == {}


def test_repair_json_args_strips_code_fence():
    raw = '```json\n{"command": "git status"}\n```'
    assert repair_json_args(raw) == {"command": "git status"}


def test_repair_json_args_trailing_comma_fixed():
    assert repair_json_args('{"a": 1, "b": 2,}') == {"a": 1, "b": 2}


def test_repair_json_args_non_dict_wrapped():
    assert repair_json_args("[1, 2]") == {"value": [1, 2]}


def test_repair_json_args_invalid_keeps_raw():
    result = repair_json_args("{no es json")
    assert "_raw_invalid_json" in result


# ---------------------------------------------------------------------------
# _parse_llama_error
# ---------------------------------------------------------------------------

def test_parse_plain_text_error():
    err = _parse_llama_error("boom interno", status_code=500)
    assert isinstance(err, LlamaServerError)
    assert err.status_code == 500
    assert "boom interno" in str(err)


def test_parse_context_exceeded_by_type():
    body = '{"error": {"message": "too many tokens", "type": "exceed_context_size_error"}}'
    err = _parse_llama_error(body, status_code=400)
    assert isinstance(err, ContextSizeExceededError)
    assert err.error_type == "exceed_context_size_error"


def test_parse_context_exceeded_by_message():
    body = '{"error": {"message": "the request exceeds the available context size"}}'
    err = _parse_llama_error(body)
    assert isinstance(err, ContextSizeExceededError)


def test_parse_context_exceeded_extracts_token_counts():
    body = (
        '{"error": {"message": "context full", "type": "exceed_context_size_error",'
        ' "n_prompt_tokens": 12345, "n_ctx": 8192}}'
    )
    err = _parse_llama_error(body, status_code=400)
    assert isinstance(err, ContextSizeExceededError)
    assert err.prompt_tokens == 12345
    assert err.ctx_size == 8192


def test_parse_generic_error_keeps_message_and_type():
    body = '{"error": {"message": "slot busy", "type": "server_error"}}'
    err = _parse_llama_error(body, status_code=503)
    assert not isinstance(err, ContextSizeExceededError)
    assert err.error_type == "server_error"
    assert "slot busy" in str(err)


def test_parse_empty_body_uses_status_code():
    err = _parse_llama_error("", status_code=502)
    assert "502" in str(err)


# ---------------------------------------------------------------------------
# StreamResult
# ---------------------------------------------------------------------------

def test_stream_result_defaults_are_independent():
    a = StreamResult()
    b = StreamResult()
    a.tool_calls.append({"id": "1"})
    assert b.tool_calls == []  # no se comparte la lista entre instancias
    assert a.content == ""
    assert a.finish_reason is None