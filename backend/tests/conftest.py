"""Fixtures shared by every test."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from smart_basket.brands import default_cache as default_brand_cache


@pytest.fixture(autouse=True)
def _fresh_brand_cache() -> Iterator[None]:
    """Brands are cached per process: never let one test's database leak into the next."""
    default_brand_cache.reset()
    yield
    default_brand_cache.reset()
