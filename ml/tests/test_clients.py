"""Offline unit tests for ModelClient adapters, profile parsing, and retry/backoff."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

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
    ModelProfile,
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


def _make_openai_mock_client(
    payloads: list[dict],
    *,
    expect_auth: bool = False,
    model_name: str = "qwen3.5:4b",
) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if expect_auth:
            assert "Authorization" in request.headers
        else:
            assert "Authorization" not in request.headers
        payloads.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": model_name,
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

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_openai_compat_ollama_thinking_symmetry_and_extra_body() -> None:
    payloads: list[dict] = []
    http_client = _make_openai_mock_client(payloads, expect_auth=False, model_name="qwen3.5:4b")
    local_profile = parse_model_spec("ollama:qwen3.5:4b")
    caller_extra = {"num_ctx": 8192}
    client = OpenAICompatClient(
        local_profile,
        extra_body=caller_extra,
        http_client=http_client,
    )

    png_bytes = b"\x89PNG\r\n\x1a\nIMG"
    res_vision = client.complete(
        [Message(role="user", parts=[TextPart("look"), ImagePart(png_bytes)])]
    )
    assert payloads[0]["enable_thinking"] is False
    assert "chat_template_kwargs" not in payloads[0]
    assert payloads[0]["num_ctx"] == 8192
    assert payloads[0]["messages"][0]["content"][1]["image_url"]["url"].startswith(
        "data:image/png;base64,"
    )
    assert res_vision.thinking == "checked image"
    assert res_vision.usage == Usage(input_tokens=50, output_tokens=12, cached_tokens=10)

    # Symmetric default: text-only turn also sets top-level enable_thinking=False
    client.complete([Message.text("user", "text only")])
    assert payloads[1]["enable_thinking"] is False
    assert "chat_template_kwargs" not in payloads[1]

    # Explicit thinking_level toggles top-level enable_thinking on both text-only and multimodal
    client.complete([Message.text("user", "think on")], thinking_level="low")
    assert payloads[2]["enable_thinking"] is True
    assert "chat_template_kwargs" not in payloads[2]

    client.complete(
        [Message(role="user", parts=[TextPart("look"), ImagePart(png_bytes)])],
        thinking_level=" ON ",
    )
    assert payloads[3]["enable_thinking"] is True
    assert "chat_template_kwargs" not in payloads[3]

    client.complete([Message.text("user", "think off")], thinking_level="none")
    assert payloads[4]["enable_thinking"] is False

    # Caller extra_body dict was not mutated
    assert caller_extra == {"num_ctx": 8192}

    # Explicit top-level extra_body override wins over default and thinking_level
    override_extra = {"enable_thinking": True}
    override_client = OpenAICompatClient(
        local_profile,
        extra_body=override_extra,
        http_client=http_client,
    )
    override_client.complete([Message(role="user", parts=[ImagePart(png_bytes)])])
    override_client.complete([Message.text("user", "override text")], thinking_level="off")
    assert payloads[5]["enable_thinking"] is True
    assert payloads[6]["enable_thinking"] is True
    assert override_extra == {"enable_thinking": True}

    # Explicit nested chat_template_kwargs.enable_thinking override is preserved untouched
    nested_override_extra = {"chat_template_kwargs": {"enable_thinking": True}}
    nested_override_client = OpenAICompatClient(
        local_profile,
        extra_body=nested_override_extra,
        http_client=http_client,
    )
    nested_override_client.complete([Message.text("user", "nested override")])
    assert "enable_thinking" not in payloads[7]
    assert payloads[7]["chat_template_kwargs"] == {"enable_thinking": True}
    assert nested_override_extra == {"chat_template_kwargs": {"enable_thinking": True}}


@pytest.mark.parametrize(
    "model_spec",
    [
        "llamacpp:qwen3.5-4b",
        "llama-server:qwen3.5-4b",
        "openai_compat:qwen3.5-4b@http://localhost:8080/v1",
        "openai_compat:qwen3.5-4b@http://127.0.0.1:8080/v1",
    ],
)
def test_openai_compat_llamacpp_and_local_thinking_symmetry(model_spec: str) -> None:
    payloads: list[dict] = []
    http_client = _make_openai_mock_client(payloads, expect_auth=False, model_name="qwen3.5-4b")
    profile = parse_model_spec(model_spec)
    assert profile.is_local is True
    client = OpenAICompatClient(profile, http_client=http_client)
    png_bytes = b"\x89PNG\r\n\x1a\nIMG"

    # Default thinking_level=None sets chat_template_kwargs.enable_thinking=False symmetrically
    client.complete([Message.text("user", "text only")])
    client.complete([Message(role="user", parts=[TextPart("look"), ImagePart(png_bytes)])])
    assert payloads[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "enable_thinking" not in payloads[0]
    assert payloads[1]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "enable_thinking" not in payloads[1]

    # Accepted truthy levels enable thinking on both text-only and multimodal turns
    for level in ("on", "true", "1", "low", "medium", "high", "xhigh", " LOW "):
        client.complete([Message.text("user", f"text {level}")], thinking_level=level)
        assert payloads[-1]["chat_template_kwargs"] == {"enable_thinking": True}
        assert "enable_thinking" not in payloads[-1]

    client.complete(
        [Message(role="user", parts=[TextPart("vision high"), ImagePart(png_bytes)])],
        thinking_level="high",
    )
    assert payloads[-1]["chat_template_kwargs"] == {"enable_thinking": True}
    assert "enable_thinking" not in payloads[-1]

    # Accepted falsy levels disable thinking on both text-only and multimodal turns
    for level in ("none", "off", "false", "0", " OFF "):
        client.complete([Message.text("user", f"text {level}")], thinking_level=level)
        assert payloads[-1]["chat_template_kwargs"] == {"enable_thinking": False}
        assert "enable_thinking" not in payloads[-1]

    client.complete(
        [Message(role="user", parts=[TextPart("vision off"), ImagePart(png_bytes)])],
        thinking_level="none",
    )
    assert payloads[-1]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "enable_thinking" not in payloads[-1]


def test_openai_compat_local_extra_body_merge_overrides_and_non_mutation() -> None:
    payloads: list[dict] = []
    http_client = _make_openai_mock_client(payloads, expect_auth=False, model_name="qwen3.5-4b")
    llama_profile = parse_model_spec("llamacpp:qwen3.5-4b")
    png_bytes = b"\x89PNG\r\n\x1a\nIMG"

    # Existing chat_template_kwargs without enable_thinking are preserved and never mutated
    merge_extra = {"chat_template_kwargs": {"add_generation_prompt": True, "custom_tag": "v1"}}
    merge_client = OpenAICompatClient(
        llama_profile,
        extra_body=merge_extra,
        http_client=http_client,
    )
    merge_client.complete([Message.text("user", "default")])
    merge_client.complete([Message.text("user", "enabled")], thinking_level="low")
    merge_client.complete([Message.text("user", "disabled again")], thinking_level=None)

    assert payloads[0]["chat_template_kwargs"] == {
        "add_generation_prompt": True,
        "custom_tag": "v1",
        "enable_thinking": False,
    }
    assert payloads[1]["chat_template_kwargs"] == {
        "add_generation_prompt": True,
        "custom_tag": "v1",
        "enable_thinking": True,
    }
    assert payloads[2]["chat_template_kwargs"] == {
        "add_generation_prompt": True,
        "custom_tag": "v1",
        "enable_thinking": False,
    }
    assert merge_extra == {
        "chat_template_kwargs": {"add_generation_prompt": True, "custom_tag": "v1"}
    }

    # Mutating caller's dict after construction does not affect the client
    merge_extra["chat_template_kwargs"]["custom_tag"] = "mutated"
    merge_client.complete([Message.text("user", "isolated")])
    assert payloads[3]["chat_template_kwargs"]["custom_tag"] == "v1"

    # Explicit nested chat_template_kwargs.enable_thinking override is preserved untouched
    nested_override = {"chat_template_kwargs": {"enable_thinking": True, "keep_me": 42}}
    nested_client = OpenAICompatClient(
        llama_profile,
        extra_body=nested_override,
        http_client=http_client,
    )
    nested_client.complete([Message.text("user", "text")], thinking_level="off")
    nested_client.complete(
        [Message(role="user", parts=[TextPart("img"), ImagePart(png_bytes)])],
        thinking_level=None,
    )
    assert payloads[4]["chat_template_kwargs"] == {"enable_thinking": True, "keep_me": 42}
    assert "enable_thinking" not in payloads[4]
    assert payloads[5]["chat_template_kwargs"] == {"enable_thinking": True, "keep_me": 42}
    assert "enable_thinking" not in payloads[5]
    assert nested_override == {"chat_template_kwargs": {"enable_thinking": True, "keep_me": 42}}

    # Explicit top-level enable_thinking override on llamacpp is preserved untouched
    top_override = {"enable_thinking": True}
    top_client = OpenAICompatClient(
        llama_profile,
        extra_body=top_override,
        http_client=http_client,
    )
    top_client.complete([Message.text("user", "top override")], thinking_level="none")
    assert payloads[6]["enable_thinking"] is True
    assert "chat_template_kwargs" not in payloads[6]
    assert top_override == {"enable_thinking": True}

    # Explicit falsy extra_body overrides win even when thinking_level="high"
    falsy_nested = {"chat_template_kwargs": {"enable_thinking": False, "keep": "yes"}}
    falsy_nested_client = OpenAICompatClient(
        llama_profile,
        extra_body=falsy_nested,
        http_client=http_client,
    )
    falsy_nested_client.complete([Message.text("user", "falsy nested")], thinking_level="high")
    assert payloads[7]["chat_template_kwargs"] == {"enable_thinking": False, "keep": "yes"}
    assert "enable_thinking" not in payloads[7]
    assert falsy_nested == {"chat_template_kwargs": {"enable_thinking": False, "keep": "yes"}}

    falsy_top = {"enable_thinking": False}
    falsy_top_llama = OpenAICompatClient(
        llama_profile,
        extra_body=falsy_top,
        http_client=http_client,
    )
    falsy_top_llama.complete([Message.text("user", "falsy top llama")], thinking_level="high")
    assert payloads[8]["enable_thinking"] is False
    assert "chat_template_kwargs" not in payloads[8]

    ollama_profile = parse_model_spec("ollama:qwen3.5:4b")
    falsy_top_ollama = OpenAICompatClient(
        ollama_profile,
        extra_body=falsy_top,
        http_client=http_client,
    )
    falsy_top_ollama.complete([Message.text("user", "falsy top ollama")], thinking_level="high")
    assert payloads[9]["enable_thinking"] is False
    assert "chat_template_kwargs" not in payloads[9]

    falsy_nested_ollama = OpenAICompatClient(
        ollama_profile,
        extra_body=falsy_nested,
        http_client=http_client,
    )
    falsy_nested_ollama.complete(
        [Message.text("user", "falsy nested ollama")],
        thinking_level="high",
    )
    assert payloads[10]["chat_template_kwargs"] == {"enable_thinking": False, "keep": "yes"}
    assert "enable_thinking" not in payloads[10]
    assert falsy_top == {"enable_thinking": False}

    # Non-mapping chat_template_kwargs fails cleanly with ClientConfigError
    for bad_kwargs in ("not-a-dict", None, 123):
        bad_client = OpenAICompatClient(
            llama_profile,
            extra_body={"chat_template_kwargs": bad_kwargs},
            http_client=http_client,
        )
        with pytest.raises(ClientConfigError, match="chat_template_kwargs"):
            bad_client.complete([Message.text("user", "bad")])


def test_openai_compat_profile_default_extra_body_deep_clone_isolation() -> None:
    payloads: list[dict] = []
    http_client = _make_openai_mock_client(payloads, expect_auth=False, model_name="qwen3.5-4b")

    nested_dict = {"tag": "orig"}
    nested_list = ["a"]
    tuple_dict = {"inner": "orig"}
    tuple_list = ["x"]
    default_extra: dict[str, Any] = {
        "chat_template_kwargs": {"custom": nested_dict},
        "items": [nested_list],
        "packed": (tuple_dict, tuple_list),
    }
    profile = ModelProfile(
        provider="openai_compat",
        provider_alias="llamacpp",
        model="qwen3.5-4b",
        base_url="http://localhost:8080/v1",
        is_local=True,
        default_extra_body=default_extra,
    )

    caller_tuple_dict = {"caller": "orig"}
    caller_extra: dict[str, Any] = {"caller_packed": (caller_tuple_dict, ["c"])}
    client = OpenAICompatClient(profile, extra_body=caller_extra, http_client=http_client)

    # Mutate original profile.default_extra_body and caller extra_body containers post-init
    nested_dict["tag"] = "mutated"
    nested_list.append("b")
    tuple_dict["inner"] = "mutated"
    tuple_list.append("y")
    caller_tuple_dict["caller"] = "mutated"

    client.complete([Message.text("user", "first")])
    client.complete([Message.text("user", "second")], thinking_level="high")

    assert payloads[0]["chat_template_kwargs"] == {
        "custom": {"tag": "orig"},
        "enable_thinking": False,
    }
    assert payloads[1]["chat_template_kwargs"] == {
        "custom": {"tag": "orig"},
        "enable_thinking": True,
    }
    assert payloads[0]["items"] == [["a"]]
    assert payloads[0]["packed"] == [{"inner": "orig"}, ["x"]]
    assert payloads[0]["caller_packed"] == [{"caller": "orig"}, ["c"]]
    assert "enable_thinking" not in profile.default_extra_body["chat_template_kwargs"]


@pytest.mark.parametrize("model_spec", ["llamacpp:qwen3.5-4b", "ollama:qwen3.5:4b"])
@pytest.mark.parametrize("bad_level", ["", "   ", "bogus", "meduim", "minimal", "yes", "no", "2"])
def test_openai_compat_local_rejects_unrecognized_thinking_level(
    model_spec: str, bad_level: str
) -> None:
    payloads: list[dict] = []
    http_client = _make_openai_mock_client(payloads, expect_auth=False)
    client = OpenAICompatClient(parse_model_spec(model_spec), http_client=http_client)
    with pytest.raises(ClientConfigError, match="accepted:"):
        client.complete([Message.text("user", "hi")], thinking_level=bad_level)
    assert payloads == []


@pytest.mark.parametrize("model_spec", ["llamacpp:qwen3.5-4b", "ollama:qwen3.5:4b"])
@pytest.mark.parametrize("bad_level", [True, False, 1])
def test_openai_compat_local_rejects_non_string_thinking_level(
    model_spec: str, bad_level: Any
) -> None:
    payloads: list[dict] = []
    http_client = _make_openai_mock_client(payloads, expect_auth=False)
    client = OpenAICompatClient(parse_model_spec(model_spec), http_client=http_client)
    with pytest.raises(ClientConfigError, match="string or None"):
        client.complete([Message.text("user", "hi")], thinking_level=bad_level)
    assert payloads == []


@pytest.mark.parametrize(
    "model_spec",
    [
        "openai:gpt-4.1",
        "openrouter:qwen/qwen3.5-4b",
        "openai_compat:my-vlm@https://vlm.example.com/v1",
    ],
)
def test_openai_compat_remote_does_not_inject_local_thinking_fields(model_spec: str) -> None:
    payloads: list[dict] = []
    http_client = _make_openai_mock_client(payloads, expect_auth=True, model_name="remote-model")
    profile = parse_model_spec(model_spec)
    assert profile.is_local is False
    client = OpenAICompatClient(profile, api_key="remote-key", http_client=http_client)
    png_bytes = b"\x89PNG\r\n\x1a\nIMG"

    client.complete([Message.text("user", "text")])
    client.complete([Message(role="user", parts=[TextPart("img"), ImagePart(png_bytes)])])
    for body in payloads[:2]:
        assert "enable_thinking" not in body
        assert "chat_template_kwargs" not in body
        assert "reasoning_effort" not in body

    client.complete([Message.text("user", "reason")], thinking_level="medium")
    assert payloads[2]["reasoning_effort"] == "medium"
    assert "enable_thinking" not in payloads[2]
    assert "chat_template_kwargs" not in payloads[2]

    # Explicit extra_body reasoning_effort is preserved untouched
    override_client = OpenAICompatClient(
        profile,
        api_key="remote-key",
        extra_body={"reasoning_effort": "high"},
        http_client=http_client,
    )
    override_client.complete([Message.text("user", "override")], thinking_level="low")
    assert payloads[3]["reasoning_effort"] == "high"
    assert "enable_thinking" not in payloads[3]
    assert "chat_template_kwargs" not in payloads[3]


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
