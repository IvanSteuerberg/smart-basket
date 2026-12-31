"""Replaying the archived responses into web offer windows, against a real PostgreSQL.

Skipped unless TEST_DATABASE_URL points at a disposable database (CI sets it). The chains, the
zones and the archives are synthetic: a run is an `ingest_run` row with its `raw_response` rows
and the gzipped bodies under `DATA_DIR`, as a crawl would have left them.
"""

import gzip
import hashlib
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, text

from smart_basket.db.migrate import alembic_config
from smart_basket.ingestion.aldi import ALGOLIA_QUERY_URL
from smart_basket.ingestion.alimerka import GRID_URL, ZIP_URL
from smart_basket.ingestion.backfill import (
    PROMOTION_PARSERS,
    PromotionBackfillError,
    backfill_promotions,
)

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

DIA_URL = "https://www.dia.es/api/v1/plp-insight/plp/quesos/curado/c/L2007?navigation=L2007&page=1"
DIA_BOOTSTRAP_URL = "https://www.dia.es/api/v1/plp-insight/plp/campaigns"
GADIS_URL = (
    "https://catalog.gadisline.com/api/v3/catalog/products/search?page_number=0"
    "&rows_per_page=24&keep_request=false&order_field=relevance&sort_type=asc"
)
LUPA_URL = "/santander/alimentacion/aceites?p=1"
LUPA_HOME_URL = "/santander/"
ALIMERKA_URL = f"{GRID_URL}?cgid=10101&start=0&sz=100"
ALIMERKA_ZIP_URL = f"{ZIP_URL}?consent=true&zipcode=24001"
ECI_URL = "/supermercado/alimentacion-general/"
ECI_HOME_URL = "/supermercado/"
TBO_ROJO = "TBO ROJO (tienes buen ojo)"
ALDI_URL = f"{ALGOLIA_QUERY_URL}?category=ofertas&page=0"
# Madrid midnight on 30 Nov, 1, 12 and 15 Dec 2026, as Aldi quotes an offer's validity.
ALDI_FROM = 1795993200
ALDI_DEC_01 = 1796079600
ALDI_DEC_12 = 1797030000
ALDI_DEC_15 = 1797289200
ALDI_UNTIL = 1796597999  # 6 Dec 2026


@dataclass(frozen=True)
class Db:
    url: str
    engine: Engine


@dataclass(frozen=True)
class Shop:
    """A chain with one zone, as the seed loader would leave them."""

    code: str
    chain_id: int
    zone_id: int
    zone_code: str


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
    return Db(url=URL, engine=engine)


def shop(db: Db, code: str = "dia", zone_code: str = "24001") -> Shop:
    """Seed one chain and one zone of the kind its adapter crawls by."""
    kind = "chain" if code == "aldi" else "postal_code"
    with db.engine.begin() as conn:
        chain_id = conn.execute(
            text("insert into chain (code, name) values (:code, :name) returning id"),
            {"code": code, "name": code.title()},
        ).scalar_one()
        zone_id = conn.execute(
            text(
                "insert into zone (chain_id, kind, code) values (:chain, :kind, :code) returning id"
            ),
            {"chain": chain_id, "kind": kind, "code": zone_code},
        ).scalar_one()
    return Shop(code=code, chain_id=chain_id, zone_id=zone_id, zone_code=zone_code)


def rows(db: Db, sql: str, **params):
    with db.engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def scalar(db: Db, sql: str, **params):
    with db.engine.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


def product_row(db: Db, shop: Shop, sku: str) -> int:
    """A product the crawl of an earlier run left in the catalog."""
    with db.engine.begin() as conn:
        return conn.execute(
            text(
                "insert into chain_product (chain_id, chain_sku, name) "
                "values (:chain, :sku, :name) returning id"
            ),
            {"chain": shop.chain_id, "sku": sku, "name": f"Producto {sku}"},
        ).scalar_one()


def seed_price(db: Db, shop: Shop, product_id: int, price: str, *, last_seen: date) -> None:
    """The price row a crawl left, which the backfill must never touch."""
    at = datetime.combine(last_seen, time(10), tzinfo=UTC)
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "insert into price_current (chain_product_id, zone_id, price, price_per_unit, "
                "valid_from, last_seen_at) values (:product, :zone, :price, :price, :at, :at)"
            ),
            {"product": product_id, "zone": shop.zone_id, "price": D(price), "at": at},
        )


def raw_row(
    db: Db, *, run_id: int, path: str, url: str = DIA_URL, day: date = date(2026, 11, 20)
) -> None:
    """One more `raw_response` row of a run, for the paths the archive lost or never had."""
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "insert into raw_response (run_id, url, fetched_at, status_code, sha256, path) "
                "values (:run, :url, :at, 200, :sha, :path)"
            ),
            {
                "run": run_id,
                "url": url,
                "at": datetime.combine(day, time(11), tzinfo=UTC),
                "sha": "0" * 64,
                "path": path,
            },
        )


def archive(
    db: Db,
    data_dir: Path,
    *,
    shop: Shop,
    day: date,
    status: str = "succeeded",
    responses: tuple[tuple[str, bytes], ...] = (),
) -> int:
    """One archived run: its `ingest_run`, one `raw_response` per body and the gzipped files."""
    started = datetime.combine(day, time(6), tzinfo=UTC)
    with db.engine.begin() as conn:
        run_id = conn.execute(
            text(
                "insert into ingest_run (chain_id, zone_id, kind, started_at, finished_at, "
                "status) values (:chain, :zone, 'catalog', :at, :at, :status) returning id"
            ),
            {"chain": shop.chain_id, "zone": shop.zone_id, "at": started, "status": status},
        ).scalar_one()
        for index, (url, body) in enumerate(responses):
            digest = hashlib.sha256(body).hexdigest()
            path = f"raw/{shop.code}/{day.isoformat()}/{digest}.json.gz"
            target = data_dir / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(gzip.compress(body))
            conn.execute(
                text(
                    "insert into raw_response (run_id, url, fetched_at, status_code, sha256, "
                    "path) values (:run, :url, :at, 200, :sha, :path)"
                ),
                {
                    "run": run_id,
                    "url": url,
                    "at": started + timedelta(minutes=index),
                    "sha": digest,
                    "path": path,
                },
            )
    return run_id


def dia_body(sku: str, *, price: float, struck: float | None = None, promo: bool = False) -> bytes:
    """A Día listing page with a single product, as its PLP endpoint answers it."""
    return json.dumps(
        {
            "plp_items": [
                {
                    "object_id": sku,
                    "display_name": f"Producto {sku} 1 l",
                    "prices": {
                        "price": price,
                        "strikethrough_price": struck if struck is not None else price,
                        "is_club_price": False,
                        "is_promo_price": promo,
                    },
                }
            ]
        }
    ).encode()


def gadis_body(sku: str, *, price: float, end: str) -> bytes:
    """A Gadis search page with a single product carrying one price-reduction icon."""
    return json.dumps(
        {
            "elements": [
                {
                    "product_code": sku,
                    "commercial_description": [{"language": "ES", "value": f"Producto {sku} 1 l"}],
                    "price": price,
                    "offers": [
                        {
                            "icon": {"name": TBO_ROJO},
                            "type": "DIPTYCH",
                            "end_date": end,
                            "is_gift": False,
                        }
                    ],
                }
            ]
        }
    ).encode()


def lupa_body(sku: str, *, price: str, struck: str) -> bytes:
    """A Lupa category page with one card carrying a struck-through old price."""
    return f"""
<ul>
  <li class="item product product-item">
    <a class="product-item-link" href="/santander/aceite-{sku}">Aceite de oliva 1 l</a>
    <span data-price-amount="{price}" data-price-type="finalPrice">{price}</span>
    <span data-price-amount="{struck}" data-price-type="oldPrice">{struck}</span>
    <form data-product-sku="{sku}"></form>
  </li>
</ul>
""".encode()


def alimerka_body(sku: str, *, price: str, struck: str) -> bytes:
    """An Alimerka grid with one tile carrying a struck-through regular price."""
    return f"""
<div data-pid="{sku}">
  <div class="pdp-link">
    <a class="link" href="https://www.alimerkaonline.es/{sku}.html">LECHE ENTERA 1 L.</a>
  </div>
  <div class="price"><span class="d-flex flex-column">
    <span class="strike-through list font-size-reduced">
      <span class="value" content="{struck}"><span class="sr-only">Price reduced from</span>
      {struck} &euro;</span>
    </span>
    <span class="sales"><span class="value" content="{price}">{price} &euro;</span></span>
  </span></div>
</div>
""".encode()


def eci_body(rows: tuple[tuple[str, str, str | None], ...]) -> bytes:
    """An El Corte Inglés listing with one card per `(sku, price, original)` row."""
    cards = ["<span>Envío a</span><span>24001</span>"]
    for sku, price, original in rows:
        url = f"/supermercado/{sku}-producto/"
        original_div = (
            f'<div class="food-prices__price--original">{original} &euro;</div>'
            if original is not None
            else ""
        )
        cards.append(
            f'<div class="artwork product food-product-preview-responsive">'
            f'<div class="food-product-preview-responsive__image_block" data-lr-plp-to-pdp="{url}">'
            f'<a class="food-product-preview-responsive__link" href="{url}">'
            f'<div class="food-product-preview-responsive__image">'
            f'<img src="https://cdn.example.com/{sku}.jpg" alt="producto" /></div></a></div>'
            f'<div class="food-prices"><div class="food-prices__price">{price} &euro;</div>'
            f"{original_div}</div>"
            f'<a class="food-product-preview-responsive__description" href="{url}">'
            f"Producto {sku}</a>"
            f'<span class="food-product-preview-responsive__sale_type">ud</span>'
            f"</div>"
        )
    return "".join(cards).encode()


def aldi_body(
    sku: str,
    *,
    price: float,
    struck: float | None = None,
    valid_from: int | None = None,
    valid_until: int | None = None,
) -> bytes:
    """An Aldi Algolia page with one hit, quoting the offer dates when it has any."""
    current_price: dict[str, object] = {"priceValue": price}
    if struck is not None:
        current_price["strikePrice"] = {"strikePriceValue": struck}
    if valid_from is not None:
        current_price["validFrom"] = valid_from
    if valid_until is not None:
        current_price["validUntil"] = valid_until
    return json.dumps(
        {"hits": [{"objectID": sku, "name": f"Producto {sku}", "currentPrice": current_price}]}
    ).encode()


def live_window(
    db: Db,
    shop: Shop,
    product_id: int,
    *,
    sku: str,
    first: date,
    last: date | None,
    promo: str,
    reference: str | None,
    source: str = "web",
) -> int:
    """A window another run (or the flyer reader) already wrote, as the table holds it."""
    bounds = "[]" if last is not None else "[)"
    with db.engine.begin() as conn:
        promotion_id = conn.execute(
            text(
                "insert into promotion (chain_id, kind, promo_price, reference_price, "
                "applied_in_price, valid, source, source_ref) values (:chain, 'promo_price', "
                ":promo, :reference, true, daterange(:first, :last, cast(:bounds as text)), "
                ":source, :sku) returning id"
            ),
            {
                "chain": shop.chain_id,
                "promo": D(promo),
                "reference": None if reference is None else D(reference),
                "first": first,
                "last": last,
                "bounds": bounds,
                "source": source,
                "sku": sku,
            },
        ).scalar_one()
        conn.execute(
            text(
                "insert into promotion_target (promotion_id, chain_product_id) "
                "values (:promotion, :product)"
            ),
            {"promotion": promotion_id, "product": product_id},
        )
        conn.execute(
            text("insert into promotion_zone (promotion_id, zone_id) values (:promotion, :zone)"),
            {"promotion": promotion_id, "zone": shop.zone_id},
        )
    return promotion_id


def web_windows(db: Db):
    """The web price windows with their inclusive first and last day."""
    return rows(
        db,
        "select p.id, p.source_ref as sku, p.promo_price, p.reference_price, p.run_id, "
        "lower(p.valid) as first_day, "
        "case when upper_inf(p.valid) then null else upper(p.valid) - 1 end as last_day "
        "from promotion p join promotion_target pt on pt.promotion_id = p.id "
        "join promotion_zone pz on pz.promotion_id = p.id "
        "where p.applied_in_price and p.source = 'web' order by p.id",
    )


def promotion_table(db: Db) -> list:
    """Every `promotion` row a second run could change, for the idempotency check."""
    return rows(
        db,
        "select id, chain_id, kind, promo_price, reference_price, applied_in_price, valid, "
        "source, source_ref, run_id from promotion order by id",
    )


def second_run_changes_nothing(db: Db, tmp_path: Path, chain: str) -> list:
    """Replay a chain twice and return the promotion table the first run left (E4a pattern)."""
    backfill_promotions(chain, data_dir=tmp_path, database_url=db.url)
    first = promotion_table(db)
    again = backfill_promotions(chain, data_dir=tmp_path, database_url=db.url)
    assert (again.inserted, again.closed, again.capped, again.conflicts) == (0, 0, 0, 0)
    assert again.covered == 1
    assert promotion_table(db) == first
    return first


#: One archived product page and one archived non-product page per HTML chain, with the SKU.
HTML_PAGES = [
    (
        "lupa",
        "100",
        LUPA_URL,
        LUPA_HOME_URL,
        lupa_body("100", price="2.99", struck="3.35"),
        b"<html><body>home</body></html>",
    ),
    (
        "alimerka",
        "10032140",
        ALIMERKA_URL,
        ALIMERKA_ZIP_URL,
        alimerka_body("10032140", price="2.99", struck="3.35"),
        b'{"action": "Stores-FindByZipcode"}',
    ),
    (
        "elcorteingles",
        "B9001",
        ECI_URL,
        ECI_HOME_URL,
        eci_body((("B9001", "2.99", "3.35"),)),
        b"<html><body>home</body></html>",
    ),
]
HTML_PAGE_ARGS = ("chain", "sku", "product_url", "other_url", "product_body", "other_body")


def test_two_runs_leave_one_window_ending_the_day_before_the_second(db, tmp_path):
    shop_ = shop(db)
    product_row(db, shop_, "100")
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=((DIA_URL, dia_body("100", price=2.99, struck=3.35, promo=True)),),
    )
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 27),
        responses=((DIA_URL, dia_body("100", price=3.35)),),
    )

    summary = backfill_promotions("dia", data_dir=tmp_path, database_url=db.url)

    assert (len(summary.runs), summary.inserted, summary.closed) == (2, 1, 1)
    [window] = web_windows(db)
    assert (window.sku, window.promo_price, window.reference_price) == ("100", D("2.99"), D("3.35"))
    assert (window.first_day, window.last_day) == (date(2026, 11, 20), date(2026, 11, 26))


def test_running_the_backfill_again_changes_nothing(db, tmp_path):
    shop_ = shop(db)
    product_row(db, shop_, "100")
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=((DIA_URL, dia_body("100", price=2.99, struck=3.35, promo=True)),),
    )
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 27),
        responses=((DIA_URL, dia_body("100", price=3.35)),),
    )

    backfill_promotions("dia", data_dir=tmp_path, database_url=db.url)
    first = promotion_table(db)
    again = backfill_promotions("dia", data_dir=tmp_path, database_url=db.url)

    assert (again.inserted, again.closed, again.covered) == (0, 0, 1)
    assert promotion_table(db) == first
    assert len(first) == 1


def test_a_window_a_later_run_wrote_is_untouched_and_caps_the_backfilled_one(db, tmp_path):
    shop_ = shop(db)
    product_id = product_row(db, shop_, "100")
    live_window(
        db,
        shop_,
        product_id,
        sku="100",
        first=date(2026, 11, 25),
        last=None,
        promo="1.20",
        reference="3.35",
    )
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=((DIA_URL, dia_body("100", price=2.99, struck=3.35, promo=True)),),
    )

    summary = backfill_promotions("dia", data_dir=tmp_path, database_url=db.url)

    assert (summary.inserted, summary.capped) == (1, 1)
    backfilled, later = sorted(web_windows(db), key=lambda window: window.first_day)
    assert (backfilled.promo_price, backfilled.first_day, backfilled.last_day) == (
        D("2.99"),
        date(2026, 11, 20),
        date(2026, 11, 24),
    )
    # The window the later run wrote is not touched: not ended, not moved.
    assert (later.promo_price, later.first_day, later.last_day) == (
        D("1.20"),
        date(2026, 11, 25),
        None,
    )


def test_an_offer_that_started_the_same_day_conflicts_and_nothing_is_written(db, tmp_path):
    shop_ = shop(db)
    product_id = product_row(db, shop_, "100")
    existing = live_window(
        db,
        shop_,
        product_id,
        sku="100",
        first=date(2026, 11, 20),
        last=date(2026, 11, 26),
        promo="2.50",
        reference="3.35",
    )
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=((DIA_URL, dia_body("100", price=2.99, struck=3.35, promo=True)),),
    )

    summary = backfill_promotions("dia", data_dir=tmp_path, database_url=db.url)

    assert (summary.inserted, summary.conflicts, summary.closed) == (0, 1, 0)
    [window] = web_windows(db)
    assert window.id == existing
    assert (window.promo_price, window.first_day, window.last_day) == (
        D("2.50"),
        date(2026, 11, 20),
        date(2026, 11, 26),
    )


def test_a_partial_run_records_offers_but_closes_nothing(db, tmp_path):
    shop_ = shop(db)
    product_id = product_row(db, shop_, "100")
    live_window(
        db,
        shop_,
        product_id,
        sku="100",
        first=date(2026, 11, 20),
        last=None,
        promo="2.99",
        reference="3.35",
    )
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 27),
        status="partial",
        responses=((DIA_URL, dia_body("100", price=3.35)),),
    )

    partial = backfill_promotions("dia", data_dir=tmp_path, database_url=db.url)

    assert (partial.inserted, partial.closed) == (0, 0)
    [still_open] = web_windows(db)
    assert still_open.last_day is None

    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 28),
        responses=((DIA_URL, dia_body("100", price=3.35)),),
    )
    succeeded = backfill_promotions("dia", data_dir=tmp_path, database_url=db.url)

    assert (succeeded.inserted, succeeded.closed) == (0, 1)
    [ended] = web_windows(db)
    assert ended.last_day == date(2026, 11, 27)


def test_a_gadis_reduction_is_written_to_its_last_day_without_a_reference(db, tmp_path):
    shop_ = shop(db, "gadis")
    product_row(db, shop_, "100")
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=((GADIS_URL, gadis_body("100", price=1.99, end="2026-11-30")),),
    )

    summary = backfill_promotions("gadis", data_dir=tmp_path, database_url=db.url)

    assert summary.inserted == 1
    [window] = web_windows(db)
    assert (window.promo_price, window.reference_price) == (D("1.99"), None)
    assert (window.first_day, window.last_day) == (date(2026, 11, 20), date(2026, 11, 30))


def test_a_gadis_offer_that_had_already_ended_writes_nothing(db, tmp_path):
    shop_ = shop(db, "gadis")
    product_row(db, shop_, "100")
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=((GADIS_URL, gadis_body("100", price=1.99, end="2026-11-10")),),
    )

    summary = backfill_promotions("gadis", data_dir=tmp_path, database_url=db.url)

    assert (summary.inserted, summary.covered) == (0, 0)
    assert web_windows(db) == []


def test_broken_archive_entries_are_counted_and_the_rest_is_replayed(db, tmp_path, caplog):
    caplog.set_level("WARNING", logger="smart_basket.ingestion")
    shop_ = shop(db)
    product_row(db, shop_, "100")
    run_id = archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=(
            (DIA_URL, dia_body("100", price=2.99, struck=3.35, promo=True)),
            (DIA_BOOTSTRAP_URL, b'{"menu_analytics": {}}'),
        ),
    )
    raw_row(db, run_id=run_id, path="raw/dia/2026-11-20/missing.json.gz")
    raw_row(db, run_id=run_id, path="../outside.json.gz")
    broken = tmp_path / "raw" / "dia" / "2026-11-20" / "broken.json.gz"
    broken.write_bytes(gzip.compress(b"<html>no json</html>"))
    raw_row(db, run_id=run_id, path="raw/dia/2026-11-20/broken.json.gz")

    summary = backfill_promotions("dia", data_dir=tmp_path, database_url=db.url)

    assert (summary.files, summary.missing, summary.outside, summary.unreadable) == (5, 1, 1, 2)
    # The one readable listing still wrote its window.
    assert summary.inserted == 1
    assert len(web_windows(db)) == 1
    assert "skipping raw response outside the data directory" in caplog.text
    assert "skipping missing raw response" in caplog.text


def test_an_unknown_sku_is_counted_and_prices_are_never_written(db, tmp_path):
    shop_ = shop(db)
    product_id = product_row(db, shop_, "100")
    seed_price(db, shop_, product_id, "3.35", last_seen=date(2026, 11, 20))
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=(
            (DIA_URL, dia_body("100", price=2.99, struck=3.35, promo=True)),
            (DIA_URL, dia_body("999", price=1.99, struck=2.50, promo=True)),
        ),
    )

    summary = backfill_promotions("dia", data_dir=tmp_path, database_url=db.url)

    assert summary.unknown_products == 1
    [window] = web_windows(db)
    assert window.sku == "100"
    at = datetime.combine(date(2026, 11, 20), time(10), tzinfo=UTC)
    current = rows(db, "select price, price_per_unit, valid_from, last_seen_at from price_current")
    assert current == [(D("3.35"), D("3.35"), at, at)]
    assert scalar(db, "select count(*) from price_history") == 0
    assert scalar(db, "select count(*) from chain_product_zone") == 0
    assert scalar(db, "select count(*) from chain_product") == 1


def test_a_zone_limit_replays_only_that_zone(db, tmp_path):
    shop_ = shop(db)
    with db.engine.begin() as conn:
        other_zone = conn.execute(
            text(
                "insert into zone (chain_id, kind, code) values (:chain, 'postal_code', '28001') "
                "returning id"
            ),
            {"chain": shop_.chain_id},
        ).scalar_one()
    product_row(db, shop_, "100")
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=((DIA_URL, dia_body("100", price=2.99, struck=3.35, promo=True)),),
    )
    other = Shop(code=shop_.code, chain_id=shop_.chain_id, zone_id=other_zone, zone_code="28001")
    archive(
        db,
        tmp_path,
        shop=other,
        day=date(2026, 11, 20),
        responses=((DIA_URL, dia_body("100", price=2.99, struck=3.35, promo=True)),),
    )

    summary = backfill_promotions("dia", data_dir=tmp_path, zone_code="24001", database_url=db.url)

    assert len(summary.runs) == 1
    assert summary.inserted == 1
    assert (
        scalar(db, "select count(*) from promotion_zone where zone_id = :zone", zone=other_zone)
        == 0
    )


def test_a_run_without_a_zone_is_skipped_and_counted(db, tmp_path):
    shop_ = shop(db)
    with db.engine.begin() as conn:
        run_id = conn.execute(
            text(
                "insert into ingest_run (chain_id, zone_id, kind, started_at, status) "
                "values (:chain, null, 'catalog', :at, 'succeeded') returning id"
            ),
            {"chain": shop_.chain_id, "at": datetime(2026, 11, 20, 6, tzinfo=UTC)},
        ).scalar_one()
    raw_row(db, run_id=run_id, path="raw/dia/2026-11-20/zone-less.json.gz")

    summary = backfill_promotions("dia", data_dir=tmp_path, database_url=db.url)

    assert summary.skipped_runs == 1
    assert summary.runs == ()
    assert web_windows(db) == []


def test_a_chain_without_a_parser_is_refused_before_anything_is_written(db):
    with pytest.raises(PromotionBackfillError, match="no archived offer parser for chain 'lidl'"):
        backfill_promotions("lidl", data_dir=Path("data"), database_url=db.url)

    assert scalar(db, "select count(*) from promotion") == 0


@pytest.mark.parametrize(HTML_PAGE_ARGS, HTML_PAGES)
def test_an_html_product_page_writes_one_window_and_its_other_page_is_unreadable(
    db, tmp_path, chain, sku, product_url, other_url, product_body, other_body
):
    shop_ = shop(db, chain)
    product_row(db, shop_, sku)
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=((product_url, product_body), (other_url, other_body)),
    )

    summary = backfill_promotions(chain, data_dir=tmp_path, database_url=db.url)

    assert (summary.files, summary.unreadable, summary.inserted) == (2, 1, 1)
    assert (summary.unknown_products, summary.closed) == (0, 0)
    [window] = web_windows(db)
    assert (window.sku, window.promo_price, window.reference_price) == (
        sku,
        D("2.99"),
        D("3.35"),
    )
    # Nothing else is written: one window and no other promotion row.
    assert len(promotion_table(db)) == 1


@pytest.mark.parametrize(HTML_PAGE_ARGS, HTML_PAGES)
def test_a_second_html_backfill_changes_nothing(
    db, tmp_path, chain, sku, product_url, other_url, product_body, other_body
):
    shop_ = shop(db, chain)
    product_row(db, shop_, sku)
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=((product_url, product_body), (other_url, other_body)),
    )

    first = second_run_changes_nothing(db, tmp_path, chain)

    assert len(first) == 1


@pytest.mark.parametrize("postcode", [b"28224", b""])
def test_eci_replay_discards_the_whole_run_after_a_delivery_mismatch(db, tmp_path, postcode):
    shop_ = shop(db, "elcorteingles")
    product_row(db, shop_, "B9001")
    first = eci_body((("B9001", "2.99", "3.35"),))
    last = eci_body((("B9002", "1.50", None),)).replace(b"24001", postcode)
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=((ECI_URL, first), (f"{ECI_URL}2/", last)),
    )
    summary = backfill_promotions("elcorteingles", data_dir=tmp_path, database_url=db.url)
    assert (summary.unreadable, summary.inserted, summary.closed) == (1, 0, 0)
    assert not web_windows(db)


def test_eci_replay_checks_http_status_even_for_a_duplicate_archive_path(db, tmp_path):
    shop_ = shop(db, "elcorteingles")
    product_row(db, shop_, "B9001")
    first = eci_body((("B9001", "2.99", "3.35"),))
    run_id = archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        status="partial",
        responses=((ECI_URL, first), (f"{ECI_URL}2/", first)),
    )
    with db.engine.begin() as conn:
        conn.execute(
            text("update raw_response set status_code = 429 where run_id = :run and url = :url"),
            {"run": run_id, "url": f"{ECI_URL}2/"},
        )
    summary = backfill_promotions("elcorteingles", data_dir=tmp_path, database_url=db.url)
    assert (summary.files, summary.unreadable, summary.inserted) == (1, 1, 0)
    assert not web_windows(db)


def test_an_eci_card_without_the_original_price_writes_no_window(db, tmp_path):
    shop_ = shop(db, "elcorteingles")
    product_row(db, shop_, "B9001")
    product_row(db, shop_, "B9002")
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=((ECI_URL, eci_body((("B9001", "2.99", "3.35"), ("B9002", "1.50", None)))),),
    )

    summary = backfill_promotions("elcorteingles", data_dir=tmp_path, database_url=db.url)

    assert (summary.inserted, summary.unknown_products) == (1, 0)
    [window] = web_windows(db)
    assert (window.sku, window.promo_price, window.reference_price) == (
        "B9001",
        D("2.99"),
        D("3.35"),
    )


@pytest.mark.parametrize("damage", ["none", "incomplete", "corrupt", "failed", "postcode"])
def test_eci_grid_backfill_requires_verified_complete_capture(db, tmp_path, damage):
    from smart_basket.ingestion.elcorteingles import BASE_URL, DEFAULT_SECTIONS, INITIAL_URL

    shop_ = shop(db, "elcorteingles")
    product_row(db, shop_, "B9001")
    responses = [(INITIAL_URL, b"<html>start</html>")]
    for slug, title in DEFAULT_SECTIONS:
        link = f"{BASE_URL}/supermercado/{slug}/"
        data = {
            "zone": "28224" if damage != "postcode" or slug != "frescos" else "24001",
            "section": title,
            "count": 1,
            "total": 1,
            "rows": [
                [
                    f"{BASE_URL}/supermercado/B9001-leche/",
                    "Leche",
                    "1 l",
                    "2,99 €\n3,35 €",
                    "2,99 € / Litro",
                    [],
                    "",
                    True,
                ]
            ],
            "url": link,
            "at": "2025-11-20T05:31:25+01:00",
        }
        responses.append((link, json.dumps(data).encode()))
    run_id = archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2025, 11, 20),
        status="failed" if damage == "failed" else "succeeded",
        responses=tuple(responses[:-1] if damage == "incomplete" else responses),
    )
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "update raw_response set status_code = null where run_id = :run "
                "and id > (select min(id) from raw_response where run_id = :run)"
            ),
            {"run": run_id},
        )
        if damage == "corrupt":
            conn.execute(
                text("update raw_response set sha256 = repeat('0',64) where run_id = :run"),
                {"run": run_id},
            )
    summary = backfill_promotions("elcorteingles", data_dir=tmp_path, database_url=db.url)
    assert (summary.unreadable, summary.inserted) == ((0, 1) if damage == "none" else (1, 0))


def test_the_html_non_product_pages_are_unreadable():
    with pytest.raises(ValueError, match="not a Lupa product page"):
        PROMOTION_PARSERS["lupa"](LUPA_HOME_URL, b"<html></html>")
    with pytest.raises(ValueError, match="not an Alimerka product grid"):
        PROMOTION_PARSERS["alimerka"](ALIMERKA_ZIP_URL, b"<html></html>")
    with pytest.raises(ValueError, match="not an El Corte Inglés product listing"):
        PROMOTION_PARSERS["elcorteingles"](ECI_HOME_URL, b"<html></html>")


def test_the_aldi_parser_keeps_every_product_whatever_the_placeholder_category():
    hit = {
        "objectID": "000000000000400123",
        "name": "Gambas cocidas congeladas",
        "currentPrice": {
            "priceValue": 5.39,
            "basePrice": [{"basePriceValue": 8.98, "basePriceScale": "kg"}],
        },
        "hierarchicalCategories": {
            "lvl0": ["Congelados"],
            "lvl1": ["Marcas > Golden Seafood", "Congelados > Pescado y marisco congelado"],
        },
    }
    body = json.dumps({"hits": [hit]}).encode()

    products = PROMOTION_PARSERS["aldi"](f"{ALGOLIA_QUERY_URL}?category=congelados&page=0", body)

    # The placeholder category only fills in when the hit has no level 2 of its own.
    assert [product.sku for product in products] == ["000000000000400123"]
    assert products[0].category_code == "lvl1:congelados/pescado-y-marisco-congelado"


def test_the_aldi_facets_answer_and_the_dia_bootstrap_are_unreadable():
    with pytest.raises(ValueError, match="not an Aldi product listing"):
        PROMOTION_PARSERS["aldi"](ALGOLIA_QUERY_URL, b'{"facets": {}}')
    with pytest.raises(ValueError, match="not a Día listing page"):
        PROMOTION_PARSERS["dia"](DIA_BOOTSTRAP_URL, b'{"menu_analytics": {}}')


def test_a_stale_offer_with_dates_in_the_past_is_written_once(db, tmp_path):
    shop_ = shop(db, "aldi")
    product_row(db, shop_, "100")
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 12, 10),
        responses=(
            (
                ALDI_URL,
                aldi_body(
                    "100", price=4.69, struck=6.29, valid_from=ALDI_FROM, valid_until=ALDI_UNTIL
                ),
            ),
        ),
    )

    first = backfill_promotions("aldi", data_dir=tmp_path, database_url=db.url)
    again = backfill_promotions("aldi", data_dir=tmp_path, database_url=db.url)

    assert (first.inserted, first.unreadable) == (1, 0)
    assert (again.inserted, again.covered) == (0, 1)
    [window] = web_windows(db)
    assert (window.sku, window.promo_price, window.reference_price) == (
        "100",
        D("4.69"),
        D("6.29"),
    )
    assert (window.first_day, window.last_day) == (date(2026, 11, 30), date(2026, 12, 6))


def test_a_stale_offer_the_live_writer_already_wrote_is_not_duplicated(db, tmp_path):
    shop_ = shop(db, "aldi")
    product_id = product_row(db, shop_, "100")
    existing = live_window(
        db,
        shop_,
        product_id,
        sku="100",
        first=date(2026, 11, 30),
        last=date(2026, 12, 6),
        promo="4.69",
        reference="6.29",
    )
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 12, 10),
        responses=(
            (
                ALDI_URL,
                aldi_body(
                    "100", price=4.69, struck=6.29, valid_from=ALDI_FROM, valid_until=ALDI_UNTIL
                ),
            ),
        ),
    )

    summary = backfill_promotions("aldi", data_dir=tmp_path, database_url=db.url)

    assert (summary.inserted, summary.covered) == (0, 1)
    [window] = web_windows(db)
    assert window.id == existing


def test_a_parser_error_other_than_value_error_only_skips_that_file(
    db, tmp_path, monkeypatch, caplog
):
    caplog.set_level("WARNING", logger="smart_basket.ingestion")
    original = PROMOTION_PARSERS["dia"]

    def flaky(url: str, body: bytes):
        if b'"explode"' in body:
            raise KeyError("explode")
        return original(url, body)

    monkeypatch.setitem(PROMOTION_PARSERS, "dia", flaky)
    shop_ = shop(db)
    product_row(db, shop_, "100")
    product_row(db, shop_, "200")
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 20),
        responses=(
            (DIA_URL, dia_body("100", price=2.99, struck=3.35, promo=True)),
            (DIA_URL, b'{"explode": 1}'),
        ),
    )
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 11, 27),
        responses=((DIA_URL, dia_body("200", price=1.49, struck=1.99, promo=True)),),
    )

    summary = backfill_promotions("dia", data_dir=tmp_path, database_url=db.url)

    assert (summary.unreadable, summary.inserted) == (1, 2)
    assert {window.sku for window in web_windows(db)} == {"100", "200"}
    assert "KeyError" in caplog.text


def test_a_window_left_empty_by_the_cap_does_not_end_the_old_covering_offer(db, tmp_path):
    shop_ = shop(db, "aldi")
    product_id = product_row(db, shop_, "100")
    covering = live_window(
        db,
        shop_,
        product_id,
        sku="100",
        first=date(2026, 12, 1),
        last=None,
        promo="2.50",
        reference="3.35",
    )
    later = live_window(
        db,
        shop_,
        product_id,
        sku="100",
        first=date(2026, 12, 12),
        last=None,
        promo="1.20",
        reference="3.35",
    )
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 12, 10),
        responses=((ALDI_URL, aldi_body("100", price=4.69, struck=6.29, valid_from=ALDI_DEC_15)),),
    )

    summary = backfill_promotions("aldi", data_dir=tmp_path, database_url=db.url)

    assert (summary.inserted, summary.closed, summary.capped) == (0, 0, 1)
    windows = {window.id: window for window in web_windows(db)}
    assert set(windows) == {covering, later}
    assert windows[covering].last_day is None
    assert windows[later].last_day is None


def test_a_second_full_run_reproduces_a_table_with_ended_windows(db, tmp_path):
    shop_ = shop(db, "aldi")
    product_row(db, shop_, "100")
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 12, 10),
        responses=((ALDI_URL, aldi_body("100", price=4.69, struck=6.29, valid_from=ALDI_DEC_01)),),
    )
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 12, 16),
        responses=((ALDI_URL, aldi_body("100", price=6.29)),),
    )

    first = backfill_promotions("aldi", data_dir=tmp_path, database_url=db.url)
    table = promotion_table(db)
    again = backfill_promotions("aldi", data_dir=tmp_path, database_url=db.url)

    assert (first.inserted, first.closed) == (1, 1)
    assert (again.inserted, again.closed, again.covered) == (0, 0, 1)
    assert promotion_table(db) == table
    [window] = web_windows(db)
    assert (window.first_day, window.last_day) == (date(2026, 12, 1), date(2026, 12, 15))


def test_an_interrupted_backfill_then_a_full_one_matches_a_single_full_run(db, tmp_path):
    # Interrupted: only the first run is archived when the first backfill replays it.
    shop_ = shop(db, "aldi")
    product_row(db, shop_, "100")
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 12, 10),
        responses=(
            (
                ALDI_URL,
                aldi_body(
                    "100", price=4.69, struck=6.29, valid_from=ALDI_FROM, valid_until=ALDI_UNTIL
                ),
            ),
        ),
    )
    interrupted = backfill_promotions("aldi", data_dir=tmp_path, database_url=db.url)
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 12, 11),
        responses=((ALDI_URL, aldi_body("100", price=6.29)),),
    )
    backfill_promotions("aldi", data_dir=tmp_path, database_url=db.url)
    replayed = promotion_table(db)

    # Fresh: both runs are archived before a single full backfill.
    with db.engine.begin() as conn:
        conn.execute(text("truncate table chain restart identity cascade"))
    shop_ = shop(db, "aldi")
    product_row(db, shop_, "100")
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 12, 10),
        responses=(
            (
                ALDI_URL,
                aldi_body(
                    "100", price=4.69, struck=6.29, valid_from=ALDI_FROM, valid_until=ALDI_UNTIL
                ),
            ),
        ),
    )
    archive(
        db,
        tmp_path,
        shop=shop_,
        day=date(2026, 12, 11),
        responses=((ALDI_URL, aldi_body("100", price=6.29)),),
    )
    backfill_promotions("aldi", data_dir=tmp_path, database_url=db.url)

    assert interrupted.inserted == 1
    assert len(replayed) == 1
    assert promotion_table(db) == replayed
