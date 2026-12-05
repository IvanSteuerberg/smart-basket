"""Embedding providers for public catalog text (ADR 0022, iteration 14 task E2).

Public catalog text is embedded with Gemini (`gemini-embedding-001`, 768 dimensions), the
OpenAI-compatible embeddings endpoint of OpenCode Go, or a local Ollama instance. All return one
vector per input, in input order, and never receive private shopper data.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Sequence
from typing import Protocol

import httpx

from smart_basket.config import Settings
from smart_basket.llm.base import LLMError, LLMQuotaError, is_quota_429, is_rate_limit_text
from smart_basket.llm.usage import LlmUsage, record_usage, timed

API = "https://generativelanguage.googleapis.com/v1beta"
#: OpenAI-compatible inference base of OpenCode Go (decision 0026, plan I20 §3.8).
GO_API = "https://opencode.ai/inference/go/openai/v1"
#: Identifies this application to OpenCode Go, as the provider expects.
USER_AGENT = "smart-basket/0.1"
#: Gemini's batch endpoint accepts at most 100 requests per call.
BATCH_SIZE = 100
DEFAULT_RETRY_DELAYS = (5.0, 15.0, 30.0, 60.0)
#: Words in an error body that mean the account quota is exhausted, not a transient rate limit.
_QUOTA_MARKERS = ("monthly", "quota", "billing", "insufficient")

#: Embedding models OpenCode Go serves (checked on 2026-12-05).
GO_EMBEDDING_MODELS = frozenset(
    {"text-embedding-3-small", "gemini-embedding-2", "qwen3-embedding-8b"}
)


class EmbeddingProvider(Protocol):
    model: str
    dimensions: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One `dimensions`-long vector per text, in input order; raises LLMError otherwise."""
        ...


class GeminiEmbeddingProvider:
    name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str,
        dimensions: int = 768,
        timeout: float = 30.0,
        client: httpx.Client | None = None,
        retry_delays: tuple[float, ...] = DEFAULT_RETRY_DELAYS,
    ) -> None:
        self.model = model
        self.dimensions = dimensions
        self._api_key = api_key
        self._client = client or httpx.Client(timeout=timeout)
        self._retry_delays = retry_delays

    def _embed_batch(self, chunk: Sequence[str]) -> list[list[float]]:
        body = {
            "requests": [
                {
                    "model": f"models/{self.model}",
                    "content": {"parts": [{"text": text}]},
                    "outputDimensionality": self.dimensions,
                    "taskType": "SEMANTIC_SIMILARITY",
                }
                for text in chunk
            ]
        }
        url = f"{API}/models/{self.model}:batchEmbedContents"
        error: str | None = None
        with timed() as elapsed:
            try:
                response = self._post_with_retry(url, body)
                response.raise_for_status()
                vectors = [
                    [float(value) for value in embedding["values"]]
                    for embedding in response.json()["embeddings"]
                ]
                if len(vectors) != len(chunk) or any(len(v) != self.dimensions for v in vectors):
                    raise LLMError(
                        f"gemini returned {len(vectors)} embeddings of unexpected size "
                        f"(expected {len(chunk)} of {self.dimensions})"
                    )
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                error = type(exc).__name__
                raise LLMError(f"gemini embeddings request failed: {exc}") from exc
            except Exception as exc:
                error = type(exc).__name__
                raise
            finally:
                # `batchEmbedContents` bills per request and reports no token counts.
                record_usage(
                    LlmUsage(
                        component="embeddings",
                        provider="gemini",
                        model=self.model,
                        batch=True,
                        latency_ms=elapsed(),
                        error=error,
                    )
                )
        return vectors

    def _post_with_retry(self, url: str, body: dict[str, object]) -> httpx.Response:
        headers = {"x-goog-api-key": self._api_key}
        for attempt in range(len(self._retry_delays) + 1):
            response = self._client.post(url, json=body, headers=headers)
            if response.status_code == 403:
                raise LLMQuotaError("gemini embeddings refused: HTTP 403")
            if is_quota_429(response):
                raise LLMQuotaError("gemini embeddings quota exhausted (429)")
            if response.status_code != 429 or attempt >= len(self._retry_delays):
                return response
            delay = self._retry_delays[attempt]
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                with contextlib.suppress(ValueError):
                    delay = max(delay, float(retry_after))
            time.sleep(delay)
        return response  # pragma: no cover

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), BATCH_SIZE):
            vectors.extend(self._embed_batch(texts[start : start + BATCH_SIZE]))
        return vectors


class GoEmbeddingProvider:
    """Embeddings from OpenCode Go's OpenAI-compatible endpoint (decision 0026, I20 E5)."""

    name = "opencode_go"

    def __init__(
        self,
        api_key: str,
        model: str,
        dimensions: int = 768,
        timeout: float = 30.0,
        client: httpx.Client | None = None,
        retry_delays: tuple[float, ...] = DEFAULT_RETRY_DELAYS,
    ) -> None:
        self.model = model
        self.dimensions = dimensions
        self._api_key = api_key
        self._client = client or httpx.Client(timeout=timeout)
        self._retry_delays = retry_delays
        #: Prompt tokens reported by the batches of the last `embed` call.
        self.last_prompt_tokens = 0

    def _embed_batch(self, chunk: Sequence[str]) -> list[list[float]]:
        body = {"model": self.model, "input": list(chunk), "dimensions": self.dimensions}
        url = f"{GO_API}/embeddings"
        error: str | None = None
        input_tokens = 0
        with timed() as elapsed:
            try:
                response = self._post_with_retry(url, body)
                response.raise_for_status()
                payload = response.json()
                records = sorted(payload["data"], key=lambda item: item["index"])
                indices = [item["index"] for item in records]
                if len(indices) == len(chunk) and indices != list(range(len(chunk))):
                    raise ValueError("embedding indices do not match the inputs")
                vectors = [[float(value) for value in item["embedding"]] for item in records]
                usage = payload.get("usage") or {}
                input_tokens = int(usage.get("prompt_tokens", 0))
                self.last_prompt_tokens += input_tokens
                if len(vectors) != len(chunk) or any(
                    len(vector) != self.dimensions for vector in vectors
                ):
                    raise LLMError(
                        f"opencode go returned {len(vectors)} embeddings of unexpected size "
                        f"(expected {len(chunk)} of {self.dimensions})"
                    )
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                error = type(exc).__name__
                raise LLMError(f"opencode go embeddings request failed: {exc}") from exc
            except Exception as exc:
                error = type(exc).__name__
                raise
            finally:
                record_usage(
                    LlmUsage(
                        component="embeddings",
                        provider="opencode_go",
                        model=self.model,
                        input_tokens=input_tokens,
                        batch=True,
                        latency_ms=elapsed(),
                        error=error,
                    )
                )
        return vectors

    def _post_with_retry(self, url: str, body: dict[str, object]) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._api_key}", "User-Agent": USER_AGENT}
        for attempt in range(len(self._retry_delays) + 1):
            response = self._client.post(url, json=body, headers=headers)
            if response.status_code in (402, 403):
                raise LLMQuotaError(f"opencode go embeddings refused: HTTP {response.status_code}")
            if response.status_code == 429:
                text = response.text.lower()
                if not is_rate_limit_text(text) and any(
                    marker in text for marker in _QUOTA_MARKERS
                ):
                    raise LLMQuotaError("opencode go embeddings quota exhausted (429)")
            if response.status_code != 429 or attempt >= len(self._retry_delays):
                return response
            delay = self._retry_delays[attempt]
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                with contextlib.suppress(ValueError):
                    delay = max(delay, float(retry_after))
            time.sleep(delay)
        return response  # pragma: no cover

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.last_prompt_tokens = 0
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), BATCH_SIZE):
            vectors.extend(self._embed_batch(texts[start : start + BATCH_SIZE]))
        return vectors


class OllamaEmbeddingProvider:
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        model: str,
        dimensions: int = 768,
        timeout: float = 30.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.model = model
        self.dimensions = dimensions
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=timeout)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        error: str | None = None
        with timed() as elapsed:
            try:
                response = self._client.post(
                    f"{self._base_url}/api/embed",
                    json={"model": self.model, "input": list(texts)},
                )
                response.raise_for_status()
                vectors = [
                    [float(value) for value in vector] for vector in response.json()["embeddings"]
                ]
                if len(vectors) != len(texts) or (
                    self.dimensions > 0
                    and any(len(vector) != self.dimensions for vector in vectors)
                ):
                    raise LLMError(
                        f"ollama returned {len(vectors)} embeddings of unexpected size "
                        f"(expected {len(texts)} of {self.dimensions})"
                    )
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                error = type(exc).__name__
                raise LLMError(f"ollama embeddings request failed: {exc}") from exc
            except Exception as exc:
                error = type(exc).__name__
                raise
            finally:
                record_usage(
                    LlmUsage(
                        component="embeddings",
                        provider="ollama",
                        model=self.model,
                        batch=True,
                        latency_ms=elapsed(),
                        error=error,
                    )
                )
        return vectors


def embedding_provider_from_settings(
    settings: Settings, *, client: httpx.Client | None = None
) -> EmbeddingProvider:
    """The configured embedding provider; raises LLMError if it cannot be built."""
    if settings.embedding_provider == "ollama":
        return OllamaEmbeddingProvider(
            settings.ollama_url,
            settings.embedding_model,
            dimensions=settings.embedding_dimensions,
            timeout=settings.llm_timeout_seconds,
            client=client,
        )
    if settings.embedding_provider == "gemini":
        if not settings.gemini_api_key:
            raise LLMError("EMBEDDING_PROVIDER=gemini needs GEMINI_API_KEY")
        return GeminiEmbeddingProvider(
            settings.gemini_api_key,
            settings.embedding_model,
            dimensions=settings.embedding_dimensions,
            timeout=settings.llm_timeout_seconds,
            client=client,
        )
    if settings.embedding_provider == "opencode_go":
        if not settings.opencode_go_key:
            raise LLMError("EMBEDDING_PROVIDER=opencode_go needs OPENCODE_GO_KEY")
        if settings.embedding_model not in GO_EMBEDDING_MODELS:
            raise LLMError(
                f"EMBEDDING_MODEL={settings.embedding_model} is not served by OpenCode Go; "
                f"use one of {', '.join(sorted(GO_EMBEDDING_MODELS))}"
            )
        return GoEmbeddingProvider(
            settings.opencode_go_key,
            settings.embedding_model,
            dimensions=settings.embedding_dimensions,
            timeout=settings.llm_timeout_seconds,
            client=client,
        )
    raise LLMError(f"unknown embedding provider: {settings.embedding_provider}")
