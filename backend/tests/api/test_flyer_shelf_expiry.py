"""Catalog prices between Madrid midnight and the overnight availability update."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text

from smart_basket.api.recommendations import get_today
from smart_basket.optimizer import BaseUnit, Product
from smart_basket.recommender.offers import load_offers
from tests.api.test_products import _flyer_product, _scalar


@pytest.mark.parametrize(
    ("chain", "source", "seen", "regular", "renewed", "expected"),
    [
        ("eleclerc", "flyer", "2027-01-05 22:59:59+00", None, False, None),
        ("lidl", "flyer", "2027-01-05 22:59:59+00", "2.50", False, "2.50"),
        ("lidl", "flyer", "2027-01-05 23:00:00+00", None, False, "1.50"),
        ("eleclerc", "flyer", "2027-01-05 20:00:00+00", None, True, "1.50"),
        ("aldi", "web", "2027-01-05 22:59:59+00", "2.50", False, "2.50"),
        ("aldi", "web", "2027-01-05 22:59:59+00", None, False, "1.50"),
    ],
)
def test_shelf_expiry(client, session, chain, source, seen, regular, renewed, expected):
    pid, chain_id, zone = _flyer_product(session, chain)
    session.execute(
        text("update price_current set last_seen_at = :seen where chain_product_id = :pid"),
        {"seen": seen, "pid": pid},
    )
    windows = ["[2026-12-29,2027-01-06)"]
    if renewed:
        windows.append("[2027-01-06,2027-01-10)")
    for window in windows:
        promo = _scalar(
            session,
            "insert into promotion (chain_id, kind, promo_price, valid, source, source_ref, "
            "reference_price, applied_in_price) values (:chain, 'promo_price', 1.50, "
            "cast(:window as daterange), :source, :window, :regular, true) returning id",
            chain=chain_id,
            source=source,
            window=window,
            regular=regular,
        )
        session.execute(
            text("insert into promotion_zone (promotion_id, zone_id) values (:promo, :zone)"),
            {"promo": promo, "zone": zone},
        )
        session.execute(
            text(
                "insert into promotion_target (promotion_id, chain_product_id) "
                "values (:promo, :pid)"
            ),
            {"promo": promo, "pid": pid},
        )

    product = Product(pid, 1, Decimal("1.50"), Decimal(1), BaseUnit.KG)
    for day, price in [(date(2027, 1, 5), "1.50"), (date(2027, 1, 6), expected)]:
        client.app.dependency_overrides[get_today] = lambda when=day: when
        response = client.get(f"/api/products/{pid}")
        offers = load_offers(session, [pid], [zone], day, today=day)
        shelf = offers.shelf_price(product, zone, 0, chain_id)
        if source == "web" and regular is None and day == date(2027, 1, 6):
            # The catalog retains the last observation, but it cannot price a new basket.
            assert shelf is None
            assert Decimal(response.json()["price"]) == Decimal("1.50")
        elif price is None:
            assert shelf is None
            assert response.status_code == 404
        else:
            assert shelf is not None
            assert response.status_code == 200
            assert Decimal(response.json()["price"]) == shelf.price == Decimal(price)
