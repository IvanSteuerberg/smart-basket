"""The catalog reads carry a weak entity tag and a short lifetime; the rest does not."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from smart_basket.api import http_cache
from smart_basket.navigation.freshness import catalog_time


@pytest.mark.parametrize("path", ["/api/sections", "/api/categories", "/api/canonicals?q=leche"])
def test_catalog_reads_are_revalidated(client: TestClient, path: str, monkeypatch) -> None:
    monkeypatch.setattr(http_cache, "catalog_time", lambda: catalog_time().replace(hour=12))
    first = client.get(path)
    assert first.status_code == 200
    assert first.headers["cache-control"] == http_cache.CACHE_CONTROL
    etag = first.headers["etag"]
    assert etag.startswith('W/"')

    again = client.get(path, headers={"If-None-Match": f'"other", {etag}'})
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["etag"] == etag

    changed = client.get(path, headers={"If-None-Match": 'W/"other"'})
    assert changed.status_code == 200
    assert changed.content == first.content


@pytest.mark.parametrize("path", ["/api/health", "/api/sections/none", "/api/canonicals?size=0"])
def test_other_answers_are_not_cached(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert "etag" not in response.headers
    assert "cache-control" not in response.headers
