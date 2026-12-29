"""Single-store reference cost and savings (FR-17, FR-29) against a synthetic catalog.

Nothing here is collected data: chains, stores, canonical products and prices exist only in the
test database and are rolled back after each test.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, event, text
from sqlalchemy.orm import Session

from smart_basket.api.app import create_app
from smart_basket.api.recommendations import get_routing_engine, get_today
from smart_basket.db import get_session

from .conftest import (
    ORIGIN,
    STORE_ONE,
    STORE_TWO,
    FakeRouting,
    World,
    _canonical,
    _category,
    _chain_category,
    _closure,
    _store,
    _zone,
    scalar,
)
from .test_multichain import _insert_chain_product
from .test_multichain import _payload as multichain_payload
from .test_multichain import multichain_world as _multichain_world_fixture
from .test_recommendations import FIVE_ITEMS
from .test_recommendations import payload as five_payload

multichain_world = _multichain_world_fixture

pytestmark = pytest.mark.db


def _seed_partial(connection: Connection) -> dict[str, int]:
    """Two stores where each one only sells one of the two requested lines."""
    ids: dict[str, int] = {}
    ids["mercadona"] = scalar(
        connection, "insert into chain (code, name) values ('mercadona', 'Mercadona') returning id"
    )
    ids["dia"] = scalar(
        connection, "insert into chain (code, name) values ('dia', 'Dia') returning id"
    )
    ids["z_merc"] = _zone(connection, ids["mercadona"], "24001", "León")
    ids["z_dia"] = _zone(connection, ids["dia"], "24002", "León")
    ids["store_merc"] = _store(
        connection, ids["mercadona"], ids["z_merc"], "Mercadona León", STORE_ONE, "Calle Ancha 1"
    )
    ids["store_dia"] = _store(
        connection, ids["dia"], ids["z_dia"], "Dia León", STORE_TWO, "Avenida Ordoño II 10"
    )

    leche = _category(connection, "leche", "Leche", 1, base_unit="l")
    _closure(connection, leche, leche, 0)
    cc_merc = _chain_category(connection, ids["mercadona"], "m-leche", "Leche", leche)
    _insert_chain_product(
        connection,
        chain_id=ids["mercadona"],
        zone_id=ids["z_merc"],
        chain_category_id=cc_merc,
        canonical_id=_canonical(connection, leche, "Leche", "", "l"),
        sku="M-LE",
        name="Leche Hacendado",
        quantity="1",
        unit="l",
        pack_count=1,
        price="0.90",
    )

    pasta = _category(connection, "pasta", "Pasta", 1, base_unit="kg")
    _closure(connection, pasta, pasta, 0)
    cc_dia = _chain_category(connection, ids["dia"], "d-pasta", "Pasta", pasta)
    _insert_chain_product(
        connection,
        chain_id=ids["dia"],
        zone_id=ids["z_dia"],
        chain_category_id=cc_dia,
        canonical_id=_canonical(connection, pasta, "Espaguetis", "", "kg"),
        sku="D-PA",
        name="Espaguetis Dia",
        quantity="1",
        unit="kg",
        pack_count=1,
        price="1.00",
    )
    return ids


@pytest.fixture
def partial_world(engine) -> Iterator[World]:
    """Synthetic world where no single store sells both requested lines, rolled back after."""
    with engine.connect() as connection:
        transaction = connection.begin()
        ids = _seed_partial(connection)
        session = Session(bind=connection)
        app = create_app()

        def _session() -> Iterator[Session]:
            yield session

        app.dependency_overrides[get_session] = _session
        app.dependency_overrides[get_today] = lambda: date(2026, 11, 13)
        app.dependency_overrides[get_routing_engine] = lambda: FakeRouting()
        with TestClient(app) as client:
            yield World(ids, client, connection)
        app.dependency_overrides.clear()
        session.close()
        transaction.rollback()


def _leaf_item(text_: str, category_key: str, unit: str) -> dict:
    return {
        "text": text_,
        "category_key": category_key,
        "quantity": "1",
        "unit": unit,
        "brand": None,
        "private_label_ok": True,
    }


def _stored(world: World, recommendation_id: str) -> dict:
    return (
        world.connection.execute(
            text(
                "select reference_cost, savings from public.recommendation "
                "where id = cast(:id as uuid)"
            ),
            {"id": recommendation_id},
        )
        .mappings()
        .one()
    )


def _product_row(world: World, sku: str) -> dict:
    return (
        world.connection.execute(
            text("select id, canonical_id from chain_product where chain_sku = :sku"), {"sku": sku}
        )
        .mappings()
        .one()
    )


def test_multichain_reports_the_cheapest_single_store_as_reference(
    multichain_world: World,
) -> None:
    response = multichain_world.client.post("/api/recommendations", json=multichain_payload())
    assert response.status_code == 200
    body = response.json()
    # The basket splits across both chains (8.90); the cheapest single store costs 10.90.
    assert body["total_cost"] == "8.90"
    assert body["reference_cost"] == "10.90"
    assert body["savings"] == "2.00"
    assert Decimal(body["reference_cost"]) - Decimal(body["total_cost"]) == Decimal(body["savings"])

    stored = _stored(multichain_world, body["id"])
    assert stored["reference_cost"] == Decimal("10.90")
    assert stored["savings"] == Decimal("2.00")


def test_reference_reports_a_larger_pack_without_changing_checkout_totals(multichain_world):
    world = multichain_world
    world.connection.execute(
        text("update chain_product set base_quantity = 1.1 where chain_sku = 'D-leche'")
    )
    response = world.client.post("/api/recommendations", json=multichain_payload()).json()
    assert response["total_cost"] == "8.90"
    assert response["reference_cost"] == "10.90"
    assert response["reference_quantity_changes"] == [
        {"line_id": 0, "current": "1", "alternative": "1.1", "base_unit": "l"}
    ]


def test_eci_single_store_reference_keeps_older_online_prices(multichain_world):
    world = multichain_world
    connection = world.connection
    # ECI supplies eggs and oil in the split. Its older milk quote is only in the
    # single-store reference. Make the other single-store basket strictly more expensive.
    connection.execute(
        text("update chain set code = 'elcorteingles' where id = :id"), {"id": world.ids["dia"]}
    )
    connection.execute(
        text("update price_current set price = 6.10 where chain_product_id = :id"),
        {"id": _product_row(world, "M-aceite")["id"]},
    )
    connection.execute(
        text("update price_current set last_seen_at = '2026-12-26 23:00:00+00' where zone_id = :z"),
        {"z": world.ids["z_dia"]},
    )
    verified = world.client.post("/api/recommendations", json=multichain_payload()).json()
    assert verified["reference_cost"] == "10.90"
    assert verified["savings"] == "2.00"
    connection.execute(
        text(
            "update price_current set last_seen_at = '2026-12-26 22:59:59+00' "
            "where chain_product_id = :id"
        ),
        {"id": _product_row(world, "D-leche")["id"]},
    )
    older = world.client.post("/api/recommendations", json=multichain_payload()).json()
    assert older["stores"] == verified["stores"]
    assert older["total_cost"] == "8.90"
    assert older["reference_cost"] == "10.90"
    assert older["savings"] == "2.00"
    assert _stored(world, older["id"]) == {
        "reference_cost": Decimal("10.90"),
        "savings": Decimal("2.00"),
    }


def test_single_store_basket_has_no_savings(world: World) -> None:
    response = world.client.post("/api/recommendations", json=five_payload(FIVE_ITEMS))
    assert response.status_code == 200
    body = response.json()
    assert body["total_cost"] == "11.70"
    # The winning plan already is the cheapest single store: nothing is saved.
    assert body["reference_cost"] == "11.70"
    assert body["savings"] == "0.00"

    stored = _stored(world, body["id"])
    assert stored["reference_cost"] == Decimal("11.70")
    assert stored["savings"] == Decimal("0.00")


def test_no_single_store_covers_the_basket_reports_no_reference(partial_world: World) -> None:
    items = [
        _leaf_item("leche", "leche", "l"),
        _leaf_item("pasta", "pasta", "kg"),
    ]
    response = partial_world.client.post(
        "/api/recommendations",
        json={
            "items": items,
            "origin": {"lat": ORIGIN.latitude, "lon": ORIGIN.longitude},
            "mode": "walk",
            "max_stores": 2,
            "priority_mode": "savings",
            "return_to_origin": True,
            "degraded": False,
        },
    )
    assert response.status_code == 200
    body = response.json()
    # Each line is only sold by one of the two stores: the basket visits both, no single store
    # covers the same lines, so there is nothing honest to compare against.
    assert len(body["stores"]) == 2
    assert body["missing"] == []
    assert body["reference_cost"] is None
    assert body["savings"] is None

    stored = _stored(partial_world, body["id"])
    assert stored["reference_cost"] is None
    assert stored["savings"] is None


def test_exact_line_flex_savings_reuses_the_prefetched_catalog_rows(world: World) -> None:
    row = _product_row(world, "L4")
    item = {
        "text": "leche sin lactosa",
        "product_id": row["id"],
        "accept": "exact",
        "quantity": "1",
        "unit": "ud",
        "brand": None,
        "private_label_ok": True,
    }
    statements: list[str] = []

    def record(conn, cursor, statement, *args) -> None:
        statements.append(statement)

    event.listen(world.connection, "before_cursor_execute", record)
    try:
        body = world.client.post("/api/recommendations", json=five_payload([item])).json()
    finally:
        event.remove(world.connection, "before_cursor_execute", record)

    assert body["flex_savings"] == {"total": "0.15", "lines": [{"line_id": 0, "savings": "0.15"}]}
    # `_product_rows` is the only statement with this shape; the flexible recalculation reuses
    # the rows fetched for the basket instead of querying the catalog again.
    product_queries = [
        statement
        for statement in statements
        if "from chain_product cp" in statement and "price_current pc" in statement
    ]
    assert len(product_queries) == 1


def test_missing_line_does_not_inflate_reference_cost(multichain_world: World) -> None:
    body_req = multichain_payload()
    body_req["items"] = [
        *body_req["items"],
        _leaf_item("trufa blanca inexistente", "categoria_inexistente", "kg"),
    ]
    response = multichain_world.client.post("/api/recommendations", json=body_req)
    assert response.status_code == 200
    body = response.json()
    assert len(body["missing"]) == 1
    assert body["total_cost"] == "8.90"
    assert body["reference_cost"] == "10.90"
    assert body["savings"] == "2.00"
