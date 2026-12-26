"""A flyer valid in some stores only: they are candidates of their own and get its offers."""

from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.config import Settings
from smart_basket.optimizer import (
    BaseUnit,
    Product,
    Promotion,
    PromotionKind,
    Target,
    TargetKind,
)
from smart_basket.recommender.candidates import candidate_stores
from smart_basket.recommender.offers import Offers
from smart_basket.recommender.service import _stores
from smart_basket.routing import TravelMode
from tests.recommender.conftest import ORIGIN


def test_an_offer_limited_to_some_stores_is_left_out_elsewhere() -> None:
    limited = Promotion(
        1,
        PromotionKind.PROMO_PRICE,
        (Target(TargetKind.PRODUCT, 5),),
        valid_from=date(2026, 1, 1),
        promo_price=D("1.00"),
    )
    everywhere = Promotion(
        2,
        PromotionKind.PROMO_PRICE,
        (Target(TargetKind.PRODUCT, 5),),
        valid_from=date(2026, 1, 1),
        promo_price=D("1.10"),
    )
    offers = Offers(by_zone={9: (limited, everywhere)}, store_ids={1: frozenset({190})})

    assert offers.for_zone(9, [5], 190) == (limited, everywhere)
    assert offers.for_zone(9, [5], 187) == (everywhere,)
    assert offers.for_zone(9, [5]) == (limited, everywhere)


def test_a_store_with_its_own_flyer_is_a_candidate_beside_the_chains_nearer_store(world) -> None:
    session = Session(bind=world.connection)
    settings = Settings()

    def carrefour() -> list[str]:
        return [
            store.name
            for store in candidate_stores(session, ORIGIN, TravelMode.CAR, settings)
            if store.chain_id == world.ids["chain2"]
        ]

    planet = world.connection.execute(
        text(
            "insert into store (chain_id, zone_id, name, format, geom) values (:c, :z, "
            "'Carrefour Planet', 'Planet', "
            "st_setsrid(st_makepoint(-5.54, 42.63), 4326)::geography) returning id"
        ),
        {"c": world.ids["chain2"], "z": world.ids["z3"]},
    ).scalar_one()
    # Same chain, zone and prices: only the nearer store is worth a visit.
    assert carrefour() == ["Carrefour"]

    world.connection.execute(
        text(
            "insert into flyer (chain_id, source, slug, title, valid, pages, applies, store_ids) "
            "values (:c, 'radarsuper', 'hiper', 'Hiper', "
            "daterange(current_date, current_date + 7), 4, true, array[:planet]::bigint[])"
        ),
        {"c": world.ids["chain2"], "planet": planet},
    )

    assert carrefour() == ["Carrefour", "Carrefour Planet"]


def test_a_product_a_flyer_added_is_sold_only_in_the_flyers_stores() -> None:
    shelf = Product(5, 50, D("2.00"), D(1), BaseUnit.KG)
    flyer = Product(6, 50, D("1.50"), D(1), BaseUnit.KG, store_ids=frozenset({190}))
    entry = SimpleNamespace(products_by_zone={9: (shelf, flyer)})
    candidates = [
        SimpleNamespace(store_id=store_id, chain_id=2, zone_id=9, excluded_product_ids=frozenset())
        for store_id in (190, 187)
    ]

    named, other = _stores(candidates, (entry,))

    assert [p.product_id for p in named.products] == [5, 6]
    assert [p.product_id for p in other.products] == [5]
