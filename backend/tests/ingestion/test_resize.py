"""`--resize` fills missing sizes and unit prices, and nothing else (task I20 E1).

The cases need a disposable PostgreSQL (`TEST_DATABASE_URL`) and copy the fixture pattern of
`test_multipacks_and_dietary.py`.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal as D

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, text

from smart_basket.db.migrate import alembic_config
from smart_basket.ingestion import resize as resize_module
from smart_basket.ingestion.quality import UnitPricing
from smart_basket.ingestion.resize import resize_count_sizes, resize_missing_sizes

URL = os.environ.get("TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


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
        conn.execute(text("truncate table chain, category restart identity cascade"))
        chain_id = conn.execute(
            text("insert into chain (code, name) values ('lupa', 'Lupa') returning id")
        ).scalar_one()
        zone_id = conn.execute(
            text(
                "insert into zone (chain_id, kind, code) "
                "values (:chain, 'salepoint', '0001') returning id"
            ),
            {"chain": chain_id},
        ).scalar_one()
    return Db(url=URL, engine=engine, chain_id=chain_id, zone_id=zone_id)


def rows(db: Db, sql: str, **params):
    with db.engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def scalar(db: Db, sql: str, **params):
    with db.engine.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


def add_product(
    db: Db,
    sku: str,
    name: str,
    *,
    price: str,
    price_per_unit: str | None = None,
    quantity: str | None = None,
    unit: str | None = None,
    pack_count: int = 1,
) -> int:
    with db.engine.begin() as conn:
        product_id = conn.execute(
            text(
                "insert into chain_product (chain_id, chain_sku, name, base_quantity, "
                "base_unit, pack_count) values (:chain, :sku, :name, :quantity, "
                ":unit, :pack) returning id"
            ),
            {
                "chain": db.chain_id,
                "sku": sku,
                "name": name,
                "quantity": None if quantity is None else D(quantity),
                "unit": unit,
                "pack": pack_count,
            },
        ).scalar_one()
        conn.execute(
            text(
                "insert into price_current (chain_product_id, zone_id, price, price_per_unit, "
                "valid_from) values (:product, :zone, :price, :ppu, now())"
            ),
            {
                "product": product_id,
                "zone": db.zone_id,
                "price": D(price),
                "ppu": None if price_per_unit is None else D(price_per_unit),
            },
        )
    return product_id


def stored(db: Db, sku: str):
    return rows(
        db,
        "select p.base_quantity, p.base_unit, p.pack_count, c.price, c.price_per_unit "
        "from chain_product p "
        "join price_current c on c.chain_product_id = p.id where p.chain_sku = :sku",
        sku=sku,
    )[0]


def history_count(db: Db) -> int:
    return scalar(db, "select count(*) from price_history")


@pytest.mark.db
@needs_db
def test_resize_fills_the_size_and_recomputes_the_unit_price(db):
    add_product(db, "galletas", "Galletas Marca 4 Unds 300 Grs", price="1.80")

    summary = resize_missing_sizes(db.url)

    assert stored(db, "galletas") == (D("0.3000"), "kg", 1, D("1.80"), D("6.0000"))
    assert history_count(db) == 0
    assert summary.filled == {"lupa": 1}
    assert summary.rejected == {}
    assert summary.still_missing == {}


@pytest.mark.db
@needs_db
def test_resize_does_not_touch_a_product_that_already_had_a_size(db):
    add_product(
        db,
        "arroz",
        "Arroz Marca 1 Kg",
        price="2.00",
        price_per_unit="1.1111",
        quantity="0.5",
        unit="kg",
    )
    add_product(db, "pañuelos", "Pañuelos Marca 6 Unds", price="1.20")

    summary = resize_missing_sizes(db.url)

    assert stored(db, "arroz") == (D("0.5"), "kg", 1, D("2.00"), D("1.1111"))
    assert stored(db, "pañuelos")[0] == D("6")
    assert summary.filled == {"lupa": 1}


@pytest.mark.db
@needs_db
def test_resize_counts_a_name_without_size_as_still_missing(db):
    add_product(db, "bolsa", "Bolsa reutilizable", price="0.10")

    summary = resize_missing_sizes(db.url)

    assert stored(db, "bolsa")[0:3] == (None, None, 1)
    assert summary.filled == {}
    assert summary.still_missing == {"lupa": 1}


@pytest.mark.db
@needs_db
def test_resize_rejects_an_implausible_size_and_writes_nothing(db):
    # 100 kg for 5 € is 0.05 €/kg, below the guard's floor, so the size is not believable.
    add_product(db, "aceite", "Aceite Marca 100 Kg", price="5.00")

    summary = resize_missing_sizes(db.url)

    assert stored(db, "aceite")[0:3] == (None, None, 1)
    assert stored(db, "aceite")[4] is None
    assert summary.filled == {}
    assert summary.rejected == {"lupa": 1}


@pytest.mark.db
@needs_db
def test_resize_is_idempotent(db):
    add_product(db, "galletas", "Galletas Marca 4 Unds 300 Grs", price="1.80")
    add_product(db, "bolsa", "Bolsa reutilizable", price="0.10")

    first = resize_missing_sizes(db.url)
    second = resize_missing_sizes(db.url)

    assert sum(first.filled.values()) == 1
    assert sum(second.filled.values()) == 0
    assert second.still_missing == {"lupa": 1}
    assert stored(db, "galletas") == (D("0.3000"), "kg", 1, D("1.80"), D("6.0000"))


@pytest.mark.db
@needs_db
def test_resize_writes_the_size_the_guard_repairs(db, monkeypatch):
    add_product(db, "yogur", "Yogur 4 x 125 grs", price="2.00")
    repaired = UnitPricing(D("0.1000"), "kg", 4, D("5.0000"), True)
    monkeypatch.setattr(resize_module, "sanitize_unit_pricing", lambda *args, **kwargs: repaired)

    summary = resize_missing_sizes(db.url)

    assert stored(db, "yogur") == (D("0.1000"), "kg", 4, D("2.00"), D("5.0000"))
    assert summary.filled == {"lupa": 1}


@pytest.mark.db
@needs_db
def test_resize_summary_keeps_and_shows_a_few_examples_per_chain(db):
    add_product(db, "galletas", "Galletas Marca 4 Unds 300 Grs", price="1.80")
    add_product(db, "yogur", "Yogur 4 x 125 grs", price="2.00")

    summary = resize_missing_sizes(db.url)

    assert summary.examples["lupa"] == [
        "Galletas Marca 4 Unds 300 Grs -> 0.3000 kg x 1",
        "Yogur 4 x 125 grs -> 0.1250 kg x 4",
    ]
    assert "    Yogur 4 x 125 grs -> 0.1250 kg x 4" in summary.message()


@pytest.mark.db
@needs_db
def test_resize_summary_keeps_at_most_five_examples_per_chain(db):
    for index in range(6):
        add_product(db, f"galletas-{index}", "Galletas Marca 4 Unds 300 Grs", price="1.80")

    summary = resize_missing_sizes(db.url)

    assert len(summary.examples["lupa"]) == 5


@pytest.mark.db
@needs_db
def test_resize_dry_run_counts_without_writing(db):
    add_product(db, "galletas", "Galletas Marca 4 Unds 300 Grs", price="1.80")

    summary = resize_missing_sizes(db.url, dry_run=True)

    assert summary.filled == {"lupa": 1}
    assert stored(db, "galletas")[0:3] == (None, None, 1)
    assert stored(db, "galletas")[4] is None
    assert summary.dry_run is True
    assert summary.message().startswith("resize (dry run):")


@pytest.mark.db
@needs_db
def test_resize_counts_turns_a_count_into_the_weight_of_the_name(db):
    add_product(
        db,
        "atun",
        "Marca Atún en aceite pack 3 uds. x 52 g.",
        price="3.12",
        price_per_unit="1.0400",
        quantity="3",
        unit="ud",
    )
    add_product(
        db,
        "salmon",
        "Supremas de salmón sin piel 2 unidades Marca",
        price="4.00",
        price_per_unit="2.0000",
        quantity="2",
        unit="ud",
    )

    summary = resize_count_sizes(db.url)

    assert stored(db, "atun") == (D("0.0520"), "kg", 3, D("3.12"), D("20.0000"))
    assert stored(db, "salmon")[:3] == (D("2.0000"), "ud", 1)
    assert summary.filled == {"lupa": 1}
    assert summary.still_missing == {"lupa": 1}
    assert history_count(db) == 0
    assert resize_count_sizes(db.url).filled == {}


@pytest.mark.db
@needs_db
def test_resize_counts_dry_run_writes_nothing(db):
    add_product(
        db,
        "atun",
        "Marca Atún en aceite pack 3 uds. x 52 g.",
        price="3.12",
        price_per_unit="1.0400",
        quantity="3",
        unit="ud",
    )

    summary = resize_count_sizes(db.url, dry_run=True)

    assert summary.filled == {"lupa": 1}
    assert stored(db, "atun")[:3] == (D("3"), "ud", 1)
    assert "resize-counts (dry run): 1 converted" in summary.message()
