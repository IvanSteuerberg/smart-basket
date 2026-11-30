"""The catalog query fetches only the rows the list can use (database tests)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from smart_basket.optimizer import Unit
from smart_basket.recommender.catalog import (
    Item,
    _product_rows,
    build_catalog,
    fetch_catalog_rows,
    load_categories,
    load_product_headers,
)

pytestmark = pytest.mark.db


def zones(world) -> set[int]:
    return {world.ids["z1"], world.ids["z2"]}


def sku_id(world, sku: str) -> int:
    return world.connection.execute(
        text("select id from chain_product where chain_sku = :sku"), {"sku": sku}
    ).scalar_one()


def generic(key: str) -> Item:
    return Item(text=key, category_key=key, quantity=Decimal(1), unit=Unit.KG)


def test_generic_line_fetches_only_its_category_tree(world):
    with Session(bind=world.connection) as session:
        categories = load_categories(session, {"lacteos"})
        rows = fetch_catalog_rows(session, [generic("lacteos")], categories, zones(world))
    lacteos = {
        world.ids["lacteos"],
        world.ids["leche"],
        world.ids["yogur"],
        world.ids["queso"],
    }
    assert rows
    assert all(set(row["ancestor_ids"]) & lacteos for row in rows)
    skus = {row["product_id"] for row in rows}
    assert sku_id(world, "L1") in skus
    assert sku_id(world, "Y1") in skus
    assert sku_id(world, "F1") not in skus
    assert sku_id(world, "R1") not in skus


def test_concrete_exact_line_fetches_only_its_product(world):
    product = sku_id(world, "L1")
    with Session(bind=world.connection) as session:
        item = Item(text="leche", product_id=product, accept="exact")
        rows = fetch_catalog_rows(session, [item], {}, zones(world))
    assert {row["product_id"] for row in rows} == {product}


def test_equivalent_line_fetches_the_canonical_and_exact_can_ask_for_it(world):
    product = sku_id(world, "Y1")
    with Session(bind=world.connection) as session:
        exact = Item(text="yogur", product_id=product, accept="exact")
        only_own = fetch_catalog_rows(session, [exact], {}, zones(world))
        with_canonical = fetch_catalog_rows(
            session, [exact], {}, zones(world), include_exact_canonicals=True
        )
        equivalent = fetch_catalog_rows(
            session, [Item(text="yogur", product_id=product)], {}, zones(world)
        )
    assert {row["product_id"] for row in only_own} == {product}
    assert {row["product_id"] for row in with_canonical} == {product, sku_id(world, "Y2")}
    assert {row["product_id"] for row in equivalent} == {product, sku_id(world, "Y2")}


def test_empty_filters_issue_no_query(world):
    statements: list[str] = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    with Session(bind=world.connection) as session:
        unknown = Item(text="nada", category_key="no_existe")
        event.listen(world.connection, "before_cursor_execute", record)
        try:
            rows = fetch_catalog_rows(session, [unknown], {}, zones(world))
        finally:
            event.remove(world.connection, "before_cursor_execute", record)
    assert rows == []
    assert statements == []


def test_build_catalog_reuses_prefetched_rows_and_headers(world):
    product = sku_id(world, "Y1")
    items = [
        Item(text="yogur", product_id=product, accept="exact"),
        generic("leche"),
    ]
    with Session(bind=world.connection) as session:
        categories = load_categories(session, {"leche"})
        headers = load_product_headers(session, [product])
        rows = fetch_catalog_rows(
            session,
            items,
            categories,
            zones(world),
            headers=headers,
            include_exact_canonicals=True,
        )
        direct = build_catalog(session, items, categories, zones(world))
        reused = build_catalog(
            session,
            items,
            categories,
            zones(world),
            prefetched_rows=rows,
            prefetched_headers=headers,
        )
    assert reused == direct
    assert set(reused[0].product_names) == {product}


def test_filtered_catalog_equals_the_unfiltered_scan(world):
    items = [
        generic("lacteos"),
        generic("panaderia"),
        generic("leche"),
        Item(text="yogur", product_id=sku_id(world, "Y1")),
        Item(text="leche", product_id=sku_id(world, "L1"), accept="exact"),
        Item(text="sarten", product_id=sku_id(world, "S1")),
        Item(text="pollo", product_id=sku_id(world, "PO1")),
    ]

    def all_ids(session, table):
        return {row[0] for row in session.execute(text(f"select id from {table}")).all()}

    with Session(bind=world.connection) as session:
        categories = load_categories(session, {"lacteos", "panaderia", "leche"})
        full = _product_rows(
            session,
            zones(world),
            all_ids(session, "category"),
            all_ids(session, "canonical_product"),
            all_ids(session, "chain_product"),
        )
        filtered = build_catalog(session, items, categories, zones(world))
        reference = build_catalog(session, items, categories, zones(world), prefetched_rows=full)
    assert filtered == reference
    # A product without canonical product is in the scan, and both zones are ordered the same.
    assert any(row["canonical_id"] is None for row in full)
    assert set(filtered[0].products_by_zone) == zones(world)
