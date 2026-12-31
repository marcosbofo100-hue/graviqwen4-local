"""Refinado de dictado con contexto: puntuacion hablada, ranking y validacion."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from app.llm_client import StreamResult
from app.speech import (
    _is_long_dictation,
    _is_plausible_refinement,
    clean_dictation_text,
    collect_project_symbols,
    expand_spoken_punctuation,
    extract_symbols_from_text,
    prepare_dictation_text,
    rank_project_files,
    refine_dictation_with_llm,
)


class _FakeLlama:
    """Devuelve una respuesta por llamada (lista) o la misma siempre (str)."""

    def __init__(self, content: str | list[str]) -> None:
        self._contents = list(content) if isinstance(content, list) else [content]
        self.calls: list[dict[str, Any]] = []

    async def stream_chat(self, *, messages, tools=None, reasoning_effort="low",
                          temperature=0.1, max_tokens=2048, session_id=None):
        self.calls.append({"messages": messages, "reasoning_effort": reasoning_effort,
                           "temperature": temperature, "max_tokens": max_tokens})
        content = self._contents.pop(0) if len(self._contents) > 1 else self._contents[0]
        yield {"type": "done", "result": StreamResult(content=content, usage={})}


def test_expand_spoken_punctuation_file_and_sentence() -> None:
    # Solo el punto es determinista; el guion bajo entre "agent" y "loop"
    # lo resuelve el LLM con la lista de archivos reales.
    assert expand_spoken_punctuation("revisa agent loop punto py") == "revisa agent loop.py"
    assert expand_spoken_punctuation("revisa el test punto") == "revisa el test."
    assert expand_spoken_punctuation("usa punto y coma") == "usa;"
    assert expand_spoken_punctuation("usa dos puntos") == "usa:"
    assert expand_spoken_punctuation("nueva linea revisa speech guion bajo py") == "revisa speech_py"


def test_clean_removes_fillers_and_duplicates() -> None:
    assert clean_dictation_text("ehh revisa revisa el el test") == "Revisa el test"


def test_prepare_pipeline() -> None:
    assert prepare_dictation_text("ehh revisa agent loop punto py y corrige el error") == (
        "Revisa agent loop.py y corrige el error"
    )


def test_rank_project_files_prefers_relevant_deep_path() -> None:
    ranked = rank_project_files(
        ["README.md", "backend/app/speech.py", "frontend/src/App.tsx"],
        "corrige speech punto py",
    )
    assert ranked[0] == "backend/app/speech.py"


def test_plausible_rejects_answer_and_truncation() -> None:
    assert _is_plausible_refinement("revisa el archivo y corrige el error", "Revisa el archivo y corrige el error.")
    assert not _is_plausible_refinement("revisa el archivo y corrige el error", "Claro, reviso el archivo.")
    assert not _is_plausible_refinement("revisa el archivo y corrige el error", "Ok.")


def test_refine_uses_context_and_validates() -> None:
    fake = _FakeLlama("Revisa backend/app/speech.py y corrige el error.")
    text, refined = asyncio.run(
        refine_dictation_with_llm(
            fake,  # type: ignore[arg-type]
            "ehh revisa speech punto py y corrige el error",
            project_files=["backend/app/speech.py"],
            recent_context=[{"role": "user", "content": "Estabamos en backend/app/speech.py"}],
            draft_context="Por favor,",
            language="es",
        )
    )
    assert refined is True
    assert text == "Revisa backend/app/speech.py y corrige el error."
    system = fake.calls[0]["messages"][0]["content"]
    assert "backend/app/speech.py" in system
    assert "Estabamos en backend/app/speech.py" in system
    assert "Por favor" in system


def test_refine_falls_back_to_deterministic_when_llm_answers() -> None:
    fake = _FakeLlama("Claro, lo reviso ahora mismo sin problema.")
    text, refined = asyncio.run(
        refine_dictation_with_llm(fake, "revisa speech punto py", project_files=["backend/app/speech.py"])  # type: ignore[arg-type]
    )
    assert refined is False
    assert text == "Revisa speech.py"


def test_extract_symbols_python_and_ts() -> None:
    py = extract_symbols_from_text(
        "MAX_TOKENS = 256\n"
        "def refine_dictation_with_llm(raw):\n    pass\n"
        "async def _stream_once():\n    pass\n"
        "class SpeechRefiner:\n    pass\n",
        filename="backend/app/speech.py",
    )
    assert [(s["name"], s["kind"]) for s in py] == [
        ("MAX_TOKENS", "constant"),
        ("refine_dictation_with_llm", "function"),
        ("_stream_once", "function"),
        ("SpeechRefiner", "class"),
    ]
    ts = extract_symbols_from_text(
        "export function handleDictationTranscript(text: string) {}\n"
        "const buildChat = () => {};\n"
        "interface DictationOptions {}\n"
        "class Composer {}\n",
        filename="frontend/src/components/ChatComposer.tsx",
    )
    assert [(s["name"], s["kind"]) for s in ts] == [
        ("handleDictationTranscript", "function"),
        ("buildChat", "function"),
        ("DictationOptions", "interface"),
        ("Composer", "class"),
    ]


def test_collect_project_symbols_ranks_relevant(tmp_path: Path) -> None:
    (tmp_path / "backend" / "app").mkdir(parents=True)
    (tmp_path / "frontend" / "src").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "speech.py").write_text(
        "def refine_dictation_with_llm(raw):\n    pass\n"
        "def unrelated_helper():\n    pass\n",
        encoding="utf-8",
    )
    (tmp_path / "frontend" / "src" / "ChatComposer.tsx").write_text(
        "export function handleDictationTranscript(text) {}\n",
        encoding="utf-8",
    )
    symbols = collect_project_symbols(
        tmp_path,
        ["backend/app/speech.py", "frontend/src/ChatComposer.tsx", "README.md"],
        "revisa refine dictation with llm y handle dictation transcript",
    )
    assert {s["name"] for s in symbols} == {
        "refine_dictation_with_llm",
        "handleDictationTranscript",
    }
    assert all(s["file"] for s in symbols)


def test_refine_includes_project_symbols_and_short_uses_one_pass() -> None:
    fake = _FakeLlama("Revisa refine_dictation_with_llm y corrige el error.")
    text, refined = asyncio.run(
        refine_dictation_with_llm(
            fake,  # type: ignore[arg-type]
            "revisa refine dictation with llm y corrige el error",
            project_symbols=[
                {"name": "refine_dictation_with_llm", "kind": "function", "file": "backend/app/speech.py"}
            ],
        )
    )
    assert refined is True
    assert text == "Revisa refine_dictation_with_llm y corrige el error."
    assert len(fake.calls) == 1
    system = fake.calls[0]["messages"][0]["content"]
    assert "refine_dictation_with_llm" in system
    assert "backend/app/speech.py" in system


def test_is_long_dictation_threshold() -> None:
    assert _is_long_dictation("palabra " * 55)
    assert not _is_long_dictation("revisa el archivo y corrige el error")


def test_long_dictation_uses_second_pass() -> None:
    raw = "revisa speech punto py y corrige el error " * 12
    first = "Revisa speech.py y corrige el error. " * 12
    second = "Revisa speech.py y corrige el error. " * 11 + "Revisa speech.py y corrige el error."
    fake = _FakeLlama([first, second])
    text, refined = asyncio.run(
        refine_dictation_with_llm(fake, raw, project_files=["backend/app/speech.py"])  # type: ignore[arg-type]
    )
    assert refined is True
    assert text == second.strip()
    assert len(fake.calls) == 2
    assert fake.calls[1]["messages"][1]["content"] == first.strip()


def test_long_dictation_second_pass_fallback_keeps_first() -> None:
    raw = "revisa speech punto py y corrige el error " * 12
    first = "Revisa speech.py y corrige el error. " * 12
    fake = _FakeLlama([first, "Claro, lo reviso."])
    text, refined = asyncio.run(
        refine_dictation_with_llm(fake, raw, project_files=["backend/app/speech.py"])  # type: ignore[arg-type]
    )
    assert refined is True
    assert text == first.strip()
    assert len(fake.calls) == 2
