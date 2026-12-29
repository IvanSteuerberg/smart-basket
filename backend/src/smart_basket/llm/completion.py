"""Route the catalog and flyer prompts without changing the offline answer format."""

from collections.abc import Mapping, Sequence
from typing import Any

from smart_basket.llm import claude
from smart_basket.llm.openai import OpenAIProvider


def complete(
    client: Any,
    model: str,
    system: str | None,
    messages: Sequence[Mapping[str, Any]],
    *,
    schema: Mapping[str, Any] | None = None,
    max_tokens: int = 512,
    effort: str = claude.DEFAULT_EFFORT,
    component: str | None = None,
    thinking: str = "disabled",
) -> str:
    if isinstance(client, OpenAIProvider):
        return client.complete(
            model, system, messages, schema=schema, max_tokens=max_tokens, component=component
        )
    return claude.complete(
        client,
        model,
        system,
        messages,
        schema=schema,
        max_tokens=max_tokens,
        component=component,
        effort=effort,
        thinking=thinking,
    )
