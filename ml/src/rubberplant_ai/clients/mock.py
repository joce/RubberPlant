"""Deterministic in-memory MockModelClient for offline tests."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .errors import ClientConfigError, ClientResponseError
from .types import CompletionResult, ImagePart, Message, ModelProfile, Usage


@dataclass(frozen=True, slots=True)
class RecordedCall:
    """Captured invocation arguments on MockModelClient."""

    messages: list[Message]
    temperature: float
    max_tokens: int
    seed: int | None
    thinking_level: str | None


MockScriptItem = str | CompletionResult | Exception
MockResponder = Callable[[RecordedCall], str | CompletionResult]


class MockModelClient:
    """Thread-safe scripted ModelClient for offline tests."""

    def __init__(
        self,
        responses: Sequence[MockScriptItem] | None = None,
        *,
        responder: MockResponder | None = None,
        profile: ModelProfile | None = None,
    ) -> None:
        if responses is not None and responder is not None:
            raise ValueError("pass either 'responses' or 'responder', not both")
        self.profile = (
            ModelProfile(provider="mock", provider_alias="mock", model="mock-v1")
            if profile is None
            else profile
        )
        self._queue: deque[MockScriptItem] = deque(responses or [])
        self._responder = responder
        self._lock = threading.Lock()
        self.calls: list[RecordedCall] = []

    def complete(
        self,
        messages: list[Message],
        *,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        seed: int | None = None,
        thinking_level: str | None = None,
    ) -> CompletionResult:
        if not self.profile.supports_vision:
            for msg in messages:
                if any(isinstance(p, ImagePart) for p in msg.parts):
                    raise ClientConfigError(
                        "model profile has supports_vision=False; cannot send ImagePart"
                    )

        call = RecordedCall(
            messages=list(messages),
            temperature=temperature,
            max_tokens=max_tokens,
            seed=seed,
            thinking_level=thinking_level,
        )
        with self._lock:
            self.calls.append(call)
            if self._responder is not None:
                item: MockScriptItem = self._responder(call)
            elif self._queue:
                item = self._queue.popleft()
            else:
                raise ClientResponseError("MockModelClient has no scripted responses left")

        if isinstance(item, Exception):
            raise item
        if isinstance(item, CompletionResult):
            return item
        return CompletionResult(
            text=item,
            usage=Usage(input_tokens=10, output_tokens=max(1, len(item) // 4), cached_tokens=0),
            latency_ms=0.5,
            model=self.profile.model,
            finish_reason="stop",
            thinking=None,
        )
