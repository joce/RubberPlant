"""Exceptions raised by ModelClient adapters and configuration parsing."""

from __future__ import annotations


class ClientError(Exception):
    """Base exception for LLM/VLM client failures."""


class ClientConfigError(ClientError):
    """Raised on invalid model specs, missing credentials, or unsupported capabilities."""


class ClientHttpError(ClientError):
    """Raised on failed HTTP requests to a model provider."""

    def __init__(self, status_code: int, body: str, *, retryable: bool) -> None:
        self.status_code = status_code
        self.body = body
        self.retryable = retryable
        super().__init__(f"HTTP {status_code} (retryable={retryable}): {body}")


class ClientResponseError(ClientError):
    """Raised when a provider returns an unexpected or malformed response payload."""
