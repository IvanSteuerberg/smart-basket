"""In-store changes, shopping dates and opening hours across the API and assistant."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.config import Settings
from smart_basket.recommender.candidates import candidate_stores
from smart_basket.routing import TravelMode
from tests.api.test_agent import _say

from .conftest import ORIGIN, _store, scalar
from .test_recommendations import FIVE_ITEMS, item, payload, product_row

pytestmark = pytest.mark.db
SUNDAY = "2026-11-15"


def _shop(world, name):
    return scalar(world.connection, "select id from store where name = :name", name=name)


def _trial(world, items, **kwargs):
    response = world.client.post(
        "/api/recommendations",
        headers={"X-Smart-Basket-Trial": "true"},
        json=payload(items, shopping_date=SUNDAY, **kwargs),
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_sunday_closure_keeps_the_nearest_shop_within_the_candidate_limit(world):
    near = _store(world.connection, world.ids["chain"], world.ids["z1"], "Near", (42.599, -5.567))
    world.connection.execute(
        text("update store set opening_hours='Mo-Sa 09:00-21:30' where id=:id"), {"id": near}
    )
    world.connection.execute(
        text("update store set opening_hours='Su 10:00-18:00' where name='Mercadona'")
    )
    with Session(bind=world.connection) as session:
        stores = candidate_stores(
            session,
            ORIGIN,
            TravelMode.WALK,
            Settings(candidate_stores=1),
            shopping_date=date.fromisoformat(SUNDAY),
        )
    assert [s.store_id for s in stores] == [near]
    plan = _trial(world, FIVE_ITEMS)
    assert plan["shopping_date"] == SUNDAY
    assert plan["stores"][0]["store_id"] == near
    assert plan["stores"][0]["opening_status"] == "unknown"
    assert plan["stores"][0]["opening_hours"] == []
    today = world.client.post("/api/recommendations", json=payload(FIVE_ITEMS)).json()
    assert today["shopping_date"] == "2026-11-13"
    assert today["stores"][0]["store_id"] == near
    assert today["stores"][0]["opening_status"] == "open"
    assert today["stores"][0]["opening_hours"] == ["09:00–21:30"]


def test_unknown_hours_and_an_exclusion_only_affect_the_named_store(world):
    near = _store(world.connection, world.ids["chain"], world.ids["z1"], "Near", (42.599, -5.567))
    milk = product_row(world, "L1")["id"]
    exact = [item("leche", product_id=milk, accept="exact")]
    result = _trial(world, exact, excluded_products=[{"store_id": near, "product_id": milk}])
    assert result["stores"][0]["name"] == "Mercadona"
    assert result["stores"][0]["opening_status"] == "unknown"
    assert result["stores"][0]["opening_hours"] == []
    assert _trial(world, exact)["stores"][0]["store_id"] == near
    assert scalar(world.connection, "select count(*) from recommendation") == 0


def test_shelf_replacement_prefers_the_current_store_and_keeps_other_purchases(world):
    shop = _shop(world, "Mercadona")
    other = _shop(world, "Mercadona Centro")
    plain = product_row(world, "Y1")["id"]
    greek = product_row(world, "Y2")["id"]
    milk = product_row(world, "L1")["id"]
    change = {
        "line_id": 0,
        "store_id": shop,
        "route_store_ids": [shop, other],
        "kept_lines": [{"line_id": 1, "store_id": other, "product_ids": [milk]}],
    }
    lines = [item("yogur", "yogur", "4"), FIVE_ITEMS[0]]
    excluded = [{"store_id": shop, "product_id": plain}]
    result = _trial(world, lines, excluded_products=excluded, replacement=change)
    bought = {s["store_id"]: s["lines"] for s in result["stores"]}
    assert bought[shop][0]["product_ids"] == [greek]
    assert bought[other][0]["product_ids"] == [milk]
    assert result["total_cost"] == "3.50"
    assert result["missing"] == []
    excluded.append({"store_id": shop, "product_id": greek})
    moved = _trial(world, lines, excluded_products=excluded, replacement=change)
    assert [s["store_id"] for s in moved["stores"]] == [other]
    assert moved["total_cost"] == "3.30"
    assert moved["route"] != result["route"]


def test_exact_replacement_never_changes_product_or_adds_an_unplanned_stop(world):
    shop = _shop(world, "Mercadona")
    plain = product_row(world, "Y1")["id"]
    result = _trial(
        world,
        [item("yogur", product_id=plain, accept="exact")],
        excluded_products=[{"store_id": shop, "product_id": plain}],
        replacement={"line_id": 0, "store_id": shop, "route_store_ids": [shop]},
    )
    assert result["stores"] == []
    assert Decimal(result["total_cost"]) == 0
    assert result["missing"][0]["line_id"] == 0
    assert result["missing"][0]["stop"] is None


@pytest.mark.parametrize(
    "changes",
    [
        {"shopping_date": "2026-11-12"},
        {"excluded_products": [{"store_id": 0, "product_id": 1}]},
        {"replacement": {"line_id": 0, "store_id": 2, "route_store_ids": [1]}},
        {"replacement": {"line_id": 7, "store_id": 1, "route_store_ids": [1]}},
    ],
)
def test_invalid_trip_returns_422(world, changes):
    response = world.client.post("/api/recommendations", json=payload(FIVE_ITEMS, **changes))
    assert response.status_code == 422


def test_assistant_keeps_the_day_and_excluded_product_when_recalculating(world):
    milk = product_row(world, "L1")["id"]
    request = payload(
        FIVE_ITEMS[:1],
        shopping_date=SUNDAY,
        excluded_products=[{"store_id": _shop(world, "Mercadona"), "product_id": milk}],
    )
    run = world.client.post("/api/agent/runs", json={"request": request, "policy": "default"})
    assert run.status_code == 200
    second = _say(world, run.json()["run_id"], "en 1 tienda", "cambiar_max_tiendas:1")
    assert second.status_code == 200
    for turn in (run.json(), second.json()):
        assert turn["recommendation"]["shopping_date"] == SUNDAY
        assert turn["recommendation"]["stores"][0]["name"] == "Mercadona Centro"
        assert turn["plan_items"][0]["quantity"] == "2"
        assert turn["plan_items"][0]["category_key"] == "leche"


def test_agent_keeps_the_missing_line_on_a_repeated_list_after_a_store_delists_it(world):
    retired = product_row(world, "Y1")["id"]
    milk = product_row(world, "L1")["id"]
    items = [
        item("yogur", product_id=retired, accept="exact"),
        item("leche", product_id=milk, accept="exact"),
    ]
    world.connection.execute(
        text("update chain_product set is_active = false where id = :id"), {"id": retired}
    )
    run = world.client.post(
        "/api/agent/runs", json={"request": payload(items), "policy": "default"}
    )
    assert run.status_code == 200, run.text
    second = _say(world, run.json()["run_id"], "en 1 tienda", "cambiar_max_tiendas:1")
    assert second.status_code == 200, second.text
    for turn in (run.json(), second.json()):
        plan = turn["recommendation"]
        assert [m["line_id"] for m in plan["missing"]] == [0]
        assert [line["product_id"] for s in plan["stores"] for line in s["lines"]] == [milk]


def test_a_swap_cannot_drop_a_covered_line_or_count_a_rejected_plan_in_bi(world):
    retired = product_row(world, "Y1")["id"]
    milk = product_row(world, "L1")["id"]
    items = [
        item("yogur", product_id=retired, accept="exact"),
        item("leche", product_id=milk, accept="exact"),
    ]
    world.connection.execute(
        text("update chain_product set is_active = false where id = :id"), {"id": retired}
    )
    request = payload(items, shopping_date=SUNDAY, required_line_ids=[0, 1])
    failed = world.client.post("/api/recommendations", json=request)
    assert failed.status_code == 409
    assert failed.json()["detail"] == (
        "Con este cambio faltaría algún producto. Se conserva tu plan anterior."
    )
    assert scalar(world.connection, "select count(*) from recommendation") == 0

    # A line already missing in the previous plan need not become available to change another.
    request["required_line_ids"] = [1]
    accepted = world.client.post("/api/recommendations", json=request)
    assert accepted.status_code == 200
    assert [m["line_id"] for m in accepted.json()["missing"]] == [0]
    assert scalar(world.connection, "select count(*) from recommendation") == 1
    request["required_line_ids"] = [2]
    assert world.client.post("/api/recommendations", json=request).status_code == 422


def test_changed_price_requires_another_confirmation_before_it_counts_in_bi(world):
    preview = _trial(world, FIVE_ITEMS[:1])
    assert preview["preview_key"]
    request = payload(FIVE_ITEMS[:1], shopping_date=SUNDAY, expected_plan=preview["preview_key"])
    world.connection.execute(text("update price_current set price = price + 0.10"))
    changed = world.client.post("/api/recommendations", json=request).json()
    assert changed["total_cost"] != preview["total_cost"]
    assert changed["preview_key"] != preview["preview_key"]
    assert scalar(world.connection, "select count(*) from recommendation") == 0
    request["expected_plan"] = changed["preview_key"]
    confirmed = world.client.post("/api/recommendations", json=request).json()
    assert confirmed["preview_key"] == changed["preview_key"]
    assert scalar(world.connection, "select count(*) from recommendation") == 1


def test_dietary_filter_survives_the_assistant_and_does_not_relax_for_a_substitute(world):
    plain = product_row(world, "Y1")["id"]
    greek = product_row(world, "Y2")["id"]
    world.connection.execute(
        text("update chain_product set dietary_tags=array['sin_lactosa'] where id=:id"),
        {"id": greek},
    )
    items = [item("yogur", "yogur", "4")]
    rules = ["sin_lactosa"]
    initial = _trial(world, items, dietary_rules=rules)
    store = initial["stores"][0]
    assert store["lines"][0]["product_id"] == greek
    run = world.client.post(
        "/api/agent/runs",
        json={"request": payload(items, dietary_rules=rules), "policy": "default"},
    ).json()
    assert run["recommendation"]["stores"][0]["lines"][0]["product_id"] == greek
    other = _trial(
        world,
        items,
        dietary_rules=rules,
        excluded_products=[{"store_id": store["store_id"], "product_id": greek}],
        replacement={
            "line_id": 0,
            "store_id": store["store_id"],
            "route_store_ids": [store["store_id"]],
        },
    )
    assert not other["stores"]
    assert [line["line_id"] for line in other["missing"]] == [0]
    assert _trial(world, items)["stores"][0]["lines"][0]["product_id"] == plain
