"""Shopping dates and published offers against the synthetic catalog."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket import offer_choices
from smart_basket.config import get_settings
from smart_basket.optimizer import BaseUnit, PriorityMode
from smart_basket.optimizer.models import CoverRule, LinePurchase, PackPurchase, PromotionKind
from smart_basket.price_quality import ECI_ZONE_CHECK_START
from smart_basket.recommender.candidates import CandidateStore
from smart_basket.recommender.catalog import Item
from smart_basket.recommender.offers import Offers
from smart_basket.recommender.service import (
    _line,
    _Observations,
    line_prices,
    recommend,
    recommend_with_basket,
)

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
    assert line["pack_details"] == []
    assert line["price_seen_at"] == before["stores"][0]["lines"][0]["price_seen_at"]
    assert _buy(world, milk, "2026-11-18")["total_cost"] == "1.20"

    query = _query(True)
    query = replace(query, items=query.items[:1], shopping_date=date(2026, 11, 16))
    prices = line_prices(Session(bind=world.connection), query, date(2026, 11, 13), get_settings())
    assert prices[0].chain_id == world.ids["chain2"]
    assert prices[0].cost == Decimal("0.80")  # The assistant asks for two litres.


@pytest.mark.db
@pytest.mark.parametrize("ends_on", [date(2026, 11, 16), date(2026, 11, 17)])
def test_waiting_for_another_discount_requires_the_selected_variety(world, monkeypatch, ends_on):
    # A catalog listing can remain on the shelf after its reviewed varieties expire.
    drink = product_row(world, "R4")["id"]
    milk = product_row(world, "L1")["id"]
    review = offer_choices.ReviewedOffer.model_validate(
        {
            "chain": "mercadona",
            "sku": "R4",
            "zone": "24001",
            "title": "Refresco",
            "url": "https://example.test/drink",
            "cover": "https://example.test/drink.webp",
            "source": "catalog",
            "unit": "ud",
            "quantity": "1",
            "count": 1,
            "price": "0.90",
            "start": "2026-11-13",
            "end": ends_on,
            "options": [
                {"label": "Lima", "name": "Refresco de lima"},
                {"label": "Limón", "name": "Refresco de limón"},
            ],
        }
    )
    monkeypatch.setattr(offer_choices, "reviews", lambda: {(review.chain, review.sku): [review]})
    world.connection.execute(
        text(
            "update chain_product set canonical_id = null, match_method = null, "
            "match_confidence = null, name = :name, url = :url, "
            "image_url = :cover where id = :id"
        ),
        {"name": review.title, "url": review.url, "cover": review.cover, "id": drink},
    )
    _offer(
        world,
        milk,
        world.ids["z1"],
        "promo_price",
        promo_price=Decimal("0.20"),
        start="2026-11-16",
        end="2026-11-18",
    )
    key = review.key(review.options[0])
    query = replace(
        _query(True),
        items=(
            Item("Refresco de lima", product_id=drink, accept="exact", variety_key=key),
            Item("Leche", product_id=milk, accept="exact"),
        ),
    )
    session = Session(bind=world.connection)
    today = date(2026, 11, 13)
    later = date(2026, 11, 16)
    before = recommend(session, query, FakeRouting(), today, get_settings())
    direct = recommend(
        session, replace(query, shopping_date=later), FakeRouting(), today, get_settings()
    )
    assert before.total_cost == "1.85"
    if later == ends_on:
        assert [line.line_id for line in direct.missing] == [0]
        assert before.wait is None
    else:
        assert not direct.missing
        assert before.wait is not None
        assert before.wait.starts_on == later
        assert before.wait.total_cost == direct.total_cost == "1.10"
        assert before.wait.savings == "0.75"


@pytest.mark.db
def test_an_ongoing_member_price_has_not_been_announced_for_the_next_trip(world):
    milk = _carrefour_milk(world, "1.20")
    _offer(
        world,
        milk,
        world.ids["z3"],
        "loyalty_price",
        promo_price=Decimal("0.70"),
        requires_loyalty=True,
    )
    estimate = _buy(world, milk, "2026-11-16", loyalty_chains=("carrefour",))
    line = estimate["stores"][0]["lines"][0]
    assert (line["price_basis"], line["cost"]) == ("observed", "0.70")
    world.connection.execute(
        text("update promotion set valid = daterange(lower(valid), '2026-11-18')")
    )
    dated = _buy(world, milk, "2026-11-16", loyalty_chains=("carrefour",))
    assert dated["stores"][0]["lines"][0]["price_basis"] == "announced"


@pytest.mark.db
def test_waiting_for_a_web_price_already_in_the_observation_does_not_discount_it_twice(world):
    milk = _carrefour_milk(world, "0.70")
    _offer(
        world,
        milk,
        world.ids["z3"],
        "promo_price",
        promo_price=Decimal("0.70"),
        applied_in_price=True,
        start="2026-11-16",
        end="2026-11-18",
    )
    world.connection.execute(text("update promotion set reference_price = 1.50"))
    before = _buy(world, milk, "2026-11-14")
    assert before["total_cost"] == "1.50"
    wait = before["wait"]
    assert wait["starts_on"] == "2026-11-16"
    assert wait["savings"] == "0.80"
    assert wait["total_cost"] == _buy(world, milk, "2026-11-16")["total_cost"] == "0.70"
    (item,) = wait["items"]
    assert (item["product_id"], item["price"], item["ends_on"]) == (milk, "0.70", "2026-11-17")
    assert _buy(world, milk, "2026-11-18")["total_cost"] == "1.50"


@pytest.mark.db
@pytest.mark.parametrize("card_only", [True, False])
def test_a_flyer_regular_price_is_available_before_its_separate_discount(world, card_only):
    milk = _carrefour_milk(world, "1.20")
    zone = world.ids["z3"]
    dates = {"start": "2026-11-16", "end": "2026-11-18"}
    _offer(
        world,
        milk,
        zone,
        "promo_price",
        promo_price=Decimal("1.20"),
        applied_in_price=True,
        **dates,
    )
    _offer(
        world,
        milk,
        zone,
        "loyalty_price" if card_only else "promo_price",
        promo_price=Decimal("0.40"),
        requires_loyalty=card_only,
        **dates,
    )
    run = world.connection.execute(
        text("insert into ingest_run (chain_id, zone_id) values (:chain, :zone) returning id"),
        {"chain": world.ids["chain2"], "zone": zone},
    ).scalar_one()
    world.connection.execute(
        text("update promotion set source = 'flyer', source_ref = 'C2', run_id = :run"),
        {"run": run},
    )
    world.connection.execute(
        text("update price_current set last_seen_run = :run where chain_product_id = :milk"),
        {"milk": milk, "run": run},
    )

    before = _buy(world, milk, "2026-11-14", loyalty_chains=("carrefour",))
    assert before["total_cost"] == "1.20"
    assert before["stores"][0]["lines"][0]["price_basis"] == "observed"
    assert before["wait"]["total_cost"] == "0.40"
    assert before["wait"]["starts_on"] == "2026-11-16"
    during = _buy(world, milk, "2026-11-16")
    assert during["total_cost"] == ("1.20" if card_only else "0.40")
    line = during["stores"][0]["lines"][0]
    assert line["price_basis"] == ("observed" if card_only else "announced")
    member = _buy(world, milk, "2026-11-17", loyalty_chains=("carrefour",))
    assert member["total_cost"] == "0.40"
    assert _buy(world, milk, "2026-11-18", loyalty_chains=("carrefour",))["stores"] == []

    # A discount left over from another run is not evidence of a published regular price.
    world.connection.execute(text("update promotion set run_id = null where not applied_in_price"))
    assert _buy(world, milk, "2026-11-14")["stores"] == []


@pytest.mark.db
def test_flyer_only_sale_ends_with_the_page_even_if_the_store_has_other_offers(world):
    milk = _carrefour_milk(world, "1.20")
    rice = product_row(world, "C1")["id"]
    zone = world.ids["z3"]
    world.connection.execute(
        text(
            """
            with issue as (
                insert into flyer (chain_id, source, slug, title, valid, pages, applies, store_ids)
                select chain_id, 'radarsuper', 'weekly', 'Weekly',
                       daterange('2026-11-12', '2026-11-20'), 4, true, array[id]
                from store where zone_id = :zone
                returning id, store_ids
            )
            insert into flyer_product (chain_product_id, flyer_id, page, position, valid, store_ids)
            select :milk, id, 2, 1, daterange('2026-11-14', '2026-11-16'), store_ids from issue
            """
        ),
        {"milk": milk, "zone": zone},
    )
    # Even a new discount must not put a flyer-only product back on the shelf.
    for product in (rice, milk):
        _offer(world, product, zone, "promo_price", promo_price=Decimal("0.30"), start="2026-11-16")
    assert _buy(world, milk, "2026-11-13")["stores"] == []
    assert _buy(world, milk, "2026-11-14")["total_cost"] == "1.20"
    last = _buy(world, milk, "2026-11-15")
    assert last["stores"][0]["lines"][0]["price_basis"] == "announced"
    assert last["wait"] is None
    assert _buy(world, milk, "2026-11-16")["missing"][0]["reason"] == "not_available"
    assert _buy(world, rice, "2026-11-16")["total_cost"] == "0.30"
    query = replace(
        _query(True),
        items=(Item("leche", product_id=milk, accept="exact"),),
        shopping_date=date(2026, 11, 16),
    )
    session = Session(bind=world.connection)
    assert line_prices(session, query, date(2026, 11, 13), get_settings()) == []

    # A later discount on the rice must not reuse a cached milk purchase after the last day.
    world.connection.execute(
        text("delete from promotion_target where chain_product_id = :milk"), {"milk": milk}
    )
    both = replace(
        query,
        items=(*query.items, Item("arroz", product_id=rice, accept="exact")),
        shopping_date=date(2026, 11, 15),
    )
    plan = recommend(session, both, FakeRouting(), date(2026, 11, 13), get_settings())
    assert not plan.missing
    assert plan.wait is None

    # A shorter replacement issue can invalidate a page before the next refresh finishes.
    world.connection.execute(text("update flyer set pages = 1 where slug = 'weekly'"))
    assert _buy(world, milk, "2026-11-15")["stores"] == []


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
def test_waiting_compares_offers_even_when_the_shop_is_closed_on_the_start_date(world):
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
    assert before["wait"]["starts_on"] == "2026-11-15"
    assert before["wait"]["total_cost"] == "0.10"
    assert _buy(world, milk, "2026-11-15")["total_cost"] == "0.10"
    assert _buy(world, milk, "2026-11-16")["total_cost"] == "0.40"


def test_comparison_checks_every_pack_without_a_postcode_date_cutoff():
    shop = CandidateStore(1, 1, "Shop", "Chain", None, 0, 0, 10, 0, chain_code="elcorteingles")
    one = PackPurchase(1, 1, Decimal("1"), Decimal("1"))
    two = replace(one, product_id=2)
    line = LinePurchase(
        "0",
        10,
        BaseUnit.KG,
        CoverRule.COVER,
        Decimal(2),
        Decimal(2),
        Decimal(2),
        Decimal(2),
        (one, two),
    )
    cutoff = ECI_ZONE_CHECK_START
    observations = _Observations(
        [
            {"zone_id": 10, "product_id": 1, "last_seen_at": cutoff},
            {"zone_id": 10, "product_id": 2, "last_seen_at": cutoff - timedelta(seconds=1)},
            {"zone_id": 11, "product_id": 2, "last_seen_at": cutoff},
        ]
    )
    assert observations.verified(shop, line)
    assert observations.verified(shop, replace(line, packs=(one,)))
    assert observations.verified(replace(shop, chain_code="dia"), line)
    assert observations.verified(replace(shop, zone_id=11), replace(line, packs=(two,)))
    assert not observations.verified(replace(shop, zone_id=12), line)


@pytest.mark.db
def test_eci_can_win_on_savings_and_appear_as_an_alternative(world):
    milk = _carrefour_milk(world, "0.40")
    world.connection.execute(
        text("update chain set code = 'elcorteingles' where id = :id"), {"id": world.ids["chain2"]}
    )
    session = Session(bind=world.connection)
    today = date(2026, 11, 13)
    query = replace(
        _query(True), items=(Item("leche semidesnatada", category_key="leche"),), max_alternatives=5
    )
    result, basket = recommend_with_basket(session, query, FakeRouting(), today, get_settings())
    assert result.total_cost == "0.95"
    assert result.cheaper is not None
    assert result.cheaper.savings == "0.55"
    best = recommend(
        session,
        replace(query, priority_mode=PriorityMode.SAVINGS),
        FakeRouting(),
        today,
        get_settings(),
    )
    assert best.total_cost == "0.40"
    assert best.stores[0].lines[0].product_id == milk
    assert best.price_zones_verified
    fixed = replace(
        query,
        items=(Item("leche", product_id=product_row(world, "L1")["id"], accept="exact"),),
        priority_mode=PriorityMode.SAVINGS,
    )
    requested = _buy(world, milk, "2026-11-13")
    assert requested["total_cost"] == "0.40"
    assert requested["stores"][0]["lines"][0]["product_id"] == milk
    flexible = recommend(session, fixed, FakeRouting(), today, get_settings()).flex_savings
    assert flexible is not None
    assert flexible.total == "0.55"
    assert any(
        store.chain_id == world.ids["chain2"]
        for alt in basket.alternatives
        for store in alt.plan.stores
    )
    assert line_prices(session, query, today, get_settings())[0].chain_id == world.ids["chain2"]


@pytest.mark.db
def test_eci_card_and_wait_savings_include_online_offers(world):
    milk = _carrefour_milk(world, "1.20")
    world.connection.execute(
        text("update chain set code = 'elcorteingles' where id = :id"), {"id": world.ids["chain2"]}
    )
    _offer(
        world,
        milk,
        world.ids["z3"],
        "loyalty_price",
        promo_price=Decimal("0.40"),
        requires_loyalty=True,
    )
    _offer(
        world,
        milk,
        world.ids["z3"],
        "promo_price",
        promo_price=Decimal("0.35"),
        start="2026-11-16",
    )
    query = replace(
        _query(True),
        items=(Item("leche semidesnatada", category_key="leche"),),
        priority_mode=PriorityMode.SAVINGS,
    )
    result = recommend(
        Session(bind=world.connection), query, FakeRouting(), date(2026, 11, 13), get_settings()
    )
    assert result.total_cost == "0.95"
    assert result.card_savings
    assert result.wait is not None
    member = _buy(world, milk, "2026-11-13", loyalty_chains=("elcorteingles",))
    assert member["total_cost"] == "0.40"
    assert member["stores"][0]["lines"][0]["offer_kind"] == "loyalty_price"
    assert _buy(world, milk, "2026-11-16")["total_cost"] == "0.35"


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


def test_mixed_pack_counts_and_costs_are_preserved_per_reference():
    purchase = LinePurchase(
        "0",
        10,
        BaseUnit.KG,
        CoverRule.COVER,
        Decimal("1"),
        Decimal("1"),
        Decimal("4.58"),
        Decimal("4.58"),
        (
            PackPurchase(1, 1, Decimal("0.4"), Decimal("1.80")),
            PackPurchase(2, 2, Decimal("0.6"), Decimal("2.78"), 3, PromotionKind.SECOND_UNIT),
        ),
    )
    line = _line(
        purchase,
        {1: "Biscuits 400 g", 2: "Biscuits 300 g"},
        {"0": "Biscuits"},
        {1: 10, 2: 10},
        {},
        {2: "/api/photos/ab/test.webp"},
        set(),
        {3: "Second unit"},
        "observed",
        {},
        None,
        {},
        Item("Biscuits", category_key="biscuits"),
    )
    first, second = line.pack_details
    assert [first.product_id, second.product_id] == line.product_ids
    assert [first.product_name, second.product_name] == line.product_names
    assert first.image_url is None
    assert second.image_url == "/api/photos/ab/test.webp"
    assert (first.packs, second.packs, line.packs) == (1, 2, 3)
    assert [p.quantity_bought for p in line.pack_details] == ["0.4", "0.6"]
    assert line.quantity_bought == "1"
    assert (first.cost, second.cost, line.cost) == ("1.80", "2.78", "4.58")
