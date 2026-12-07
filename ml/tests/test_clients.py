"""Offline unit tests for ModelClient adapters, profile parsing, and retry/backoff."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from rubberplant_ai.clients import (
    AnthropicClient,
    ClientConfigError,
    ClientHttpError,
    ClientResponseError,
    CompletionResult,
    GeminiClient,
    ImagePart,
    Message,
    MockModelClient,
    OpenAICompatClient,
    Pricing,
    RetryConfig,
    TextPart,
    Usage,
    create_client,
    parse_model_spec,
    parse_retry_after,
)


def test_parse_model_spec_and_pricing() -> None:
    p_carbon = parse_model_spec("gemini:gemini-4-carbon")
    assert p_carbon.provider == "gemini"
    assert p_carbon.model == "gemini-4-carbon"
    assert p_carbon.is_local is False
    assert p_carbon.pricing == Pricing(4.00, 20.00, 0.20)

    p_gem = parse_model_spec("gemini:gemini-4-neon")
    assert p_gem.provider == "gemini"
    assert p_gem.model == "gemini-4-neon"
    assert p_gem.is_local is False
    assert p_gem.pricing == Pricing(3.00, 15.00, 0.15)

    p_hydro = parse_model_spec("gemini:gemini-4-hydrogen-001")
    assert p_hydro.pricing == Pricing(1.50, 7.50, 0.075)

    p_lite = parse_model_spec("gemini:gemini-3.5-flash-lite")
    assert p_lite.pricing == Pricing(0.30, 2.50, 0.03)

    override_pricing = Pricing(1.0, 2.0)
    p_override = parse_model_spec("gemini:gemini-4-neon", pricing=override_pricing)
    assert p_override.pricing == override_pricing

    p_ollama = parse_model_spec("ollama:qwen3.5:4b")
    assert p_ollama.provider == "openai_compat"
    assert p_ollama.model == "qwen3.5:4b"
    assert p_ollama.base_url == "http://localhost:11434/v1"
    assert p_ollama.is_local is True

    p_llama = parse_model_spec("llamacpp:qwen3-vl-4b@http://localhost:8080/v1/")
    assert p_llama.provider == "openai_compat"
    assert p_llama.model == "qwen3-vl-4b"
    assert p_llama.base_url == "http://localhost:8080/v1"
    assert p_llama.is_local is True

    p_custom = parse_model_spec("openai_compat:my-vlm@https://vlm.example.com/v1")
    assert p_custom.is_local is False
    assert p_custom.base_url == "https://vlm.example.com/v1"

    for bad in (
        "no_colon",
        ":missing_provider",
        "gemini:",
        "unknown:model",
        "openai_compat:m",
        "mock:m@http://x",
        "openai_compat:m@https://user:pass@example.com/v1",
        "openai_compat:m@https://example.com/v1?key=secret",
        "openai_compat:m@https://example.com/v1#frag",
    ):
        with pytest.raises(ClientConfigError):
            parse_model_spec(bad)

    pricing = Pricing(
        input_per_million_usd=2.0,
        output_per_million_usd=8.0,
        cached_input_per_million_usd=0.5,
    )
    usd = pricing.estimate_usd(
        Usage(input_tokens=1_000_000, output_tokens=500_000, cached_tokens=400_000)
    )
    # 600k uncached * $2 + 400k cached * $0.5 + 500k out * $8 = 1.2 + 0.2 + 4.0 = 5.4
    assert usd == pytest.approx(5.4)


def test_gemini_client_request_response_and_vision_guard() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "modelVersion": "gemini-4-neon-001",
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "parts": [
                                {"text": "internal thought", "thought": True},
                                {"text": "```rp\naxiom: F;\n```"},
                            ]
                        },
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 100,
                    "candidatesTokenCount": 25,
                    "thoughtsTokenCount": 15,
                    "cachedContentTokenCount": 40,
                },
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    profile = parse_model_spec("gemini:gemini-4-neon")
    client = GeminiClient(
        profile,
        api_key="secret-gem-key",
        include_thoughts=True,
        http_client=http_client,
    )

    png_bytes = b"\x89PNG\r\n\x1a\nDATA"
    result = client.complete(
        [
            Message.text("system", "You are an L-system expert."),
            Message(role="user", parts=[TextPart("Edit"), ImagePart(png_bytes)]),
        ],
        temperature=0.1,
        max_tokens=1024,
        seed=42,
        thinking_level="medium",
    )

    assert len(captured) == 1
    req = captured[0]
    assert req.url == httpx.URL(
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-neon:generateContent"
    )
    assert req.headers["x-goog-api-key"] == "secret-gem-key"
    assert "key=" not in str(req.url)

    body = json.loads(req.content)
    assert body["systemInstruction"] == {"parts": [{"text": "You are an L-system expert."}]}
    assert body["generationConfig"] == {
        "temperature": 0.1,
        "maxOutputTokens": 1024,
        "seed": 42,
        "thinkingConfig": {"thinkingLevel": "medium", "includeThoughts": True},
    }
    assert body["contents"][0]["parts"][1] == {
        "inlineData": {
            "mimeType": "image/png",
            "data": base64.b64encode(png_bytes).decode("ascii"),
        }
    }

    assert result.text == "```rp\naxiom: F;\n```"
    assert result.thinking == "internal thought"
    assert result.usage == Usage(input_tokens=100, output_tokens=40, cached_tokens=40)
    assert result.model == "gemini-4-neon-001"
    assert result.finish_reason == "STOP"

    no_vision = GeminiClient(
        parse_model_spec("gemini:gemini-4-neon", supports_vision=False),
        api_key="k",
        http_client=http_client,
    )
    with pytest.raises(ClientConfigError):
        no_vision.complete([Message(role="user", parts=[ImagePart(png_bytes)])])


def test_openai_compat_local_vision_thinking_default_and_extra_body() -> None:
    payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert "Authorization" not in request.headers  # local Ollama without key
        payloads.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "qwen3.5:4b",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": "axiom: F;",
                            "reasoning_content": "checked image",
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 50,
                    "completion_tokens": 12,
                    "prompt_tokens_details": {"cached_tokens": 10},
                },
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    local_profile = parse_model_spec("ollama:qwen3.5:4b")
    client = OpenAICompatClient(
        local_profile,
        extra_body={"num_ctx": 8192},
        http_client=http_client,
    )

    png_bytes = b"\x89PNG\r\n\x1a\nIMG"
    res_vision = client.complete(
        [Message(role="user", parts=[TextPart("look"), ImagePart(png_bytes)])]
    )
    assert payloads[0]["enable_thinking"] is False
    assert payloads[0]["num_ctx"] == 8192
    assert payloads[0]["messages"][0]["content"][1]["image_url"]["url"].startswith(
        "data:image/png;base64,"
    )
    assert res_vision.thinking == "checked image"
    assert res_vision.usage == Usage(input_tokens=50, output_tokens=12, cached_tokens=10)

    # Subsequent text-only call does not inherit enable_thinking=False mutation
    client.complete([Message.text("user", "text only")])
    assert "enable_thinking" not in payloads[1]

    # Explicit extra_body override wins over default False
    override_client = OpenAICompatClient(
        local_profile,
        extra_body={"enable_thinking": True},
        http_client=http_client,
    )
    override_client.complete([Message(role="user", parts=[ImagePart(png_bytes)])])
    assert payloads[2]["enable_thinking"] is True


def test_anthropic_client_request_and_usage_normalization() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "model": "claude-sonnet-4-6",
                "stop_reason": "end_turn",
                "content": [
                    {"type": "thinking", "thinking": "step by step"},
                    {"type": "text", "text": "axiom: F;"},
                ],
                "usage": {
                    "input_tokens": 30,
                    "cache_read_input_tokens": 20,
                    "cache_creation_input_tokens": 10,
                    "output_tokens": 15,
                },
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = create_client(
        "anthropic:claude-sonnet-4-6",
        api_key="ant-key",
        http_client=http_client,
    )
    assert isinstance(client, AnthropicClient)
    res = client.complete(
        [
            Message.text("system", "sys"),
            Message(role="user", parts=[TextPart("hi"), ImagePart(b"\x89PNG\r\n\x1a\nX")]),
        ],
        thinking_level="low",
    )
    assert captured[0].headers["x-api-key"] == "ant-key"
    assert captured[0].headers["anthropic-version"] == "2023-06-01"
    body = json.loads(captured[0].content)
    assert body["system"] == "sys"
    assert body["thinking"] == {"type": "enabled", "budget_tokens": 1024}
    assert "temperature" not in body
    assert res.thinking == "step by step"
    assert res.text == "axiom: F;"
    assert res.usage == Usage(input_tokens=60, output_tokens=15, cached_tokens=20)


def test_retry_backoff_retry_after_and_idempotency() -> None:
    attempts = 0
    seen_bodies: list[bytes] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        seen_bodies.append(request.content)
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "1.5"}, text="rate limited")
        if attempts == 2:
            raise httpx.ReadTimeout("read timed out", request=request)
        if attempts == 3:
            return httpx.Response(503, text="unavailable")
        return httpx.Response(
            200,
            json={
                "model": "gpt-4.1",
                "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2},
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = OpenAICompatClient(
        parse_model_spec("openai:gpt-4.1"),
        api_key="super-secret-openai-key",
        retry=RetryConfig(max_retries=3, base_delay_s=0.1, max_delay_s=5.0, jitter_ratio=0.0),
        http_client=http_client,
        sleep_fn=sleeps.append,
    )
    res = client.complete([Message.text("user", "ping")])
    assert res.text == "ok"
    assert attempts == 4
    assert sleeps == [1.5, 0.2, 0.4]
    # Identical payload across every retry attempt
    assert len(set(seen_bodies)) == 1

    # Non-retryable 401 fails immediately without sleeping or leaking API key
    def auth_fail(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="invalid token")

    fail_sleeps: list[float] = []
    fail_client = OpenAICompatClient(
        parse_model_spec("openai:gpt-4.1"),
        api_key="super-secret-openai-key",
        retry=RetryConfig(max_retries=3),
        http_client=httpx.Client(transport=httpx.MockTransport(auth_fail)),
        sleep_fn=fail_sleeps.append,
    )
    with pytest.raises(ClientHttpError) as exc_info:
        fail_client.complete([Message.text("user", "ping")])
    assert exc_info.value.status_code == 401
    assert exc_info.value.retryable is False
    assert fail_sleeps == []
    assert "super-secret-openai-key" not in str(exc_info.value)


def test_parse_retry_after_numeric_and_http_date() -> None:
    assert parse_retry_after("2.5") == 2.5
    assert parse_retry_after("nan") is None
    assert parse_retry_after("-1") is None
    assert parse_retry_after("invalid-date") is None
    assert parse_retry_after("Mon, 01 Jan 99999 00:00:00 GMT") is None

    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    future = now + timedelta(seconds=12)
    header = future.strftime("%a, %d %b %Y %H:%M:%S GMT")
    assert parse_retry_after(header, now_fn=lambda: now) == pytest.approx(12.0)


def test_mock_model_client_playback_and_errors() -> None:
    mock = create_client("mock:test-model", mock_responses=["first", CompletionResult(
        text="second",
        usage=Usage(1, 2, 0),
        latency_ms=1.0,
        model="test-model",
        finish_reason="stop",
    )])
    assert isinstance(mock, MockModelClient)
    r1 = mock.complete([Message.text("user", "one")], seed=7)
    r2 = mock.complete([Message.text("user", "two")], thinking_level="low")
    assert r1.text == "first"
    assert r2.text == "second"
    assert len(mock.calls) == 2
    assert mock.calls[0].seed == 7
    assert mock.calls[1].thinking_level == "low"

    with pytest.raises(ClientResponseError):
        mock.complete([Message.text("user", "three")])


def test_retry_config_finiteness_and_bench_timeout_arg() -> None:
    from rubberplant_ai.cli import build_parser

    for bad_timeout in (0.0, -5.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="timeout_s"):
            RetryConfig(timeout_s=bad_timeout)
    with pytest.raises(ValueError, match="retry delays"):
        RetryConfig(base_delay_s=float("nan"))
    with pytest.raises(ValueError, match="jitter_ratio"):
        RetryConfig(jitter_ratio=float("nan"))

    parser = build_parser()
    assert parser.parse_args(["bench"]).timeout == 180.0
    assert parser.parse_args(["bench", "--timeout", "600"]).timeout == 600.0
    for invalid in ("0", "-10", "nan", "inf", "abc"):
        with pytest.raises(SystemExit):
            parser.parse_args(["bench", "--timeout", invalid])
