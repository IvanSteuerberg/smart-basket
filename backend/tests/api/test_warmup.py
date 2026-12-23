"""The caches the API fills when it starts."""

from __future__ import annotations

import asyncio
import os

import pytest

from smart_basket.api.warmup import warm_catalog

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set"),
]


def test_the_warm_up_reads_every_section_the_web_opens(client):
    body = client.get("/api/sections").json()
    sections = [section["key"] for section in body["sections"]]
    families = [
        family["key"]
        for section in sections
        for family in client.get("/api/families", params={"section": section}).json()
    ]
    expected = 3 + len(sections) + 2 * len(families)
    assert asyncio.run(warm_catalog(client.app)) == expected
