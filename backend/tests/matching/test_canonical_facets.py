"""The characteristic values each canonical holds, for the navigation filters (decision 0031)."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass

import pytest
from alembic import command
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.orm import Session

from smart_basket.config import Settings
from smart_basket.db.migrate import alembic_config
from smart_basket.matching.canonical_facets import FacetsReport, refresh_canonical_facets
from smart_basket.matching.canonical_ordinary import OrdinaryReport
from smart_basket.matching.characteristics import parse_schema, seed_schema
from smart_basket.worker import jobs

URL = os.environ.get("TEST_DATABASE_URL")

#: key, name, level, parent key.
CATEGORIES = (
    ("lacteos", "Lácteos", 1, None),
    ("yogures", "Yogures", 2, "lacteos"),
    ("yogur", "Yogur", 3, "yogures"),
)

#: A tiny schema: `sabor` separates, `sin_lactosa` is a filter, and both enter the facets.
SCHEMA = {
    "version": 1,
    "families": [
        {
            "family": "yogures",
            "characteristics": [
                {
                    "key": "sabor",
                    "role": "separates",
                    "values": [
                        {"key": "natural", "forms": ["natural"], "ordinary": True},
                        {"key": "fresa", "forms": ["fresa"]},
                        {"key": "limon", "forms": ["limón"]},
                    ],
                },
                {
                    "key": "sin_lactosa",
                    "role": "filter",
                    "values": [{"key": "si", "forms": ["sin lactosa"]}, {"key": "no"}],
                },
            ],
        }
    ],
}


@dataclass
class World:
    """The rolled-back session plus the ids of the synthetic taxonomy and schema."""

    session: Session
    chain_id: int
    categories: dict[str, int]
    characteristics: dict[str, int]


@pytest.fixture(scope="module")
def engine():
    if not URL:
        pytest.skip("TEST_DATABASE_URL not set")
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def db(engine) -> Iterator[World]:
    with engine.connect() as connection:
        transaction = connection.begin()
        session = Session(bind=connection)
        yield _seed(session)
        session.close()
        transaction.rollback()


def _scalar(connection: Connection, sql: str, **params):
    return connection.execute(text(sql), params).scalar_one()


def _seed(session: Session) -> World:
    connection = session.connection()
    connection.execute(
        text(
            "truncate chain, category, canonical_product, chain_product, characteristic, "
            "characteristic_value, product_characteristic restart identity cascade"
        )
    )
    chain_id = _scalar(
        connection, "insert into chain (code, name) values ('mercadona', 'Mercadona') returning id"
    )
    categories: dict[str, int] = {}
    for key, name, level, parent in CATEGORIES:
        categories[key] = _scalar(
            connection,
            "insert into category (key, name, level, parent_id) "
            "values (:key, :name, :level, :parent) returning id",
            key=key,
            name=name,
            level=level,
            parent=categories.get(parent) if parent else None,
        )
    parents = {key: parent for key, _, _, parent in CATEGORIES}
    for key in categories:
        depth = 0
        node: str | None = key
        while node is not None:
            connection.execute(
                text(
                    "insert into category_closure (ancestor_id, descendant_id, depth) "
                    "values (:ancestor, :descendant, :depth)"
                ),
                {"ancestor": categories[node], "descendant": categories[key], "depth": depth},
            )
            node = parents[node]
            depth += 1
    seed_schema(session, parse_schema(SCHEMA))
    characteristics = {
        key: _scalar(
            connection,
            "select id from characteristic where key = :key",
            key=key,
        )
        for key in ("sabor", "sin_lactosa")
    }
    return World(session, chain_id, categories, characteristics)


def add_canonical(db: World, leaf: str, name: str, variant_key: str = "") -> int:
    return _scalar(
        db.session.connection(),
        "insert into canonical_product (category_id, name, variant_key, base_unit) "
        "values (:category, :name, :variant, 'ud') returning id",
        category=db.categories[leaf],
        name=name,
        variant=variant_key,
    )


def add_product(db: World, sku: str, canonical_id: int) -> int:
    return _scalar(
        db.session.connection(),
        "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit, "
        "canonical_id, match_method) "
        "values (:chain, :sku, :name, 1, 'ud', :canonical, 'rule') returning id",
        chain=db.chain_id,
        sku=sku,
        name=f"Producto {sku}",
        canonical=canonical_id,
    )


def state(db: World, product_id: int, characteristic: str, value: str) -> None:
    """Give a product a value of a characteristic."""
    db.session.connection().execute(
        text(
            "insert into product_characteristic "
            "(chain_product_id, characteristic_id, value_key, status, source, schema_version) "
            "values (:product, :characteristic, :value, 'value', 'rule', 1)"
        ),
        {
            "product": product_id,
            "characteristic": db.characteristics[characteristic],
            "value": value,
        },
    )


def deactivate(db: World, product_id: int) -> None:
    db.session.connection().execute(
        text("update chain_product set is_active = false where id = :id"), {"id": product_id}
    )


def merge(db: World, merged: int, target: int) -> None:
    db.session.connection().execute(
        text("update canonical_product set merged_into = :target where id = :id"),
        {"id": merged, "target": target},
    )


def stored_facets(db: World) -> dict[int, dict[str, list[str]]]:
    return dict(
        db.session.connection()
        .execute(text("select id, facets from canonical_product order by id"))
        .all()
    )


@pytest.mark.db
def test_facets_collect_the_values_of_the_active_products(db: World) -> None:
    canonical = add_canonical(db, "yogur", "Yogur natural")
    first = add_product(db, "p1", canonical)
    state(db, first, "sabor", "fresa")
    state(db, first, "sin_lactosa", "si")
    second = add_product(db, "p2", canonical)
    state(db, second, "sabor", "natural")
    gone = add_product(db, "p3", canonical)
    state(db, gone, "sabor", "limon")
    deactivate(db, gone)

    report = refresh_canonical_facets(db.session)

    assert report == FacetsReport(written=1)
    assert stored_facets(db) == {canonical: {"sabor": ["fresa", "natural"], "sin_lactosa": ["si"]}}


@pytest.mark.db
def test_a_canonical_whose_products_hold_no_value_gets_an_empty_object(db: World) -> None:
    bare = add_canonical(db, "yogur", "Yogur natural")
    add_product(db, "p1", bare)
    valued = add_canonical(db, "yogur", "Yogur de fresa", variant_key="sabor:fresa")
    state(db, add_product(db, "p2", valued), "sabor", "fresa")

    report = refresh_canonical_facets(db.session)

    assert report == FacetsReport(written=2)
    assert stored_facets(db) == {bare: {}, valued: {"sabor": ["fresa"]}}


@pytest.mark.db
def test_a_canonical_that_moved_leaves_the_values_of_its_old_family(db: World) -> None:
    moved = add_canonical(db, "yogur", "Yogur de fresa")
    state(db, add_product(db, "p1", moved), "sabor", "fresa")
    refresh_canonical_facets(db.session)
    assert stored_facets(db) == {moved: {"sabor": ["fresa"]}}

    other = _scalar(
        db.session.connection(),
        "insert into category (key, name, level) values ('otra', 'Otra', 2) returning id",
    )
    db.session.connection().execute(
        text(
            "with moved as (update canonical_product set category_id = :other) "
            "insert into category_closure (ancestor_id, descendant_id, depth) "
            "values (:other, :other, 0)"
        ),
        {"other": other},
    )
    refresh_canonical_facets(db.session)
    assert stored_facets(db) == {moved: {}}


@pytest.mark.db
def test_a_full_run_clears_the_facets_of_a_merged_canonical(db: World) -> None:
    target = add_canonical(db, "yogur", "Yogur natural")
    state(db, add_product(db, "p1", target), "sabor", "natural")
    merged = add_canonical(db, "yogur", "Yogur de fresa", variant_key="sabor:fresa")
    state(db, add_product(db, "p2", merged), "sabor", "fresa")
    refresh_canonical_facets(db.session)
    assert stored_facets(db)[merged] == {"sabor": ["fresa"]}

    merge(db, merged, target)
    refresh_canonical_facets(db.session)

    assert stored_facets(db)[merged] == {}
    assert stored_facets(db)[target] == {"sabor": ["natural"]}


@pytest.mark.db
def test_a_scoped_run_leaves_the_other_canonicals_alone(db: World) -> None:
    refreshed = add_canonical(db, "yogur", "Yogur natural")
    state(db, add_product(db, "p1", refreshed), "sabor", "natural")
    untouched = add_canonical(db, "yogur", "Yogur de fresa", variant_key="sabor:fresa")
    state(db, add_product(db, "p2", untouched), "sabor", "fresa")
    refresh_canonical_facets(db.session)
    state(db, add_product(db, "p3", untouched), "sin_lactosa", "si")

    report = refresh_canonical_facets(db.session, [refreshed])

    assert report == FacetsReport(written=1)
    assert stored_facets(db)[refreshed] == {"sabor": ["natural"]}
    assert stored_facets(db)[untouched] == {"sabor": ["fresa"]}


def test_refresh_catalog_views_writes_the_ordinary_verdict_and_the_facets(monkeypatch) -> None:
    session = object()
    events = []
    monkeypatch.setattr(jobs, "session_scope", lambda: nullcontext(session))
    monkeypatch.setattr(
        jobs,
        "refresh_canonical_ordinary",
        lambda s: events.append(("ordinary", s)) or OrdinaryReport(ordinary=2),
    )
    monkeypatch.setattr(
        jobs,
        "refresh_canonical_facets",
        lambda s: events.append(("facets", s)) or FacetsReport(written=3),
    )

    jobs.refresh_catalog_views()

    assert events == [("ordinary", session), ("facets", session)]


def test_a_failing_catalog_views_refresh_does_not_stop_the_pipeline(
    monkeypatch, tmp_path, caplog
) -> None:
    calls = []
    monkeypatch.setattr(jobs, "get_settings", lambda: Settings(_env_file=None, data_dir=tmp_path))
    monkeypatch.setattr(jobs, "import_missing_stores", lambda: None)
    monkeypatch.setattr(jobs, "forecast_offer_ends", lambda: None)
    monkeypatch.setattr(jobs, "copy_photos", lambda: None)
    monkeypatch.setattr(jobs, "ingest_catalogs", lambda: calls.append("ingest"))
    monkeypatch.setattr(jobs, "enter_products", lambda: calls.append("entry"))

    def fail() -> None:
        calls.append("views")
        raise RuntimeError("views boom")

    monkeypatch.setattr(jobs, "refresh_catalog_views", fail)
    monkeypatch.setattr(jobs, "refresh_flyers", lambda: calls.append("flyers"))
    monkeypatch.setattr(jobs, "watch_prices", lambda: calls.append("watch"))
    monkeypatch.setattr(jobs, "refresh_bi", lambda: calls.append("bi"))
    with caplog.at_level(logging.ERROR, logger=jobs.log.name):
        jobs.daily_pipeline()

    assert calls == ["ingest", "entry", "views", "flyers", "watch", "bi"]
    assert any(
        record.getMessage().startswith("catalog views refresh failed") for record in caplog.records
    )
