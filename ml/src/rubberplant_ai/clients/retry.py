"""Shared HTTP POST + retry/backoff policy for REST model adapters."""

from __future__ import annotations

import email.utils
import math
import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from .errors import ClientHttpError, ClientResponseError

_RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
_ERROR_BODY_MAX_CHARS = 1024


@dataclass(frozen=True, slots=True)
class RetryConfig:
    """Exponential backoff + Retry-After configuration for HTTP calls."""

    max_retries: int = 3
    base_delay_s: float = 0.5
    max_delay_s: float = 30.0
    jitter_ratio: float = 0.2
    timeout_s: float = 120.0

    def __post_init__(self) -> None:
        if self.max_retries < 0:
            raise ValueError(f"max_retries must be >= 0, got {self.max_retries}")
        if (
            not math.isfinite(self.base_delay_s)
            or not math.isfinite(self.max_delay_s)
            or self.base_delay_s < 0
            or self.max_delay_s < 0
        ):
            raise ValueError("retry delays must be finite and >= 0")
        if not math.isfinite(self.jitter_ratio) or not 0.0 <= self.jitter_ratio <= 1.0:
            raise ValueError(f"jitter_ratio must be in [0, 1], got {self.jitter_ratio}")
        if not math.isfinite(self.timeout_s) or self.timeout_s <= 0:
            raise ValueError(f"timeout_s must be finite and > 0, got {self.timeout_s}")


def parse_retry_after(
    value: str | None,
    *,
    now_fn: Callable[[], datetime] | None = None,
) -> float | None:
    """Parse an HTTP Retry-After header (numeric seconds or HTTP-date) into seconds >= 0."""
    if not value:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None

    try:
        secs = float(cleaned)
        if math.isfinite(secs) and secs >= 0.0:
            return secs
        return None
    except ValueError:
        pass

    try:
        dt = email.utils.parsedate_to_datetime(cleaned)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    now = datetime.now(UTC) if now_fn is None else now_fn()
    return max(0.0, (dt - now).total_seconds())


def _compute_delay(
    attempt: int,
    retry: RetryConfig,
    retry_after_s: float | None,
    rand_fn: Callable[[], float],
) -> float:
    if retry_after_s is not None:
        return min(retry.max_delay_s, max(0.0, retry_after_s))
    exp = min(retry.max_delay_s, retry.base_delay_s * (2**attempt))
    if retry.jitter_ratio > 0 and exp > 0:
        span = exp * retry.jitter_ratio
        exp = max(0.0, exp + (2.0 * rand_fn() - 1.0) * span)
    return min(retry.max_delay_s, exp)


def _truncate_body(text: str) -> str:
    if len(text) <= _ERROR_BODY_MAX_CHARS:
        return text
    return f"{text[:_ERROR_BODY_MAX_CHARS]}...(truncated)"


def post_json_with_retry(
    client: httpx.Client,
    url: str,
    *,
    headers: Mapping[str, str],
    payload: Mapping[str, Any],
    retry: RetryConfig,
    sleep_fn: Callable[[float], None] = time.sleep,
    rand_fn: Callable[[], float] = random.random,
) -> tuple[dict[str, Any], float]:
    """POST JSON payload with retries on 429/5xx/timeouts; returns `(body_dict, latency_ms)`."""
    req_headers = dict(headers)
    req_payload = dict(payload)

    for attempt in range(retry.max_retries + 1):
        started = time.perf_counter()
        try:
            response = client.post(
                url,
                headers=req_headers,
                json=req_payload,
                timeout=retry.timeout_s,
            )
        except (
            httpx.TimeoutException,
            httpx.ConnectError,
            httpx.RemoteProtocolError,
            httpx.ReadError,
            httpx.WriteError,
        ) as exc:
            if attempt >= retry.max_retries:
                raise ClientHttpError(
                    0,
                    f"transport error after {attempt + 1} attempts: {type(exc).__name__}: {exc}",
                    retryable=True,
                ) from exc
            sleep_fn(_compute_delay(attempt, retry, None, rand_fn))
            continue
        except httpx.HTTPError as exc:
            raise ClientHttpError(0, f"HTTP client error: {exc}", retryable=False) from exc

        latency_ms = (time.perf_counter() - started) * 1000.0
        status = response.status_code

        if 200 <= status < 300:
            try:
                data = response.json()
            except ValueError as exc:
                raise ClientResponseError(
                    f"provider returned invalid JSON body: {exc}"
                ) from exc
            if not isinstance(data, dict):
                raise ClientResponseError(
                    f"expected JSON object from provider, got {type(data).__name__}"
                )
            return data, latency_ms

        retryable = status in _RETRYABLE_STATUS_CODES or 500 <= status <= 599
        body_snippet = _truncate_body(response.text)
        if retryable and attempt < retry.max_retries:
            retry_after = parse_retry_after(response.headers.get("Retry-After"))
            sleep_fn(_compute_delay(attempt, retry, retry_after, rand_fn))
            continue

        raise ClientHttpError(status, body_snippet, retryable=retryable)

    raise AssertionError("unreachable")  # pragma: no cover
