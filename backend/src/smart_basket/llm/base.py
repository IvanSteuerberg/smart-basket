"""The provider protocol: JSON output constrained by a schema, and free text."""

from __future__ import annotations

from typing import Any, Protocol

import httpx

from smart_basket.config import Settings


class LLMError(RuntimeError):
    """The provider failed, timed out or returned invalid JSON."""


class LLMQuotaError(LLMError):
    """The provider refused for billing or quota (no balance, key disabled): retrying is useless."""


def is_quota_429(response: httpx.Response) -> bool:
    """Whether a 429 answer is a billing/quota refusal (retrying it is useless)."""
    if response.status_code != 429:
        return False
    text = response.text.lower()
    if is_rate_limit_text(text):
        return False
    return "billing" in text or "exceeded your current quota" in text


def is_rate_limit_text(text: str) -> bool:
    """Whether an error body describes a short-window rate limit (per minute or per second).

    Gemini words its per-minute limits as "exceeded your current quota" too; the quota id
    (`...PerMinute...`) is what tells them apart from an exhausted balance.
    """
    lowered = text.lower()
    markers = ("perminute", "per minute", "persecond", "per second")
    return any(marker in lowered for marker in markers)


class LLMProvider(Protocol):
    name: str

    def generate_json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        """One call whose answer must follow `schema`; raises LLMError otherwise."""
        ...

    def generate_text(self, prompt: str) -> str:
        """Free text (the explanation of a recommendation)."""
        ...


def provider_from_settings(settings: Settings) -> LLMProvider | None:
    """The configured provider, or None in rules-only mode (`LLM_PROVIDER=none`, FR-41)."""
    from smart_basket.llm.claude import AnthropicProvider
    from smart_basket.llm.deepseek import DeepSeekProvider
    from smart_basket.llm.gemini import GeminiProvider
    from smart_basket.llm.ollama import OllamaProvider

    if settings.llm_provider == "openai":
        from smart_basket.llm.openai import openai_provider

        return openai_provider(settings)
    if settings.llm_provider == "ollama":
        return OllamaProvider(
            settings.ollama_url, settings.ollama_model, timeout=settings.llm_timeout_seconds
        )
    if settings.llm_provider == "gemini":
        if not settings.gemini_api_key:
            raise LLMError("LLM_PROVIDER=gemini needs GEMINI_API_KEY")
        return GeminiProvider(
            settings.gemini_api_key,
            settings.gemini_model,
            timeout=settings.llm_timeout_seconds,
            thinking_level=settings.gemini_thinking_level,
            max_output_tokens=settings.gemini_max_output_tokens,
        )
    if settings.llm_provider == "deepseek":
        if not settings.deepseek_api_key:
            raise LLMError("LLM_PROVIDER=deepseek needs DEEPSEEK_API_KEY")
        return DeepSeekProvider(
            settings.deepseek_api_key, settings.deepseek_model, timeout=settings.llm_timeout_seconds
        )
    if settings.llm_provider == "anthropic":
        if not settings.anthropic_api_key:
            raise LLMError("LLM_PROVIDER=anthropic needs ANTHROPIC_API_KEY")
        return AnthropicProvider(
            settings.anthropic_api_key,
            settings.anthropic_model,
            timeout=settings.llm_timeout_seconds,
            effort=settings.anthropic_effort,
        )
    return None
