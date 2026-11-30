"""BI dimensions, León holidays and reference baskets against a real PostgreSQL (FR-31, FR-33).

Skipped unless TEST_DATABASE_URL points at a disposable database. Every test seeds a small,
synthetic world, truncates the public and `bi` dimension tables first, and rolls its work back.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from smart_basket.bi.dimensions import seed_reference_baskets, sync_dimensions
from smart_basket.db.migrate import alembic_config

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

#: (table, natural key) of every dimension, used to look for duplicate rows.
DIMENSION_KEYS = (
    ("bi.dim_chain", "chain_id"),
    ("bi.dim_zone", "zone_id"),
    ("bi.dim_store", "store_id, valid_from"),
    ("bi.dim_category", "category_id"),
    ("bi.dim_brand", "brand_id, valid_from"),
    ("bi.dim_product", "canonical_id, valid_from"),
    ("bi.dim_reference_basket", "basket_id"),
)

TRUNCATE = """
truncate bi.dim_chain, bi.dim_zone, bi.dim_store, bi.dim_category, bi.dim_brand,
         bi.dim_product, bi.dim_reference_basket,
         public.chain, public.category, public.brand, public.reference_basket
restart identity cascade
"""


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        session.execute(text(TRUNCATE))
        session.commit()
        yield session
        session.rollback()


def scalar(session: Session, sql: str, **params):
    return session.execute(text(sql), params).scalar_one()


def duplicate_groups(session: Session, table: str, columns: str) -> int:
    return scalar(
        session,
        f"select count(*) from (select {columns} from {table} "
        f"group by {columns} having count(*) > 1) duplicates",
    )


def _category(
    session: Session,
    key: str,
    name: str,
    level: int,
    parent_id: int | None = None,
    base_unit: str | None = None,
) -> int:
    return scalar(
        session,
        "insert into category (key, name, level, parent_id, base_unit) "
        "values (:key, :name, :level, :parent, :unit) returning id",
        key=key,
        name=name,
        level=level,
        parent=parent_id,
        unit=base_unit,
    )


def _closure(session: Session, ancestor: int, descendant: int, depth: int) -> None:
    session.execute(
        text(
            "insert into category_closure (ancestor_id, descendant_id, depth) "
            "values (:ancestor, :descendant, :depth)"
        ),
        {"ancestor": ancestor, "descendant": descendant, "depth": depth},
    )


def _brand(session: Session, name: str, owner_chain_id: int | None = None) -> int:
    return scalar(
        session,
        "insert into brand (name, is_private_label, owner_chain_id) "
        "values (:name, :private, :owner) returning id",
        name=name,
        private=owner_chain_id is not None,
        owner=owner_chain_id,
    )


def _canonical(
    session: Session, category_id: int, name: str, variant_key: str, base_unit: str
) -> int:
    return scalar(
        session,
        "insert into canonical_product (category_id, name, variant_key, base_unit) "
        "values (:category, :name, :variant, :unit) returning id",
        category=category_id,
        name=name,
        variant=variant_key,
        unit=base_unit,
    )


def _chain_product(session: Session, chain_id: int, sku: str, canonical_id: int) -> None:
    session.execute(
        text(
            "insert into chain_product (chain_id, chain_sku, name, canonical_id, match_method) "
            "values (:chain, :sku, :name, :canonical, 'rule')"
        ),
        {"chain": chain_id, "sku": sku, "name": sku, "canonical": canonical_id},
    )


def _store(
    session: Session,
    chain_id: int,
    zone_id: int,
    name: str,
    point: tuple[float, float],
    is_active: bool,
) -> int:
    latitude, longitude = point
    return scalar(
        session,
        "insert into store (chain_id, zone_id, name, geom, is_active) values "
        "(:chain, :zone, :name, st_setsrid(st_makepoint(:lon, :lat), 4326)::geography, :active) "
        "returning id",
        chain=chain_id,
        zone=zone_id,
        name=name,
        lon=longitude,
        lat=latitude,
        active=is_active,
    )


def seed_world(session: Session) -> dict[str, int]:
    """Two chains, a three-level taxonomy, brands, canonicals and stores."""
    ids: dict[str, int] = {}
    ids["chain"] = scalar(
        session, "insert into chain (code, name) values ('mercadona', 'Mercadona') returning id"
    )
    ids["chain2"] = scalar(
        session, "insert into chain (code, name) values ('carrefour', 'Carrefour') returning id"
    )
    ids["z1"] = scalar(
        session,
        "insert into zone (chain_id, kind, code) values (:c, 'chain', 'all') returning id",
        c=ids["chain"],
    )
    ids["z2"] = scalar(
        session,
        "insert into zone (chain_id, kind, code) values (:c, 'chain', 'all') returning id",
        c=ids["chain2"],
    )

    ids["lacteos"] = _category(session, "lacteos", "Lácteos", 1)
    ids["leche"] = _category(session, "leche", "Leche", 2, ids["lacteos"])
    ids["leche_entera"] = _category(session, "leche_entera", "Leche entera", 3, ids["leche"], "l")
    ids["yogur_natural"] = _category(
        session, "yogur_natural", "Yogur natural", 3, ids["leche"], "ud"
    )
    ids["despensa"] = _category(session, "despensa", "Despensa", 1)
    ids["arroz"] = _category(session, "arroz", "Arroz", 2, ids["despensa"])
    ids["arroz_redondo"] = _category(
        session, "arroz_redondo", "Arroz redondo", 3, ids["arroz"], "kg"
    )
    ids["vacio"] = _category(session, "vacio", "Vacío", 3, ids["arroz"], "ud")

    for key in (
        "lacteos",
        "leche",
        "leche_entera",
        "yogur_natural",
        "despensa",
        "arroz",
        "arroz_redondo",
        "vacio",
    ):
        _closure(session, ids[key], ids[key], 0)
    for parent, child in (
        ("lacteos", "leche"),
        ("leche", "leche_entera"),
        ("leche", "yogur_natural"),
        ("despensa", "arroz"),
        ("arroz", "arroz_redondo"),
        ("arroz", "vacio"),
    ):
        _closure(session, ids[parent], ids[child], 1)
    for root, leaf in (
        ("lacteos", "leche_entera"),
        ("lacteos", "yogur_natural"),
        ("despensa", "arroz_redondo"),
        ("despensa", "vacio"),
    ):
        _closure(session, ids[root], ids[leaf], 2)

    ids["hacendado"] = _brand(session, "Hacendado", ids["chain"])
    ids["pascual"] = _brand(session, "Pascual")

    ids["can_leche"] = _canonical(session, ids["leche_entera"], "Leche entera", "", "l")
    ids["can_desnatada"] = _canonical(
        session, ids["leche_entera"], "Leche entera desnatada", "desnatada", "l"
    )
    ids["can_yogur_fibra"] = _canonical(
        session, ids["yogur_natural"], "Yogur natural", "con_fibra", "ud"
    )
    ids["can_yogur_azucar"] = _canonical(
        session, ids["yogur_natural"], "Yogur natural", "azucarado", "ud"
    )
    ids["can_arroz"] = _canonical(session, ids["arroz_redondo"], "Arroz redondo", "", "kg")
    ids["can_arroz_viejo"] = _canonical(session, ids["arroz_redondo"], "Arroz viejo", "", "kg")
    session.execute(
        text("update canonical_product set merged_into = :target where id = :id"),
        {"target": ids["can_arroz"], "id": ids["can_arroz_viejo"]},
    )

    for sku, canonical in (
        ("SKU-L1", ids["can_leche"]),
        ("SKU-L2", ids["can_leche"]),
        ("SKU-L3", ids["can_desnatada"]),
        ("SKU-Y1", ids["can_yogur_fibra"]),
        ("SKU-Y2", ids["can_yogur_fibra"]),
        ("SKU-Y3", ids["can_yogur_fibra"]),
        ("SKU-Y4", ids["can_yogur_azucar"]),
        ("SKU-A1", ids["can_arroz"]),
    ):
        _chain_product(session, ids["chain"], sku, canonical)

    ids["store"] = _store(
        session, ids["chain"], ids["z1"], "Mercadona León", (42.5987, -5.5671), True
    )
    ids["store_closed"] = _store(
        session, ids["chain2"], ids["z2"], "Carrefour León", (42.61, -5.56), False
    )
    return ids


def write_baskets(tmp_path: Path, baskets: list[dict]) -> Path:
    path = tmp_path / "reference_baskets_es.json"
    path.write_text(
        json.dumps({"version": 1, "baskets": baskets}, ensure_ascii=False), encoding="utf-8"
    )
    return tmp_path


def test_sync_twice_is_idempotent(session, tmp_path):
    seed_world(session)
    session.commit()
    data_dir = write_baskets(
        tmp_path,
        [
            {
                "code": "basket_a",
                "name": "Cesta A",
                "items": [
                    {"category_key": "leche_entera", "quantity": 1, "weight": 1},
                    {"category_key": "arroz_redondo", "quantity": 1, "weight": 1},
                ],
            },
            {
                "code": "basket_b",
                "name": "Cesta B",
                "items": [
                    {
                        "category_key": "leche_entera",
                        "variant_key": "desnatada",
                        "quantity": 1,
                        "weight": 1,
                    },
                    {"category_key": "yogur_natural", "quantity": 1, "weight": 1},
                ],
            },
        ],
    )

    assert seed_reference_baskets(session, data_dir) == 2
    first = sync_dimensions(session)
    session.commit()
    assert seed_reference_baskets(session, data_dir) == 2
    second = sync_dimensions(session)
    session.commit()

    assert first == second
    assert first.chains == 2
    assert first.zones == 2
    assert first.stores == 2
    assert first.categories == 8
    assert first.brands == 3  # sentinel "Sin marca" plus Hacendado and Pascual
    assert first.products == 6
    assert first.reference_baskets == 2
    assert first.holidays_marked == 45  # 15 holidays per year for 2025-2027
    for table, columns in DIMENSION_KEYS:
        assert duplicate_groups(session, table, columns) == 0, table


def test_dimensions_flatten_hierarchy_and_derive_flags(session):
    ids = seed_world(session)
    session.commit()
    sync_dimensions(session)
    session.commit()

    leaf = session.execute(
        text("select level1, level2, level3 from bi.dim_category where category_id = :id"),
        {"id": ids["leche_entera"]},
    ).one()
    assert tuple(leaf) == ("Lácteos", "Leche", "Leche entera")
    root = session.execute(
        text("select level1, level2, level3 from bi.dim_category where category_id = :id"),
        {"id": ids["lacteos"]},
    ).one()
    assert tuple(root) == ("Lácteos", None, None)

    store = session.execute(
        text("select longitude, latitude, is_current from bi.dim_store where store_id = :id"),
        {"id": ids["store"]},
    ).one()
    assert store.longitude == pytest.approx(-5.5671)
    assert store.latitude == pytest.approx(42.5987)
    assert store.is_current is True
    closed = session.execute(
        text("select is_current from bi.dim_store where store_id = :id"),
        {"id": ids["store_closed"]},
    ).scalar_one()
    assert closed is False

    sentinel = session.execute(
        text("select name, brand_type from bi.dim_brand where brand_id is null")
    ).one()
    assert (sentinel.name, sentinel.brand_type) == ("Sin marca", "unknown")
    brands = dict(
        session.execute(
            text("select name, brand_type from bi.dim_brand where brand_id is not null")
        ).all()
    )
    assert brands == {"Hacendado": "private_label", "Pascual": "manufacturer"}

    merged = session.execute(
        text("select is_current from bi.dim_product where canonical_id = :id"),
        {"id": ids["can_arroz_viejo"]},
    ).scalar_one()
    assert merged is False
    product = session.execute(
        text(
            "select p.is_current, c.category_key from bi.dim_product p "
            "join bi.dim_category c on c.category_key = p.category_key "
            "where p.canonical_id = :id"
        ),
        {"id": ids["can_arroz"]},
    ).one()
    assert product.is_current is True
    assert (
        product.category_key
        == session.execute(
            text("select category_key from bi.dim_category where category_id = :id"),
            {"id": ids["arroz_redondo"]},
        ).scalar_one()
    )


def test_leon_holidays_are_marked(session):
    sync_dimensions(session)
    session.commit()

    for day, name in (
        ("2026-10-05", "San Froilán"),
        ("2026-04-23", "Día de Castilla y León"),
        ("2026-04-02", "Jueves Santo"),
        ("2027-03-26", "Viernes Santo"),
        ("2025-06-24", "San Juan"),
    ):
        row = session.execute(
            text("select is_holiday_leon, holiday_name from bi.dim_date where date = :day"),
            {"day": day},
        ).one()
        assert row.is_holiday_leon is True, day
        assert row.holiday_name == name, day

    workday = session.execute(
        text("select is_holiday_leon, holiday_name from bi.dim_date where date = '2026-11-03'")
    ).one()
    assert (workday.is_holiday_leon, workday.holiday_name) == (False, None)
    assert (
        scalar(
            session,
            "select count(*) from bi.dim_date "
            "where is_holiday_leon and date between '2025-01-01' and '2027-12-31'",
        )
        == 45
    )


def test_seed_reference_baskets_resolves_variants_and_fallbacks(session, tmp_path):
    ids = seed_world(session)
    session.commit()
    data_dir = write_baskets(
        tmp_path,
        [
            {
                "code": "prueba",
                "name": "Cesta de prueba",
                "items": [
                    {
                        "category_key": "leche_entera",
                        "variant_key": "desnatada",
                        "quantity": 2,
                        "weight": 1,
                    },
                    {"category_key": "leche_entera", "quantity": 1, "weight": 1},
                    {"category_key": "yogur_natural", "quantity": 1, "weight": 1},
                    {
                        "category_key": "arroz_redondo",
                        "variant_key": "integral",
                        "quantity": 1,
                        "weight": 1,
                    },
                    {"category_key": "vacio", "quantity": 1, "weight": 1},
                    {"category_key": "no_existe", "quantity": 1, "weight": 1},
                ],
            }
        ],
    )

    assert seed_reference_baskets(session, data_dir) == 1
    basket_id = scalar(session, "select id from reference_basket where code = 'prueba'")
    items = dict(
        session.execute(
            text(
                "select canonical_id, quantity from reference_basket_item where basket_id = :basket"
            ),
            {"basket": basket_id},
        ).all()
    )
    # Exact variant, exact plain canonical, and the fallback with the most active products;
    # the unknown leaf, the empty leaf and the missing variant are skipped without failing.
    assert items == {
        ids["can_desnatada"]: Decimal("2.0000"),
        ids["can_leche"]: Decimal("1.0000"),
        ids["can_yogur_fibra"]: Decimal("1.0000"),
    }

    seed_reference_baskets(session, data_dir)
    assert (
        scalar(
            session,
            "select count(*) from reference_basket_item where basket_id = :basket",
            basket=basket_id,
        )
        == 3
    )
