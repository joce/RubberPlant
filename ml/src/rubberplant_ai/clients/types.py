"""Core message, profile, pricing, usage, and ModelClient protocol types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

Role = Literal["system", "user", "assistant"]


@dataclass(frozen=True, slots=True)
class TextPart:
    """Plain text content part inside a Message."""

    text: str


@dataclass(frozen=True, slots=True)
class ImagePart:
    """Raw image bytes content part (typically PNG) inside a Message."""

    data: bytes
    mime_type: str = "image/png"

    def __post_init__(self) -> None:
        if not isinstance(self.data, (bytes, bytearray)) or not self.data:
            raise ValueError("ImagePart.data must be non-empty bytes")
        if not self.mime_type or "/" not in self.mime_type:
            raise ValueError(f"invalid ImagePart.mime_type: {self.mime_type!r}")


ContentPart = TextPart | ImagePart


@dataclass(frozen=True, slots=True)
class Message:
    """Provider-agnostic chat message."""

    role: Role
    parts: list[ContentPart]

    @classmethod
    def text(cls, role: Role, text: str) -> Message:
        """Construct a single-part text message."""
        return cls(role=role, parts=[TextPart(text=text)])


@dataclass(frozen=True, slots=True)
class Usage:
    """Normalized token usage counts across providers."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0


@dataclass(frozen=True, slots=True)
class Pricing:
    """Per-million-token USD pricing metadata."""

    input_per_million_usd: float
    output_per_million_usd: float
    cached_input_per_million_usd: float | None = None

    def estimate_usd(self, usage: Usage) -> float:
        """Estimate USD cost from normalized token usage."""
        cached = max(0, min(usage.cached_tokens, usage.input_tokens))
        uncached = max(0, usage.input_tokens - cached)
        cached_rate = (
            self.input_per_million_usd
            if self.cached_input_per_million_usd is None
            else self.cached_input_per_million_usd
        )
        return (
            uncached * self.input_per_million_usd
            + cached * cached_rate
            + max(0, usage.output_tokens) * self.output_per_million_usd
        ) / 1_000_000.0


@dataclass(frozen=True, slots=True)
class ModelProfile:
    """Resolved model configuration and capability metadata."""

    provider: str
    provider_alias: str
    model: str
    base_url: str | None = None
    supports_vision: bool = True
    pricing: Pricing | None = None
    is_local: bool = False
    default_extra_body: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CompletionResult:
    """Normalized completion response returned by ModelClient.complete()."""

    text: str
    usage: Usage
    latency_ms: float
    model: str
    finish_reason: str
    thinking: str | None = None


@runtime_checkable
class ModelClient(Protocol):
    """Narrow provider-agnostic LLM/VLM interface."""

    profile: ModelProfile

    def complete(
        self,
        messages: list[Message],
        *,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        seed: int | None = None,
        thinking_level: str | None = None,
    ) -> CompletionResult: ...
