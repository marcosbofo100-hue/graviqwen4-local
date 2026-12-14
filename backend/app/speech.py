"""Transcripcion local de voz con faster-whisper (CPU) y post-correccion literal con Qwen4."""

from __future__ import annotations

import asyncio
import io
import os
import tempfile
import threading
import wave
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from .llm_client import LlamaClient


ALLOWED_WHISPER_MODELS = {"small", "medium", "large-v3-turbo"}


class SpeechTranscriber:
    """Wrapper lazy y thread-safe sobre faster-whisper en CPU."""

    def __init__(
        self,
        *,
        model_size: str = "small",
        device: str = "cpu",
        compute_type: str = "int8",
        cpu_threads: int = 6,
    ) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.cpu_threads = cpu_threads
        self._model: Any = None
        self._loaded_size: str | None = None
        self._lock = threading.Lock()

    def _get_model(self, requested_size: str | None = None) -> Any:
        target_size = (
            requested_size
            if requested_size in ALLOWED_WHISPER_MODELS
            else self.model_size
        )
        if self._model is not None and self._loaded_size == target_size:
            return self._model
        with self._lock:
            if self._model is None or self._loaded_size != target_size:
                from faster_whisper import WhisperModel

                self._model = WhisperModel(
                    target_size,
                    device=self.device,
                    compute_type=self.compute_type,
                    cpu_threads=self.cpu_threads,
                )
                self._loaded_size = target_size
                self.model_size = target_size
        return self._model

    def preload(self, model_size: str | None = None) -> bool:
        """Precarga WhisperModel en segundo plano para evitar pausa en el primer dictado."""
        try:
            self._get_model(model_size)
            return True
        except Exception:
            return False

    @staticmethod
    def _decode_wav_float32_16k(audio_bytes: bytes) -> np.ndarray | None:
        """Decodifica WAV PCM int16 a float32 mono 16kHz en memoria para evitar archivos temporales."""
        if len(audio_bytes) < 44 or audio_bytes[:4] != b"RIFF" or audio_bytes[8:12] != b"WAVE":
            return None
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                if wf.getsampwidth() != 2 or wf.getframerate() != 16000:
                    return None
                n_channels = wf.getnchannels()
                if n_channels < 1:
                    return None
                frames = wf.readframes(wf.getnframes())
            pcm = np.frombuffer(frames, dtype=np.int16)
            if n_channels > 1:
                pcm = pcm.reshape(-1, n_channels).mean(axis=1)
            return (pcm.astype(np.float32) / 32768.0)
        except Exception:
            return None

    def transcribe_bytes(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "dictation.wav",
        language: str | None = "es",
        model_size: str | None = None,
        interim: bool = False,
    ) -> dict[str, Any]:
        if not audio_bytes:
            return {"raw_text": "", "language": language or "es", "duration_s": 0.0}

        model = self._get_model(model_size)
        lang_arg = None if not language or language == "auto" else language
        transcribe_kwargs: dict[str, Any] = {
            "language": lang_arg,
            "beam_size": 1 if interim else 5,
            "temperature": 0.0,
            "vad_filter": True,
            "vad_parameters": {"min_silence_duration_ms": 350},
            "condition_on_previous_text": False,
            "no_speech_threshold": 0.6,
            "log_prob_threshold": -1.0,
            "compression_ratio_threshold": 2.2,
            "hallucination_silence_threshold": 0.5,
        }

        pcm_audio = self._decode_wav_float32_16k(audio_bytes)
        if pcm_audio is not None:
            segments, info = model.transcribe(pcm_audio, **transcribe_kwargs)
            parts = [seg.text.strip() for seg in segments if getattr(seg, "text", "").strip()]
            raw_text = " ".join(parts).strip()
            detected_lang = getattr(info, "language", None) or (language or "es")
            duration_s = round(float(getattr(info, "duration", 0.0) or (len(pcm_audio) / 16000.0)), 2)
            return {
                "raw_text": raw_text,
                "language": detected_lang,
                "duration_s": duration_s,
            }

        suffix = Path(filename or "dictation.wav").suffix or ".wav"
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp.write(audio_bytes)
                tmp_path = tmp.name

            # temperature=0.0 y hallucination_silence_threshold evitan que Whisper
            # invente palabras o frases durante silencios/pausas; no inyectar
            # initial_prompt evita que el decodificador copie palabras del prompt.
            segments, info = model.transcribe(tmp_path, **transcribe_kwargs)
            parts = [seg.text.strip() for seg in segments if getattr(seg, "text", "").strip()]
            raw_text = " ".join(parts).strip()
            detected_lang = getattr(info, "language", None) or (language or "es")
            duration_s = round(float(getattr(info, "duration", 0.0) or 0.0), 2)
            return {
                "raw_text": raw_text,
                "language": detected_lang,
                "duration_s": duration_s,
            }
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass


async def refine_dictation_with_llm(
    llama_client: LlamaClient,
    raw_text: str,
    *,
    project_hints: list[str] | None = None,
    timeout_s: float = 12.0,
) -> tuple[str, bool]:
    """Corrige puntuacion, tildes y errores foneticos obvios manteniendo las palabras exactas."""
    cleaned = (raw_text or "").strip()
    if not cleaned or len(cleaned) < 4:
        return cleaned, False

    hints_block = ""
    if project_hints:
        hints_block = (
            "\nNombres exactos de archivos/carpetas del proyecto (solo si el usuario los nombro): "
            + ", ".join(project_hints[:25])
        )

    system_prompt = (
        "Eres un corrector ortografico literal de dictado por voz. "
        "Tu unica tarea es anadir puntuacion, tildes y mayusculas manteniendo LITERALMENTE "
        "las mismas palabras que dijo el usuario:\n"
        "- NO parafrasees, NO sustituyas palabras por sinonimos, NO inventes ni agregues nada.\n"
        "- Solo corrige separaciones o errores foneticos evidentes de transcripcion si coincide "
        "con un termino tecnico o archivo mencionado.\n"
        "- NO respondas a la peticion ni pongas comillas alrededor.\n"
        "- Devuelve UNICAMENTE el texto corregido."
        f"{hints_block}"
    )

    max_tokens = max(128, min(1024, len(cleaned) // 2 + 128))

    async def _call() -> str:
        out = ""
        async for ev in llama_client.stream_chat(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": cleaned},
            ],
            tools=None,
            reasoning_effort="off",
            temperature=0.0,
            max_tokens=max_tokens,
        ):
            if ev["type"] == "done":
                out = (ev["result"].content or "").strip()
        return out

    try:
        refined = await asyncio.wait_for(_call(), timeout=timeout_s)
    except Exception:
        return cleaned, False

    if not refined:
        return cleaned, False
    if len(refined) > len(cleaned) * 1.6 + 40:
        return cleaned, False
    return refined, True
