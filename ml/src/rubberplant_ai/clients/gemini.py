"""Google GenAI REST adapter (`generateContent`)."""

from __future__ import annotations

import base64
import os
from collections.abc import Callable, Sequence
from typing import Any

import httpx

from .errors import ClientConfigError, ClientResponseError
from .retry import RetryConfig, post_json_with_retry
from .types import CompletionResult, ImagePart, Message, ModelProfile, TextPart, Usage


def _encode_gemini_parts(
    parts: Sequence[TextPart | ImagePart], *, supports_vision: bool
) -> list[dict[str, Any]]:
    encoded: list[dict[str, Any]] = []
    for part in parts:
        if isinstance(part, TextPart):
            encoded.append({"text": part.text})
        elif isinstance(part, ImagePart):
            if not supports_vision:
                raise ClientConfigError(
                    "model profile has supports_vision=False; cannot send ImagePart"
                )
            encoded.append(
                {
                    "inlineData": {
                        "mimeType": part.mime_type,
                        "data": base64.b64encode(part.data).decode("ascii"),
                    }
                }
            )
        else:
            raise ClientConfigError(f"unsupported message part: {type(part).__name__}")
    return encoded


class GeminiClient:
    """Direct httpx REST client for Google Gemini `generateContent`."""

    def __init__(
        self,
        profile: ModelProfile,
        *,
        api_key: str | None = None,
        include_thoughts: bool = False,
        retry: RetryConfig | None = None,
        http_client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        if profile.provider != "gemini":
            raise ClientConfigError(
                f"GeminiClient requires provider='gemini', got {profile.provider!r}"
            )
        if not profile.base_url:
            raise ClientConfigError("GeminiClient requires profile.base_url")

        resolved_key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")
        resolved_key = resolved_key.strip()
        if not resolved_key:
            raise ClientConfigError("GEMINI_API_KEY is required for GeminiClient")

        self.profile = profile
        self._api_key = resolved_key
        self._include_thoughts = include_thoughts
        self._retry = RetryConfig() if retry is None else retry
        self._owns_client = http_client is None
        self._client = httpx.Client() if http_client is None else http_client
        self._sleep_fn = sleep_fn

    def __enter__(self) -> GeminiClient:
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
        system_texts: list[str] = []
        contents: list[dict[str, Any]] = []

        for msg in messages:
            if msg.role == "system":
                for part in msg.parts:
                    if not isinstance(part, TextPart):
                        raise ClientConfigError("Gemini systemInstruction only supports TextPart")
                    system_texts.append(part.text)
            elif msg.role in {"user", "assistant"}:
                role = "user" if msg.role == "user" else "model"
                parts = _encode_gemini_parts(
                    msg.parts, supports_vision=self.profile.supports_vision
                )
                if not parts:
                    raise ClientConfigError("message.parts must not be empty")
                contents.append({"role": role, "parts": parts})
            else:
                raise ClientConfigError(f"unsupported message role: {msg.role!r}")

        if not contents:
            raise ClientConfigError("at least one non-system message is required")

        gen_config: dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        }
        if seed is not None:
            gen_config["seed"] = seed
        if thinking_level is not None:
            thinking_cfg: dict[str, Any] = {"thinkingLevel": thinking_level}
            if self._include_thoughts:
                thinking_cfg["includeThoughts"] = True
            gen_config["thinkingConfig"] = thinking_cfg

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": gen_config,
        }
        if system_texts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_texts)}]}

        url = f"{self.profile.base_url}/models/{self.profile.model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self._api_key,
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
        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise ClientResponseError(f"Gemini response missing candidates: {data!r}")

        cand = candidates[0]
        if not isinstance(cand, dict):
            raise ClientResponseError("Gemini candidate entry must be an object")

        finish_reason = str(cand.get("finishReason") or "UNKNOWN")
        content = cand.get("content") or {}
        if not isinstance(content, dict):
            raise ClientResponseError("Gemini candidate.content must be an object")

        raw_parts = content.get("parts") or []
        if not isinstance(raw_parts, list):
            raise ClientResponseError("Gemini candidate.content.parts must be a list")

        text_chunks: list[str] = []
        thought_chunks: list[str] = []
        for part in raw_parts:
            if not isinstance(part, dict):
                continue
            txt = part.get("text")
            if isinstance(txt, str):
                if part.get("thought") is True:
                    thought_chunks.append(txt)
                else:
                    text_chunks.append(txt)

        usage_meta = data.get("usageMetadata") or {}
        if not isinstance(usage_meta, dict):
            usage_meta = {}
        prompt_tokens = int(usage_meta.get("promptTokenCount") or 0)
        candidates_tokens = int(usage_meta.get("candidatesTokenCount") or 0)
        thoughts_tokens = int(usage_meta.get("thoughtsTokenCount") or 0)
        cached_tokens = int(usage_meta.get("cachedContentTokenCount") or 0)

        return CompletionResult(
            text="".join(text_chunks),
            usage=Usage(
                input_tokens=prompt_tokens,
                output_tokens=candidates_tokens + thoughts_tokens,
                cached_tokens=cached_tokens,
            ),
            latency_ms=latency_ms,
            model=str(data.get("modelVersion") or self.profile.model),
            finish_reason=finish_reason,
            thinking="".join(thought_chunks) if thought_chunks else None,
        )
