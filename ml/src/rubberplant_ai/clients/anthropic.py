"""Optional Anthropic Messages REST adapter (`/v1/messages`)."""

from __future__ import annotations

import base64
import os
from collections.abc import Callable
from typing import Any

import httpx

from .errors import ClientConfigError, ClientResponseError
from .retry import RetryConfig, post_json_with_retry
from .types import CompletionResult, ImagePart, Message, ModelProfile, TextPart, Usage

_ANTHROPIC_VERSION = "2023-06-01"
_THINKING_BUDGETS = {
    "low": 1024,
    "medium": 2048,
    "high": 4096,
}


class AnthropicClient:
    """Direct httpx REST client for Anthropic Messages API."""

    def __init__(
        self,
        profile: ModelProfile,
        *,
        api_key: str | None = None,
        retry: RetryConfig | None = None,
        http_client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        if profile.provider != "anthropic":
            raise ClientConfigError(
                f"AnthropicClient requires provider='anthropic', got {profile.provider!r}"
            )
        if not profile.base_url:
            raise ClientConfigError("AnthropicClient requires profile.base_url")

        resolved_key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY", "")
        resolved_key = resolved_key.strip()
        if not resolved_key:
            raise ClientConfigError("ANTHROPIC_API_KEY is required for AnthropicClient")

        self.profile = profile
        self._api_key = resolved_key
        self._retry = RetryConfig() if retry is None else retry
        self._owns_client = http_client is None
        self._client = httpx.Client() if http_client is None else http_client
        self._sleep_fn = sleep_fn

    def __enter__(self) -> AnthropicClient:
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
        del seed  # Anthropic Messages API does not accept a seed parameter.
        system_texts: list[str] = []
        wire_messages: list[dict[str, Any]] = []

        for msg in messages:
            if msg.role == "system":
                for part in msg.parts:
                    if not isinstance(part, TextPart):
                        raise ClientConfigError("Anthropic system prompt only supports TextPart")
                    system_texts.append(part.text)
                continue

            if not msg.parts:
                raise ClientConfigError("message.parts must not be empty")

            content_blocks: list[dict[str, Any]] = []
            for part in msg.parts:
                if isinstance(part, TextPart):
                    content_blocks.append({"type": "text", "text": part.text})
                elif isinstance(part, ImagePart):
                    if not self.profile.supports_vision:
                        raise ClientConfigError(
                            "model profile has supports_vision=False; cannot send ImagePart"
                        )
                    content_blocks.append(
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": part.mime_type,
                                "data": base64.b64encode(part.data).decode("ascii"),
                            },
                        }
                    )
                else:
                    raise ClientConfigError(f"unsupported message part: {type(part).__name__}")
            wire_messages.append({"role": msg.role, "content": content_blocks})

        if not wire_messages:
            raise ClientConfigError("at least one non-system message is required")

        payload: dict[str, Any] = {
            "model": self.profile.model,
            "max_tokens": max_tokens,
            "messages": wire_messages,
        }
        if system_texts:
            payload["system"] = "\n\n".join(system_texts)

        thinking_enabled = False
        if thinking_level is not None:
            budget = _THINKING_BUDGETS.get(thinking_level.strip().lower())
            if budget is not None and max_tokens > budget:
                payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
                thinking_enabled = True

        if not thinking_enabled:
            payload["temperature"] = temperature

        url = f"{self.profile.base_url}/messages"
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self._api_key,
            "anthropic-version": _ANTHROPIC_VERSION,
        }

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
        blocks = data.get("content")
        if not isinstance(blocks, list):
            raise ClientResponseError(f"Anthropic response missing content blocks: {data!r}")

        text_chunks: list[str] = []
        thinking_chunks: list[str] = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text" and isinstance(block.get("text"), str):
                text_chunks.append(block["text"])
            elif btype == "thinking" and isinstance(block.get("thinking"), str):
                thinking_chunks.append(block["thinking"])

        usage_raw = data.get("usage") or {}
        if not isinstance(usage_raw, dict):
            usage_raw = {}
        raw_input = int(usage_raw.get("input_tokens") or 0)
        cache_read = int(usage_raw.get("cache_read_input_tokens") or 0)
        cache_create = int(usage_raw.get("cache_creation_input_tokens") or 0)

        return CompletionResult(
            text="".join(text_chunks),
            usage=Usage(
                input_tokens=raw_input + cache_read + cache_create,
                output_tokens=int(usage_raw.get("output_tokens") or 0),
                cached_tokens=cache_read,
            ),
            latency_ms=latency_ms,
            model=str(data.get("model") or self.profile.model),
            finish_reason=str(data.get("stop_reason") or "unknown"),
            thinking="".join(thinking_chunks) if thinking_chunks else None,
        )
