"""Every model call reports its tokens to the usage sink (no database, no network)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import httpx
import pytest

from smart_basket.agent.actions import ActionKind, CandidateAction
from smart_basket.agent.observations import Observation, ObservationKind
from smart_basket.agent.policies import DeepSeekChatPolicy, GeminiChatPolicy
from smart_basket.agent.state import AgentState, LineState
from smart_basket.agent.watcher_agent import (
    WatcherObservation,
    WatcherObservationKind,
    WatcherSeverity,
    WatcherState,
    valid_watcher_actions,
)
from smart_basket.agent.watcher_policies import DeepSeekWatcherPolicy
from smart_basket.llm.base import LLMError, LLMQuotaError
from smart_basket.llm.deepseek import chat
from smart_basket.llm.embeddings import (
    GeminiEmbeddingProvider,
    GoEmbeddingProvider,
    OllamaEmbeddingProvider,
)
from smart_basket.llm.gemini import API as GEMINI_API
from smart_basket.llm.gemini import GeminiProvider
from smart_basket.llm.ollama import OllamaProvider
from smart_basket.llm.usage import (
    InMemoryUsageSink,
    current_component,
    set_usage_sink,
    usage_component,
)

DIMENSIONS = 768
Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def sink() -> Iterator[InMemoryUsageSink]:
    """Install an in-memory sink for the test and restore the previous one afterwards."""
    installed = InMemoryUsageSink()
    previous = set_usage_sink(installed)
    try:
        yield installed
    finally:
        set_usage_sink(previous)


def _client(handler: Handler, *, base_url: str = "") -> httpx.Client:
    return httpx.Client(base_url=base_url, transport=httpx.MockTransport(handler))


def _json_body(request: httpx.Request) -> dict[str, Any]:
    body = json.loads(request.content)
    assert isinstance(body, dict)
    return body


# --- DeepSeek --------------------------------------------------------------------------------


def test_deepseek_records_cache_and_reasoning_tokens(sink: InMemoryUsageSink) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"action_key": "cambiar_modo"}'}}],
                "usage": {
                    "prompt_tokens": 120,
                    "prompt_cache_hit_tokens": 80,
                    "completion_tokens": 30,
                    "completion_tokens_details": {"reasoning_tokens": 10},
                },
            },
        )

    chat(_client(handler), "test-key", "deepseek-flash", [{"role": "user", "content": "x"}])

    (usage,) = sink.records
    assert usage.provider == "deepseek"
    assert usage.model == "deepseek-flash"
    assert usage.input_tokens == 120
    assert usage.cached_input_tokens == 80
    assert usage.output_tokens == 20  # completion minus reasoning
    assert usage.thinking_tokens == 10
    assert usage.error is None


@pytest.mark.parametrize("status", [500, 402])
def test_deepseek_failures_record_the_error_without_the_key(
    sink: InMemoryUsageSink, status: int
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text="upstream said no")

    with pytest.raises(LLMError):
        chat(_client(handler), "top-secret", "deepseek-flash", [{"role": "user", "content": "x"}])

    (usage,) = sink.records
    assert usage.error is not None
    assert f"HTTP {status}" in usage.error
    assert "top-secret" not in usage.error


# --- Gemini provider -------------------------------------------------------------------------


def _gemini_provider(handler: Handler, **kwargs: Any) -> GeminiProvider:
    return GeminiProvider(
        "test-key", "gemini-3.5-flash-lite", client=_client(handler, base_url=GEMINI_API), **kwargs
    )


def _gemini_text_body(text: str) -> dict[str, Any]:
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


def test_gemini_provider_records_usage_metadata(sink: InMemoryUsageSink) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = _gemini_text_body("hola")
        body["usageMetadata"] = {
            "promptTokenCount": 100,
            "cachedContentTokenCount": 40,
            "candidatesTokenCount": 12,
            "thoughtsTokenCount": 3,
        }
        return httpx.Response(200, json=body)

    assert _gemini_provider(handler).generate_text("explica") == "hola"

    (usage,) = sink.records
    assert usage.provider == "gemini"
    assert usage.input_tokens == 100
    assert usage.cached_input_tokens == 40
    assert usage.output_tokens == 12
    assert usage.thinking_tokens == 3


def test_gemini_default_request_omits_thinking_and_output_cap() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_gemini_text_body("ok"))

    _gemini_provider(handler).generate_text("explica")

    config = _json_body(requests[0])["generationConfig"]
    assert "thinkingConfig" not in config
    assert "maxOutputTokens" not in config


def test_gemini_request_carries_the_configured_limits() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_gemini_text_body("ok"))

    _gemini_provider(handler, thinking_level="low", max_output_tokens=256).generate_text("explica")

    config = _json_body(requests[0])["generationConfig"]
    assert config["thinkingConfig"] == {"thinkingLevel": "low"}
    assert config["maxOutputTokens"] == 256


# --- Ollama ----------------------------------------------------------------------------------


def test_ollama_provider_records_prompt_and_eval_counts(sink: InMemoryUsageSink) -> None:
    provider = OllamaProvider(
        "http://ollama.test",
        "qwen3.5:0.8b",
        client=_client(
            lambda request: httpx.Response(
                200,
                json={
                    "message": {"content": "hola"},
                    "prompt_eval_count": 9,
                    "eval_count": 4,
                },
            ),
            base_url="http://ollama.test",
        ),
    )

    assert provider.generate_text("explica") == "hola"

    (usage,) = sink.records
    assert usage.provider == "ollama"
    assert usage.input_tokens == 9
    assert usage.output_tokens == 4


# --- embeddings ------------------------------------------------------------------------------


def _vector(seed: float = 0.0) -> list[float]:
    return [seed] * DIMENSIONS


def test_gemini_embeddings_record_one_row_per_batch(sink: InMemoryUsageSink) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={"embeddings": [{"values": _vector(i)} for i in range(len(body["requests"]))]},
        )

    provider = GeminiEmbeddingProvider(
        "test-key",
        "gemini-embedding-001",
        dimensions=DIMENSIONS,
        client=_client(handler),
        retry_delays=(0.0,),
    )
    provider.embed([f"item {i}" for i in range(250)])

    assert len(sink.records) == 3
    assert all(usage.batch for usage in sink.records)
    assert all(usage.component == "embeddings" for usage in sink.records)
    assert all(usage.provider == "gemini" for usage in sink.records)


def test_go_embeddings_record_the_prompt_tokens(sink: InMemoryUsageSink) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        inputs = len(body["input"])
        return httpx.Response(
            200,
            json={
                "data": [{"index": i, "embedding": _vector(i)} for i in range(inputs)],
                "usage": {"prompt_tokens": inputs, "total_tokens": inputs},
            },
        )

    provider = GoEmbeddingProvider(
        "test-key",
        "text-embedding-3-small",
        dimensions=DIMENSIONS,
        client=_client(handler),
        retry_delays=(0.0,),
    )
    provider.embed([f"item {i}" for i in range(250)])

    assert [usage.input_tokens for usage in sink.records] == [100, 100, 50]
    assert all(usage.provider == "opencode_go" for usage in sink.records)
    assert all(usage.batch for usage in sink.records)
    assert provider.last_prompt_tokens == 250


def test_ollama_embeddings_record_one_batch(sink: InMemoryUsageSink) -> None:
    provider = OllamaEmbeddingProvider(
        "http://ollama.test",
        "nomic-embed-text",
        dimensions=DIMENSIONS,
        client=_client(
            lambda request: httpx.Response(200, json={"embeddings": [_vector(0.0), _vector(1.0)]})
        ),
    )
    provider.embed(["a", "b"])

    (usage,) = sink.records
    assert usage.provider == "ollama"
    assert usage.batch


# --- component, nesting and sink failures ----------------------------------------------------


def test_usage_component_nests_and_restores_the_parent() -> None:
    with usage_component("outer"):
        assert current_component() == "outer"
        with usage_component("inner"):
            assert current_component() == "inner"
        assert current_component() == "outer"
    assert current_component() == "unknown"


def test_a_failing_sink_does_not_break_the_call() -> None:
    class BoomSink:
        def record(self, usage: object) -> None:
            raise RuntimeError("sink down")

    previous = set_usage_sink(BoomSink())
    try:
        text = chat(
            _client(
                lambda request: httpx.Response(
                    200, json={"choices": [{"message": {"content": "hola"}}]}
                )
            ),
            "test-key",
            "deepseek-flash",
            [{"role": "user", "content": "x"}],
        )
    finally:
        set_usage_sink(previous)

    assert text == "hola"


# --- policies --------------------------------------------------------------------------------


def _state() -> AgentState:
    return AgentState(
        lines=(
            LineState(
                index=0,
                raw_text="leche entera",
                canonical_name="Leche entera",
                quantity=Decimal("1"),
                unit="l",
            ),
        ),
        mode="car",
        priority="time",
    )


def _observation() -> Observation:
    return Observation(kind=ObservationKind.SHOPPER_REQUEST, summary="pregunta")


def _candidates() -> tuple[CandidateAction, ...]:
    return (
        CandidateAction(
            key="cambiar_modo",
            kind=ActionKind.CAMBIAR_MODO,
            args={"mode": "walk"},
            label="Cambiar el modo",
        ),
    )


def test_deepseek_chat_policy_records_the_recommender_component(sink: InMemoryUsageSink) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"action_key": "cambiar_modo"}'}}]},
        )

    DeepSeekChatPolicy("test-key", client=_client(handler)).choose(
        _state(), _observation(), _candidates()
    )

    (usage,) = sink.records
    assert usage.component == "recommender"
    assert usage.provider == "deepseek"


def test_deepseek_watcher_policy_records_the_watcher_component(sink: InMemoryUsageSink) -> None:
    observation = WatcherObservation(
        kind=WatcherObservationKind.PRICE_SPIKE,
        summary="precio alto",
        chain_code="caprabo",
        severity=WatcherSeverity.MEDIUM,
        product_name="Aceite 1 l",
        canonical_name="Aceite",
        observed_value=Decimal("12.50"),
        baseline_value=Decimal("10.00"),
        delta_pct=Decimal("25.00"),
        details={},
    )
    candidates = valid_watcher_actions(WatcherState(), observation)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "action_key": "registrar_alerta",
                                    "confidence": 0.9,
                                    "rationale": "subida corroborada",
                                }
                            )
                        }
                    }
                ]
            },
        )

    DeepSeekWatcherPolicy("test-key", client=_client(handler)).choose(
        WatcherState(), observation, candidates
    )

    (usage,) = sink.records
    assert usage.component == "watcher"
    assert usage.provider == "deepseek"


def test_gemini_chat_policy_records_metadata_and_component(sink: InMemoryUsageSink) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = _gemini_text_body(json.dumps({"action_key": "cambiar_modo"}))
        body["usageMetadata"] = {
            "promptTokenCount": 50,
            "candidatesTokenCount": 5,
            "thoughtsTokenCount": 2,
        }
        return httpx.Response(200, json=body)

    GeminiChatPolicy("test-key", client=_client(handler)).choose(
        _state(), _observation(), _candidates()
    )

    (usage,) = sink.records
    assert usage.component == "recommender"
    assert usage.provider == "gemini"
    assert usage.input_tokens == 50
    assert usage.output_tokens == 5
    assert usage.thinking_tokens == 2


def test_gemini_chat_billing_429_raises_quota_error_with_one_request(
    sink: InMemoryUsageSink,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(429, text="billing hard limit reached")

    with pytest.raises(LLMQuotaError):
        GeminiChatPolicy("test-key", client=_client(handler)).choose(
            _state(), _observation(), _candidates()
        )

    assert len(requests) == 1
    (usage,) = sink.records
    assert usage.error is not None
