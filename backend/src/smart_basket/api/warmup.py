"""Fills the catalog caches when the API starts, so the first shopper does not wait for them.

The first listing of a family reads its rows and sorts the whole catalog, up to two seconds.
The requests go through the app itself: whatever an answer keeps is what gets warm.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI

from smart_basket.config import get_settings

log = logging.getLogger(__name__)


async def warm_catalog(app: FastAPI) -> int:
    """Ask for the home, every section and every family once; how many answered."""
    answered = 0
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://warmup") as client:

        async def read(path: str, **params: str) -> Any:
            nonlocal answered
            response = await client.get(path, params=params)
            response.raise_for_status()
            answered += 1
            return response.json()

        sections = await read("/api/sections")
        await read("/api/categories")
        await read("/api/chains")
        for section in sections["sections"]:
            for family in await read("/api/families", section=section["key"]):
                await read("/api/canonicals", family=family["key"])
                await read(f"/api/families/{family['key']}")
    return answered


def _warm(app: FastAPI) -> None:
    try:
        log.info("catalog warm: %d answers ready", asyncio.run(warm_catalog(app)))
    except Exception:
        log.warning("catalog not warmed; the first requests fill it", exc_info=True)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    if get_settings().warm_catalog:
        # Its own thread: the API answers from the first moment.
        threading.Thread(target=_warm, args=(app,), name="warmup", daemon=True).start()
    yield
