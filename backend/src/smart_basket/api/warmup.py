"""Fills the catalog caches when the API starts and again when the catalog changes.

The first listing of a family reads its rows and sorts the whole catalog, up to two seconds.
The requests go through the app itself: whatever an answer keeps is what gets warm. Shoppers
read the old entries while the new ones are made, so nobody waits for them.

Then it asks, one at a time and leaving room for the shoppers, for the listings one tap away
from any family, so that the first of them to filter by a supermarket finds the answer made.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import make_url, text
from sqlalchemy.orm import Session

from smart_basket.api.catalog import prefill_lists
from smart_basket.api.lexicon_cache import preprocessor_for, shelf_words_for
from smart_basket.api.reader import shelf_reader
from smart_basket.api.zones import CATALOG_DAY_SQL
from smart_basket.brands import brands_for
from smart_basket.config import get_settings
from smart_basket.db import session_scope
from smart_basket.navigation.freshness import catalog_time, refresh_now, refresh_started, watch

log = logging.getLogger(__name__)

#: How often the watcher asks whether the catalog changed: one small query.
CHECK_SECONDS = 60.0
#: A crawl changes the catalog for hours; it is refreshed this often until it settles.
BUSY_REFRESH_SECONDS = 900.0

_SORTS = ("popular", "unit_price", "price", "name")

#: Rows ever written to the tables a listing reads, from the statistics PostgreSQL already keeps,
#: and the day, because promotions start and end with it.
_CATALOG_STATE_SQL = text(
    f"""
    select {CATALOG_DAY_SQL}::text || ':' || coalesce(sum(n_tup_ins + n_tup_upd + n_tup_del), 0)
    from pg_stat_user_tables
    where relname in (
        'brand', 'canonical_category_link', 'canonical_product', 'category', 'chain',
        'chain_category', 'chain_product', 'chain_product_zone', 'characteristic',
        'characteristic_value', 'flyer', 'flyer_product',
        'offer_end_forecast', 'price_current', 'product_characteristic', 'promotion',
        'promotion_target', 'promotion_zone', 'store', 'zone'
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


#: What the web sends with every listing (`PAGE_SIZE` and the default sort of `router.ts`).
_WEB_PAGE = {"sort": "relevance", "size": "24"}
#: Values of a characteristic shown as buttons before «Ver más» (`VISIBLE_VALUES`).
_VISIBLE_VALUES = 12
_LISTING_SORTS = ("popular", "unit_price", "price", "name")

type _Query = tuple[str, dict[str, str]]


def _one_tap_away(
    scope: dict[str, str], chains: list[str], family: dict[str, Any] | None
) -> Iterator[_Query]:
    """The listing of a section or family and the ones a single tap opens from it."""

    def listing(**changes: str) -> _Query:
        return "/api/canonicals", {**scope, **_WEB_PAGE, "page": "1", **changes}

    yield listing()
    yield listing(page="2")
    if family is not None:
        for section in family["sections"]:
            yield listing(nav=section["key"])
        for facet in family["facets"]:
            for value in facet["values"][:_VISIBLE_VALUES]:
                yield listing(v=f"{facet['key']}:{value['key']}")
    for chain in chains:
        yield listing(chains=chain)
    yield listing(on_promo="true")
    for sort in _LISTING_SORTS:
        yield listing(sort=sort)


async def prefill_catalog(app: FastAPI, stop: threading.Event) -> int:
    """Make the answers one tap away from every section and family, and the common searches."""
    made = 0
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://warmup") as client:

        async def read(path: str, params: dict[str, str] | None = None) -> Any:
            nonlocal made
            started = time.monotonic()
            response = await client.get(path, params=params)
            response.raise_for_status()
            made += 1
            # As long resting as working: a shopper who arrives now is served first.
            await asyncio.sleep(time.monotonic() - started)
            return response.json()

        chains = [chain["code"] for chain in (await read("/api/chains"))["chains"]]
        families: list[str] = []
        for section in (await read("/api/sections"))["sections"]:
            key = section["key"]
            families += [family["key"] for family in await read("/api/families", {"section": key})]
            for path, params in _one_tap_away({"section": key}, chains, None):
                await read(path, params)
        for key in families:
            family = await read(f"/api/families/{key}")
            for path, params in _one_tap_away({"family": key}, chains, family):
                if stop.is_set():
                    return made
                await read(path, params)
        with session_scope() as session:
            made += prefill_lists(session)
        # The names of the articles are what people type.
        for section in (await read("/api/categories"))["sections"]:
            for group in section["children"]:
                for named in (group, *group["children"]):
                    if stop.is_set():
                        return made
                    if named["listed"]:
                        query = {"q": named["name"].lower(), **_WEB_PAGE, "page": "1"}
                        await read("/api/canonicals", query)
    return made


def refresh_catalog(app: FastAPI, unchanged: bool = False) -> int:
    """Replace every entry the warm-up reaches, and drop the answers made with the old ones.

    With `unchanged`, the answers brought from the last run are of this same catalog and stay.
    """
    started = refresh_now()
    token = refresh_started.set(started)
    try:
        answered = asyncio.run(warm_catalog(app))
    finally:
        refresh_started.reset(token)
    watch.refreshed_from = started
    if not unchanged:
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
        #: The state of the catalog at the last look.
        self.seen: str | None = None
        self._warmed_at = 0.0
        #: The last look found the catalog as the one before did.
        self.settled = False

    @property
    def current(self) -> bool:
        """What is in memory is the catalog of the last look."""
        return self._warmed is not None and self.seen == self._warmed

    def check(self) -> bool:
        """One look at the catalog; whether it was refreshed."""
        state = self._state()
        settled = self.seen is None or state == self.seen
        self.settled = settled
        self.seen = state
        if state == self._warmed:
            return False
        busy_for = self._clock() - self._warmed_at
        if (
            self._warmed is not None
            and not settled
            and busy_for < BUSY_REFRESH_SECONDS
            and (":" not in state or state.partition(":")[0] == self._warmed.partition(":")[0])
        ):
            return False
        answered = self._refresh()
        self._warmed, self._warmed_at = state, self._clock()
        log.info("catalog in memory: %d answers ready", answered)
        return True


def answers_file() -> Path:
    return get_settings().data_dir / "answers.jsonl.gz"


def _database() -> str:
    return make_url(get_settings().database_url).database or ""


def restore_answers(app: FastAPI) -> str | None:
    """Open with the answers of the last run, shown until the first refresh ends."""
    state: str | None = app.state.answers.restore(
        answers_file(), watch.generation, _database(), day=catalog_time().date()
    )
    if state is not None:
        watch.active = True
        log.info("answers of the last run: %d", len(app.state.answers))
    return state


def warm_list_reader(session: Session) -> None:
    """Build the indexes both the rules and the optional model need on the first list."""
    preprocessor_for(session)
    shelf_words_for(session)
    brands_for(session)
    shelf_reader(session)


def _watch(app: FastAPI, stop: threading.Event, restored: str | None = None) -> None:
    watcher: CatalogWatcher

    def refresh() -> int:
        nonlocal restored
        unchanged, restored = restored is not None and restored == watcher.seen, None
        return refresh_catalog(app, unchanged)

    watcher = CatalogWatcher(refresh)
    try:
        with session_scope() as session:
            warm_list_reader(session)
    except Exception:
        log.warning("the shelves will be read with the first list", exc_info=True)
    while not stop.is_set():
        refreshed = False
        try:
            refreshed = watcher.check()
            # A look that failed for a moment turned it off, and nothing changed meanwhile.
            watch.active = watch.active or watcher.current
        except Exception:
            # Without a watcher the entries go back to expiring by themselves.
            watch.active = False
            log.warning("catalog not refreshed; trying again later", exc_info=True)
        try:
            if refreshed and watcher.settled and watcher.seen is not None:
                made, state = asyncio.run(prefill_catalog(app, stop)), watcher.seen
                if not stop.is_set():
                    app.state.answers.save(answers_file(), watch.generation, _database(), state)
                log.info("catalog prefilled: %d", made)
        except Exception:
            log.warning("catalog not prefilled; the answers are made when asked", exc_info=True)
        stop.wait(CHECK_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    stop = threading.Event()
    if get_settings().warm_catalog:
        # Its own thread: the API answers from the first moment.
        restored = restore_answers(app)
        threading.Thread(
            target=_watch, args=(app, stop, restored), name="catalog-watch", daemon=True
        ).start()
    yield
    stop.set()
    watch.active = False
