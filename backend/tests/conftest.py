"""Fixtures shared by every test."""

from __future__ import annotations

import os
from collections.abc import Iterator

import httpx
import pytest

from smart_basket.brands import default_cache as default_brand_cache
from smart_basket.llm.usage import NullUsageSink, set_usage_sink

#: What a test opens without naming a database is the disposable one, or none at all: the
#: default of the settings is `localhost:5432`, where the application's own data may be.
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://no-test-database@127.0.0.1:1/none"
)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """A request that would leave the machine fails its test: no suite calls a chain or a model.

    `pytest.fail` raises past the `except Exception` of the jobs that log a failure and go on.
    """

    def refuse(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        pytest.fail(f"a test tried to reach {request.url.host}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)


@pytest.fixture(autouse=True)
def _fresh_brand_cache() -> Iterator[None]:
    """Brands are cached per process: never let one test's database leak into the next."""
    default_brand_cache.reset()
    yield
    default_brand_cache.reset()


@pytest.fixture(autouse=True)
def _null_usage_sink() -> Iterator[None]:
    """Keep tests from writing token usage to the database; tests override this fixture."""
    previous = set_usage_sink(NullUsageSink())
    yield
    set_usage_sink(previous)
