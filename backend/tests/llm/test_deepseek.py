"""DeepSeek provider: JSON mode with the schema in the prompt, text, failures (no network)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from smart_basket.config import Settings
from smart_basket.llm.base import LLMError, LLMQuotaError, provider_from_settings
from smart_basket.llm.deepseek import DeepSeekProvider

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"items": {"type": "array"}},
    "required": ["items"],
}


def _provider(content: str, requests: list[httpx.Request]) -> DeepSeekProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return DeepSeekProvider("test-key", client=client)


def test_generate_json_puts_the_schema_in_the_system_prompt() -> None:
    requests: list[httpx.Request] = []
    answer = _provider('{"items": []}', requests).generate_json("SISTEMA", "lista", SCHEMA)

    body = json.loads(requests[0].content)
    assert answer == {"items": []}
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["content"].startswith("SISTEMA")
    assert json.dumps(SCHEMA, ensure_ascii=False) in body["messages"][0]["content"]
    assert body["messages"][1] == {"role": "user", "content": "lista"}


def test_generate_text_does_not_ask_for_json() -> None:
    requests: list[httpx.Request] = []
    text = _provider("Hola", requests).generate_text("explica")

    assert text == "Hola"
    assert "response_format" not in json.loads(requests[0].content)


@pytest.mark.parametrize("content", ["no json", "[1, 2]", "   "])
def test_generate_json_rejects_unusable_answers(content: str) -> None:
    with pytest.raises(LLMError):
        _provider(content, []).generate_json("s", "u", SCHEMA)


def test_generate_text_raises_quota_error_on_402_without_retrying() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(402, json={"error": {"message": "Insufficient Balance"}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = DeepSeekProvider("test-key", client=client)

    with pytest.raises(LLMQuotaError):
        provider.generate_text("explica")
    assert len(requests) == 1


def test_provider_from_settings_needs_the_deepseek_key() -> None:
    with pytest.raises(LLMError):
        provider_from_settings(Settings(llm_provider="deepseek", deepseek_api_key=None))
    provider = provider_from_settings(Settings(llm_provider="deepseek", deepseek_api_key="k"))
    assert isinstance(provider, DeepSeekProvider)
