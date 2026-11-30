"""Provider-agnostic LLM/VLM client interface and adapters."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from .anthropic import AnthropicClient
from .errors import ClientConfigError, ClientError, ClientHttpError, ClientResponseError
from .gemini import GeminiClient
from .mock import MockModelClient, MockScriptItem, RecordedCall
from .openai_compat import OpenAICompatClient
from .profiles import parse_model_spec
from .retry import RetryConfig, parse_retry_after, post_json_with_retry
from .types import (
    CompletionResult,
    ContentPart,
    ImagePart,
    Message,
    ModelClient,
    ModelProfile,
    Pricing,
    Role,
    TextPart,
    Usage,
)


def create_client(
    model_spec: str,
    *,
    api_key: str | None = None,
    supports_vision: bool | None = None,
    pricing: Pricing | None = None,
    extra_body: Mapping[str, Any] | None = None,
    retry: RetryConfig | None = None,
    http_client: httpx.Client | None = None,
    mock_responses: Sequence[MockScriptItem] | None = None,
) -> ModelClient:
    """Construct a `ModelClient` from a `<provider>:<model>[@base_url]` spec."""
    profile = parse_model_spec(
        model_spec,
        supports_vision=supports_vision,
        pricing=pricing,
    )
    if profile.provider == "gemini":
        return GeminiClient(profile, api_key=api_key, retry=retry, http_client=http_client)
    if profile.provider == "openai_compat":
        return OpenAICompatClient(
            profile,
            api_key=api_key,
            extra_body=extra_body,
            retry=retry,
            http_client=http_client,
        )
    if profile.provider == "anthropic":
        return AnthropicClient(profile, api_key=api_key, retry=retry, http_client=http_client)
    if profile.provider == "mock":
        return MockModelClient(responses=mock_responses, profile=profile)
    raise ClientConfigError(f"unsupported provider {profile.provider!r}")


__all__ = [
    "AnthropicClient",
    "ClientConfigError",
    "ClientError",
    "ClientHttpError",
    "ClientResponseError",
    "CompletionResult",
    "ContentPart",
    "GeminiClient",
    "ImagePart",
    "Message",
    "MockModelClient",
    "MockScriptItem",
    "ModelClient",
    "ModelProfile",
    "OpenAICompatClient",
    "Pricing",
    "RecordedCall",
    "RetryConfig",
    "Role",
    "TextPart",
    "Usage",
    "create_client",
    "parse_model_spec",
    "parse_retry_after",
    "post_json_with_retry",
]
