"""Claude through the Anthropic SDK: request shape, schema subset, failures, usage (no network)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import anthropic
import httpx2
import pytest

from smart_basket.config import Settings
from smart_basket.llm.answer_book import AnswerBook, MissingAnswer
from smart_basket.llm.base import LLMError, LLMQuotaError, provider_from_settings
from smart_basket.llm.claude import AnthropicProvider, claude_client, complete, strict_schema
from smart_basket.llm.interpret import ITEM_SCHEMA
from smart_basket.llm.usage import InMemoryUsageSink, set_usage_sink

from .fake_claude import FakeClaude, claude_message


@pytest.fixture
def sink() -> Iterator[InMemoryUsageSink]:
    installed = InMemoryUsageSink()
    previous = set_usage_sink(installed)
    try:
        yield installed
    finally:
        set_usage_sink(previous)


def _status_error(status: int, message: str) -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.APIStatusError(
        message, response=httpx2.Response(status, request=request), body=None
    )


def test_strict_schema_closes_objects_and_drops_unsupported_limits() -> None:
    schema = strict_schema(ITEM_SCHEMA)
    item = schema["properties"]["items"]["items"]

    assert schema["additionalProperties"] is False
    assert item["additionalProperties"] is False
    assert item["properties"]["brand"] == {"anyOf": [{"type": "string"}, {"type": "null"}]}
    assert item["properties"]["unit"]["enum"] == ["ud", "kg", "g", "l", "ml"]
    watcher = strict_schema(
        {
            "type": "object",
            "properties": {
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "rationale": {"type": "string", "maxLength": 200},
            },
        }
    )
    assert watcher["properties"]["confidence"] == {"type": "number"}
    assert watcher["properties"]["rationale"] == {"type": "string"}
    # A property named like a keyword is a property, not a limit.
    named = strict_schema({"type": "object", "properties": {"minimum": {"type": "number"}}})
    assert named["properties"] == {"minimum": {"type": "number"}}


def test_complete_disables_thinking_sends_the_schema_and_no_sampling() -> None:
    client = FakeClaude(claude_message('{"action_key": "cambiar_modo"}'))
    schema = {"type": "object", "properties": {"action_key": {"type": "string", "enum": ["a"]}}}

    text = complete(
        client,
        "claude-haiku-5-5",
        "SISTEMA",
        [{"role": "user", "content": "x"}],
        schema=schema,
        max_tokens=64,
    )

    request = client.requests[0]
    assert text == '{"action_key": "cambiar_modo"}'
    assert request["model"] == "claude-haiku-5-5"
    assert request["system"] == "SISTEMA"
    assert request["thinking"] == {"type": "disabled"}
    assert request["output_config"]["effort"] == "low"
    assert request["output_config"]["format"] == {
        "type": "json_schema",
        "schema": strict_schema(schema),
    }
    assert request["max_tokens"] == 64
    assert not {"temperature", "top_p", "top_k"} & set(request)


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(claude_message("   "), id="blank"),
        pytest.param(claude_message("{}", stop_reason="refusal"), id="refusal"),
        pytest.param(claude_message('{"a": ', stop_reason="max_tokens"), id="cut"),
        pytest.param(_status_error(529, "Overloaded"), id="overloaded"),
    ],
)
def test_complete_failures_raise_llm_error(answer: object) -> None:
    with pytest.raises(LLMError):
        complete(FakeClaude(answer), "claude-haiku-5-5", None, [{"role": "user", "content": "x"}])


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(_status_error(402, "Payment required"), id="402"),
        pytest.param(
            _status_error(400, "Your credit balance is too low to access the API"), id="credit"
        ),
    ],
)
def test_no_credit_is_a_quota_error(error: anthropic.APIStatusError) -> None:
    with pytest.raises(LLMQuotaError):
        complete(FakeClaude(error), "claude-haiku-5-5", None, [{"role": "user", "content": "x"}])


def test_empty_balance_stops_queued_calls_without_counting_them(monkeypatch, sink):
    sdk = FakeClaude(_status_error(400, "Your credit balance is too low"))
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kwargs: sdk)
    monkeypatch.setattr("smart_basket.llm.claude.monotonic", lambda: 10.0)
    client = claude_client("test", 2)
    messages = [{"role": "user", "content": "x"}]
    for _ in range(74):
        with pytest.raises(LLMQuotaError):
            complete(client, "test-model", None, messages)
    assert len(sdk.requests) == len(sink.records) == 1
    assert sink.records[0].error == "no credit left: HTTP 400"

    # No account-global latch. Newly created clients can try independently.
    sdk._answer = claude_message("ok")
    assert complete(claude_client("other", 2), "test-model", None, messages) == "ok"
    monkeypatch.setattr("smart_basket.llm.claude.monotonic", lambda: 310.0)
    assert complete(client, "test-model", None, messages) == "ok"
    assert len(sdk.requests) == len(sink.records) == 3


def test_bad_request_without_billing_error_does_not_suspend_client(monkeypatch, sink):
    sdk = FakeClaude(_status_error(400, "Invalid message"))
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kwargs: sdk)
    client = claude_client("test", 2)
    with pytest.raises(LLMError, match="Invalid message"):
        complete(client, "test-model", None, [])
    sdk._answer = claude_message("ok")
    assert complete(client, "test-model", None, [{"role": "user", "content": "x"}]) == "ok"
    assert len(sdk.requests) == len(sink.records) == 2


def test_answer_book_hits_and_misses_never_count_as_anthropic_calls(
    tmp_path: Path, sink: InMemoryUsageSink
) -> None:
    book = AnswerBook(tmp_path)
    messages = [{"role": "user", "content": "Compare these products"}]
    with pytest.raises(MissingAnswer):
        complete(book, "claude-haiku-5-5", None, messages)
    (key,) = book.missing
    book.answers[key] = "same"
    assert complete(book, "claude-haiku-5-5", None, messages) == "same"
    assert sink.records == []


def test_complete_records_cached_tokens_as_part_of_the_input(sink: InMemoryUsageSink) -> None:
    answer = claude_message("hola", input_tokens=50, cached=200, written=30, output_tokens=7)

    complete(
        FakeClaude(answer),
        "claude-haiku-5-5",
        None,
        [{"role": "user", "content": "x"}],
        component="recommender",
    )

    usage = sink.records[-1]
    assert (usage.provider, usage.model, usage.component) == (
        "anthropic",
        "claude-haiku-5-5",
        "recommender",
    )
    assert (usage.input_tokens, usage.cached_input_tokens, usage.output_tokens) == (280, 200, 7)
    assert usage.error is None


def test_a_refusal_is_recorded_as_an_error(sink: InMemoryUsageSink) -> None:
    with pytest.raises(LLMError):
        complete(
            FakeClaude(claude_message("{}", stop_reason="refusal")),
            "claude-haiku-5-5",
            None,
            [{"role": "user", "content": "x"}],
        )

    assert sink.records[-1].error == "anthropic refused the request"


def test_provider_parses_json_and_text() -> None:
    client = FakeClaude(claude_message('{"items": []}'))
    provider = AnthropicProvider("test-key", client=client)

    assert provider.generate_json("SISTEMA", "lista", ITEM_SCHEMA) == {"items": []}
    assert client.requests[0]["messages"] == [{"role": "user", "content": "lista"}]
    assert provider.generate_text("explica") == '{"items": []}'
    assert "format" not in client.requests[1]["output_config"]


def test_provider_rejects_an_answer_that_is_not_an_object() -> None:
    provider = AnthropicProvider("test-key", client=FakeClaude(claude_message("[1, 2]")))

    with pytest.raises(LLMError):
        provider.generate_json("SISTEMA", "lista", ITEM_SCHEMA)


def test_provider_from_settings_needs_the_key() -> None:
    with pytest.raises(LLMError):
        provider_from_settings(Settings(llm_provider="anthropic", anthropic_api_key=None))
    provider = provider_from_settings(
        Settings(llm_provider="anthropic", anthropic_api_key="k", anthropic_effort="medium")
    )
    assert isinstance(provider, AnthropicProvider)
    assert (provider.model, provider.effort) == ("claude-haiku-5-5", "medium")
