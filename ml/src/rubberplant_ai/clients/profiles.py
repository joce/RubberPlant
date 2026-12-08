"""Model specification parser (`<provider>:<model>[@base_url]`)."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from .errors import ClientConfigError
from .types import ModelProfile, Pricing

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


@dataclass(frozen=True, slots=True)
class _ProviderDefaults:
    provider: str
    default_base_url: str | None
    is_local: bool = False
    requires_base_url: bool = False


_PROVIDER_MAP: dict[str, _ProviderDefaults] = {
    "gemini": _ProviderDefaults(
        provider="gemini",
        default_base_url="https://generativelanguage.googleapis.com/v1beta",
    ),
    "openai": _ProviderDefaults(
        provider="openai_compat",
        default_base_url="https://api.openai.com/v1",
    ),
    "openrouter": _ProviderDefaults(
        provider="openai_compat",
        default_base_url="https://openrouter.ai/api/v1",
    ),
    "ollama": _ProviderDefaults(
        provider="openai_compat",
        default_base_url="http://localhost:11434/v1",
        is_local=True,
    ),
    "llamacpp": _ProviderDefaults(
        provider="openai_compat",
        default_base_url="http://localhost:8080/v1",
        is_local=True,
    ),
    "llama-server": _ProviderDefaults(
        provider="openai_compat",
        default_base_url="http://localhost:8080/v1",
        is_local=True,
    ),
    "openai_compat": _ProviderDefaults(
        provider="openai_compat",
        default_base_url=None,
        requires_base_url=True,
    ),
    "anthropic": _ProviderDefaults(
        provider="anthropic",
        default_base_url="https://api.anthropic.com/v1",
    ),
    "mock": _ProviderDefaults(
        provider="mock",
        default_base_url=None,
    ),
}


def _validate_base_url(url: str) -> str:
    cleaned = url.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ClientConfigError(f"invalid base_url {url!r}: expected http(s)://host[:port][/path]")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ClientConfigError(
            "base_url must not contain embedded credentials, query strings, or fragments"
        )
    return cleaned


def _is_local_url(url: str | None) -> bool:
    if not url:
        return False
    host = urlsplit(url).hostname
    return host is not None and host.lower() in _LOCAL_HOSTS


def _default_pricing(provider: str, model: str) -> Pricing | None:
    if provider != "gemini":
        return None
    norm = model.strip().lower()
    if norm == "gemini-4-carbon" or norm.startswith("gemini-4-carbon-"):
        return Pricing(
            input_per_million_usd=4.00,
            output_per_million_usd=20.00,
            cached_input_per_million_usd=0.20,
        )
    if norm == "gemini-4-neon" or norm.startswith("gemini-4-neon-"):
        return Pricing(
            input_per_million_usd=3.00,
            output_per_million_usd=15.00,
            cached_input_per_million_usd=0.15,
        )
    if norm == "gemini-4-hydrogen" or norm.startswith("gemini-4-hydrogen-"):
        return Pricing(
            input_per_million_usd=1.50,
            output_per_million_usd=7.50,
            cached_input_per_million_usd=0.075,
        )
    if norm == "gemini-3.5-flash-lite" or norm.startswith("gemini-3.5-flash-lite-"):
        return Pricing(
            input_per_million_usd=0.30,
            output_per_million_usd=2.50,
            cached_input_per_million_usd=0.03,
        )
    return None


def parse_model_spec(
    spec: str,
    *,
    supports_vision: bool | None = None,
    pricing: Pricing | None = None,
) -> ModelProfile:
    """Parse `<provider>:<model>[@base_url]` into a `ModelProfile`."""
    raw = spec.strip()
    if ":" not in raw:
        raise ClientConfigError(
            f"invalid model spec {spec!r}: expected '<provider>:<model>[@base_url]'"
        )

    alias_raw, remainder = raw.split(":", 1)
    alias = alias_raw.strip().lower()
    if not alias:
        raise ClientConfigError(f"invalid model spec {spec!r}: empty provider")

    defaults = _PROVIDER_MAP.get(alias)
    if defaults is None:
        supported = ", ".join(sorted(_PROVIDER_MAP))
        raise ClientConfigError(f"unknown model provider {alias!r} (supported: {supported})")

    if "@" in remainder:
        model_raw, url_raw = remainder.split("@", 1)
        base_url: str | None = _validate_base_url(url_raw)
    else:
        model_raw = remainder
        base_url = defaults.default_base_url

    model = model_raw.strip()
    if not model:
        raise ClientConfigError(f"invalid model spec {spec!r}: empty model name")

    if defaults.requires_base_url and base_url is None:
        raise ClientConfigError(
            f"provider {alias!r} requires '@base_url' (e.g. '{alias}:{model}@http://localhost:8080/v1')"
        )

    if defaults.provider == "mock" and base_url is not None:
        raise ClientConfigError("mock provider does not accept '@base_url'")

    is_local = defaults.is_local or _is_local_url(base_url)
    vision = True if supports_vision is None else supports_vision
    resolved_pricing = _default_pricing(defaults.provider, model) if pricing is None else pricing

    return ModelProfile(
        provider=defaults.provider,
        provider_alias=alias,
        model=model,
        base_url=base_url,
        supports_vision=vision,
        pricing=resolved_pricing,
        is_local=is_local,
    )
