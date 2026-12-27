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
from smart_basket.ingestion.resize import (
    resize_count_sizes,
    resize_missing_sizes,
    resize_packs,
    resize_sold_by_kilo,
    resize_weight_ranges,
)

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
def test_resize_takes_a_name_without_size_as_one_package(db):
    add_product(db, "bolsa", "Bolsa reutilizable", price="0.10")

    summary = resize_missing_sizes(db.url)

    assert stored(db, "bolsa") == (D("1"), "ud", 1, D("0.10"), D("0.1000"))
    assert summary.filled == {}
    assert summary.still_missing == {"lupa": 1}


@pytest.mark.db
@needs_db
def test_resize_rejects_an_implausible_size_and_takes_one_package(db):
    # 100 kg for 5 € is 0.05 €/kg, below the guard's floor, so the size is not believable.
    add_product(db, "aceite", "Aceite Marca 100 Kg", price="5.00")

    summary = resize_missing_sizes(db.url)

    assert stored(db, "aceite") == (D("1"), "ud", 1, D("5.00"), D("5.0000"))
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
    assert second.still_missing == {}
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


@pytest.mark.db
@needs_db
def test_resize_ranges_reads_the_count_instead_of_the_weight_range(db):
    add_product(
        db,
        "panal",
        "Pañales bebé seco Dodot T4 (9-14 kg) 78 ud.",
        price="23.40",
        price_per_unit="1.6714",
        quantity="14",
        unit="kg",
    )
    add_product(
        db,
        "merluza",
        "Merluza del pincho 2-3 kg",
        price="19.90",
        price_per_unit="6.6333",
        quantity="3",
        unit="kg",
    )
    add_product(
        db,
        "arroz",
        "Arroz redondo Marca 1 kg",
        price="1.30",
        price_per_unit="1.3000",
        quantity="1",
        unit="kg",
    )

    # A range in grams is the weight of a piece, not what the basket weighs.
    add_product(
        db,
        "kiwi",
        "Kiwi (52-95 g) cesta 1 kg",
        price="3.50",
        price_per_unit="36.8421",
        quantity="0.095",
        unit="kg",
    )

    summary = resize_weight_ranges(db.url)

    assert stored(db, "kiwi")[:3] == (D("1.0000"), "kg", 1)
    assert stored(db, "panal") == (D("78.0000"), "ud", 1, D("23.40"), D("0.3000"))
    assert stored(db, "merluza") == (None, None, 1, D("19.90"), None)
    assert stored(db, "arroz")[:3] == (D("1.0000"), "kg", 1)
    assert summary.filled == {"lupa": 2}
    assert summary.still_missing == {"lupa": 1}
    assert history_count(db) == 0
    again = resize_weight_ranges(db.url)
    assert (again.filled, again.still_missing) == ({}, {})


@pytest.mark.db
@needs_db
def test_resize_ranges_dry_run_writes_nothing(db):
    add_product(
        db,
        "panal",
        "Pañales bebé seco Dodot T4 (9-14 kg) 78 ud.",
        price="23.40",
        price_per_unit="1.6714",
        quantity="14",
        unit="kg",
    )

    summary = resize_weight_ranges(db.url, dry_run=True)

    assert summary.filled == {"lupa": 1}
    assert stored(db, "panal")[:3] == (D("14.0000"), "kg", 1)
    assert "resize-ranges (dry run): 1 read again" in summary.message()


@pytest.mark.db
@needs_db
def test_resize_ranges_reads_again_a_size_that_came_from_a_grade_or_a_fraction(db):
    add_product(
        db,
        "cordero",
        "Cordero lechal 6/7 kilo",
        price="27.99",
        price_per_unit="3.9986",
        quantity="7",
        unit="kg",
    )
    add_product(
        db,
        "cafe",
        "Café intensidad 7 cápsulas compatibles estuche 18 cápsulas",
        price="7.45",
        price_per_unit="1.0643",
        quantity="7",
        unit="ud",
    )
    add_product(
        db,
        "rulo",
        "Mantequilla Asturiana Rulo 1/2 Kilo",
        price="6.25",
        price_per_unit="3.1250",
        quantity="2",
        unit="kg",
    )
    add_product(
        db,
        "almendra",
        "Almendra calibre 14/16 bolsa 200 g",
        price="3.00",
        price_per_unit="15.0000",
        quantity="0.2",
        unit="kg",
    )

    summary = resize_weight_ranges(db.url)

    assert stored(db, "cordero") == (D("1.0000"), "kg", 1, D("27.99"), D("27.9900"))
    assert stored(db, "cafe") == (D("18.0000"), "ud", 1, D("7.45"), D("0.4139"))
    assert stored(db, "rulo") == (D("0.5000"), "kg", 1, D("6.25"), D("12.5000"))
    assert stored(db, "almendra")[:3] == (D("0.2000"), "kg", 1)
    assert summary.filled == {"lupa": 3}
    again = resize_weight_ranges(db.url)
    assert (again.filled, again.still_missing) == ({}, {})


@pytest.mark.db
@needs_db
def test_resize_counts_a_variable_tray_once_and_keeps_independent_counts(db):
    for sku, name, count in [
        ("tray", "Alas de pollo 14-18 uds", "18"),
        ("filetes", "Filetes 4/6 piezas", "6"),
        ("battery", "Pilas 23A 2 unidades", "2"),
        ("other", "Estuche 6 a 8 piezas", "3"),
    ]:
        add_product(db, sku, name, price="5.34", quantity=count, unit="ud")
    assert resize_weight_ranges(db.url, dry_run=True).filled == {"lupa": 2}
    assert stored(db, "tray")[0] == 18
    assert resize_weight_ranges(db.url).filled == {"lupa": 2}
    for sku in ("tray", "filetes"):
        assert stored(db, sku) == (1, "ud", 1, D("5.34"), D("5.34"))
    assert stored(db, "battery")[0] == 2
    assert stored(db, "other")[0] == 3
    assert not resize_weight_ranges(db.url).filled
    assert history_count(db) == 0


@pytest.mark.db
@needs_db
def test_resize_preserves_added_weight_and_independent_radar_sizes(db):
    with db.engine.begin() as conn:
        conn.execute(text("update chain set code = 'alcampo' where id = :i"), {"i": db.chain_id})
    for sku, name, size in [
        ("potato", "Patata malla 3 kg+1 kg gratis", "4"),
        ("bag", "Patata lavada 5 kg + 1 kg", "6"),
        ("octopus", "Pulpo congelado 2 a 3 kg", "3"),
    ]:
        add_product(db, sku, name, price="5.39", quantity=size, unit="kg")
    assert not resize_weight_ranges(db.url).filled
    assert [stored(db, sku)[0] for sku in ("potato", "bag", "octopus")] == [4, 6, 3]


@pytest.mark.db
@needs_db
def test_resize_only_reweighs_a_mixed_gift_with_a_confirmed_count(db):
    for sku, count in (("gift", 3), ("other", 4)):
        add_product(
            db,
            sku,
            "Bombones 2 x 198 gr + 1 gratis 187 g.",
            price="13.48",
            quantity="0.198",
            unit="kg",
            pack_count=count,
        )
    assert resize_packs(db.url).filled == {"lupa": 1}
    assert stored(db, "gift") == (D("0.583"), "kg", 1, D("13.48"), D("23.1218"))
    assert stored(db, "other")[2] == 4
    assert not resize_packs(db.url).filled


@pytest.mark.db
@needs_db
def test_resize_only_replaces_a_multiplier_when_the_label_confirms_it(db):
    with db.engine.begin() as conn:
        conn.execute(
            text("update chain set code = 'elcorteingles' where id = :i"), {"i": db.chain_id}
        )
    for sku, name, grams, packs, packaging in [
        ("snack", "Snack para gatos 20 x 14 g", 14, 23, "envase | 280 g"),
        ("unclear", "Snack para gatos 20 x 14 g", 14, 23, "envase | 310 g"),
        ("near", "Snack para gatos 20 x 14 g", 14, 23, "envase | 285 g"),
        ("gift", "Snack para gatos 20 x 14 g + 3 gratis", 14, 23, "envase | 280 g"),
        ("cakes", "Magdalenas 8 unidades envasadas en pack de 2", 336, 2, "envase | 336 g"),
        ("corn", "Tortitas 60 Grs Pack 4 x 2 Unds", 60, 4, None),
    ]:
        pid = add_product(
            db, sku, name, price="14.99", quantity=str(D(grams) / 1000), unit="kg", pack_count=packs
        )
        with db.engine.begin() as conn:
            conn.execute(
                text("update chain_product set packaging = :packaging where id = :id"),
                {"packaging": packaging, "id": pid},
            )
    assert resize_packs(db.url, dry_run=True).filled == {"elcorteingles": 3}
    assert stored(db, "snack")[2] == 23
    assert resize_packs(db.url).filled == {"elcorteingles": 3}
    assert stored(db, "snack") == (D("0.014"), "kg", 20, D("14.99"), D("53.5357"))
    assert stored(db, "unclear")[2] == stored(db, "gift")[2] == 23
    assert stored(db, "near")[2] == 23
    assert stored(db, "cakes")[2] == stored(db, "corn")[2] == 1
    assert not resize_packs(db.url).filled
    assert history_count(db) == 0


@pytest.mark.db
@needs_db
def test_resize_packs_reads_a_single_unit_as_the_pack_it_is(db):
    add_product(
        db,
        "pepsi",
        "Pepsi pack de 12 latas de 33 cl.",
        price="8.95",
        price_per_unit="27.1212",
        quantity="0.33",
        unit="l",
    )
    add_product(
        db,
        "berlinas",
        "Berlinas rellenas 300 g (4 ud de 75 g)",
        price="3.50",
        price_per_unit="11.6667",
        quantity="0.3",
        unit="kg",
    )
    add_product(
        db,
        "croissant",
        "Croissant Pasquier 240 Gr. Pack 6.",
        price="2.50",
        price_per_unit="10.4167",
        quantity="0.24",
        unit="kg",
    )

    summary = resize_packs(db.url)

    assert stored(db, "pepsi") == (D("0.3300"), "l", 12, D("8.95"), D("2.2601"))
    # Already stored with the total of the pack, and a weight nobody says is per unit.
    assert stored(db, "berlinas")[:3] == (D("0.3000"), "kg", 1)
    assert stored(db, "croissant")[:3] == (D("0.2400"), "kg", 1)
    assert summary.filled == {"lupa": 1}
    assert "resize-packs: 1 read as a pack" in summary.message()
    assert history_count(db) == 0
    again = resize_packs(db.url)
    assert again.filled == {}


@pytest.mark.db
@needs_db
def test_resize_packs_dry_run_writes_nothing(db):
    add_product(
        db,
        "pepsi",
        "Pepsi pack de 12 latas de 33 cl.",
        price="8.95",
        price_per_unit="27.1212",
        quantity="0.33",
        unit="l",
    )

    summary = resize_packs(db.url, dry_run=True)

    assert summary.filled == {"lupa": 1}
    assert stored(db, "pepsi")[:3] == (D("0.3300"), "l", 1)
    assert "resize-packs (dry run): 1 read as a pack" in summary.message()


@pytest.mark.db
@needs_db
def test_resize_kilos_stores_a_product_priced_per_kilo_as_one_kilogram(db):
    # The weight of one piece, from the chain's own field, divided a price per kilogram.
    add_product(
        db,
        "pimiento",
        "Pimiento rojo kg",
        price="2.69",
        price_per_unit="7.3297",
        quantity="0.367",
        unit="kg",
    )
    add_product(
        db,
        "langostino",
        "Langostino cocido 40-60 piezas/kg",
        price="9.95",
        price_per_unit="0.1658",
        quantity="60",
        unit="ud",
    )
    # A size of its own in the name, and a product already stored as one kilogram.
    add_product(db, "naranja", "Naranja malla 3 kg", price="3.69", quantity="3", unit="kg")
    add_product(db, "puerro", "Puerros kg", price="2.69", quantity="1", unit="kg")

    summary = resize_sold_by_kilo(db.url, dry_run=True)
    assert summary.filled == {"lupa": 2}
    assert stored(db, "pimiento")[:3] == (D("0.3670"), "kg", 1)
    assert "resize-kilos (dry run): 2 stored as one kilogram" in summary.message()

    resize_sold_by_kilo(db.url)

    assert stored(db, "pimiento") == (D("1.0000"), "kg", 1, D("2.69"), D("2.6900"))
    assert stored(db, "langostino") == (D("1.0000"), "kg", 1, D("9.95"), D("9.9500"))
    assert stored(db, "naranja")[:3] == (D("3.0000"), "kg", 1)
    assert stored(db, "puerro")[:3] == (D("1.0000"), "kg", 1)
    assert resize_sold_by_kilo(db.url).filled == {}
