"""Pluggable LLM backends.

A backend turns `Settings` into the three things a Pydantic AI agent needs: a model (initialised with
`settings.llm_api_key`), the output spec for a structured result, and per-request model settings.
`settings.llm_mode` picks the backend by name.

To add a provider, subclass `LLMBackend` and decorate it with `@register_backend("name")`. Import the
provider's SDK inside `build_model` so its package stays optional.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, get_args

from pydantic import BaseModel
from pydantic_ai import NativeOutput
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings

from ..config import Effort, Settings

_REGISTRY: dict[str, type[LLMBackend]] = {}
ALL_EFFORTS = frozenset(get_args(Effort))


def register_backend(name: str):
    def deco(cls: type[LLMBackend]) -> type[LLMBackend]:
        cls.name = name
        _REGISTRY[name] = cls
        return cls

    return deco


def available_backends() -> list[str]:
    return sorted(_REGISTRY)


def get_backend(settings: Settings) -> LLMBackend:
    try:
        cls = _REGISTRY[settings.llm_mode]
    except KeyError:
        raise ValueError(
            f"Unknown LLM backend {settings.llm_mode!r}; available: {', '.join(available_backends())}"
        ) from None
    return cls(settings)


class LLMBackend(ABC):
    name: str = ""
    default_model: str = ""
    """Used when `settings.llm_model` is unset."""
    supported_efforts: frozenset[str] = ALL_EFFORTS
    """Effort values this backend accepts. Narrow it for providers with fewer levels; keep `default`."""

    def __init__(self, settings: Settings):
        self.settings = settings
        if settings.llm_effort not in self.supported_efforts:
            raise ValueError(
                f"LLM backend {self.name!r} does not support effort {settings.llm_effort!r}; "
                f"use one of: {', '.join(sorted(self.supported_efforts))}"
            )

    @property
    def model_name(self) -> str:
        return self.settings.llm_model or self.default_model

    @property
    def effort(self) -> str | None:
        """The effort to send, or None for the model's default."""
        return None if self.settings.llm_effort == "default" else self.settings.llm_effort

    def describe(self) -> str:
        return f"{self.name}:{self.model_name} (effort {self.settings.llm_effort})"

    @property
    def api_key(self) -> str | None:
        key = self.settings.llm_api_key
        return key.get_secret_value() if key is not None else None

    @abstractmethod
    def build_model(self) -> Model: ...

    def output_type(self, schema: type[BaseModel]) -> Any:
        """How the agent should get structured output. Default: tool-call output (works everywhere)."""
        return schema

    def model_settings(self) -> ModelSettings | None:
        return None

    @property
    def prompt_cache_ttl_s(self) -> float | None:
        """How long the provider keeps the cached system prompt, or None when this backend doesn't cache it."""
        return None


@register_backend("mock")
class MockBackend(LLMBackend):
    """Offline: a `FunctionModel` answering with keyword heuristics. Ignores the API key, model and effort."""

    default_model = "mock-heuristics"

    def build_model(self) -> Model:
        from pydantic_ai.models.function import FunctionModel

        from .heuristics import mock_model_fn

        return FunctionModel(mock_model_fn, model_name=self.model_name)


@register_backend("anthropic")
class AnthropicBackend(LLMBackend):
    """Claude through the Anthropic API."""

    default_model = "claude-haiku-5-5"

    def build_model(self) -> Model:
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        # api_key=None lets the SDK fall back to ANTHROPIC_API_KEY or an `ant auth login` profile.
        return AnthropicModel(self.model_name, provider=AnthropicProvider(api_key=self.api_key))

    def output_type(self, schema: type[BaseModel]) -> Any:
        return NativeOutput(schema)  # API-enforced JSON schema (structured outputs)

    def model_settings(self) -> ModelSettings:
        from pydantic_ai.models.anthropic import AnthropicModelSettings

        ms = AnthropicModelSettings(max_tokens=4096)
        if self.settings.llm_prompt_cache != "off":
            # cache_control on the system prompt: every check sends the same instructions, so after the first request
            # they are read from the cache (~10% of the input price) instead of processed again. The instructions must
            # stay above the model's minimum cacheable length (512 tokens on Haiku 5.5) or nothing is cached.
            ms["anthropic_cache_instructions"] = self.settings.llm_prompt_cache
        if self.effort is not None:
            ms["anthropic_effort"] = self.effort
        # Haiku has no server-side refusal fallback, so only send it for models that support it.
        if self.settings.llm_server_fallback and not self.model_name.startswith("claude-haiku"):
            # Server-side refusal fallback: if a safety classifier declines, the API retries on a fallback model.
            ms["anthropic_betas"] = ["server-side-fallback-2026-07-01"]
            ms["extra_body"] = {"fallbacks": "default"}
        return ms

    @property
    def prompt_cache_ttl_s(self) -> float | None:
        return {"off": None, "5m": 300.0, "1h": 3600.0}[self.settings.llm_prompt_cache]
