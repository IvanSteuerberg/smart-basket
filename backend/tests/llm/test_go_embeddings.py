"""OpenCode Go embeddings against `httpx.MockTransport` (never the real network)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from smart_basket.config import Settings
from smart_basket.llm.base import LLMError, LLMQuotaError
from smart_basket.llm.embeddings import GoEmbeddingProvider, embedding_provider_from_settings

DIMENSIONS = 768
URL = "https://opencode.ai/inference/go/openai/v1/embeddings"


def _vector(seed: float = 0.0) -> list[float]:
    return [seed] * DIMENSIONS


def _go(
    handler: Any,
    api_key: str = "secret",
    retry_delays: tuple[float, ...] = (0.0,),
) -> GoEmbeddingProvider:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return GoEmbeddingProvider(
        api_key=api_key,
        model="text-embedding-3-small",
        dimensions=DIMENSIONS,
        client=client,
        retry_delays=retry_delays,
    )


def _ok(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    data = [{"index": i, "embedding": _vector(float(i))} for i in range(len(body["input"]))]
    return httpx.Response(
        200,
        json={"data": data, "usage": {"prompt_tokens": len(body["input"]), "total_tokens": 3}},
    )


def test_go_posts_body_headers_and_dimensions():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok(request)

    vectors = _go(handler, api_key="top-secret").embed(["Leche entera", "Yogur natural"])

    assert len(vectors) == 2
    assert all(len(vector) == DIMENSIONS for vector in vectors)

    request = seen[0]
    assert str(request.url) == URL
    assert request.headers["Authorization"] == "Bearer top-secret"
    assert request.headers["User-Agent"] == "smart-basket/0.1"
    body = json.loads(request.content)
    assert body["model"] == "text-embedding-3-small"
    assert body["input"] == ["Leche entera", "Yogur natural"]
    assert body["dimensions"] == DIMENSIONS


def test_go_batches_in_chunks_of_100():
    batch_sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        batch_sizes.append(len(body["input"]))
        return _ok(request)

    vectors = _go(handler).embed([f"item {i}" for i in range(250)])

    assert len(vectors) == 250
    assert batch_sizes == [100, 100, 50]


def test_go_empty_input_skips_http():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no HTTP call expected")

    assert _go(handler).embed([]) == []


def test_go_orders_vectors_by_response_index():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 2, "embedding": _vector(2.0)},
                    {"index": 0, "embedding": _vector(0.0)},
                    {"index": 1, "embedding": _vector(1.0)},
                ],
                "usage": {"prompt_tokens": 3, "total_tokens": 3},
            },
        )

    vectors = _go(handler).embed(["a", "b", "c"])

    assert [vector[0] for vector in vectors] == [0.0, 1.0, 2.0]


def test_go_records_last_prompt_tokens():
    provider = _go(_ok)

    provider.embed(["a", "b"])

    assert provider.last_prompt_tokens == 2


def test_go_rejects_wrong_dimensions():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.0] * 3}]})

    with pytest.raises(LLMError, match="unexpected size"):
        _go(handler).embed(["x"])


def test_go_rejects_wrong_embedding_count():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": _vector()}]})

    with pytest.raises(LLMError, match="unexpected size"):
        _go(handler).embed(["a", "b"])


def test_go_retries_a_plain_429_then_succeeds():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return _ok(request)

    vectors = _go(handler, retry_delays=(0.0,)).embed(["x"])

    assert len(vectors) == 1
    assert len(requests) == 2


def test_go_raises_quota_error_on_monthly_429_without_retrying():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(429, json={"error": {"message": "monthly limit reached"}})

    with pytest.raises(LLMQuotaError):
        _go(handler).embed(["x"])
    assert len(requests) == 1


def test_go_raises_quota_error_on_402_without_retrying():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(402, text="payment required")

    with pytest.raises(LLMQuotaError):
        _go(handler).embed(["x"])
    assert len(requests) == 1


def test_go_raises_llm_error_on_http_failure_without_leaking_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    with pytest.raises(LLMError) as excinfo:
        _go(handler, api_key="top-secret").embed(["x"])
    assert "top-secret" not in str(excinfo.value)


def test_provider_from_settings_builds_go_with_key():
    settings = Settings(
        embedding_provider="opencode_go",
        embedding_model="text-embedding-3-small",
        opencode_go_key="go-key",
    )

    provider = embedding_provider_from_settings(settings)

    assert isinstance(provider, GoEmbeddingProvider)
    assert provider.model == "text-embedding-3-small"
    assert provider.dimensions == 768


def test_provider_from_settings_requires_opencode_go_key():
    settings = Settings(embedding_provider="opencode_go", opencode_go_key=None)

    with pytest.raises(LLMError, match="OPENCODE_GO_KEY"):
        embedding_provider_from_settings(settings)
