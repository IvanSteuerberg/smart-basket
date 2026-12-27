"""The cached order of the listings without search or product filters (iteration 21)."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.api.canonicals import default_catalog_order_cache
from smart_basket.api.products import CatalogOrderCache, default_product_order_cache
from tests.api.conftest import FakeClock
from tests.api.test_products import Catalog, _canonical, _chain_category, _product, seed_catalog

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


@pytest.fixture
def catalog(session: Session) -> Catalog:
    return seed_catalog(session)


def _add_cheap_banana(session: Session) -> int:
    """A new canonical with one product, cheaper than every product of the seeded catalog."""
    chain_id = session.execute(text("select id from chain where code = 'mercadona'")).scalar_one()
    zone_id = session.execute(
        text("select id from zone where chain_id = :chain and kind = 'warehouse' order by id"),
        {"chain": chain_id},
    ).scalar()
    canonical_id = _canonical(session, "platano", "Plátano macho")
    product_id = _product(
        session,
        chain_id=chain_id,
        chain_category_id=_chain_category(session, chain_id, "T-PLATANO-MACHO", "platano"),
        zone_id=zone_id,
        sku="platano-macho",
        name="Plátano macho",
        price="0.10",
        canonical_id=canonical_id,
    )
    session.flush()
    return product_id


def _listing(client, path: str, **params) -> tuple[list[str], int]:
    response = client.get(path, params={"size": 60, **params})
    assert response.status_code == 200, response.text
    body = response.json()
    return [item["name"] for item in body["items"]], body["total"]


def test_order_cache_slices_one_load_until_its_ttl():
    clock = FakeClock()
    cache = CatalogOrderCache(ttl_seconds=60.0, clock=clock)
    listings = [[(5, 1, False), (3, 2, False), (8, 1, False), (2, 3, False)], [(9, 1, False)]]
    loads: list[str] = []

    def load():
        loads.append("load")
        return listings[len(loads) - 1]

    assert cache.page("name", load, None, 0, 3) == ([5, 3, 8], 4)
    assert cache.page("name", load, None, 3, 3) == ([2], 4)
    assert cache.page("name", load, None, 6, 3) == ([], 4)
    # A section keeps the rows of its categories, in the same order.
    assert cache.page("name", load, {1, 3}, 0, 2) == ([5, 8], 3)
    assert cache.page("name", load, {1, 3}, 2, 2) == ([2], 3)
    assert cache.page("name", load, set(), 0, 2) == ([], 0)
    clock.sleep(59.0)
    assert cache.page("name", load, None, 0, 3) == ([5, 3, 8], 4)
    assert len(loads) == 1

    clock.sleep(2.0)
    assert cache.page("name", load, None, 0, 3) == ([9], 1)
    assert len(loads) == 2


def test_order_cache_keeps_one_order_per_sort_and_forgets_them_on_reset():
    cache = CatalogOrderCache(ttl_seconds=60.0, clock=FakeClock())
    assert cache.page("name", lambda: [(1, 1, False), (2, 1, True)], None, 0, 5) == ([1, 2], 2)
    assert cache.page("price", lambda: [(2, 1, True), (1, 1, False)], None, 0, 5) == ([2, 1], 2)
    assert cache.page("name", lambda: [], None, 0, 5) == ([1, 2], 2)
    cache.reset()
    assert cache.page("name", lambda: [], None, 0, 5) == ([], 0)


def test_order_cache_lists_the_unit_most_of_the_page_is_priced_in_first():
    cache = CatalogOrderCache(ttl_seconds=60.0, clock=FakeClock())
    rows = [(1, 1, True), (2, 1, False), (3, 2, True), (4, 1, False), (5, 2, True)]
    assert cache.page("unit_price", lambda: rows, None, 0, 9)[0] == [1, 3, 5, 2, 4]
    # Every listing decides with its own rows: this section is mostly weighed.
    assert cache.page("unit_price", lambda: rows, {1}, 0, 9)[0] == [2, 4, 1]
    # The other orders are not grouped.
    assert cache.page("name", lambda: rows, None, 0, 9)[0] == [1, 2, 3, 4, 5]


def test_unconfirmed_prices_do_not_vote_on_the_dominant_unit_or_displace_a_local_price():
    cache = CatalogOrderCache(ttl_seconds=60.0, clock=FakeClock())
    rows = [(1, 1, None), (2, 1, True), (3, 1, False), (4, 2, True), (5, 1, None)]
    assert cache.page("unit_price", lambda: rows, None, 0, 9) == ([2, 4, 3, 1, 5], 5)
    assert cache.page("unit_price", lambda: rows, {1}, 0, 9) == ([3, 2, 1, 5], 4)
    assert cache.page_for_ids("unit_price", lambda: rows, {1, 2, 5}, 1, 2) == ([1, 5], 3)


@pytest.mark.parametrize(
    ("path", "cache"),
    [
        ("/api/products", default_product_order_cache),
        ("/api/canonicals", default_catalog_order_cache),
    ],
)
@pytest.mark.parametrize("section", [None, "fruta_verdura"])
def test_plain_listing_reuses_the_order_until_the_cache_is_reset(
    client, session: Session, catalog: Catalog, path: str, cache: CatalogOrderCache, section
):
    params = {"sort": "price", **({"section": section} if section else {})}
    first = _listing(client, path, **params)
    assert "Plátano macho" not in first[0]

    _add_cheap_banana(session)

    # The order of a listing without search or product filters is reused for a minute...
    assert _listing(client, path, **params) == first
    # ...while a search or a product filter always reads the catalog.
    assert _listing(client, path, q="platano macho", **params) == (["Plátano macho"], 1)
    assert _listing(client, path, max_price="0.50", **params) == (["Plátano macho"], 1)

    cache.reset()
    names, total = _listing(client, path, **params)
    assert names == ["Plátano macho", *first[0]]
    assert total == first[1] + 1


@pytest.mark.parametrize("path", ["/api/products", "/api/canonicals"])
def test_a_row_gone_since_the_order_was_cached_is_left_out(
    client, session: Session, catalog: Catalog, path: str
):
    names, total = _listing(client, path, sort="name")
    assert "Yogur natural Pascual" in names or "Yogur natural" in names

    session.execute(
        text("update chain_product set is_active = false where id = :id"),
        {"id": catalog.products["yogur-1"]},
    )
    session.flush()

    # The rows of the page are read from the catalog: the product no longer listed is not
    # shown, and the total catches up when the cached order expires.
    gone = ("Yogur natural Pascual", "Yogur natural")
    after, stale_total = _listing(client, path, sort="name")
    assert after == [name for name in names if name not in gone]
    assert stale_total == total
