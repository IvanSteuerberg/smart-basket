"""Persistence of catalog runs against a real PostgreSQL, per the criteria of task E3.

Skipped unless TEST_DATABASE_URL points at a disposable database (CI sets it). The chain and the
warehouse zone are seeded with plain SQL, the way `smart-basket-seed` will.
"""

import gzip
import hashlib
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from functools import partial
from pathlib import Path
from threading import Barrier

import httpx
import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, text

from smart_basket.config import Settings
from smart_basket.db.migrate import alembic_config
from smart_basket.ingestion import (
    CategoryObservation,
    CrawlError,
    IngestSetupError,
    ProductObservation,
    RawResponse,
    backfill_images,
    ingest_catalog,
    store,
)
from smart_basket.ingestion.__main__ import ChainEntry
from smart_basket.ingestion.alcampo import AlcampoAdapter
from smart_basket.ingestion.base import OfferObservation
from smart_basket.ingestion.dia import parse_dia_products
from smart_basket.ingestion.gadis import parse_gadis_products
from smart_basket.photos import USABLE_PHOTO_SQL, photo_path
from smart_basket.price_quality import ECI_ZONE_CHECK_START
from smart_basket.worker import jobs

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

T1 = datetime(2026, 1, 1, 10, tzinfo=UTC)
T2 = datetime(2026, 1, 2, 10, tzinfo=UTC)
T3 = datetime(2026, 1, 3, 10, tzinfo=UTC)
T1_7 = datetime(2026, 1, 8, 10, tzinfo=UTC)
T1_25 = datetime(2026, 1, 26, 10, tzinfo=UTC)

CATEGORIES = (
    CategoryObservation(code="112", name="Aceite, vinagre y sal", parent_code=None),
    CategoryObservation(code="420", name="Aceite de oliva", parent_code="112"),
)


class FakeAdapter:
    """An adapter with a fixed script; the store must not care where observations come from."""

    chain_code = "mercadona"

    def __init__(self, observations: tuple = (), chain_code: str = "mercadona") -> None:
        self.observations = observations
        self.chain_code = chain_code

    def crawl(self, zone_code: str, *, max_categories: int | None = None):
        yield from self.observations


@dataclass(frozen=True)
class Db:
    url: str
    engine: Engine
    chain_id: int
    zone_id: int


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    cfg = alembic_config(URL)
    command.upgrade(cfg, "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def db(engine) -> Db:
    with engine.begin() as conn:
        conn.execute(text("truncate table chain restart identity cascade"))
        chain_id = conn.execute(
            text("insert into chain (code, name) values ('mercadona', 'Mercadona') returning id")
        ).scalar_one()
        zone_id = conn.execute(
            text(
                "insert into zone (chain_id, kind, code) "
                "values (:chain, 'warehouse', 'W1') returning id"
            ),
            {"chain": chain_id},
        ).scalar_one()
    return Db(url=URL, engine=engine, chain_id=chain_id, zone_id=zone_id)


def seed_zone(db: Db, *, chain: str, kind: str, code: str) -> tuple[int, int]:
    """Add one more chain with a single zone of the given kind (postal code, warehouse...)."""
    sql = "insert into zone (chain_id, kind, code) values (:chain, :kind, :code) returning id"
    with db.engine.begin() as conn:
        chain_id = conn.execute(
            text("insert into chain (code, name) values (:code, :name) returning id"),
            {"code": chain, "name": chain.title()},
        ).scalar_one()
        zone_id = conn.execute(
            text(sql), {"chain": chain_id, "kind": kind, "code": code}
        ).scalar_one()
    return chain_id, zone_id


def rows(db: Db, sql: str, **params):
    with db.engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def scalar(db: Db, sql: str, **params):
    with db.engine.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


def product(
    sku: str,
    price: str,
    *,
    price_per_unit: str | None = None,
    category: str = "420",
    base_quantity: str = "1",
    base_unit: str = "l",
    pack_count: int = 1,
    image_url: str | None = None,
) -> ProductObservation:
    return ProductObservation(
        sku=sku,
        name=f"Producto {sku}",
        packaging="Botella",
        url=f"https://example.test/product/{sku}",
        category_code=category,
        base_quantity=D(base_quantity),
        base_unit=base_unit,
        pack_count=pack_count,
        price=D(price),
        price_per_unit=D(price_per_unit or price),
        image_url=image_url,
    )


def flyer_product(
    sku: str,
    name: str,
    *,
    price: str,
    regular_price: str | None = None,
    is_temporary: bool = False,
) -> ProductObservation:
    """A flyer-borne product with its regular (pre-offer) price and temporality."""
    return ProductObservation(
        sku=sku,
        name=name,
        packaging=None,
        url=f"https://example.test/flyer/{sku}",
        category_code="420",
        base_quantity=None,
        base_unit=None,
        pack_count=1,
        price=D(price),
        price_per_unit=None,
        regular_price=None if regular_price is None else D(regular_price),
        is_temporary=is_temporary,
    )


def web_offer(
    sku: str,
    price: str,
    *,
    regular_price: str,
    valid_from: str | None = None,
    valid_until: str | None = None,
) -> ProductObservation:
    """A lasting web product whose shelf price carries an offer with its regular price."""
    return replace(
        product(sku, price),
        regular_price=D(regular_price),
        valid_from=valid_from,
        valid_until=valid_until,
    )


def dia_product(sku: str, *, price: float, struck: float, promo: bool) -> ProductObservation:
    """A Dia product as its listing returns it: the price and the struck-through one."""
    payload = {
        "plp_items": [
            {
                "object_id": sku,
                "display_name": f"Producto {sku} 1 l",
                "prices": {
                    "price": price,
                    "strikethrough_price": struck,
                    "is_club_price": False,
                    "is_promo_price": promo,
                },
            }
        ]
    }
    (observation,) = parse_dia_products(payload, category_code="420")
    return observation


def gadis_product(sku: str, *, price: float, icon: str, end: str) -> ProductObservation:
    """A Gadis product whose shelf price carries one of the price-reduction icons."""
    payload = {
        "elements": [
            {
                "product_code": sku,
                "commercial_description": [{"language": "ES", "value": f"Producto {sku} 1 l"}],
                "price": price,
                "offers": [
                    {"icon": {"name": icon}, "type": "DIPTYCH", "end_date": end, "is_gift": False}
                ],
            }
        ]
    }
    (observation,) = parse_gadis_products(payload, category_code="420")
    return observation


def web_windows(db: Db):
    """The web price windows of the zone with their inclusive first and last day."""
    return rows(
        db,
        "select p.id, p.source_ref as sku, p.promo_price, p.reference_price, "
        "lower(p.valid) as first_day, "
        "case when upper_inf(p.valid) then null else upper(p.valid) - 1 end as last_day "
        "from promotion p join promotion_target pt on pt.promotion_id = p.id "
        "join promotion_zone pz on pz.promotion_id = p.id "
        "where p.applied_in_price and p.source = 'web' order by p.id",
    )


def photo(db: Db, sku: str = "100") -> str | None:
    return scalar(db, "select image_url from chain_product where chain_sku = :sku", sku=sku)


def image_page(*images: tuple[str, str]) -> bytes:
    """A level 2 page as Mercadona sends it, with just what the photo backfill reads."""
    products = [{"id": sku, "thumbnail": url} for sku, url in images]
    return json.dumps(
        {"categories": [{"id": 420, "name": "Aceite de oliva", "products": products}]}
    ).encode()


def run(db: Db, observations: tuple, now: datetime, data_dir: Path, **kwargs):
    return ingest_catalog(
        FakeAdapter(observations),
        "W1",
        data_dir=data_dir,
        now=now,
        database_url=db.url,
        **kwargs,
    )


def test_parallel_catalogs_isolate_identical_skus_zones_and_files(db, tmp_path, monkeypatch):
    """All three runs must open before any adapter can start returning products."""
    prices = {"mercadona": "1.25", "dia": "1.55", "gadis": "2.00"}
    for chain in ("dia", "gadis"):
        seed_zone(db, chain=chain, kind="warehouse", code="W1")
    ready = Barrier(len(prices), timeout=15)

    class ConcurrentAdapter(FakeAdapter):
        def crawl(self, zone_code, *, max_categories=None):
            ready.wait()
            yield from CATEGORIES
            yield product("100", prices[self.chain_code])
            yield RawResponse("https://example.test/items", 200, b"same content")

        def close(self):
            pass

    def entry(chain):
        return ChainEntry(lambda *, delay: ConcurrentAdapter(chain_code=chain), lambda _: ["W1"])

    settings = Settings(_env_file=None, data_dir=tmp_path, ingest_parallel_sources=3)
    monkeypatch.setattr(jobs, "ADAPTERS", {chain: entry(chain) for chain in prices})
    monkeypatch.setattr(jobs, "ingest_catalog", partial(ingest_catalog, database_url=db.url))
    zones = [(chain, "W1") for chain in prices]
    results, denied = jobs._read_sources(settings, zones)
    assert results == [(zone, True) for zone in zones]
    assert not denied
    records = rows(
        db,
        "select c.code, pc.price, raw.path from ingest_run r "
        "join chain c on c.id = r.chain_id join raw_response raw on raw.run_id = r.id "
        "join price_current pc on pc.zone_id = r.zone_id "
        "join chain_product p on p.id = pc.chain_product_id and p.chain_id = c.id "
        "where r.status = 'succeeded' and p.chain_sku = '100'",
    )
    assert len(records) == len(prices)
    assert {r.code: r.price for r in records} == {c: D(price) for c, price in prices.items()}
    for record in records:
        assert record.path.startswith(f"raw/{record.code}/")
        assert gzip.decompress((tmp_path / record.path).read_bytes()) == b"same content"


def test_same_price_twice_keeps_one_current_row_and_no_history(db, tmp_path):
    observations = (*CATEGORIES, product("100", "1.00"))
    first = run(db, observations, T1, tmp_path)
    second = run(db, observations, T2, tmp_path)

    assert first.prices_changed == 1
    assert second.prices_changed == 0
    assert scalar(db, "select count(*) from price_current") == 1
    assert scalar(db, "select count(*) from price_history") == 0
    assert scalar(db, "select valid_from from price_current") == T1


def test_price_change_closes_the_old_interval(db, tmp_path):
    run(db, (*CATEGORIES, product("100", "1.00")), T1, tmp_path)
    second = run(db, (*CATEGORIES, product("100", "1.20")), T2, tmp_path)

    assert second.prices_changed == 1
    current = rows(db, "select price, valid_from from price_current")[0]
    assert current.price == D("1.20")
    assert current.valid_from == T2
    history = rows(db, "select price, valid_from, valid_to from price_history")[0]
    assert history.price == D("1.00")
    assert history.valid_from == T1
    assert history.valid_to == T2


def test_partial_run_records_the_error_and_marks_nothing_unavailable(db, tmp_path):
    run(db, (*CATEGORIES, product("100", "1.00")), T1, tmp_path)
    failing = (
        *CATEGORIES,
        product("200", "2.00"),
        CrawlError(url="https://example.test/api/categories/113/", error="HTTP 500"),
    )
    second = run(db, failing, T2, tmp_path)

    assert second.status == "partial"
    assert second.errors == (
        {"url": "https://example.test/api/categories/113/", "error": "HTTP 500"},
    )
    stored = scalar(db, "select errors from ingest_run where id = :id", id=second.run_id)
    assert stored == [{"url": "https://example.test/api/categories/113/", "error": "HTTP 500"}]
    assert scalar(
        db,
        "select is_available from chain_product_zone z "
        "join chain_product p on p.id = z.chain_product_id where p.chain_sku = '100'",
    )
    assert scalar(db, "select count(*) from chain_product where is_active") == 2


def test_complete_run_marks_unseen_products_unavailable(db, tmp_path):
    run(db, (*CATEGORIES, product("100", "1.00"), product("200", "2.00")), T1, tmp_path)
    run(db, (*CATEGORIES, product("100", "1.00")), T2, tmp_path)

    available = dict(
        rows(
            db,
            "select p.chain_sku, z.is_available from chain_product p "
            "join chain_product_zone z on z.chain_product_id = p.id",
        )
    )
    assert available == {"100": True, "200": False}
    active = dict(rows(db, "select chain_sku, is_active from chain_product"))
    assert active == {"100": True, "200": False}


def test_a_category_that_loses_most_products_at_once_keeps_them_for_a_week(db, tmp_path):
    whole = [product(f"1{i:02d}", "1.00", category="112") for i in range(20)]
    oil = [product(f"2{i:02d}", "2.00") for i in range(12)]
    run(db, (*CATEGORIES, *whole, *oil), T1, tmp_path)

    # The oil listing broke after three products; the rest of the catalog was read whole.
    second = run(db, (*CATEGORIES, *whole, *oil[:3]), T2, tmp_path)

    assert second.status == "succeeded"
    assert any("category Aceite de oliva: only 3 of 12" in e["error"] for e in second.errors)
    assert scalar(db, "select count(*) from chain_product_zone where is_available") == 32

    # A week later the category is still short: the products unseen since then go off sale.
    run(db, (*CATEGORIES, *whole, *oil[:3]), T1_25, tmp_path)
    assert scalar(db, "select count(*) from chain_product_zone where is_available") == 23


def test_product_available_in_another_zone_stays_active(db, tmp_path):
    with db.engine.begin() as conn:
        second_zone = conn.execute(
            text(
                "insert into zone (chain_id, kind, code) "
                "values (:chain, 'warehouse', 'W2') returning id"
            ),
            {"chain": db.chain_id},
        ).scalar_one()

    observations = (*CATEGORIES, product("100", "1.00"), product("200", "2.00"))
    run(db, observations, T1, tmp_path)
    ingest_catalog(FakeAdapter(observations), "W2", data_dir=tmp_path, now=T2, database_url=db.url)
    run(db, (*CATEGORIES, product("100", "1.00")), T3, tmp_path)

    assert (
        scalar(
            db,
            "select is_available from chain_product_zone z "
            "join chain_product p on p.id = z.chain_product_id "
            "where p.chain_sku = '200' and z.zone_id = :zone",
            zone=db.zone_id,
        )
        is False
    )
    assert scalar(
        db,
        "select is_available from chain_product_zone z "
        "join chain_product p on p.id = z.chain_product_id "
        "where p.chain_sku = '200' and z.zone_id = :zone",
        zone=second_zone,
    )
    assert scalar(db, "select is_active from chain_product where chain_sku = '200'") is True


def test_limited_run_never_marks_products_unavailable(db, tmp_path):
    run(db, (*CATEGORIES, product("100", "1.00"), product("200", "2.00")), T1, tmp_path)
    run(db, (*CATEGORIES, product("100", "1.00")), T2, tmp_path, max_categories=1)

    assert scalar(
        db,
        "select is_available from chain_product_zone z "
        "join chain_product p on p.id = z.chain_product_id where p.chain_sku = '200'",
    )


def test_raw_responses_are_gzipped_and_recorded(db, tmp_path):
    body = b'{"results": []}'
    summary = run(
        db,
        (*CATEGORIES, RawResponse("https://example.test/api/categories/", 200, body)),
        T1,
        tmp_path,
    )

    digest = hashlib.sha256(body).hexdigest()
    expected = f"raw/mercadona/2026-01-01/{digest}.json.gz"
    stored_path = scalar(db, "select path from raw_response where run_id = :id", id=summary.run_id)
    assert stored_path == expected
    assert scalar(db, "select sha256 from raw_response where run_id = :id", id=summary.run_id) == (
        digest
    )
    with gzip.open(tmp_path / expected, "rb") as archived:
        assert archived.read() == body


def test_repeated_alcampo_page_preserves_the_last_price_and_both_captures(db, tmp_path):
    seed_zone(db, chain="alcampo", kind="postal_code", code="24003")
    category = "/alcampo/c/fruta-27"
    next_page = f"{category}/pagina/2"
    card = (
        '<article class="rs-tp"><a class="rs-tp-enl" href="/alcampo/p/{0}">{0} 1 kg</a>'
        '<span class="rs-precio">{1} €</span></article>'
    )
    pear = card.format("pera", "2,50")
    pages = {
        "/alcampo": f'<a href="{category}">Fruta</a>',
        category: card.format("manzana", "1,00") + f'<a href="{next_page}">2</a>',
        next_page: pear,
    }

    def handler(request):
        return httpx.Response(200, text=pages[request.url.path])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = AlcampoAdapter(delay=0, client=client)
        first = ingest_catalog(adapter, "24003", data_dir=tmp_path, now=T1, database_url=db.url)
        pages[next_page] = pages[category]
        second = ingest_catalog(adapter, "24003", data_dir=tmp_path, now=T2, database_url=db.url)

    assert first.complete
    assert second.status == "partial"
    assert rows(
        db,
        "select pc.price, pc.last_seen_at, z.is_available, p.is_active from chain_product p "
        "join price_current pc on pc.chain_product_id = p.id "
        "join chain_product_zone z on z.chain_product_id = p.id where p.chain_sku = 'pera'",
    ) == [(D("2.50"), T1, True, True)]
    captures = rows(
        db,
        "select path from raw_response where url = :url order by run_id",
        url=f"https://radarsuper.com{next_page}",
    )
    assert [gzip.decompress((tmp_path / row.path).read_bytes()) for row in captures] == [
        pear.encode(),
        pages[category].encode(),
    ]


def test_adapter_history_only_pairs_intact_responses_from_the_same_run(db, tmp_path):
    seen = []

    class Reader(FakeAdapter):
        def read_archive(self, runs):
            seen.extend(runs)

    url = "https://example.test/leaflet"
    for instant, body in [(T1, b"old"), (T2, b"new")]:
        run(db, (*CATEGORIES, product("a", "1"), RawResponse(url, 200, body)), instant, tmp_path)
    path = scalar(db, "select path from raw_response order by run_id limit 1")
    with gzip.open(tmp_path / path, "wb") as stream:
        stream.write(b"different document")
    adapter = Reader((*CATEGORIES, product("a", "1"), RawResponse(url, 200, b"current")))
    ingest_catalog(adapter, "W1", data_dir=tmp_path, now=T3, database_url=db.url)
    assert seen == [{url: "new"}]


def test_adapter_history_keeps_valid_pairs_from_partial_runs_in_observation_order(db, tmp_path):
    seen = []

    class Reader(FakeAdapter):
        def read_archive(self, runs):
            seen.extend(runs)

    index = "https://example.test/index"
    viewer = "https://example.test/leaflet"
    failed = "https://example.test/other"
    # Replay an older observation after a newer one. A run ID is not a capture date.
    for instant, body in [(T2, b"extended"), (T1, b"first")]:
        observations = (
            *CATEGORIES,
            product("a", "1"),
            RawResponse(index, 200, body),
            RawResponse(viewer, 200, b"issue"),
            RawResponse(failed, 503, b"unavailable"),
            CrawlError(failed, "HTTP 503"),
        )
        assert run(db, observations, instant, tmp_path).status == "partial"
    adapter = Reader((*CATEGORIES, product("a", "1")))
    ingest_catalog(adapter, "W1", data_dir=tmp_path, now=T3, database_url=db.url)
    assert seen == [
        {index: "first", viewer: "issue"},
        {index: "extended", viewer: "issue"},
    ]


def test_categories_are_upserted_without_overwriting_category_id(db, tmp_path):
    with db.engine.begin() as conn:
        category_id = conn.execute(
            text(
                "insert into category (key, name, level) values ('aceite', 'Aceite', 3)"
                " on conflict (key) do update set name = excluded.name returning id"
            )
        ).scalar_one()
        conn.execute(
            text(
                "insert into chain_category (chain_id, code, name, parent_code, category_id) "
                "values (:chain, '420', 'Nombre viejo', '112', :category)"
            ),
            {"chain": db.chain_id, "category": category_id},
        )

    run(db, (*CATEGORIES, product("100", "1.00")), T1, tmp_path)

    stored = rows(
        db,
        "select name, parent_code, category_id from chain_category where code = '420'",
    )[0]
    assert stored.name == "Aceite de oliva"
    assert stored.parent_code == "112"
    assert stored.category_id == category_id


def test_sizes_are_stored_normalized(db, tmp_path):
    run(
        db,
        (
            *CATEGORIES,
            product("100", "9.00", base_quantity="0.25", pack_count=4),
        ),
        T1,
        tmp_path,
    )

    stored = rows(
        db,
        "select base_quantity, base_unit, pack_count from chain_product where chain_sku = '100'",
    )[0]
    assert stored.base_quantity == D("0.25")
    assert stored.base_unit == "l"
    assert stored.pack_count == 4


@pytest.mark.parametrize(
    ("change", "kept"),
    [
        ({}, True),
        ({"name": "Other item"}, False),
        ({"packaging": "Another bottle"}, False),
        ({"base_quantity": D("0.5")}, False),
        ({"pack_count": 2}, False),
        ({"image_url": "https://cdn.test/new.jpg"}, False),
    ],
)
def test_reviewed_local_photo_only_fills_a_gap_for_the_same_pack(db, tmp_path, change, kept):
    item = product("100", "1.00")
    run(db, (*CATEGORIES, item), T1, tmp_path)
    url = "/api/photos/ab/" + "ab" * 16 + ".webp"
    with db.engine.begin() as conn:
        conn.execute(
            text("update chain_product set image_url=:u where chain_sku='100'"), {"u": url}
        )
    run(db, (*CATEGORIES, replace(item, **change)), T2, tmp_path)
    assert photo(db) == (url if kept else change.get("image_url"))


def test_rotating_photo_preserves_review_until_a_real_revision(db, tmp_path, monkeypatch):
    monkeypatch.setattr("smart_basket.config.get_settings", lambda: Settings(photos_dir=tmp_path))
    base = "https://www.alimerkaonline.es/on/demandware.static/-/Sites-base-catalog/default/"
    old = base + "v1798543270767/principal/0/10030300.000.png"
    revised = old.replace("v1798543270767", "dw0101abcd")
    local = "/api/photos/ab/" + "ab" * 16 + ".webp"
    for url in (old, old.replace("0/10030300", "8/10032768"), revised, local, None):
        query = f"select {USABLE_PHOTO_SQL} from (select cast(:url as text) as image_url) cp"
        assert scalar(db, query, url=url) == bool(photo_path(url))
    item = product("100", "1.00")
    run(db, (*CATEGORIES, item), T1, tmp_path)
    with db.engine.begin() as conn:
        conn.execute(
            text("update chain_product set image_url=:u where chain_sku='100'"), {"u": local}
        )
    run(db, (*CATEGORIES, replace(item, image_url=old)), T2, tmp_path)
    assert photo(db) == local
    run(db, (*CATEGORIES, replace(item, image_url=revised)), T3, tmp_path)
    assert photo(db) == revised


def test_product_photo_is_stored_updated_and_cleared(db, tmp_path):
    run(
        db,
        (*CATEGORIES, product("100", "1.00", image_url="https://cdn.test/a.jpg")),
        T1,
        tmp_path,
    )
    assert photo(db) == "https://cdn.test/a.jpg"

    run(
        db,
        (*CATEGORIES, product("100", "1.00", image_url="https://cdn.test/b.jpg")),
        T2,
        tmp_path,
    )
    assert photo(db) == "https://cdn.test/b.jpg"

    run(db, (*CATEGORIES, product("100", "1.00")), T3, tmp_path)
    assert photo(db) is None


def test_backfill_takes_each_photo_from_the_newest_response_that_has_it(db, tmp_path):
    older = image_page(("100", "https://cdn.test/old.jpg"), ("200", "https://cdn.test/200.jpg"))
    newer = image_page(("100", "https://cdn.test/new.jpg"))
    run(
        db,
        (
            *CATEGORIES,
            product("100", "1.00"),
            product("200", "2.00"),
            RawResponse("https://example.test/api/categories/112/", 200, older),
        ),
        T1,
        tmp_path,
    )
    run(
        db,
        (
            *CATEGORIES,
            product("100", "1.00"),
            product("200", "2.00"),
            RawResponse("https://example.test/api/categories/112/", 200, newer),
        ),
        T2,
        tmp_path,
    )

    summary = backfill_images("mercadona", data_dir=tmp_path, database_url=db.url)

    assert (summary.updated, summary.unchanged, summary.missing) == (2, 0, 0)
    assert photo(db, "100") == "https://cdn.test/new.jpg"
    assert photo(db, "200") == "https://cdn.test/200.jpg"
    # The backfill reads the archive only: prices and sightings stay as the crawl left them.
    assert scalar(db, "select last_seen from chain_product where chain_sku = '100'") == T2
    assert scalar(db, "select count(*) from price_history") == 0


def test_backfill_is_idempotent(db, tmp_path):
    body = image_page(("100", "https://cdn.test/a.jpg"))
    run(
        db,
        (
            *CATEGORIES,
            product("100", "1.00"),
            RawResponse("https://example.test/api/categories/112/", 200, body),
        ),
        T1,
        tmp_path,
    )

    backfill_images("mercadona", data_dir=tmp_path, database_url=db.url)
    again = backfill_images("mercadona", data_dir=tmp_path, database_url=db.url)

    assert (again.updated, again.unchanged, again.missing) == (0, 1, 0)
    assert photo(db) == "https://cdn.test/a.jpg"


def test_backfill_skips_a_missing_response_file(db, tmp_path, caplog):
    caplog.set_level("WARNING", logger="smart_basket.ingestion")
    summary = run(db, (*CATEGORIES, product("100", "1.00")), T1, tmp_path)
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "insert into raw_response (run_id, url, fetched_at, status_code, sha256, path) "
                "values (:run, 'https://example.test/api/categories/', :at, 200, :sha, :path)"
            ),
            {
                "run": summary.run_id,
                "at": T1,
                "sha": "0" * 64,
                "path": "raw/mercadona/2026-01-01/missing.json.gz",
            },
        )

    backfilled = backfill_images("mercadona", data_dir=tmp_path, database_url=db.url)

    assert (backfilled.updated, backfilled.unchanged, backfilled.missing) == (0, 0, 1)
    assert backfilled.responses_skipped == 1
    assert "skipping missing or unreadable raw response" in caplog.text


def test_backfill_never_reads_a_response_outside_the_data_directory(db, tmp_path, caplog):
    caplog.set_level("WARNING", logger="smart_basket.ingestion")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    summary = run(db, (*CATEGORIES, product("100", "1.00")), T1, data_dir)
    outside = tmp_path / "outside.json.gz"
    with gzip.open(outside, "wt", encoding="utf-8") as body:
        body.write(image_page(("100", "https://cdn.test/outside.jpg")).decode())
    with db.engine.begin() as conn:
        for path in ("../outside.json.gz", str(outside)):
            conn.execute(
                text(
                    "insert into raw_response (run_id, url, fetched_at, status_code, sha256, path) "
                    "values (:run, 'https://example.test/api/categories/', :at, 200, :sha, :path)"
                ),
                {"run": summary.run_id, "at": T1, "sha": "0" * 64, "path": path},
            )

    backfilled = backfill_images("mercadona", data_dir=data_dir, database_url=db.url)

    assert (backfilled.updated, backfilled.unchanged, backfilled.missing) == (0, 0, 1)
    assert backfilled.responses_skipped == 2
    assert photo(db) is None
    assert caplog.text.count("skipping raw response outside the data directory") == 2


def test_price_per_unit_change_closes_the_old_interval(db, tmp_path):
    run(db, (*CATEGORIES, product("100", "1.00", price_per_unit="1.00")), T1, tmp_path)
    smaller = product("100", "1.00", price_per_unit="1.10", base_quantity="0.909")
    second = run(db, (*CATEGORIES, smaller), T2, tmp_path)

    assert second.prices_changed == 1
    current = rows(db, "select price, price_per_unit, valid_from from price_current")[0]
    assert current.price == D("1.00")
    assert current.price_per_unit == D("1.10")
    assert current.valid_from == T2
    history = rows(db, "select price, price_per_unit, valid_from, valid_to from price_history")[0]
    assert history.price_per_unit == D("1.00")
    assert (history.price, history.valid_from, history.valid_to) == (D("1.00"), T1, T2)


def test_a_unit_price_that_contradicts_the_size_gives_way_to_it(db, tmp_path):
    # Gadis prints 0,94 € per 100 ml for a 400 ml shampoo; a rounding to cents stays.
    shampoo = product("100", "3.75", price_per_unit="0.94", base_quantity="0.4")
    rounded = product("200", "1.80", price_per_unit="0.05", base_quantity="40", base_unit="ud")
    run(db, (*CATEGORIES, shampoo, rounded), T1, tmp_path)

    stored = rows(db, "select price_per_unit from price_current order by price")
    assert [row.price_per_unit for row in stored] == [D("0.05"), D("9.375")]


def test_product_reappearing_after_unavailable_becomes_available(db, tmp_path):
    # The price interval stays open while a product is unavailable: a reappearance with the
    # same price keeps it, and a changed price closes it as any other change would.
    observations = (*CATEGORIES, product("100", "1.00"), product("200", "2.00"))
    run(db, observations, T1, tmp_path)
    run(db, (*CATEGORIES, product("100", "1.00")), T2, tmp_path)

    def availability(sku: str) -> bool:
        return scalar(
            db,
            "select is_available from chain_product_zone z "
            "join chain_product p on p.id = z.chain_product_id where p.chain_sku = :sku",
            sku=sku,
        )

    assert availability("200") is False

    third = run(db, observations, T3, tmp_path)

    assert third.status == "succeeded"
    assert availability("200") is True
    assert (
        scalar(
            db,
            "select valid_from from price_current c "
            "join chain_product p on p.id = c.chain_product_id where p.chain_sku = '200'",
        )
        == T1
    )
    assert (
        scalar(
            db,
            "select count(*) from price_history h "
            "join chain_product p on p.id = h.chain_product_id where p.chain_sku = '200'",
        )
        == 0
    )


def test_a_product_with_only_its_last_known_price_goes_off_sale_and_keeps_its_price(db, tmp_path):
    run(db, (*CATEGORIES, product("100", "1.00"), product("200", "2.00")), T1, tmp_path)
    stale = replace(product("200", "1.43"), price_is_current=False)
    second = run(db, (*CATEGORIES, product("100", "1.00"), stale), T2, tmp_path)

    def state(sku: str):
        with db.engine.connect() as conn:
            return conn.execute(
                text(
                    "select z.is_available, c.price, z.last_seen from chain_product_zone z "
                    "join chain_product p on p.id = z.chain_product_id "
                    "join price_current c on c.chain_product_id = p.id "
                    "and c.zone_id = z.zone_id where p.chain_sku = :sku"
                ),
                {"sku": sku},
            ).one()

    assert second.status == "succeeded"
    available, price, seen = state("200")
    assert (available, price, seen) == (False, D("2.00"), T2)
    assert state("100")[0] is True
    # Once the source sees its price again it is back on sale at that price.
    run(db, (*CATEGORIES, product("100", "1.00"), product("200", "1.90")), T3, tmp_path)
    assert state("200")[:2] == (True, D("1.90"))


def test_a_product_off_sale_takes_the_price_per_unit_of_its_size_read_again(db, tmp_path):
    first = product("300", "3.98", base_quantity="1", base_unit="kg")
    run(db, (*CATEGORIES, first), T1, tmp_path)
    tray = replace(
        product("300", "3.98", price_per_unit="7.95", base_quantity="0.5006", base_unit="kg"),
        price_is_current=False,
    )
    run(db, (*CATEGORIES, tray), T2, tmp_path)

    with db.engine.connect() as conn:
        price, unit_price, quantity = conn.execute(
            text(
                "select c.price, c.price_per_unit, p.base_quantity from price_current c "
                "join chain_product p on p.id = c.chain_product_id where p.chain_sku = '300'"
            )
        ).one()
    assert (price, unit_price, quantity) == (D("3.98"), D("7.95"), D("0.5006"))


def test_a_double_pack_prices_all_the_washes_once(db, tmp_path):
    gel = replace(
        product("312", "21.20", price_per_unit="0.424", base_quantity="50", base_unit="ud"),
        name="Gel lavavajillas pack de 2 unidades de 50 lavados",
    )
    run(db, (*CATEGORIES, gel), T1, tmp_path)
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "select p.base_quantity, p.pack_count, c.price, c.price_per_unit "
                "from price_current c join chain_product p on p.id = c.chain_product_id "
                "where p.chain_sku = '312'"
            )
        ).one()
    assert tuple(row) == (D("50"), 2, D("21.20"), D("0.212"))


def test_a_pack_with_free_units_is_stored_whole(db, tmp_path):
    tablets = replace(
        product("310", "10.75", price_per_unit="0.3583", base_quantity="30", base_unit="ud"),
        name="Pastillas lavavajillas LAVAPLUS 30 uds + 30 uds gratis",
    )
    run(db, (*CATEGORIES, tablets), T1, tmp_path)

    with db.engine.connect() as conn:
        quantity, unit_price = conn.execute(
            text(
                "select p.base_quantity, c.price_per_unit from price_current c "
                "join chain_product p on p.id = c.chain_product_id where p.chain_sku = '310'"
            )
        ).one()
    assert (quantity, unit_price) == (D("60"), D("0.1792"))


def test_run_whose_tree_request_fails_ends_failed_and_keeps_its_row(db, tmp_path):
    class BrokenAdapter:
        chain_code = "mercadona"

        def crawl(self, zone_code, *, max_categories=None):
            raise RuntimeError("tree request failed")

    summary = ingest_catalog(BrokenAdapter(), "W1", data_dir=tmp_path, now=T1, database_url=db.url)

    assert summary.status == "failed"
    assert summary.complete is False
    row = rows(db, "select status, finished_at from ingest_run where id = :id", id=summary.run_id)
    assert row[0].status == "failed"
    assert row[0].finished_at is not None


def test_refusal_diagnostics_survive_persistence_without_changing_the_http_reason(db, tmp_path):
    failure = CrawlError(
        "https://www.elcorteingles.es",
        "HTTP 403",
        request_context="other food API GET during page setup (fetch)",
    )
    summary = run(db, (failure,), T1, tmp_path)
    stored = scalar(db, "select errors from ingest_run where id = :id", id=summary.run_id)
    assert summary.status == "failed"
    assert stored == [failure.as_record()]
    assert stored[0]["error"] == "HTTP 403"
    assert stored[0]["request_context"] == failure.request_context


def test_persistence_failure_closes_the_run_as_failed(db, tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(store, "_persist", boom)
    with pytest.raises(RuntimeError, match="disk full"):
        run(db, (*CATEGORIES, product("100", "1.00")), T1, tmp_path)

    row = rows(db, "select status, finished_at, errors from ingest_run")[0]
    assert row.status == "failed"
    assert row.finished_at is not None
    assert "disk full" in row.errors[0]["error"]


def test_interrupted_crawl_closes_the_run_as_failed(db, tmp_path):
    class InterruptedAdapter:
        chain_code = "mercadona"

        def crawl(self, zone_code, *, max_categories=None):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        ingest_catalog(InterruptedAdapter(), "W1", data_dir=tmp_path, now=T1, database_url=db.url)

    row = rows(db, "select status, finished_at from ingest_run")[0]
    assert row.status == "failed"
    assert row.finished_at is not None


def test_a_failing_close_does_not_hide_the_original_error(db, tmp_path, monkeypatch, caplog):
    def broken_persist(*args, **kwargs):
        raise RuntimeError("disk full")

    def broken_close(*args, **kwargs):
        raise RuntimeError("database gone")

    caplog.set_level("ERROR", logger="smart_basket.ingestion")
    monkeypatch.setattr(store, "_persist", broken_persist)
    monkeypatch.setattr(store, "_close_run", broken_close)

    with pytest.raises(RuntimeError, match="disk full"):
        run(db, (*CATEGORIES, product("100", "1.00")), T1, tmp_path)

    assert "could not close run" in caplog.text


def test_abandoned_running_run_is_closed_when_the_next_one_starts(db, tmp_path):
    with db.engine.begin() as conn:
        old_id = conn.execute(
            text(
                "insert into ingest_run (chain_id, zone_id, kind, started_at, status) "
                "values (:chain, :zone, 'catalog', now() - interval '7 hours', 'running') "
                "returning id"
            ),
            {"chain": db.chain_id, "zone": db.zone_id},
        ).scalar_one()
        recent_id = conn.execute(
            text(
                "insert into ingest_run (chain_id, zone_id, kind, started_at, status) "
                "values (:chain, :zone, 'catalog', now() - interval '1 hour', 'running') "
                "returning id"
            ),
            {"chain": db.chain_id, "zone": db.zone_id},
        ).scalar_one()

    summary = run(db, (*CATEGORIES, product("100", "1.00")), T1, tmp_path)

    statuses = dict(rows(db, "select id, status from ingest_run"))
    assert statuses[old_id] == "failed"
    assert statuses[recent_id] == "running"
    assert statuses[summary.run_id] == "succeeded"
    assert scalar(db, "select errors from ingest_run where id = :id", id=old_id) == [
        {"url": None, "error": "abandoned run"}
    ]
    assert scalar(db, "select finished_at from ingest_run where id = :id", id=old_id) is not None


def test_below_threshold_run_ends_partial_and_marks_nothing_unavailable(db, tmp_path):
    observations = (
        *CATEGORIES,
        product("100", "1.00"),
        product("200", "2.00"),
        product("300", "3.00"),
        product("400", "4.00"),
    )
    run(db, observations, T1, tmp_path)
    second = run(db, (*CATEGORIES, product("100", "1.00")), T2, tmp_path)

    assert second.status == "partial"
    assert second.complete is False
    assert any("available products seen" in error["error"] for error in second.errors)
    assert scalar(db, "select count(*) from chain_product_zone where is_available") == 4
    stored = rows(db, "select status, errors from ingest_run where id = :id", id=second.run_id)[0]
    assert stored.status == "partial"
    assert any("available products seen" in error["error"] for error in stored.errors)


def test_empty_run_ends_partial_and_marks_nothing_unavailable(db, tmp_path):
    run(db, (*CATEGORIES, product("100", "1.00"), product("200", "2.00")), T1, tmp_path)
    second = run(db, CATEGORIES, T2, tmp_path)

    assert second.status == "partial"
    assert second.complete is False
    assert any("available products seen" in error["error"] for error in second.errors)
    assert scalar(db, "select count(*) from chain_product_zone where is_available") == 2


def test_product_listed_in_two_sections_is_stored_once(db, tmp_path):
    observations = (
        *CATEGORIES,
        product("100", "1.00", category="420"),
        product("100", "1.00", category="421"),
    )
    summary = run(db, observations, T1, tmp_path)

    assert summary.products_seen == 1
    assert scalar(db, "select count(*) from chain_product where chain_sku = '100'") == 1


def test_observation_at_the_interval_start_does_not_replace_the_price(db, tmp_path):
    run(db, (*CATEGORIES, product("100", "1.00")), T1, tmp_path)
    second = run(db, (*CATEGORIES, product("100", "1.20")), T1, tmp_path)

    assert second.prices_changed == 0
    current = rows(db, "select price, valid_from from price_current")[0]
    assert current.price == D("1.00")
    assert current.valid_from == T1
    assert scalar(db, "select count(*) from price_history") == 0


def test_older_observation_refreshes_last_seen_without_replacing_the_price(db, tmp_path):
    run(db, (*CATEGORIES, product("100", "1.00")), T2, tmp_path)
    older = run(db, (*CATEGORIES, product("100", "1.20")), T1, tmp_path)

    assert older.prices_changed == 0
    current = rows(
        db,
        "select price, valid_from, last_seen_run from price_current",
    )[0]
    assert current.price == D("1.00")
    assert current.valid_from == T2
    assert current.last_seen_run == older.run_id
    assert scalar(db, "select count(*) from price_history") == 0


def test_missing_chain_or_zone_asks_for_the_seed_loader(tmp_path):
    adapter = FakeAdapter((), chain_code="other")
    with pytest.raises(IngestSetupError, match="smart-basket-seed"):
        ingest_catalog(adapter, "W1", data_dir=tmp_path, database_url=URL)
    with pytest.raises(IngestSetupError, match="smart-basket-seed"):
        ingest_catalog(FakeAdapter(()), "W9", data_dir=tmp_path, database_url=URL)


def test_postal_code_adapter_ingests_the_matching_zone_kind(db, tmp_path):
    chain_id, _ = seed_zone(db, chain="dia", kind="postal_code", code="24001")

    class PostalCodeAdapter(FakeAdapter):
        zone_kind = "postal_code"

    adapter = PostalCodeAdapter((*CATEGORIES, product("900", "1.00")), chain_code="dia")
    summary = ingest_catalog(adapter, "24001", data_dir=tmp_path, now=T1, database_url=db.url)

    assert summary.status == "succeeded"
    assert (summary.chain_code, summary.zone_code) == ("dia", "24001")
    stored = rows(db, "select status from ingest_run where chain_id = :chain", chain=chain_id)
    assert [record.status for record in stored] == ["succeeded"]


@pytest.fixture
def eci_run(db, tmp_path):
    seed_zone(db, chain="elcorteingles", kind="postal_code", code="24001")

    class PostalCodeAdapter(FakeAdapter):
        zone_kind = "postal_code"

    def ingest(days, *items):
        adapter = PostalCodeAdapter((*CATEGORIES, *items), chain_code="elcorteingles")
        return ingest_catalog(
            adapter,
            "24001",
            data_dir=tmp_path,
            now=ECI_ZONE_CHECK_START + timedelta(days=days),
            database_url=db.url,
        )

    return ingest


@pytest.mark.parametrize(
    "change", [{"name": "Other"}, {"packaging": "Two bottles"}, {"url": "https://example.test/2"}]
)
def test_eci_missing_listing_photo_keeps_only_the_same_product(db, eci_run, change):
    url = "https://cdn.grupoelcorteingles.es/SGFM/first.jpg"
    item = product("100", "1.20")
    eci_run(0, replace(item, image_url=url))
    eci_run(1, item)
    assert photo(db) == url
    other = "https://cdn.grupoelcorteingles.es/SGFM/new.jpg"
    eci_run(2, replace(item, image_url=other))
    assert photo(db) == other
    eci_run(3, replace(item, **change))
    assert photo(db) is None


def test_eci_same_price_starts_a_leon_interval_only_once(db, eci_run):
    item = product("100", "1.20")
    eci_run(-1, item)
    first = eci_run(0, item)
    second = eci_run(1, item)
    assert first.complete
    assert second.complete
    assert first.prices_changed == second.prices_changed == 0
    assert rows(db, "select price, valid_from, valid_to from price_history") == [
        (D("1.20"), ECI_ZONE_CHECK_START - timedelta(days=1), ECI_ZONE_CHECK_START)
    ]
    assert rows(db, "select price, valid_from, last_seen_run from price_current") == [
        (D("1.20"), ECI_ZONE_CHECK_START, second.run_id)
    ]


@pytest.mark.parametrize("days", [0, 1])
def test_eci_rejects_replayed_catalog_before_changing_products_or_stock(db, eci_run, days):
    current = eci_run(1, product("100", "1.20"))
    replay = eci_run(days, product("200", "0.95"))
    assert replay.status == "failed"
    assert replay.prices_changed == 0
    assert rows(db, "select chain_sku, is_active from chain_product") == [("100", True)]
    assert rows(db, "select is_available, last_seen from chain_product_zone") == [
        (True, ECI_ZONE_CHECK_START + timedelta(days=1))
    ]
    assert scalar(db, "select last_seen_run from price_current") == current.run_id


def test_eci_flyer_products_neither_block_nor_count_toward_web_coverage(db, eci_run):
    eci_run(1, product("flyer:1", "1.20"), product("flyer:2", "1.30"))
    assert eci_run(0, product("100", "1.10")).complete
    assert scalar(db, "select count(*) from chain_product_zone where is_available") == 3


def test_eci_sparse_section_only_retains_products_from_the_verified_zone(db, eci_run):
    aisle = [product(str(i), "1.00") for i in range(12)]
    rest = [product(f"B{i}", "1.00", category="112") for i in range(16)]
    eci_run(-1, *aisle, *rest)
    # Neither a partial crawl nor one below the global threshold can retire the old aisle.
    assert eci_run(0, CrawlError("/", "incomplete")).status == "failed"
    assert eci_run(0, product("100", "3.00"), CrawlError("/", "incomplete")).status == "failed"
    assert eci_run(1, product("0", "7.00"), product("new", "2.00")).status == "partial"
    assert scalar(db, "select count(*) from price_current where price != 1.00") == 0
    assert scalar(db, "select count(*) from chain_product") == 28
    assert scalar(db, "select count(*) from chain_product_zone where is_available") == 28
    assert eci_run(2, *aisle[:4], *rest).complete
    assert scalar(db, "select count(*) from chain_product_zone where is_available") == 20
    assert scalar(db, "select count(*) from chain_product where is_active") == 20
    # After the switch the normal one-week hold still protects a sparse León aisle.
    assert eci_run(3, *aisle, *rest).complete
    held = eci_run(4, *aisle[:4], *rest)
    assert held.complete
    assert held.errors
    assert scalar(db, "select count(*) from chain_product_zone where is_available") == 28


def test_adapter_without_zone_kind_looks_the_zone_up_as_a_warehouse(db, tmp_path):
    # FakeAdapter omits `zone_kind`, so the store reads it as `warehouse`: a seeded postal code
    # is not found and the error names the kind it looked for.
    seed_zone(db, chain="dia", kind="postal_code", code="24001")
    adapter = FakeAdapter((), chain_code="dia")

    with pytest.raises(IngestSetupError, match="warehouse zone '24001' of chain 'dia'"):
        ingest_catalog(adapter, "24001", data_dir=tmp_path, now=T1, database_url=db.url)


def test_only_a_complete_flyer_rotation_retires_undated_extras(db, tmp_path):
    class FlyerAdapter(FakeAdapter):
        retention_policy = "controlled_staples"

    def fly(instant, *observations):
        return ingest_catalog(
            FlyerAdapter((*CATEGORIES, *observations)),
            "W1",
            data_dir=tmp_path,
            now=instant,
            database_url=db.url,
        )

    extra = OfferObservation(kind="second_unit", source="flyer", percent=D("30"))
    dated = replace(extra, valid_until="2026-01-10")
    first = replace(product("a", "1.20"), offers=(extra, dated))
    second = replace(product("b", "1.50"), offers=(extra,))
    sql = "select source_ref, upper_inf(valid) from promotion order by 1, 2"
    assert fly(T1, first).complete
    assert not fly(T2, second, CrawlError("https://example.test", "timeout")).complete
    assert rows(db, sql) == [("a", False), ("a", True), ("b", True)]
    assert fly(T3, second).complete
    assert rows(db, sql) == [("a", False), ("b", True)]


@pytest.mark.parametrize("archive_status", [None, 200, 503])
def test_controlled_staples_retention_reverts_the_price_then_expires(db, tmp_path, archive_status):
    # Option B of decision 0006: a flyer staple not seen again keeps selling at its recorded
    # reference price while the 21-day TTL holds; a temporary item drops out immediately.
    _, zone_id = seed_zone(db, chain="lidl", kind="chain", code="es")

    class FlyerAdapter(FakeAdapter):
        zone_kind = "chain"
        retention_policy = "controlled_staples"

    staple = flyer_product(
        "lidl-tomate", "Tomate frito con cebolla Baresa", price="2.59", regular_price="3.48"
    )
    staple = replace(staple, flyer_price_text="2,59")
    turron = flyer_product(
        "lidl-turron", "Turrón Deluxe", price="3.99", regular_price="4.99", is_temporary=True
    )

    def state(sku: str):
        return rows(
            db,
            "select p.is_active, z.is_available from chain_product p "
            "join chain_product_zone z on z.chain_product_id = p.id "
            "where p.chain_sku = :sku and z.zone_id = :zone",
            sku=sku,
            zone=zone_id,
        )[0]

    def fly(observations, now):
        return ingest_catalog(
            FlyerAdapter(observations, chain_code="lidl"),
            "es",
            data_dir=tmp_path,
            now=now,
            database_url=db.url,
        )

    pages = (
        (RawResponse("https://example.test/flyer", archive_status, b"flyer"),)
        if archive_status is not None
        else ()
    )
    first = fly((*CATEGORIES, *pages, staple, turron), T1)
    assert first.status == "succeeded"
    # The offer landed as a flyer promotion remembering its regular price; the temporary
    # item never gets one, so nothing can keep it alive after its flyer is gone.
    reference = scalar(
        db,
        "select pr.reference_price from promotion pr "
        "join promotion_target pt on pt.promotion_id = pr.id "
        "join chain_product p on p.id = pt.chain_product_id where p.chain_sku = 'lidl-tomate'",
    )
    assert reference == D("3.48")
    assert scalar(db, "select raw_text from promotion where source_ref='lidl-tomate'") == "2,59"
    assert (
        scalar(
            db,
            "select count(*) from promotion pr "
            "join promotion_target pt on pt.promotion_id = pr.id "
            "join chain_product p on p.id = pt.chain_product_id where p.chain_sku = 'lidl-turron'",
        )
        == 0
    )

    # Seven days later the flyer rotated: neither item is in the new one, but the run is
    # still complete because flyer catalogs rotate by design.
    second = fly((*CATEGORIES, product("900", "9.00")), T1_7)
    assert second.status == "succeeded"

    staple_state = state("lidl-tomate")
    assert (staple_state.is_active, staple_state.is_available) == (True, True)
    current = (
        "select c.price, c.valid_from, c.last_seen_at, c.last_seen_run from price_current c "
        "join chain_product p on p.id = c.chain_product_id where p.chain_sku = 'lidl-tomate'"
    )
    assert rows(db, current) == [(D("3.48"), T1_7, T1, first.run_id)]
    # A subsequent rotation with an unchanged regular price is not a new sighting either.
    assert fly((*CATEGORIES, product("900", "9.00")), T1_7.replace(day=9)).complete
    assert rows(db, current) == [(D("3.48"), T1_7, T1, first.run_id)]
    # Recover a legacy date that was bumped by a previous version, without guessing a run.
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "update price_current set last_seen_at = :day, last_seen_run = :run "
                "where chain_product_id in (select id from chain_product "
                "where chain_sku = 'lidl-tomate')"
            ),
            {"day": T1_7, "run": second.run_id},
        )
    assert fly((*CATEGORIES, product("900", "9.00")), T1_7.replace(day=10)).complete
    expected_run = first.run_id if archive_status == 200 else None
    assert rows(db, current) == [(D("3.48"), T1_7, T1, expected_run)]
    history = rows(
        db,
        "select h.price, h.valid_from, h.valid_to from price_history h "
        "join chain_product p on p.id = h.chain_product_id where p.chain_sku = 'lidl-tomate'",
    )
    assert [(row.price, row.valid_from, row.valid_to) for row in history] == [(D("2.59"), T1, T1_7)]
    turron_state = state("lidl-turron")
    assert (turron_state.is_active, turron_state.is_available) == (False, False)

    # Twenty-five days after its last sighting the staple is past the 21-day TTL and leaves.
    third = fly((*CATEGORIES, product("900", "9.00")), T1_25)
    assert third.status == "succeeded"
    staple_state = state("lidl-tomate")
    assert (staple_state.is_active, staple_state.is_available) == (False, False)


def _size(db: Db):
    return rows(
        db,
        "select p.base_quantity, p.base_unit, p.stated_quantity, p.stated_unit, "
        "  pc.price_per_unit "
        "from chain_product p join price_current pc on pc.chain_product_id = p.id",
    )[0]


def test_measures_follow_each_observation_even_without_a_matching_pass(db, tmp_path):
    tray = replace(
        product("100", "3.00", base_unit="kg", base_quantity="1"), name="Uva blanca al peso"
    )
    run(db, (*CATEGORIES, tray), T1, tmp_path)
    assert scalar(db, "select measures from chain_product") == {"kg": "1.0000"}

    smaller = replace(tray, base_quantity=D("0.5008"), price_per_unit=D("5.9904"))
    run(db, (*CATEGORIES, smaller), T2, tmp_path)
    assert scalar(db, "select measures from chain_product") == {"kg": "0.5008"}
    assert tuple(_size(db)) == (D("0.5008"), "kg", None, None, D("5.9904"))


def test_returning_item_uses_live_unit_before_recording_a_price_change(db, tmp_path):
    from sqlalchemy.orm import Session

    from smart_basket.agent.catalog_merge import follow_merges

    sweets = replace(
        product("100", "5.75", base_unit="kg", base_quantity="0.105", price_per_unit="54.7619"),
        name="Caramelos sin azúcar 150 uds. 105 g.",
    )
    run(db, (*CATEGORIES, sweets), T1, tmp_path)
    with db.engine.begin() as conn:
        category = conn.scalar(
            text(
                "insert into category (key, name, level, base_unit) "
                "values ('sweets_return', 'Caramelos', 1, 'kg') "
                "on conflict (key) do update set name = excluded.name returning id"
            )
        )
        parent = None
        for name, unit in [("Caramelos", "kg"), ("Menta", "ud"), ("Menta dulce", "ud")]:
            parent = conn.scalar(
                text(
                    "insert into canonical_product "
                    "(category_id, name, variant_key, base_unit, merged_into) "
                    "values (:category, :name, '', :unit, :parent) "
                    "on conflict (category_id, name, variant_key) do update "
                    "set merged_into = excluded.merged_into returning id"
                ),
                {"category": category, "name": name, "unit": unit, "parent": parent},
            )
        conn.execute(
            text(
                "update chain_product set canonical_id = :old, match_method = 'rule', "
                "is_active = false"
            ),
            {"old": parent},
        )
        conn.execute(text("update chain_product_zone set is_available = false"))

    second = run(db, (*CATEGORIES, sweets), T2, tmp_path)
    assert second.prices_changed == 0
    with Session(db.engine) as session, session.begin():
        assert follow_merges(session) == 1
    assert scalar(db, "select count(*) from price_history") == 0
    assert tuple(_size(db)) == (D("0.1050"), "kg", None, None, D("54.7619"))
    assert scalar(db, "select measures from chain_product") == {"ud": "150.0000", "kg": "0.1050"}


def test_a_product_compared_in_another_measure_keeps_it_across_runs(db, tmp_path):
    from dataclasses import replace

    from sqlalchemy.orm import Session

    from smart_basket.matching.comparable import sync_comparable_sizes

    mayonnaise = replace(
        product("100", "2.15", price_per_unit="4.7778", base_quantity="0.45"),
        name="Mayonesa 430 g (450 ml)",
    )
    run(db, (*CATEGORIES, mayonnaise), T1, tmp_path)
    # Matched to a canonical compared by weight, which the product also states.
    with Session(db.engine) as session, session.begin():
        category = session.execute(
            text(
                # The fixture only empties the chains: the leaf of an earlier run is reused.
                "insert into category (key, name, level, base_unit) "
                "values ('mayonesa_store_test', 'Mayonesa', 1, 'kg') "
                "on conflict (key) do update set name = excluded.name returning id"
            )
        ).scalar_one()
        canonical = session.execute(
            text(
                "insert into canonical_product (category_id, name, variant_key, base_unit) "
                "values (:category, 'Mayonesa', '', 'kg') "
                "on conflict (category_id, name, variant_key) do update set base_unit = 'kg' "
                "returning id"
            ),
            {"category": category},
        ).scalar_one()
        for index in range(2):
            session.execute(
                text(
                    "insert into chain_product (chain_id, chain_sku, name, base_quantity, "
                    "base_unit, canonical_id, match_method) "
                    "values (:chain, :sku, 'Mayonesa 450 g', 0.45, 'kg', :canonical, 'rule')"
                ),
                {"chain": db.chain_id, "sku": f"other-{index}", "canonical": canonical},
            )
        session.execute(
            text(
                "update chain_product set canonical_id = :canonical, match_method = 'rule' "
                "where chain_sku = '100'"
            ),
            {"canonical": canonical},
        )
        sync_comparable_sizes(session)
    assert tuple(_size(db)) == (D("0.4300"), "kg", D("0.4500"), "l", D("5.0000"))

    # The same observation again changes nothing: the unit price per litre it carries is not a
    # price change of a product compared by weight.
    second = run(db, (*CATEGORIES, mayonnaise), T2, tmp_path)

    assert second.prices_changed == 0
    assert scalar(db, "select count(*) from price_history") == 0
    assert tuple(_size(db)) == (D("0.4300"), "kg", D("0.4500"), "l", D("5.0000"))

    # The chain states a smaller package: both sizes follow at once.
    smaller = replace(
        mayonnaise,
        name="Mayonesa 400 g (420 ml)",
        base_quantity=D("0.42"),
        price_per_unit=D("5.1190"),
    )
    third = run(db, (*CATEGORIES, smaller), T3, tmp_path)

    assert third.prices_changed == 1
    assert tuple(_size(db)) == (D("0.4000"), "kg", D("0.4200"), "l", D("5.3750"))
    assert scalar(db, "select measures from chain_product where chain_sku = '100'") == {
        "kg": "0.4000",
        "l": "0.4200",
    }

    # It no longer states its weight: back to the size the chain states.
    plain = replace(smaller, name="Mayonesa 420 ml")
    run(db, (*CATEGORIES, plain), T1_7, tmp_path)

    assert tuple(_size(db)) == (D("0.4200"), "l", None, None, D("5.1190"))


def test_offers_outside_the_price_are_stored_apart_and_replaced_at_each_run(db, tmp_path):
    card = OfferObservation(
        kind="loyalty_price",
        source="web",
        promo_price=D("1.19"),
        requires_loyalty=True,
        label="Club Dia",
    )
    pair = OfferObservation(
        kind="second_unit", source="web", percent=D("50"), valid_until="2026-01-14"
    )
    ended = OfferObservation(
        kind="promo_price", source="web", promo_price=D("0.99"), valid_until="2025-12-31"
    )
    seen = replace(product("100", "1.59"), offers=(card, pair, ended))

    assert run(db, (*CATEGORIES, seen), T1, tmp_path).status == "succeeded"

    stored = rows(
        db,
        "select p.kind, p.promo_price, p.percent, p.requires_loyalty, p.applied_in_price, "
        "lower(p.valid) as v_from, upper(p.valid) as v_to, p.raw_text, pz.zone_id "
        "from promotion p join promotion_target pt on pt.promotion_id = p.id "
        "join promotion_zone pz on pz.promotion_id = p.id order by p.kind",
    )
    # The shelf price stays the one everyone pays; the ended offer is not stored.
    assert scalar(db, "select price from price_current") == D("1.59")
    assert [
        (r.kind, r.promo_price, r.percent, r.requires_loyalty, r.applied_in_price, r.raw_text)
        for r in stored
    ] == [
        ("loyalty_price", D("1.19"), None, True, False, "Club Dia"),
        ("second_unit", None, D("50.00"), False, False, None),
    ]
    assert {(r.v_from, r.v_to, r.zone_id) for r in stored} == {
        (T1.date(), None, db.zone_id),
        (T1.date(), date(2026, 1, 15), db.zone_id),
    }

    # The next run no longer shows the card price: only the multi-buy is left.
    again = replace(product("100", "1.59"), offers=(pair,))
    assert run(db, (*CATEGORIES, again), T1_7, tmp_path).status == "succeeded"
    assert [r.kind for r in rows(db, "select kind from promotion")] == ["second_unit"]


def test_an_offer_end_years_out_is_read_as_no_end(db, tmp_path):
    typo = OfferObservation(
        kind="percent_off",
        source="web",
        percent=D("5"),
        valid_from="2025-11-18",
        valid_until="2202-12-01",
    )
    seen = replace(product("100", "3.45"), offers=(typo,))

    assert run(db, (*CATEGORIES, seen), T1, tmp_path).status == "succeeded"

    assert rows(db, "select lower(valid) as v_from, upper(valid) as v_to from promotion") == [
        (date(2025, 11, 18), None)
    ]


def test_a_dated_offer_ends_on_its_last_day_without_a_crawl(db, tmp_path):
    # Two shelf prices with an offer until 5 January: one with its regular price, one without
    # it. The web price without a reference is left to the next crawl.
    with_regular = replace(
        product("100", "2.00", base_quantity="1", base_unit="l"),
        regular_price=D("3.00"),
        valid_from="2026-01-01",
        valid_until="2026-01-05",
    )
    only_offer = replace(product("200", "1.50"), is_temporary=True, valid_until="2026-01-05")
    # A lasting product with an end date but no regular price keeps its price.
    lasting = replace(product("400", "2.50"), valid_until="2026-01-05")
    plain = product("300", "0.99")
    assert run(
        db, (*CATEGORIES, with_regular, only_offer, plain, lasting), T1, tmp_path
    ).status == ("succeeded")

    # Still on the last day: nothing changes.
    assert store.expire_offers(db.url, today=date(2026, 1, 5)).reverted == 0

    summary = store.expire_offers(db.url, today=date(2026, 1, 6))
    assert (summary.reverted, summary.withdrawn) == (1, 0)
    prices = dict(
        rows(
            db,
            "select p.chain_sku, c.price from price_current c "
            "join chain_product p on p.id = c.chain_product_id",
        )
    )
    assert prices == {"100": D("3.00"), "200": D("1.50"), "300": D("0.99"), "400": D("2.50")}
    ended = datetime(2026, 1, 5, 23, tzinfo=UTC)  # midnight in Madrid
    assert rows(
        db,
        "select h.price, h.valid_to, c.valid_from, c.price_per_unit from price_history h "
        "join price_current c on c.chain_product_id = h.chain_product_id",
    ) == [(D("2.00"), ended, ended, D("3.0000"))]
    available = dict(
        rows(
            db,
            "select p.chain_sku, z.is_available and p.is_active from chain_product p "
            "join chain_product_zone z on z.chain_product_id = p.id",
        )
    )
    assert available == {"100": True, "200": True, "300": True, "400": True}

    # A second pass finds nothing left to end.
    again = store.expire_offers(db.url, today=date(2026, 1, 7))
    assert (again.reverted, again.withdrawn) == (0, 0)


def test_a_web_window_without_reference_that_ends_leaves_the_product_on_sale(db, tmp_path):
    # A Gadis-style price reduction: the shelf price is the offer, with no reference and an
    # end. The calendar ends the window, but the product is still sold and keeps its price
    # until a crawl reads the chain again.
    seen = replace(product("300", "1.20"), is_temporary=True, valid_until="2026-01-05")
    run(db, (*CATEGORIES, seen), T1, tmp_path)

    summary = store.expire_offers(db.url, today=date(2026, 1, 6))

    assert (summary.reverted, summary.withdrawn) == (0, 0)
    assert scalar(db, "select price from price_current") == D("1.20")
    assert scalar(db, "select is_available from chain_product_zone") is True
    assert scalar(db, "select count(*) from price_history") == 0
    [window] = web_windows(db)
    assert (window.first_day, window.last_day) == (T1.date(), date(2026, 1, 5))


def test_a_flyer_window_without_reference_that_ends_takes_the_product_off_sale(db, tmp_path):
    class FlyerAdapter(FakeAdapter):
        retention_policy = "controlled_staples"

    # A temporary flyer product is only sold while its flyer lasts: without a reference price
    # there is nothing to go back to, so the expiry takes it off sale in the zone and chain.
    seen = replace(
        flyer_product("200", "Turrón Deluxe", price="3.99"),
        is_temporary=True,
        valid_until="2026-01-05",
    )
    ingested = ingest_catalog(
        FlyerAdapter((*CATEGORIES, seen)), "W1", data_dir=tmp_path, now=T1, database_url=db.url
    )
    assert ingested.status == "succeeded"

    summary = store.expire_offers(db.url, today=date(2026, 1, 6))

    assert (summary.reverted, summary.withdrawn) == (0, 1)
    assert scalar(db, "select price from price_current") == D("3.99")
    assert rows(
        db,
        "select z.is_available, p.is_active from chain_product p "
        "join chain_product_zone z on z.chain_product_id = p.id",
    ) == [(False, False)]


def test_a_dia_offer_in_the_price_leaves_its_window_and_ends_when_the_price_rises(db, tmp_path):
    reduced = dia_product("100", price=2.99, struck=3.35, promo=True)
    assert (reduced.price, reduced.regular_price, reduced.offers) == (D("2.99"), D("3.35"), ())

    run(db, (*CATEGORIES, reduced), T1, tmp_path)

    [window] = web_windows(db)
    assert (window.promo_price, window.reference_price) == (D("2.99"), D("3.35"))
    assert (window.first_day, window.last_day) == (T1.date(), None)
    assert scalar(db, "select price from price_current") == D("2.99")

    # The offer is gone and the shelf price is back up: its window stays, ended, as history.
    full_price = dia_product("100", price=3.35, struck=3.35, promo=False)
    assert run(db, (*CATEGORIES, full_price), T2, tmp_path).status == "succeeded"

    [ended] = web_windows(db)
    assert ended.id == window.id
    assert (ended.promo_price, ended.reference_price, ended.last_day) == (
        D("2.99"),
        D("3.35"),
        T1.date(),
    )
    assert scalar(db, "select price from price_current") == D("3.35")


def test_a_gadis_price_reduction_is_stored_as_a_window_ending_on_its_last_day(db, tmp_path):
    icon = "TBO ROJO (tienes buen ojo)"
    reduced = gadis_product("100", price=1.99, icon=icon, end="2026-12-16")
    assert (reduced.price, reduced.regular_price, reduced.valid_until) == (
        D("1.99"),
        None,
        "2026-12-16",
    )

    run(db, (*CATEGORIES, reduced), T1, tmp_path)

    [window] = web_windows(db)
    assert (window.promo_price, window.reference_price) == (D("1.99"), None)
    assert (window.first_day, window.last_day) == (T1.date(), date(2026, 12, 16))

    # The same offer on the next run keeps its row instead of adding a second one.
    run(db, (*CATEGORIES, reduced), T2, tmp_path)

    [again] = web_windows(db)
    assert again.id == window.id
    assert (again.first_day, again.last_day) == (T1.date(), date(2026, 12, 16))


def test_a_gadis_offer_whose_end_has_already_passed_records_no_window(db, tmp_path):
    # The chain still lists yesterday's TBO ROJO: the offer is over, so its stale end date
    # must not become a week-long offer starting today. The observed price stands.
    stale = gadis_product("100", price=1.99, icon="TBO ROJO (tienes buen ojo)", end="2025-12-31")
    assert (stale.price, stale.regular_price, stale.valid_until) == (
        D("1.99"),
        None,
        "2025-12-31",
    )

    assert run(db, (*CATEGORIES, stale), T1, tmp_path).status == "succeeded"

    assert web_windows(db) == []
    assert scalar(db, "select price from price_current") == D("1.99")
    assert scalar(db, "select is_available from chain_product_zone") is True


def test_an_undated_web_offer_is_stored_open_and_kept_across_runs(db, tmp_path):
    seen = web_offer("100", "2.00", regular_price="3.00")

    assert run(db, (*CATEGORIES, seen), T1, tmp_path).status == "succeeded"

    [first] = web_windows(db)
    assert (first.promo_price, first.reference_price) == (D("2.00"), D("3.00"))
    assert (first.first_day, first.last_day) == (T1.date(), None)

    assert run(db, (*CATEGORIES, seen), T2, tmp_path).status == "succeeded"

    [again] = web_windows(db)
    assert again.id == first.id
    assert (again.first_day, again.last_day) == (T1.date(), None)


def test_a_dated_web_offer_seen_again_with_a_later_end_keeps_its_row(db, tmp_path):
    seen = replace(
        web_offer("100", "2.00", regular_price="3.00"),
        valid_from="2026-01-01",
        valid_until="2026-01-05",
    )
    run(db, (*CATEGORIES, seen), T1, tmp_path)
    [first] = web_windows(db)

    longer = replace(seen, valid_until="2026-01-10")
    run(db, (*CATEGORIES, longer), T2, tmp_path)

    [again] = web_windows(db)
    assert again.id == first.id
    assert (again.first_day, again.last_day) == (date(2026, 1, 1), date(2026, 1, 10))


def test_a_web_offer_that_changes_price_ends_the_old_window_and_starts_a_new_one(db, tmp_path):
    seen = replace(
        web_offer("100", "2.00", regular_price="3.00"),
        valid_from="2026-01-01",
        valid_until="2026-01-05",
    )
    run(db, (*CATEGORIES, seen), T1, tmp_path)

    changed = replace(seen, price=D("1.80"), valid_from="2026-01-02")
    run(db, (*CATEGORIES, changed), T2, tmp_path)

    assert [
        (window.promo_price, window.first_day, window.last_day) for window in web_windows(db)
    ] == [
        (D("2.00"), date(2026, 1, 1), date(2026, 1, 1)),
        (D("1.80"), date(2026, 1, 2), date(2026, 1, 5)),
    ]


def test_a_product_seen_without_its_offer_ends_the_window_instead_of_deleting_it(db, tmp_path):
    run(db, (*CATEGORIES, web_offer("100", "2.00", regular_price="3.00")), T1, tmp_path)
    [window] = web_windows(db)

    assert run(db, (*CATEGORIES, product("100", "3.00")), T2, tmp_path).status == "succeeded"

    [ended] = web_windows(db)
    assert ended.id == window.id
    assert ended.last_day == date(2026, 1, 1)


def test_a_partial_run_does_not_end_the_web_windows_it_stops_seeing(db, tmp_path):
    fillers = [product(f"20{i}", "1.00") for i in range(3)]
    run(
        db,
        (*CATEGORIES, web_offer("100", "2.00", regular_price="3.00"), *fillers),
        T1,
        tmp_path,
    )

    # Too few products seen: the catalog is not trusted, so the absence proves nothing.
    second = run(db, (*CATEGORIES, product("100", "3.00")), T2, tmp_path)

    assert second.status == "partial"
    [window] = web_windows(db)
    assert window.last_day is None


def test_a_window_that_starts_on_the_observation_day_is_deleted_when_the_offer_is_gone(
    db, tmp_path
):
    run(db, (*CATEGORIES, web_offer("100", "2.00", regular_price="3.00")), T1, tmp_path)
    assert len(web_windows(db)) == 1

    # Ending this window the day before would leave an empty range.
    run(db, (*CATEGORIES, product("100", "3.00")), T1, tmp_path)

    assert web_windows(db) == []


def test_an_open_web_offer_never_expires(db, tmp_path):
    run(db, (*CATEGORIES, web_offer("100", "2.00", regular_price="3.00")), T1, tmp_path)

    summary = store.expire_offers(db.url, today=date(2027, 1, 1))

    assert (summary.reverted, summary.withdrawn) == (0, 0)
    assert scalar(db, "select price from price_current") == D("2.00")
    assert scalar(db, "select is_available from chain_product_zone") is True


def test_an_ended_web_offer_is_not_expired_again_when_the_regular_price_is_back(db, tmp_path):
    seen = replace(
        web_offer("100", "2.00", regular_price="3.00"),
        valid_from="2026-01-01",
        valid_until="2026-01-05",
    )
    run(db, (*CATEGORIES, seen), T1, tmp_path)
    run(db, (*CATEGORIES, product("100", "3.00")), T2, tmp_path)

    summary = store.expire_offers(db.url, today=date(2026, 1, 10))

    assert (summary.reverted, summary.withdrawn) == (0, 0)
    assert scalar(db, "select price from price_current") == D("3.00")
    assert scalar(db, "select count(*) from price_history") == 1


def test_the_effective_price_of_a_web_offer_in_its_four_cases(db, tmp_path):
    until = "2026-01-05"
    still_on = web_offer("100", "2.00", regular_price="3.00", valid_until=until)
    with_reference = web_offer("200", "1.50", regular_price="2.50", valid_until=until)
    without_reference = replace(product("300", "1.20"), is_temporary=True, valid_until=until)
    open_offer = web_offer("400", "2.00", regular_price="3.00")
    run(
        db,
        (*CATEGORIES, still_on, with_reference, without_reference, open_offer),
        T1,
        tmp_path,
    )

    def prices():
        return dict(
            rows(
                db,
                "select p.chain_sku, c.price from price_current c "
                "join chain_product p on p.id = c.chain_product_id",
            )
        )

    # Still on: its last day keeps the observed price.
    assert store.expire_offers(db.url, today=date(2026, 1, 5)).reverted == 0
    assert prices() == {"100": D("2.00"), "200": D("1.50"), "300": D("1.20"), "400": D("2.00")}

    # Past its end: one with a reference returns to it; one without keeps its price and stays
    # on sale, since only the next crawl can bring the chain's real price.
    summary = store.expire_offers(db.url, today=date(2026, 1, 6))
    assert (summary.reverted, summary.withdrawn) == (2, 0)
    assert prices() == {"100": D("3.00"), "200": D("2.50"), "300": D("1.20"), "400": D("2.00")}
    available = dict(
        rows(
            db,
            "select p.chain_sku, z.is_available from chain_product p "
            "join chain_product_zone z on z.chain_product_id = p.id",
        )
    )
    assert available["300"] is True
    assert available["400"] is True

    # An offer without an end keeps its price until a run sees it gone.
    assert store.expire_offers(db.url, today=date(2026, 12, 31)).reverted == 0
    assert prices()["400"] == D("2.00")
    run(db, (*CATEGORIES, product("100", "3.00"), product("400", "3.00")), T1_7, tmp_path)
    assert prices()["400"] == D("3.00")
    [window] = [w for w in web_windows(db) if w.sku == "400"]
    assert window.last_day == date(2026, 1, 7)


def test_the_announced_previous_price_is_stored_and_cleared(db, tmp_path):
    announced = replace(product("100", "4.50"), announced_previous_price=D("5.00"))
    run(db, (*CATEGORIES, announced), T1, tmp_path)
    assert scalar(db, "select announced_previous_price from price_current") == D("5.00")

    # A later observation without it clears the column even when the price is the same.
    run(db, (*CATEGORIES, product("100", "4.50")), T2, tmp_path)
    assert scalar(db, "select announced_previous_price from price_current") is None

    # A new announcement on the same price is stored without a price change.
    again = replace(product("100", "4.50"), announced_previous_price=D("6.00"))
    run(db, (*CATEGORIES, again), T3, tmp_path)
    assert scalar(db, "select announced_previous_price from price_current") == D("6.00")
    assert scalar(db, "select count(*) from price_history") == 0


def test_an_offer_replaced_at_the_same_price_is_not_expired_with_its_old_reference(db, tmp_path):
    # Given an offer whose window the store closed itself, the promo price unchanged but a new
    # regular price: the old window ends the day before and a new one starts.
    seen = web_offer("100", "2.00", regular_price="3.00", valid_until="2026-01-05")
    run(db, (*CATEGORIES, seen), T1, tmp_path)
    replaced = web_offer("100", "2.00", regular_price="3.50", valid_until="2026-01-05")
    run(db, (*CATEGORIES, replaced), T2, tmp_path)
    assert [
        (window.reference_price, window.first_day, window.last_day) for window in web_windows(db)
    ] == [
        (D("3.00"), date(2026, 1, 1), date(2026, 1, 1)),
        (D("3.50"), date(2026, 1, 2), date(2026, 1, 5)),
    ]

    # When the expiry runs while the new window is on, the closed old one is not the offer
    # that ended: its reference must not come back and no history row may be invented.
    still_on = store.expire_offers(db.url, today=date(2026, 1, 3))
    assert (still_on.reverted, still_on.withdrawn) == (0, 0)
    assert scalar(db, "select price from price_current") == D("2.00")
    assert scalar(db, "select count(*) from price_history") == 0

    # Then the new window's own last day passes, and only that window is reverted, to its own
    # reference: one revert, one history row.
    past_its_end = store.expire_offers(db.url, today=date(2026, 1, 6))
    assert (past_its_end.reverted, past_its_end.withdrawn) == (1, 0)
    assert scalar(db, "select price from price_current") == D("3.50")
    assert rows(db, "select price from price_history") == [(D("2.00"),)]


def test_a_price_the_chain_stops_calling_an_offer_is_not_reverted_or_withdrawn(db, tmp_path):
    # Given a dated offer, when a succeeded run sees the same price without the "before" price
    # and closes the window itself.
    seen = web_offer("100", "2.00", regular_price="3.00", valid_until="2026-01-05")
    run(db, (*CATEGORIES, seen), T1, tmp_path)
    assert run(db, (*CATEGORIES, product("100", "2.00")), T2, tmp_path).status == "succeeded"
    [window] = web_windows(db)
    assert (window.first_day, window.last_day) == (date(2026, 1, 1), date(2026, 1, 1))

    # Then the expiry does not read that closed window as the offer coming to an end: the
    # price stays the one the chain shows and the product stays on sale.
    summary = store.expire_offers(db.url, today=date(2026, 1, 6))

    assert (summary.reverted, summary.withdrawn) == (0, 0)
    assert scalar(db, "select price from price_current") == D("2.00")
    assert scalar(db, "select is_available from chain_product_zone") is True
    assert scalar(db, "select count(*) from price_history") == 0


def test_the_date_expiry_clears_the_announced_previous_price_of_the_offer(db, tmp_path):
    # Given a dated offer that announces a previous price, when its last day passes.
    seen = replace(
        web_offer("100", "2.00", regular_price="3.00", valid_until="2026-01-05"),
        announced_previous_price=D("2.50"),
    )
    run(db, (*CATEGORIES, seen), T1, tmp_path)
    assert scalar(db, "select announced_previous_price from price_current") == D("2.50")

    summary = store.expire_offers(db.url, today=date(2026, 1, 6))

    # Then the price goes back to the reference and the announcement goes with the offer.
    assert (summary.reverted, summary.withdrawn) == (1, 0)
    current = rows(db, "select price, announced_previous_price from price_current")[0]
    assert (current.price, current.announced_previous_price) == (D("3.00"), None)
    assert rows(db, "select price from price_history") == [(D("2.00"),)]


def test_an_offer_whose_end_had_passed_is_recorded_once_however_many_runs_see_it(db, tmp_path):
    # Given a chain that still lists an offer that ended before the run: the window matches no
    # window of the product, so it must not be inserted again by every run.
    stale = replace(
        web_offer("100", "2.00", regular_price="3.00"),
        valid_from="2025-12-20",
        valid_until="2025-12-24",
    )

    assert run(db, (*CATEGORIES, stale), T1, tmp_path).status == "succeeded"
    assert run(db, (*CATEGORIES, stale), T2, tmp_path).status == "succeeded"

    assert [
        (window.promo_price, window.reference_price, window.first_day, window.last_day)
        for window in web_windows(db)
    ] == [(D("2.00"), D("3.00"), date(2025, 12, 20), date(2025, 12, 24))]


def test_an_offer_that_ends_before_it_starts_lasts_a_week(db, tmp_path):
    # Given an end before the start, which is a typo in the chain's page, the offer lasts the
    # week it always lasted instead of being read as one without an end.
    typo = replace(
        web_offer("100", "2.00", regular_price="3.00"),
        valid_from="2026-01-01",
        valid_until="2025-12-30",
    )

    run(db, (*CATEGORIES, typo), T1, tmp_path)

    [window] = web_windows(db)
    assert (window.first_day, window.last_day) == (date(2026, 1, 1), date(2026, 1, 8))
