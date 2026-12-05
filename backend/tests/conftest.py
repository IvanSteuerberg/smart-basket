"""Fixtures shared by every test."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from smart_basket.brands import default_cache as default_brand_cache
from smart_basket.llm.usage import NullUsageSink, set_usage_sink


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
