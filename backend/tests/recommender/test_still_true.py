"""What was priced for today is reused for another day only where no offer changes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from smart_basket.optimizer import Promotion, PromotionKind, Target, TargetKind
from smart_basket.recommender.offers import Offers

TODAY, DAY = date(2026, 12, 24), date(2026, 12, 28)


def offer(number: int, product: int, start: date, end: date | None = None) -> Promotion:
    return Promotion(
        promotion_id=number,
        kind=PromotionKind.PROMO_PRICE,
        targets=(Target(TargetKind.PRODUCT, product),),
        valid_from=start,
        valid_to=end,
        promo_price=Decimal("1.00"),
    )


def test_only_offers_that_start_or_end_change_a_product() -> None:
    lasting = offer(1, 10, date(2026, 12, 1))
    ending = offer(2, 20, date(2026, 12, 1), date(2026, 12, 26))
    coming = offer(3, 30, date(2026, 12, 27))
    now = Offers(by_zone={1: (lasting, ending), 2: (lasting,)})
    later = Offers(by_zone={1: (lasting, ending, coming), 2: (lasting,)})

    assert now.changed_by(later, TODAY, DAY) == {1: {20, 30}, 2: set()}
    assert now.changed_by(now, TODAY, TODAY) == {1: set(), 2: set()}


def test_an_offer_on_several_products_changes_all_of_them() -> None:
    # `load_offers` gives one entry per product of the promotion.
    both = tuple(offer(1, product, date(2026, 12, 27)) for product in (10, 20))
    assert Offers().changed_by(Offers(by_zone={1: both}), TODAY, DAY) == {1: {10, 20}}
