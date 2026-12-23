"""Fills the catalog caches when the API starts and again when the catalog changes.

The first listing of a family reads its rows and sorts the whole catalog, up to two seconds.
The requests go through the app itself: whatever an answer keeps is what gets warm. Shoppers
read the old entries while the new ones are made, so nobody waits for them.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import text

from smart_basket.config import get_settings
from smart_basket.db import session_scope
from smart_basket.navigation.freshness import refresh_now, refresh_started, watch

log = logging.getLogger(__name__)

#: How often the watcher asks whether the catalog changed: one small query.
CHECK_SECONDS = 60.0
#: A crawl changes the catalog for hours; it is refreshed this often until it settles.
BUSY_REFRESH_SECONDS = 900.0

_SORTS = ("popular", "unit_price", "price", "name")

#: Rows ever written to the tables a listing reads, from the statistics PostgreSQL already keeps,
#: and the day, because promotions start and end with it.
_CATALOG_STATE_SQL = text(
    """
    select current_date::text || ':' || coalesce(sum(n_tup_ins + n_tup_upd + n_tup_del), 0)
    from pg_stat_user_tables
    where relname in (
        'brand', 'canonical_category_link', 'canonical_product', 'category', 'chain',
        'chain_product', 'chain_product_zone', 'characteristic', 'characteristic_value',
        'price_current', 'product_characteristic', 'promotion', 'promotion_target',
        'promotion_zone', 'zone'
    )
    """
)


def catalog_state() -> str:
    """A text that changes when the catalog does."""
    with session_scope() as session:
        return str(session.execute(_CATALOG_STATE_SQL).scalar_one())


async def warm_catalog(app: FastAPI) -> int:
    """Ask for what the web opens first in every section and family; how many answered."""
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
        for sort in _SORTS:
            await read("/api/canonicals", sort=sort)
            await read("/api/products", sort=sort)
        for section in sections["sections"]:
            for family in await read("/api/families", section=section["key"]):
                await read("/api/canonicals", family=family["key"])
                await read(f"/api/families/{family['key']}")
    return answered


def refresh_catalog(app: FastAPI) -> int:
    """Replace every entry the warm-up reaches, and drop the answers made with the old ones."""
    token = refresh_started.set(refresh_now())
    try:
        answered = asyncio.run(warm_catalog(app))
    finally:
        refresh_started.reset(token)
    watch.generation += 1
    watch.active = True
    return answered


class CatalogWatcher:
    """Refreshes when the state changed and has settled, or has been changing for a while."""

    def __init__(
        self,
        refresh: Callable[[], int],
        state: Callable[[], str] = catalog_state,
        clock: Callable[[], float] = refresh_now,
    ) -> None:
        self._refresh = refresh
        self._state = state
        self._clock = clock
        self._warmed: str | None = None
        self._seen: str | None = None
        self._warmed_at = 0.0

    def check(self) -> bool:
        """One look at the catalog; whether it was refreshed."""
        state = self._state()
        settled = state == self._seen
        self._seen = state
        if state == self._warmed:
            return False
        busy_for = self._clock() - self._warmed_at
        if self._warmed is not None and not settled and busy_for < BUSY_REFRESH_SECONDS:
            return False
        answered = self._refresh()
        self._warmed, self._warmed_at = state, self._clock()
        log.info("catalog in memory: %d answers ready", answered)
        return True


def _watch(app: FastAPI, stop: threading.Event) -> None:
    watcher = CatalogWatcher(lambda: refresh_catalog(app))
    while not stop.is_set():
        try:
            watcher.check()
        except Exception:
            # Without a watcher the entries go back to expiring by themselves.
            watch.active = False
            log.warning("catalog not refreshed; trying again later", exc_info=True)
        stop.wait(CHECK_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    stop = threading.Event()
    if get_settings().warm_catalog:
        # Its own thread: the API answers from the first moment.
        threading.Thread(target=_watch, args=(app, stop), name="catalog-watch", daemon=True).start()
    yield
    stop.set()
    watch.active = False
