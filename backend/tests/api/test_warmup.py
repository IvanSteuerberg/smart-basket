"""The caches the API fills when it starts."""

from __future__ import annotations

import asyncio
import os
import threading
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, text

from smart_basket.api import http_cache, warmup
from smart_basket.api.kept_answers import KeptAnswers
from smart_basket.api.warmup import (
    BUSY_REFRESH_SECONDS,
    CatalogWatcher,
    catalog_state,
    prefill_catalog,
    refresh_catalog,
    warm_catalog,
)
from smart_basket.navigation.freshness import catalog_time, refresh_now, watch
from smart_basket.navigation.service import KeyedCache
from tests.api.conftest import forget_category_caches
from tests.api.test_catalog_filters import seed_filter_catalog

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
    expected = 3 + 2 * 4 + len(sections) + 2 * len(families)
    assert asyncio.run(warm_catalog(client.app)) == expected


@pytest.fixture
def watched():
    yield
    watch.active = False
    watch.refreshed_from = float("-inf")


def test_a_kept_answer_is_sent_again_until_the_catalog_is_refreshed(client, watched):
    refresh_catalog(client.app)
    first = client.get("/api/sections")
    again = client.get("/api/sections")
    assert again.content == first.content
    assert again.headers["etag"] == first.headers["etag"]
    seen = client.get("/api/sections", headers={"If-None-Match": first.headers["etag"]})
    assert seen.status_code == 304
    generation = watch.generation
    refresh_catalog(client.app)
    assert watch.generation == generation + 1
    assert client.get("/api/sections").status_code == 200


def test_a_catalog_day_expires_kept_and_in_memory_answers(client, watched, monkeypatch):
    now = [catalog_time().replace(hour=23, minute=57, second=59, microsecond=0)]
    monkeypatch.setattr(http_cache, "catalog_time", lambda: now[0])
    monkeypatch.setattr(watch, "_day", now[0].date())
    monkeypatch.setattr(watch, "day_started", float("-inf"))
    monkeypatch.setattr(watch, "generation", watch.generation)
    watch.active = True
    cache: KeyedCache[int] = KeyedCache(600)
    assert cache.cached(1, lambda: 1) == 1
    first = client.get("/api/sections")
    assert first.headers["cache-control"] == http_cache.CACHE_CONTROL
    generation = watch.generation
    now[0] += timedelta(seconds=1)
    seen = client.get("/api/sections", headers={"If-None-Match": first.headers["etag"]})
    assert seen.status_code == 304
    assert seen.headers["cache-control"] == "private, no-cache"
    now[0] += timedelta(minutes=2)
    assert client.get("/api/sections").status_code == 200
    assert watch.generation == generation + 1
    assert cache.cached(1, lambda: 2) == 2


def test_slow_catalog_query_does_not_prime_tomorrows_http_cache(client, watched, monkeypatch):
    start = catalog_time().replace(hour=23, minute=59, second=59)
    end = start + timedelta(seconds=2)
    times = iter([start, end])
    monkeypatch.setattr(http_cache, "catalog_time", lambda: next(times, end))
    monkeypatch.setattr(watch, "_day", start.date())
    monkeypatch.setattr(watch, "day_started", float("-inf"))
    monkeypatch.setattr(watch, "generation", watch.generation)
    watch.active = True
    response = client.get("/api/sections")
    assert response.headers["cache-control"] == "private, no-store"
    assert client.app.state.answers.get(("/api/sections", b""), watch.generation) is None
    assert client.get("/api/sections").headers["cache-control"] == http_cache.CACHE_CONTROL


def test_an_entry_does_not_expire_while_the_catalog_is_watched(watched):
    now = [0.0]
    cache: KeyedCache[int] = KeyedCache(10.0, clock=lambda: now[0])
    assert cache.cached(1, lambda: 1) == 1
    now[0] = 100.0
    watch.active = True
    assert cache.cached(1, lambda: 2) == 1
    watch.active = False
    assert cache.cached(1, lambda: 2) == 2


def test_the_watcher_waits_for_a_crawl_to_settle():
    now, state, refreshed = [0.0], ["a"], []
    watcher = CatalogWatcher(
        lambda: refreshed.append(state[0]) or 1, state=lambda: state[0], clock=lambda: now[0]
    )
    assert watcher.check()
    assert not watcher.check()
    state[0] = "b"
    assert not watcher.check()  # It has just changed: it may still be changing.
    assert watcher.check()
    for tick in range(3):
        state[0] = f"c{tick}"
        assert not watcher.check()
    now[0] = BUSY_REFRESH_SECONDS + 1
    state[0] = "c9"
    assert watcher.check()
    assert refreshed == ["a", "b", "c9"]


def test_new_catalog_day_refreshes_immediately():
    state = ["2026-12-27:1"]
    watcher = CatalogWatcher(lambda: 1, state=lambda: state[0])
    assert watcher.check()
    state[0] = "2026-12-27:2"
    assert not watcher.check()
    state[0] = "2026-12-28:3"
    assert watcher.check()
    assert not watcher.check()


def test_the_state_of_the_catalog_starts_with_the_day(client):
    assert catalog_state()[4] == "-"


def test_the_listings_one_tap_away_are_made_before_anybody_asks(client, session, watched):
    seed_filter_catalog(session)
    forget_category_caches()
    refresh_catalog(client.app)
    made = asyncio.run(prefill_catalog(client.app, threading.Event()))
    stopped = threading.Event()
    stopped.set()
    # Told to stop, it leaves before the families.
    assert 3 < asyncio.run(prefill_catalog(client.app, stopped)) < made


def test_a_restarted_api_opens_with_the_answers_it_had(client, session, watched, tmp_path):
    seed_filter_catalog(session)
    forget_category_caches()
    refresh_catalog(client.app)
    made = client.get("/api/sections")
    path = tmp_path / "answers.jsonl.gz"
    assert client.app.state.answers.save(path, watch.generation, "shop", "monday:1") >= 1

    restarted = KeptAnswers()
    assert restarted.restore(path, 5, "another") is None
    assert restarted.restore(path, 5, "shop", day=catalog_time().date()) is None
    assert len(restarted) == 0
    assert restarted.restore(path, 5, "shop") == "monday:1"
    kept = restarted.get(("/api/sections", b""), 5)
    assert kept is not None
    assert (kept.body, kept.etag) == (made.content, made.headers["etag"])


def test_a_broken_copy_of_the_answers_is_ignored(tmp_path):
    path = tmp_path / "answers.jsonl.gz"
    path.write_bytes(b"half a file")
    assert KeptAnswers().restore(path, 0, "shop") is None


def test_the_same_catalog_keeps_the_answers_of_the_last_run(client, watched):
    generation = watch.generation
    refresh_catalog(client.app, unchanged=True)
    assert watch.generation == generation


class _Looks:
    """Stands in for the stop event of the watcher: it stops after some looks at the catalog."""

    def __init__(self, looks: int) -> None:
        self.left = looks

    def is_set(self) -> bool:
        return self.left == 0

    def wait(self, _seconds: float) -> None:
        self.left -= 1


@pytest.fixture
def quick_watch(client, watched, monkeypatch, tmp_path):
    """The watcher over a catalog that does not change, without reading it."""

    def refresh(_app, _unchanged=False) -> int:
        watch.active = True
        return 1

    async def prefill(_app, _stop) -> int:
        return 1

    monkeypatch.setattr(warmup, "refresh_catalog", refresh)
    monkeypatch.setattr(warmup, "prefill_catalog", prefill)
    monkeypatch.setattr(warmup, "answers_file", lambda: tmp_path / "answers.jsonl.gz")
    monkeypatch.setattr(CatalogWatcher.__init__, "__defaults__", (lambda: "monday:1", refresh_now))
    return client.app


def test_the_watch_prepares_the_list_indexes_once_even_without_a_model(quick_watch, monkeypatch):
    built = []
    for name in ("preprocessor_for", "shelf_words_for", "brands_for", "shelf_reader"):
        monkeypatch.setattr(warmup, name, lambda session, name=name: built.append(name))
    warmup._watch(quick_watch, _Looks(2))
    assert sorted(built) == ["brands_for", "preprocessor_for", "shelf_reader", "shelf_words_for"]


def test_a_copy_that_cannot_be_written_does_not_stop_the_watch(quick_watch, monkeypatch, tmp_path):
    (tmp_path / "file").write_text("", encoding="utf-8")
    monkeypatch.setattr(warmup, "answers_file", lambda: tmp_path / "file" / "answers.jsonl.gz")
    warmup._watch(quick_watch, _Looks(1))
    # The catalog is in memory and it is watched: only its copy on disk is missing.
    assert watch.active


def test_the_watch_goes_on_after_the_database_was_away_for_a_moment(quick_watch, monkeypatch):
    looks = iter(["monday:1", ConnectionError("restarting"), "monday:1"])

    def state() -> str:
        look = next(looks)
        if isinstance(look, Exception):
            assert watch.active
            raise look
        return look

    monkeypatch.setattr(CatalogWatcher.__init__, "__defaults__", (state, refresh_now))
    warmup._watch(quick_watch, _Looks(3))
    assert watch.active


def test_a_refresh_leaves_nothing_of_the_old_catalog(client, session, watched):
    catalog = seed_filter_catalog(session)
    forget_category_caches()
    refresh_catalog(client.app)

    def bonito() -> int:
        return client.get("/api/canonicals", params={"category": "bonito"}).json()["total"]

    assert bonito() == 0
    session.execute(
        text(
            "insert into canonical_category_link (canonical_id, category_id, accepted, source)"
            " select :canonical, id, true, 'llm' from category where key = 'bonito'"
        ),
        {"canonical": catalog.canonicals["atun"]},
    )
    assert bonito() == 0  # Still the answer of before, until the watcher refreshes.

    refresh_catalog(client.app)

    assert bonito() == 1


@pytest.mark.parametrize(
    "insert",
    [
        # The chains the web lists and the zone each one shows its prices of.
        "insert into store (chain_id, zone_id, name, geom) "
        "values (1, 1, 'Nueva', st_setsrid(st_makepoint(-5.57, 42.6), 4326)::geography)",
        # The leaf of a product without a canonical.
        "insert into chain_category (chain_id, code, name) values (1, 'W-1', 'Nueva')",
        # «Compra ya» on the page of a product.
        "insert into offer_end_forecast (chain_product_id, zone_id, ends_on, made_on, price) "
        "values (1, 1, '2026-12-01', '2026-11-20', 1)",
    ],
    ids=["store", "chain_category", "offer_end_forecast"],
)
def test_what_a_kept_answer_shows_is_watched(client, insert):
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    with engine.connect() as connection:

        def state() -> str:
            connection.execute(text("select pg_stat_force_next_flush()"))
            connection.commit()
            return str(connection.execute(warmup._CATALOG_STATE_SQL).scalar_one())

        before = state()
        # PostgreSQL counts the rows of a transaction that is undone too.
        connection.execute(text("set local session_replication_role = replica"))
        connection.execute(text(insert))
        connection.rollback()
        assert state() != before
    engine.dispose()
