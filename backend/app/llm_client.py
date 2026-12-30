"""Cliente asincrono hacia llama-server (OpenAI-compatible SSE + parseo de pensamiento/tools)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx


def detect_model_family(model_label: str | None) -> str:
    """Clasifica la familia del modelo activo para ajustar effort y sampling."""
    low = (model_label or "").strip().lower()
    if "mistral-5" in low or "mistral5" in low or "mistral_5" in low:
        return "mistral5"
    if "muse" in low or "glimmer" in low:
        return "museglimmer"
    if "qwen4" in low or "qwen-4" in low or "qwen3" in low or "qwen-3" in low:
        return "qwen4"
    return "generic"


def repair_json_args(raw: str) -> dict[str, Any]:
    """Intenta parsear argumentos JSON de tool calls tolerando wrappers menores."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return {}
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except json.JSONDecodeError:
        # Eliminar comas finales antes de } o ]
        fixed = re.sub(r",\s*([}\]])", r"\1", cleaned)
        try:
            parsed = json.loads(fixed)
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        except json.JSONDecodeError:
            return {"_raw_invalid_json": raw}


class LlamaServerError(RuntimeError):
    """Error HTTP o de streaming devuelto por llama-server con detalle legible."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_type: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_type = error_type


class ContextSizeExceededError(LlamaServerError):
    """Error especifico cuando la peticion supera el tamano de contexto disponible en llama-server."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        prompt_tokens: int | None = None,
        ctx_size: int | None = None,
    ) -> None:
        super().__init__(message, status_code=status_code, error_type="exceed_context_size_error")
        self.prompt_tokens = prompt_tokens
        self.ctx_size = ctx_size


def _parse_llama_error(raw_body: str, status_code: int | None = None) -> LlamaServerError:
    """Convierte respuestas de error de llama-server en excepciones tipadas."""
    err_msg = raw_body.strip() or (f"HTTP {status_code}" if status_code else "Error de llama-server")
    err_type: str | None = None
    prompt_toks: int | None = None
    ctx_sz: int | None = None
    try:
        parsed = json.loads(raw_body)
        err_obj = parsed.get("error") if isinstance(parsed, dict) else None
        if isinstance(err_obj, dict):
            err_msg = str(err_obj.get("message") or err_msg)
            raw_type = err_obj.get("type")
            err_type = str(raw_type) if raw_type is not None else None
            if err_obj.get("n_prompt_tokens") is not None:
                prompt_toks = int(err_obj["n_prompt_tokens"])
            if err_obj.get("n_ctx") is not None:
                ctx_sz = int(err_obj["n_ctx"])
    except (json.JSONDecodeError, TypeError, ValueError):
        pass

    low_msg = err_msg.lower()
    if (
        err_type in ("exceed_context_size_error", "context_length_exceeded")
        or "exceeds the available context size" in low_msg
        or ("context" in low_msg and ("exceed" in low_msg or "too long" in low_msg or "maximum context length" in low_msg))
    ):
        return ContextSizeExceededError(
            err_msg,
            status_code=status_code,
            prompt_tokens=prompt_toks,
            ctx_size=ctx_sz,
        )
    prefix = f"Error de llama-server ({status_code}): " if status_code else "Error de llama-server: "
    return LlamaServerError(f"{prefix}{err_msg}", status_code=status_code, error_type=err_type)


@dataclass
class StreamResult:
    content: str = ""
    reasoning_content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    timings: dict[str, Any] = field(default_factory=dict)
    finish_reason: str | None = None


class LlamaClient:
    """Cliente HTTP/SSE para hablar con llama-server local."""

    def __init__(
        self,
        base_url: str,
        timeout_s: float = 300.0,
        model_name: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.model_name = (model_name or os.environ.get("QWEN4_MODEL_NAME") or "qwen4").strip() or "qwen4"
        self.api_key = (api_key if api_key is not None else os.environ.get("QWEN4_LLM_API_KEY", "")).strip()
        self.last_gen_tps: float | None = None
        self.last_prompt_tps: float | None = None
        self._runtime_ctx_size: int | None = None
        self._runtime_ctx_ts: float = 0.0
        self._llama_vision_supported: bool | None = None
        self._llama_props_ts: float = 0.0
        self._detected_model_label: str | None = None
        self._detected_engine: str | None = None
        self._model_sampling_defaults: dict[str, Any] = {}
        self._model_effort_levels: list[str] = []
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None

    def _auth_headers(self, extra: dict[str, str] | None = None) -> dict[str, str] | None:
        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if extra:
            headers.update(extra)
        return headers or None

    def _get_client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is None or self._client.is_closed or self._client_loop is not loop:
            self._client = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
                timeout=httpx.Timeout(15.0, read=self.timeout_s),
            )
            self._client_loop = loop
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None
        self._client_loop = None

    async def health(self) -> dict[str, Any]:
        client = self._get_client()
        try:
            r = await client.get(f"{self.base_url}/health", headers=self._auth_headers(), timeout=3.0)
            try:
                data = r.json() if r.content else {}
            except ValueError:
                data = {}
            if not isinstance(data, dict):
                data = {}
            if r.status_code != 200:
                self._llama_vision_supported = None
                self._llama_props_ts = 0.0
                self._detected_model_label = None
                self._detected_engine = None
                self._model_sampling_defaults = {}
                self._model_effort_levels = []
                return {"online": False, "status_code": r.status_code, "details": data}
            raw_ctx = data.get("max_context") or data.get("n_ctx")
            if raw_ctx is not None:
                try:
                    parsed_ctx = int(raw_ctx)
                    if parsed_ctx >= 2048:
                        self._runtime_ctx_size = parsed_ctx
                        self._runtime_ctx_ts = time.monotonic()
                except (TypeError, ValueError):
                    pass
            online = bool(data.get("loaded", True))
            svc = str(data.get("service") or "").lower()
            next_engine = "basalt" if svc == "basalt" else "llama.cpp"
            model_changed = False
            if self._detected_engine and self._detected_engine != next_engine:
                self._detected_model_label = None
                model_changed = True
            self._detected_engine = next_engine
            raw_model = str(data.get("model") or "").strip()
            if raw_model:
                if self._detected_model_label and self._detected_model_label != raw_model:
                    model_changed = True
                self._detected_model_label = raw_model
            if model_changed:
                self._llama_props_ts = 0.0
                self._model_sampling_defaults = {}
                self._model_effort_levels = []
            # Consultar /props (con cache 30s o al cambiar de modelo) tanto en Basalt como en llama-server
            # para leer dinamicamente los parametros recomendados del pack (sampling + reasoning_effort_levels + vision).
            if online:
                now = time.monotonic()
                if self._llama_props_ts == 0.0 or (now - self._llama_props_ts) >= 30.0:
                    try:
                        pr = await client.get(f"{self.base_url}/props", headers=self._auth_headers(), timeout=1.5)
                        if pr.status_code == 200:
                            pdata = pr.json() if pr.content else {}
                            if isinstance(pdata, dict):
                                modalities = pdata.get("modalities")
                                if svc != "basalt" and isinstance(modalities, dict) and "vision" in modalities:
                                    self._llama_vision_supported = bool(modalities.get("vision"))
                                dgs = pdata.get("default_generation_settings")
                                if isinstance(dgs, dict):
                                    params = dgs.get("params")
                                    if isinstance(params, dict):
                                        self._model_sampling_defaults = {
                                            k: params[k]
                                            for k in ("temperature", "top_p", "top_k", "min_p", "repetition_penalty")
                                            if k in params and params[k] is not None
                                        }
                                raw_mp = pdata.get("model_path") or (dgs.get("model") if isinstance(dgs, dict) else None)
                                if not self._detected_model_label and isinstance(raw_mp, str) and raw_mp.strip():
                                    base_mp = os.path.basename(raw_mp.strip().replace("\\", "/"))
                                    if base_mp:
                                        self._detected_model_label = base_mp
                                caps = pdata.get("chat_template_caps")
                                if isinstance(caps, dict):
                                    raw_levels = caps.get("reasoning_effort_levels")
                                    if isinstance(raw_levels, list):
                                        self._model_effort_levels = [
                                            str(lv).strip().lower() for lv in raw_levels if str(lv).strip()
                                        ]
                    except (httpx.HTTPError, ValueError):
                        pass
                    finally:
                        self._llama_props_ts = now
                if svc != "basalt" and "images" not in data and self._llama_vision_supported is not None:
                    data = {**data, "images": self._llama_vision_supported}
            return {"online": online, "status_code": r.status_code, "details": data}
        except httpx.HTTPError:
            self._llama_vision_supported = None
            self._llama_props_ts = 0.0
            self._detected_model_label = None
            self._detected_engine = None
            self._model_sampling_defaults = {}
            self._model_effort_levels = []
            return {"online": False, "details": {}}

    async def vision_supported(self) -> bool:
        """True solo si el servidor activo declara soporte de imagenes.

        Si la capacidad es desconocida (health sin `images` ni cache de /props),
        se conserva el comportamiento previo (True) para no romper Basalt ni
        servidores que no exponen la modalidad; solo un `images: False`
        explicito desactiva la hidratacion de media.
        """
        try:
            health = await self.health()
        except Exception:
            return True
        details = health.get("details") if isinstance(health, dict) else None
        if isinstance(details, dict) and isinstance(details.get("images"), bool):
            return bool(details["images"])
        if self._llama_vision_supported is not None:
            return bool(self._llama_vision_supported)
        return True

    def observe_runtime_ctx_size(self, ctx_size: int | None) -> None:
        """Registra un limite real de contexto observado en respuestas o errores del motor LLM."""
        if ctx_size is None:
            return
        try:
            parsed = int(ctx_size)
        except (TypeError, ValueError):
            return
        if parsed >= 2048:
            self._runtime_ctx_size = parsed
            self._runtime_ctx_ts = time.monotonic()

    async def get_runtime_ctx_size(self, fallback: int, *, ttl_s: float = 30.0) -> int:
        """Devuelve el limite de contexto real del motor activo (Basalt/llama.cpp) con cache TTL."""
        now = time.monotonic()
        if self._runtime_ctx_size is not None and (now - self._runtime_ctx_ts) < ttl_s:
            return self._runtime_ctx_size
        await self.health()
        return self._runtime_ctx_size if self._runtime_ctx_size is not None else int(fallback)

    async def slots_status(self) -> dict[str, Any]:
        client = self._get_client()
        try:
            r = await client.get(f"{self.base_url}/slots", headers=self._auth_headers(), timeout=2.0)
            if r.status_code == 200:
                slots = r.json()
                if not isinstance(slots, list):
                    return {"is_processing": False, "slots": []}
                processing = any(bool(s.get("is_processing")) for s in slots if isinstance(s, dict))
                return {"is_processing": processing, "slots": slots}
            return {"is_processing": False, "slots": []}
        except (httpx.HTTPError, ValueError):
            return {"is_processing": False, "slots": []}

    def active_model_family(self) -> str:
        """Devuelve la familia detectada en /health o un fallback desde model_name."""
        return detect_model_family(self._detected_model_label or self.model_name)

    @staticmethod
    def build_chat_template_kwargs(
        reasoning_effort: str,
        model_family: str = "generic",
        supported_effort_levels: list[str] | None = None,
    ) -> dict[str, Any]:
        eff = str(reasoning_effort or "high").strip().lower()
        fam = (model_family or "generic").strip().lower()
        if fam == "mistral5":
            if eff in ("off", "none", "medium", "low"):
                mapped = "low"
            elif eff in ("xhigh", "max"):
                mapped = "max"
            else:
                mapped = "high"
            return {"enable_thinking": True, "reasoning_effort": mapped}
        if fam == "museglimmer":
            if eff == "off":
                return {"enable_thinking": False, "reasoning_effort": "low"}
            mapped = eff if eff in ("low", "medium", "high", "xhigh") else "high"
            return {"enable_thinking": True, "reasoning_effort": mapped}
        if eff == "off":
            return {"enable_thinking": False}
        if supported_effort_levels:
            levels = [str(lv).strip().lower() for lv in supported_effort_levels if str(lv).strip()]
            if eff in levels:
                return {"enable_thinking": True, "reasoning_effort": eff}
            if eff == "xhigh" and "max" in levels:
                return {"enable_thinking": True, "reasoning_effort": "max"}
            if eff == "max" and "xhigh" in levels:
                return {"enable_thinking": True, "reasoning_effort": "xhigh"}
            if "high" in levels:
                return {"enable_thinking": True, "reasoning_effort": "high"}
            if levels:
                return {"enable_thinking": True, "reasoning_effort": levels[-1]}
        return {"enable_thinking": True, "reasoning_effort": eff}

    @staticmethod
    def build_sampling_params(
        *,
        model_family: str,
        reasoning_effort: str,
        temperature: float,
        has_tools: bool,
        model_defaults: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resuelve dinamicamente sampling por modelo priorizando los defaults del pack (/props)."""
        fam = (model_family or "generic").strip().lower()
        eff = str(reasoning_effort or "high").strip().lower()
        defaults = model_defaults if isinstance(model_defaults, dict) else {}

        # 1) Temperatura: determinista en 'off'; calibrada (ej. 0.4) con tools para precision en edit_file;
        #    y en chat libre sin tools respeta la temperatura recomendada del pack (/props) si existe.
        if eff == "off":
            eff_temp = min(temperature, 0.3) if fam == "mistral5" else 0.1
        elif has_tools:
            eff_temp = temperature
        elif isinstance(defaults.get("temperature"), (int, float)):
            eff_temp = float(defaults["temperature"])
        else:
            eff_temp = temperature

        out: dict[str, Any] = {"temperature": eff_temp}
        if eff == "off":
            if fam == "mistral5":
                out["top_p"] = float(defaults["top_p"]) if isinstance(defaults.get("top_p"), (int, float)) else 0.95
                out["min_p"] = float(defaults["min_p"]) if isinstance(defaults.get("min_p"), (int, float)) else 0.005
            return out

        # 2) Si el motor reporto defaults nativos del pack via /props, usarlos dinamicamente para cualquier modelo.
        has_props_sampling = any(k in defaults for k in ("top_p", "top_k", "min_p"))
        if has_props_sampling:
            if isinstance(defaults.get("top_p"), (int, float)):
                out["top_p"] = float(defaults["top_p"])
            if isinstance(defaults.get("top_k"), (int, float)):
                tk = int(defaults["top_k"])
                if tk > 0:
                    out["top_k"] = tk
            if isinstance(defaults.get("min_p"), (int, float)):
                out["min_p"] = float(defaults["min_p"])
            return out

        # 3) Fallbacks verificados por familia cuando /props no esta disponible.
        if fam == "museglimmer":
            out["top_p"] = 0.95
            out["top_k"] = 64
            out["min_p"] = 0.0
        elif fam == "mistral5":
            out["top_p"] = 0.95
            out["min_p"] = 0.005
        elif fam == "qwen4":
            out["top_p"] = 0.95
            out["top_k"] = 20
            out["min_p"] = 0.0
        # Para cualquier modelo generico desconocido sin /props, omitir top_k/top_p/min_p
        # para que Basalt/llama.cpp aplique automaticamente los defaults embebidos en el archivo del modelo.
        return out

    async def stream_chat(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        reasoning_effort: str = "high",
        temperature: float = 0.6,
        max_tokens: int = 16384,
        session_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Emite eventos incrementales y al final un evento 'done' con StreamResult."""
        family = self.active_model_family()
        sampling = self.build_sampling_params(
            model_family=family,
            reasoning_effort=reasoning_effort,
            temperature=temperature,
            has_tools=bool(tools),
            model_defaults=self._model_sampling_defaults,
        )
        payload: dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            **sampling,
            "max_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
            "chat_template_kwargs": self.build_chat_template_kwargs(
                reasoning_effort,
                model_family=family,
                supported_effort_levels=self._model_effort_levels or None,
            ),
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        acc_content: list[str] = []
        acc_reasoning: list[str] = []
        tc_builders: dict[int, dict[str, Any]] = {}
        tc_last_reported: dict[int, int] = {}
        tc_name_reported: set[int] = set()
        usage: dict[str, Any] = {}
        timings: dict[str, Any] = {}
        finish_reason: str | None = None
        in_inline_think = False
        pending_tag_buf = ""

        yield {"type": "llm_phase", "phase": "prefill"}

        client = self._get_client()
        emitted_any = False
        first_token_at: float | None = None
        max_connect_attempts = 3
        retry_delays = (1.0, 2.0)

        req_headers = self._auth_headers({"x-session-id": str(session_id)} if session_id else None)

        for conn_attempt in range(max_connect_attempts):
            try:
                async with client.stream(
                    "POST",
                    f"{self.base_url}/v1/chat/completions",
                    json=payload,
                    headers=req_headers or None,
                    timeout=httpx.Timeout(15.0, read=self.timeout_s),
                ) as resp:
                    if resp.status_code == 503 and not emitted_any and conn_attempt < max_connect_attempts - 1:
                        await resp.aread()
                        await asyncio.sleep(retry_delays[conn_attempt])
                        continue
                    if resp.status_code >= 400:
                        raw_body = (await resp.aread()).decode("utf-8", errors="replace")
                        raise _parse_llama_error(raw_body, status_code=resp.status_code)
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue

                        if isinstance(chunk.get("error"), dict):
                            raise _parse_llama_error(json.dumps(chunk), status_code=resp.status_code)

                        if isinstance(chunk.get("usage"), dict):
                            usage = chunk["usage"]
                        if isinstance(chunk.get("timings"), dict):
                            timings = chunk["timings"]

                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        choice = choices[0]
                        if choice.get("finish_reason"):
                            finish_reason = choice["finish_reason"]
                        delta = choice.get("delta") or {}

                        r_delta = delta.get("reasoning_content") or delta.get("reasoning") or ""
                        if r_delta:
                            if first_token_at is None:
                                first_token_at = time.monotonic()
                            emitted_any = True
                            acc_reasoning.append(r_delta)
                            yield {"type": "thinking_delta", "delta": r_delta}

                        c_delta = delta.get("content") or ""
                        if c_delta:
                            if first_token_at is None:
                                first_token_at = time.monotonic()
                            emitted_any = True
                            # Fallback defensivo por si el servidor emite <think> dentro de content
                            combined = pending_tag_buf + c_delta
                            pending_tag_buf = ""
                            while combined:
                                if not in_inline_think:
                                    idx = combined.find("<think>")
                                    if idx == -1:
                                        # Comprobar posible prefijo parcial de <think>
                                        if "<" in combined and "<think>".startswith(combined[combined.rfind("<") :]):
                                            cut = combined.rfind("<")
                                            text_out = combined[:cut]
                                            pending_tag_buf = combined[cut:]
                                            combined = ""
                                        else:
                                            text_out = combined
                                            combined = ""
                                        if text_out:
                                            acc_content.append(text_out)
                                            yield {"type": "content_delta", "delta": text_out}
                                    else:
                                        before = combined[:idx]
                                        if before:
                                            acc_content.append(before)
                                            yield {"type": "content_delta", "delta": before}
                                        in_inline_think = True
                                        combined = combined[idx + len("<think>") :]
                                else:
                                    idx = combined.find("</think>")
                                    if idx == -1:
                                        if "<" in combined and "</think>".startswith(combined[combined.rfind("<") :]):
                                            cut = combined.rfind("<")
                                            think_out = combined[:cut]
                                            pending_tag_buf = combined[cut:]
                                            combined = ""
                                        else:
                                            think_out = combined
                                            combined = ""
                                        if think_out:
                                            acc_reasoning.append(think_out)
                                            yield {"type": "thinking_delta", "delta": think_out}
                                    else:
                                        think_out = combined[:idx]
                                        if think_out:
                                            acc_reasoning.append(think_out)
                                            yield {"type": "thinking_delta", "delta": think_out}
                                        in_inline_think = False
                                        combined = combined[idx + len("</think>") :]

                        for tc_delta in delta.get("tool_calls") or []:
                            emitted_any = True
                            idx = int(tc_delta.get("index", 0))
                            slot = tc_builders.setdefault(
                                idx,
                                {
                                    "id": tc_delta.get("id") or f"call_{idx}",
                                    "type": "function",
                                    "function": {"name": "", "arguments": ""},
                                },
                            )
                            if tc_delta.get("id"):
                                slot["id"] = tc_delta["id"]
                            fn = tc_delta.get("function") or {}
                            if fn.get("name"):
                                slot["function"]["name"] += fn["name"]
                            if fn.get("arguments"):
                                slot["function"]["arguments"] += fn["arguments"]

                            cur_name = slot["function"]["name"]
                            cur_args = slot["function"]["arguments"]
                            cur_len = len(cur_args)
                            prev_len = tc_last_reported.get(idx, 0)
                            if (cur_name and idx not in tc_name_reported) or (cur_len - prev_len >= 150):
                                if cur_name:
                                    tc_name_reported.add(idx)
                                tc_last_reported[idx] = cur_len
                                yield {
                                    "type": "tool_call_progress",
                                    "index": idx,
                                    "name": cur_name or "tool",
                                    "chars": cur_len,
                                    "preview": cur_args[-200:],
                                }
                break
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if not emitted_any and conn_attempt < max_connect_attempts - 1:
                    await asyncio.sleep(retry_delays[conn_attempt])
                    continue
                raise

        if pending_tag_buf:
            if in_inline_think:
                acc_reasoning.append(pending_tag_buf)
                yield {"type": "thinking_delta", "delta": pending_tag_buf}
            else:
                acc_content.append(pending_tag_buf)
                yield {"type": "content_delta", "delta": pending_tag_buf}

        if timings.get("predicted_per_second"):
            self.last_gen_tps = round(float(timings["predicted_per_second"]), 2)
        elif first_token_at is not None and usage.get("completion_tokens"):
            gen_elapsed = max(0.05, time.monotonic() - first_token_at)
            self.last_gen_tps = round(float(usage["completion_tokens"]) / gen_elapsed, 2)
        if timings.get("prompt_per_second"):
            self.last_prompt_tps = round(float(timings["prompt_per_second"]), 2)

        ordered_tcs = [tc_builders[k] for k in sorted(tc_builders)]
        yield {
            "type": "done",
            "result": StreamResult(
                content="".join(acc_content),
                reasoning_content="".join(acc_reasoning),
                tool_calls=ordered_tcs,
                usage=usage,
                timings=timings,
                finish_reason=finish_reason,
            ),
        }
