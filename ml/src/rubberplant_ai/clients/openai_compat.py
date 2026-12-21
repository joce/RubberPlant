"""OpenAI-compatible REST adapter (OpenAI, OpenRouter, Ollama, llama-server)."""

from __future__ import annotations

import base64
import os
from collections.abc import Callable, Mapping
from typing import Any

import httpx

from .errors import ClientConfigError, ClientResponseError
from .retry import RetryConfig, post_json_with_retry
from .types import CompletionResult, ImagePart, Message, ModelProfile, TextPart, Usage

_LOCAL_THINKING_FALSE = frozenset({"none", "off", "false", "0"})
_LOCAL_THINKING_TRUE = frozenset({"on", "true", "1", "low", "medium", "high", "xhigh"})
_LOCAL_THINKING_ACCEPTED = ", ".join(sorted(_LOCAL_THINKING_FALSE | _LOCAL_THINKING_TRUE))


def _clone_extra_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _clone_extra_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clone_extra_value(item) for item in value]
    if type(value) is tuple:
        return tuple(_clone_extra_value(item) for item in value)
    return value


def _has_enable_thinking_override(extra: Mapping[str, Any]) -> bool:
    if "enable_thinking" in extra:
        return True
    chat_kwargs = extra.get("chat_template_kwargs")
    return isinstance(chat_kwargs, Mapping) and "enable_thinking" in chat_kwargs


def _parse_local_thinking_level(thinking_level: str | None) -> bool:
    if thinking_level is None:
        return False
    if not isinstance(thinking_level, str):
        raise ClientConfigError(
            f"thinking_level must be a string or None, got {type(thinking_level).__name__}"
        )
    norm = thinking_level.strip().lower()
    if norm in _LOCAL_THINKING_FALSE:
        return False
    if norm in _LOCAL_THINKING_TRUE:
        return True
    raise ClientConfigError(
        f"unrecognized thinking_level {thinking_level!r} for local OpenAI-compatible client "
        f"(accepted: {_LOCAL_THINKING_ACCEPTED})"
    )


def _extract_openai_text(raw_content: Any) -> str:
    if raw_content is None:
        return ""
    if isinstance(raw_content, str):
        return raw_content
    if isinstance(raw_content, list):
        chunks: list[str] = []
        for item in raw_content:
            if (
                isinstance(item, dict)
                and item.get("type") == "text"
                and isinstance(item.get("text"), str)
            ):
                chunks.append(item["text"])
        return "".join(chunks)
    raise ClientResponseError(
        f"unexpected OpenAI message content type: {type(raw_content).__name__}"
    )


class OpenAICompatClient:
    """Direct httpx REST client for OpenAI-compatible `/chat/completions` endpoints."""

    def __init__(
        self,
        profile: ModelProfile,
        *,
        api_key: str | None = None,
        extra_body: Mapping[str, Any] | None = None,
        retry: RetryConfig | None = None,
        http_client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        if profile.provider != "openai_compat":
            raise ClientConfigError(
                f"OpenAICompatClient requires provider='openai_compat', got {profile.provider!r}"
            )
        if not profile.base_url:
            raise ClientConfigError("OpenAICompatClient requires profile.base_url")

        if api_key is not None:
            resolved_key = api_key.strip()
        elif profile.provider_alias == "openrouter":
            resolved_key = (
                os.environ.get("OPENROUTER_API_KEY", "").strip()
                or os.environ.get("OPENAI_API_KEY", "").strip()
            )
        else:
            resolved_key = os.environ.get("OPENAI_API_KEY", "").strip()

        if not profile.is_local and not resolved_key:
            env_hint = (
                "OPENROUTER_API_KEY / OPENAI_API_KEY"
                if profile.provider_alias == "openrouter"
                else "OPENAI_API_KEY"
            )
            raise ClientConfigError(
                f"{env_hint} is required for non-local endpoint {profile.base_url!r}"
            )

        self.profile = profile
        self._api_key = resolved_key
        self._extra_body: dict[str, Any] = {
            k: _clone_extra_value(v) for k, v in profile.default_extra_body.items()
        }
        if extra_body is not None:
            for k, v in extra_body.items():
                self._extra_body[k] = _clone_extra_value(v)
        self._retry = RetryConfig() if retry is None else retry
        self._owns_client = http_client is None
        self._client = httpx.Client() if http_client is None else http_client
        self._sleep_fn = sleep_fn

    def __enter__(self) -> OpenAICompatClient:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def complete(
        self,
        messages: list[Message],
        *,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        seed: int | None = None,
        thinking_level: str | None = None,
    ) -> CompletionResult:
        if not messages:
            raise ClientConfigError("at least one message is required")

        wire_messages: list[dict[str, Any]] = []
        for msg in messages:
            if not msg.parts:
                raise ClientConfigError("message.parts must not be empty")
            if all(isinstance(p, TextPart) for p in msg.parts):
                joined = "".join(p.text for p in msg.parts if isinstance(p, TextPart))
                wire_messages.append({"role": msg.role, "content": joined})
                continue

            parts_out: list[dict[str, Any]] = []
            for part in msg.parts:
                if isinstance(part, TextPart):
                    parts_out.append({"type": "text", "text": part.text})
                elif isinstance(part, ImagePart):
                    if not self.profile.supports_vision:
                        raise ClientConfigError(
                            "model profile has supports_vision=False; cannot send ImagePart"
                        )
                    b64 = base64.b64encode(part.data).decode("ascii")
                    parts_out.append(
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{part.mime_type};base64,{b64}"},
                        }
                    )
                else:
                    raise ClientConfigError(f"unsupported message part: {type(part).__name__}")
            wire_messages.append({"role": msg.role, "content": parts_out})

        payload: dict[str, Any] = {
            "model": self.profile.model,
            "messages": wire_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if seed is not None:
            payload["seed"] = seed

        for k, v in self._extra_body.items():
            payload[k] = _clone_extra_value(v)

        if self.profile.is_local:
            if not _has_enable_thinking_override(payload):
                enabled = _parse_local_thinking_level(thinking_level)
                if self.profile.provider_alias.strip().lower() == "ollama":
                    payload["enable_thinking"] = enabled
                else:
                    if "chat_template_kwargs" in payload:
                        existing_kwargs = payload["chat_template_kwargs"]
                        if not isinstance(existing_kwargs, Mapping):
                            raise ClientConfigError(
                                "extra_body['chat_template_kwargs'] must be a mapping, "
                                f"got {type(existing_kwargs).__name__}"
                            )
                        payload["chat_template_kwargs"] = {
                            **existing_kwargs,
                            "enable_thinking": enabled,
                        }
                    else:
                        payload["chat_template_kwargs"] = {"enable_thinking": enabled}
        elif thinking_level is not None and "reasoning_effort" not in payload:
            payload["reasoning_effort"] = thinking_level

        url = f"{self.profile.base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        kwargs: dict[str, Any] = {
            "headers": headers,
            "payload": payload,
            "retry": self._retry,
        }
        if self._sleep_fn is not None:
            kwargs["sleep_fn"] = self._sleep_fn

        data, latency_ms = post_json_with_retry(self._client, url, **kwargs)
        return self._parse_response(data, latency_ms)

    def _parse_response(self, data: dict[str, Any], latency_ms: float) -> CompletionResult:
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ClientResponseError(f"OpenAI-compatible response missing choices: {data!r}")

        choice = choices[0]
        if not isinstance(choice, dict):
            raise ClientResponseError("OpenAI-compatible choice entry must be an object")

        msg = choice.get("message") or {}
        if not isinstance(msg, dict):
            raise ClientResponseError("OpenAI-compatible choice.message must be an object")

        text = _extract_openai_text(msg.get("content"))
        thinking_val = msg.get("reasoning_content")
        if thinking_val is None:
            thinking_val = msg.get("reasoning")
        thinking = thinking_val if isinstance(thinking_val, str) and thinking_val else None

        usage_raw = data.get("usage") or {}
        if not isinstance(usage_raw, dict):
            usage_raw = {}
        details = usage_raw.get("prompt_tokens_details") or {}
        if not isinstance(details, dict):
            details = {}

        return CompletionResult(
            text=text,
            usage=Usage(
                input_tokens=int(usage_raw.get("prompt_tokens") or 0),
                output_tokens=int(usage_raw.get("completion_tokens") or 0),
                cached_tokens=int(details.get("cached_tokens") or 0),
            ),
            latency_ms=latency_ms,
            model=str(data.get("model") or self.profile.model),
            finish_reason=str(choice.get("finish_reason") or "unknown"),
            thinking=thinking,
        )
