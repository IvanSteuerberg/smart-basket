"""Anthropic Messages API transport (`claude-haiku-5-5`) through the official SDK.

Structured outputs (`output_config.format`) make the server follow the JSON schema, so an
answer outside the offered enum cannot come back; the callers still check it in code. Thinking
is disabled and effort is low: the agents choose one closed action, and Haiku 5.5 accepts
disabled thinking at effort `high` or below. No sampling parameter is sent, since Haiku 5.5
rejects any value but the default.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from time import monotonic
from typing import Any

import anthropic

from smart_basket.llm.answer_book import AnswerBook
from smart_basket.llm.base import LLMError, LLMQuotaError
from smart_basket.llm.usage import LlmUsage, current_component, record_usage, timed

DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_EFFORT = "low"

#: Schema keywords structured outputs do not take; the callers check them in code instead.
_UNSUPPORTED_KEYWORDS = frozenset(
    {
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "uniqueItems",
    }
)


class ClaudeClient:
    """Share a short billing pause across calls using this SDK client.

    The work pool may already have calls in flight. Once one reports an empty
    balance, queued work fails locally. A new job gets a fresh client and a
    long-lived client can recover after a top-up.
    """

    def __init__(self, sdk: anthropic.Anthropic) -> None:
        self.messages = sdk.messages
        self.retry_after = 0.0


def claude_client(api_key: str, timeout: float, retries: int = 1) -> ClaudeClient:
    """An SDK client that retries once: the agents have their own retry and time budget.

    Who asks for many things at once wants more `retries`: some are refused until others end.
    """
    return ClaudeClient(anthropic.Anthropic(api_key=api_key, timeout=timeout, max_retries=retries))


def strict_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """`schema` in the subset structured outputs accept.

    Every object closes its properties (`additionalProperties: false`), a list of types
    becomes `anyOf`, and numeric, length and array-size limits are dropped.
    """
    node = {key: value for key, value in schema.items() if key not in _UNSUPPORTED_KEYWORDS}
    kind = node.get("type")
    if isinstance(kind, list):
        del node["type"]
        node["anyOf"] = [{"type": each} for each in kind]
    properties = node.get("properties")
    if isinstance(properties, Mapping):
        node["properties"] = {name: strict_schema(sub) for name, sub in properties.items()}
    if node.get("type") == "object" or isinstance(properties, Mapping):
        node["additionalProperties"] = False
    items = node.get("items")
    if isinstance(items, Mapping):
        node["items"] = strict_schema(items)
    for key in ("anyOf", "allOf"):
        if isinstance(node.get(key), list):
            node[key] = [strict_schema(sub) for sub in node[key]]
    for key in ("$defs", "definitions"):
        if isinstance(node.get(key), Mapping):
            node[key] = {name: strict_schema(sub) for name, sub in node[key].items()}
    return node


def claude_usage_fields(usage: Any) -> dict[str, int]:
    """Token fields of an Anthropic `usage`: the input counts cached and cache-written tokens."""
    if usage is None:
        return {}
    cached = int(getattr(usage, "cache_read_input_tokens", None) or 0)
    written = int(getattr(usage, "cache_creation_input_tokens", None) or 0)
    return {
        "input_tokens": int(getattr(usage, "input_tokens", None) or 0) + cached + written,
        "cached_input_tokens": cached,
        "output_tokens": int(getattr(usage, "output_tokens", None) or 0),
        "thinking_tokens": 0,
    }


def _is_quota(exc: anthropic.APIStatusError) -> bool:
    """A billing refusal (no credit left): retrying is useless."""
    if exc.status_code == 402:
        return True
    return exc.status_code == 400 and "credit balance" in str(exc).lower()


def complete(
    client: ClaudeClient | anthropic.Anthropic | AnswerBook,
    model: str,
    system: str | None,
    messages: Sequence[Mapping[str, Any]],
    *,
    schema: Mapping[str, Any] | None = None,
    max_tokens: int = 512,
    effort: str = DEFAULT_EFFORT,
    component: str | None = None,
    thinking: str = "disabled",
) -> str:
    """One message; returns its text (JSON when `schema` is given) or raises `LLMError`.

    `thinking` is `disabled` (the agents) or `adaptive`, for a judgement worth a few hundred
    tokens of reasoning (matching a flyer offer to products).
    """
    if isinstance(client, ClaudeClient) and monotonic() < client.retry_after:
        raise LLMQuotaError("anthropic: no credit left (recent refusal on this client)")
    output_config: dict[str, Any] = {"effort": effort}
    if schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": strict_schema(schema)}
    request: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [dict(message) for message in messages],
        "thinking": {"type": thinking},
        "output_config": output_config,
    }
    if system:
        request["system"] = system
    tokens: dict[str, int] = {}
    error: str | None = None
    with timed() as elapsed:
        try:
            response = client.messages.create(**request)
            tokens = claude_usage_fields(getattr(response, "usage", None))
            if response.stop_reason == "refusal":
                raise LLMError("anthropic refused the request")
            if response.stop_reason == "max_tokens":
                raise LLMError("anthropic answer was cut at max_tokens")
            text = "".join(
                block.text for block in response.content if getattr(block, "type", "") == "text"
            )
        except anthropic.APIStatusError as exc:
            error = f"{type(exc).__name__}: HTTP {exc.status_code}"
            if _is_quota(exc):
                error = f"no credit left: HTTP {exc.status_code}"
                if isinstance(client, ClaudeClient):
                    client.retry_after = monotonic() + 300
                raise LLMQuotaError(f"anthropic: no credit left ({exc.status_code})") from exc
            raise LLMError(f"anthropic request failed: {exc}") from exc
        except anthropic.APIConnectionError as exc:
            error = type(exc).__name__
            raise LLMError(f"anthropic request failed: {exc}") from exc
        except LLMError as exc:
            error = str(exc)
            raise
        except Exception as exc:
            error = type(exc).__name__
            raise
        finally:
            # A local answer or a question queued for later made no provider call.
            if not isinstance(client, AnswerBook):
                record_usage(
                    LlmUsage(
                        component=component or current_component(),
                        provider="anthropic",
                        model=model,
                        latency_ms=elapsed(),
                        error=error,
                        **tokens,
                    )
                )
    if not text.strip():
        raise LLMError("anthropic returned empty content")
    return text


class AnthropicProvider:
    """`LLMProvider` over the Anthropic API (interpretation and explanation)."""

    name = "anthropic"

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        timeout: float = 30.0,
        client: anthropic.Anthropic | None = None,
        *,
        effort: str = DEFAULT_EFFORT,
        thinking: str = "disabled",
        retries: int = 1,
    ) -> None:
        self.model = model
        self.effort = effort
        self.thinking = thinking
        self._client = client or claude_client(api_key, timeout, retries)

    def generate_json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        text = complete(
            self._client,
            self.model,
            system,
            [{"role": "user", "content": user}],
            schema=schema,
            max_tokens=8192 if self.thinking == "disabled" else 16_000,
            effort=self.effort,
            thinking=self.thinking,
        )
        try:
            answer = json.loads(text)
        except ValueError as exc:
            raise LLMError("anthropic returned invalid JSON") from exc
        if not isinstance(answer, dict):
            raise LLMError("anthropic returned no JSON object")
        return answer

    def generate_text(self, prompt: str) -> str:
        return complete(
            self._client,
            self.model,
            None,
            [{"role": "user", "content": prompt}],
            max_tokens=2048,
            effort=self.effort,
        )
