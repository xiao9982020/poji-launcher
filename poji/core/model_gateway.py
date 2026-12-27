"""ModelGateway: one request/response contract for chat & vision models.

The gateway owns provider credentials (from the settings config passed by the
caller) and never logs or publishes API keys. Transports are injectable for
tests and for legacy compatibility (e.g. tests patching app.chat_completion).
"""
from __future__ import annotations

import json
import time
import urllib.error
from dataclasses import dataclass, field
from typing import Any, Callable

from .events import EventBus
from .http_client import http_json

Transport = Callable[[dict, list, "int | None", "float | None"], str]


CHAT_MIN_ARMOR_TOKENS = 2048
CHAT_MAX_EXPAND_TOKENS = 8192
CHAT_DEFAULT_TIMEOUT_SECONDS = 120
CHAT_RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


def _positive_int(value, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _normalize_chat_content(content) -> str:
    """Accept both plain-string content and the list-of-parts format."""
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    parts.append(text)
                elif isinstance(text, dict) and isinstance(text.get("value"), str):
                    parts.append(text["value"])
        return "".join(parts)
    return str(content)


@dataclass(frozen=True)
class ModelRequest:
    config: dict
    messages: list[dict]
    max_tokens: int | None = None
    temperature: float | None = None
    kind: str = "chat"  # "chat" | "vision" | "director" | "test" (metadata only)


@dataclass(frozen=True)
class ModelResponse:
    text: str
    model: str = ""
    provider: str = ""
    kind: str = "chat"
    status: int = 200
    raw: dict = field(default_factory=dict)


class ModelGateway:
    """Unified model request/response gateway.

    ``transport`` receives ``(config, messages, max_tokens, temperature)`` and
    returns the assistant text. The default transport performs an
    OpenAI-compatible ``/chat/completions`` request using ``config``.
    """

    def __init__(self, transport: Transport | None = None, event_bus: EventBus | None = None,
                 *, http_request: Callable | None = None) -> None:
        self._transport = transport
        self._http_request = http_request
        self._events = event_bus

    def _default_transport(self, config: dict, messages: list, max_tokens: int | None, temperature: float | None) -> str:
        request = self._http_request or http_json
        base = str(config.get("base_url") or "https://api.deepseek.com").rstrip("/")
        url = base + "/chat/completions"
        key = str(config.get("api_key") or "").strip()
        if not key:
            raise RuntimeError("还没有配置对话 API Key")
        armor_mode = bool(config.get("_armor_budget"))
        budget = _positive_int(max_tokens or config.get("max_tokens") or 800, 800)
        if armor_mode:
            budget = max(budget, CHAT_MIN_ARMOR_TOKENS)
        hard_cap = max(budget, CHAT_MAX_EXPAND_TOKENS) if armor_mode else budget
        timeout = _positive_int(config.get("timeout"), CHAT_DEFAULT_TIMEOUT_SECONDS)
        try:
            retries = max(0, int(config.get("_retries", 1)))
        except (TypeError, ValueError):
            retries = 1
        attempts = 0
        expansions = 0
        last_partial: str | None = None
        while True:
            payload = {
                "model": config.get("model") or "deepseek-flash",
                "messages": messages,
                "max_tokens": budget,
                "temperature": float(temperature if temperature is not None else config.get("temperature", 0.85)),
            }
            try:
                status, data = request(url, payload, {"Authorization": "Bearer " + key}, timeout=timeout)
            except (urllib.error.URLError, OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                if attempts < retries:
                    attempts += 1
                    time.sleep(0.8 * attempts)
                    continue
                if last_partial is not None:
                    return last_partial
                raise RuntimeError(f"模型请求失败：{type(exc).__name__}: {exc}") from exc
            if status in CHAT_RETRYABLE_STATUS and attempts < retries:
                attempts += 1
                time.sleep(0.8 * attempts)
                continue
            if status >= 400 or not isinstance(data, dict):
                if last_partial is not None:
                    return last_partial
                msg = ""
                if isinstance(data, dict):
                    err = data.get("error")
                    msg = err.get("message") if isinstance(err, dict) else str(err or data.get("message") or "")
                raise RuntimeError(f"模型请求失败（HTTP {status}）{('：' + msg) if msg else ''}")
            if "choices" not in data and data.get("error"):
                if last_partial is not None:
                    return last_partial
                err = data.get("error")
                msg = err.get("message") if isinstance(err, dict) else str(err)
                raise RuntimeError(f"模型请求失败：{msg}")
            try:
                choice = data["choices"][0]
                content = _normalize_chat_content(choice["message"].get("content"))
            except Exception as exc:
                if last_partial is not None:
                    return last_partial
                raise RuntimeError("模型返回了无法识别的数据") from exc
            finish_reason = str(choice.get("finish_reason") or "").lower()
            if finish_reason == "length":
                last_partial = content
                if armor_mode and expansions < 2 and budget < hard_cap:
                    expansions += 1
                    budget = min(max(budget * 2, budget + 512), hard_cap)
                    continue
            return content

    def complete(self, request: ModelRequest) -> ModelResponse:
        if not isinstance(request.config, dict):
            raise TypeError("config must be a dict")
        if not isinstance(request.messages, list) or not request.messages:
            raise ValueError("messages must be a non-empty list")
        transport = self._transport or self._default_transport
        model = str(request.config.get("model") or "")
        provider = str(request.config.get("provider") or request.config.get("base_url") or "")
        started = time.monotonic()
        try:
            text = transport(request.config, request.messages, request.max_tokens, request.temperature)
        except Exception as exc:
            if self._events is not None:
                self._events.publish(
                    "model.failed", kind=request.kind, provider=provider, model=model,
                    error_type=type(exc).__name__, duration_ms=int((time.monotonic() - started) * 1000),
                )
            raise
        if not isinstance(text, str):
            text = "" if text is None else str(text)
        response = ModelResponse(text=text, model=model, provider=provider, kind=request.kind, raw={})
        if self._events is not None:
            self._events.publish(
                "model.completed", kind=request.kind, provider=provider, model=model,
                duration_ms=int((time.monotonic() - started) * 1000), chars=len(text),
            )
        return response

    def chat(self, config: dict, messages: list[dict], max_tokens: int | None = None,
             temperature: float | None = None, *, kind: str = "chat") -> ModelResponse:
        return self.complete(ModelRequest(config=config, messages=messages, max_tokens=max_tokens,
                                          temperature=temperature, kind=kind))
