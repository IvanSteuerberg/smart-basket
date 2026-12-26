"""Shopping dates and published offers against the synthetic catalog."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.config import get_settings
from smart_basket.optimizer import BaseUnit, PriorityMode
from smart_basket.optimizer.models import CoverRule, LinePurchase, PackPurchase, PromotionKind
from smart_basket.recommender.catalog import Item
from smart_basket.recommender.offers import Offers
from smart_basket.recommender.service import line_prices, recommend

from .conftest import FakeRouting
from .test_recommendations import _carrefour_milk, _offer, _query, product_row


def _buy(world, milk: int, day: str, **kwargs) -> dict:
    query = replace(
        _query(True),
        items=(Item("leche", product_id=milk, accept="exact"),),
        shopping_date=date.fromisoformat(day),
        **kwargs,
    )
    result = recommend(
        Session(bind=world.connection), query, FakeRouting(), date(2026, 11, 13), get_settings()
    ).model_dump(mode="json")
    assert result["shopping_date"] == day
    return result


@pytest.mark.db
def test_the_same_day_is_priced_for_the_basket_waiting_and_the_assistant(world):
    milk = _carrefour_milk(world, "1.20")
    _offer(
        world,
        milk,
        world.ids["z3"],
        "promo_price",
        promo_price=Decimal("0.40"),
        start="2026-11-16",
        end="2026-11-18",
    )
    before = _buy(world, milk, "2026-11-14")
    assert before["total_cost"] == "1.20"
    assert before["stores"][0]["lines"][0]["price_basis"] == "observed"
    assert before["wait"]["starts_on"] == "2026-11-16"

    start = _buy(world, milk, "2026-11-16")
    assert start["total_cost"] == before["wait"]["total_cost"] == "0.40"
    assert start["wait"] is None
    line = start["stores"][0]["lines"][0]
    assert line["price_basis"] == "announced"
    assert line["product_ids"] == [milk]
    assert line["product_names"] == [line["product_name"]]
    assert line["price_seen_at"] == before["stores"][0]["lines"][0]["price_seen_at"]
    assert _buy(world, milk, "2026-11-18")["total_cost"] == "1.20"

    query = _query(True)
    query = replace(query, items=query.items[:1], shopping_date=date(2026, 11, 16))
    prices = line_prices(Session(bind=world.connection), query, date(2026, 11, 13), get_settings())
    assert prices[0].chain_id == world.ids["chain2"]
    assert prices[0].cost == Decimal("0.80")  # The assistant asks for two litres.


@pytest.mark.db
def test_an_expired_shelf_offer_restores_the_published_regular_price_only_in_its_zone(world):
    milk = product_row(world, "L1")["id"]
    _offer(
        world,
        milk,
        world.ids["z1"],
        "promo_price",
        promo_price=Decimal("0.95"),
        applied_in_price=True,
        end="2026-11-16",
    )
    world.connection.execute(text("update promotion set reference_price = 1.80"))
    last = _buy(world, milk, "2026-11-15")
    assert last["total_cost"] == "0.95"
    assert last["stores"][0]["lines"][0]["price_basis"] == "announced"

    # The other zone still sells at its own observed price.
    other = _buy(world, milk, "2026-11-16", priority_mode=PriorityMode.SAVINGS)
    assert other["total_cost"] == "1.00"
    assert other["stores"][0]["lines"][0]["price_basis"] == "observed"

    world.connection.execute(
        text("update store set is_active = false where zone_id = :z"), {"z": world.ids["z2"]}
    )
    later = _buy(world, milk, "2026-11-16")
    assert later["total_cost"] == later["reference_cost"] == "1.80"
    assert later["stores"][0]["lines"][0]["price_basis"] == "regular"

    # Seeing the same price again after expiry supersedes the old window.
    world.connection.execute(
        text(
            "update price_current set last_seen_at = '2026-11-15 23:00:00+00' "
            "where chain_product_id = :milk"
        ),
        {"milk": milk},
    )
    fresh = _buy(world, milk, "2026-11-17")
    assert fresh["total_cost"] == "0.95"
    assert fresh["stores"][0]["lines"][0]["price_basis"] == "observed"


@pytest.mark.db
def test_an_expired_price_needs_a_reference_or_an_applicable_new_price(world):
    milk = _carrefour_milk(world, "1.20")
    zone = world.ids["z3"]
    _offer(
        world,
        milk,
        zone,
        "promo_price",
        promo_price=Decimal("1.20"),
        applied_in_price=True,
        end="2026-11-16",
    )
    _offer(world, milk, zone, "percent_off", percent=Decimal("50"), start="2026-11-16")
    _offer(
        world,
        milk,
        zone,
        "loyalty_price",
        promo_price=Decimal("1.30"),
        requires_loyalty=True,
        start="2026-11-16",
    )
    plain = _buy(world, milk, "2026-11-16")
    assert plain["stores"] == []
    assert plain["missing"][0]["reason"] == "not_available"

    member = _buy(world, milk, "2026-11-16", loyalty_chains=("carrefour",))
    assert member["total_cost"] == "1.30"
    line = member["stores"][0]["lines"][0]
    assert line["offer_kind"] == "loyalty_price"
    assert line["price_basis"] == "announced"


@pytest.mark.db
def test_waiting_skips_a_shop_closed_on_the_first_start_date(world):
    milk = _carrefour_milk(world, "1.20")
    world.connection.execute(
        text("update store set opening_hours = 'Mo-Sa 09:00-14:00' where zone_id = :z"),
        {"z": world.ids["z3"]},
    )
    for start, end, price in (("2026-11-15", "2026-11-16", "0.10"), ("2026-11-16", None, "0.40")):
        _offer(
            world,
            milk,
            world.ids["z3"],
            "promo_price",
            promo_price=Decimal(price),
            start=start,
            end=end,
        )
    before = _buy(world, milk, "2026-11-14")
    assert before["wait"]["starts_on"] == "2026-11-16"
    assert before["wait"]["total_cost"] == "0.40"


def test_a_mixed_line_reports_the_offer_even_when_the_first_pack_was_observed():
    observed = PackPurchase(1, 1, Decimal("1"), Decimal("1.20"))
    announced = PackPurchase(2, 1, Decimal("0.5"), Decimal("0.45"), 3, PromotionKind.PROMO_PRICE)
    line = LinePurchase(
        "0",
        10,
        BaseUnit.KG,
        CoverRule.COVER,
        Decimal("1.5"),
        Decimal("1.5"),
        Decimal("1.65"),
        Decimal("1.65"),
        (observed, announced),
    )
    offers = Offers(future=True, expired={(1, 1): Decimal("1.20")})
    assert offers.basis(1, line) == "announced"
    plain = replace(line, packs=(observed, replace(announced, promotion_id=None)))
    assert offers.basis(1, plain) == "regular"
    assert offers.basis(2, plain) == "observed"
