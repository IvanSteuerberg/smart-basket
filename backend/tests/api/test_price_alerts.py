"""Price signals and alerts over a synthetic catalog (FR-43); today is 13 November 2026."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text

from smart_basket.api.price_alerts import alert_time
from smart_basket.api.recommendations import get_today

from .test_products import Catalog, _chain_category, _product, seed_catalog

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


@pytest.fixture
def shop(session, client):
    catalog = seed_catalog(session)
    client.app.dependency_overrides[get_today] = lambda: date(2026, 11, 13)
    client.app.dependency_overrides[alert_time] = lambda: datetime(2026, 11, 13, 12, tzinfo=UTC)
    session.execute(text("update price_current set last_seen_at = '2026-11-13 06:00+00'"))
    return Shop(session, client, catalog)


class Shop:
    def __init__(self, session, client, catalog: Catalog) -> None:
        self.session, self.client, self.catalog = session, client, catalog
        self.products = [
            dict(row)
            for row in session.execute(
                text(
                    "select cp.id, cp.canonical_id, pc.price, pc.zone_id from chain_product cp "
                    "join price_current pc on pc.chain_product_id = cp.id "
                    "join chain_product_zone z on z.chain_product_id = cp.id and z.is_available "
                    "where cp.is_active and cp.canonical_id = :canonical order by pc.price, cp.id"
                ),
                {"canonical": catalog.canonicals["platano"]},
            ).mappings()
        ]

    def set(self, product: dict, price: str, unit_price: str | None = None) -> None:
        self.session.execute(
            text(
                "update price_current set price = cast(:price as numeric), "
                "price_per_unit = cast(:unit as numeric) where chain_product_id = :id"
            ),
            {"id": product["id"], "price": price, "unit": unit_price or price},
        )

    def before(self, product: dict, price: str, start: str, end: str, unit: str | None = None):
        self.session.execute(
            text(
                "insert into price_history (chain_product_id, zone_id, price, price_per_unit, "
                "valid_from, valid_to) values (:id, :zone, cast(:price as numeric), "
                "cast(:unit as numeric), cast(:start as timestamptz), cast(:end as timestamptz))"
            ),
            {
                "id": product["id"],
                "zone": product["zone_id"],
                "price": price,
                "unit": unit or price,
                "start": start,
                "end": end,
            },
        )

    def offer(self, product: dict, start: str, end: str, price: str, applied: bool) -> None:
        promotion = self.session.execute(
            text(
                "insert into promotion (chain_id, kind, promo_price, applied_in_price, valid, "
                "source) select chain_id, 'promo_price', cast(:price as numeric), :applied, "
                "daterange(cast(:start as date), cast(:end as date)), 'web' from chain_product "
                "where id = :id returning id"
            ),
            {
                "id": product["id"],
                "price": price,
                "applied": applied,
                "start": start,
                "end": end,
            },
        ).scalar_one()
        self.session.execute(
            text("insert into promotion_target (promotion_id, chain_product_id) values (:p, :c)"),
            {"p": promotion, "c": product["id"]},
        )

    def signal(self, product: dict) -> dict:
        response = self.client.get(f"/api/products/{product['id']}")
        assert response.status_code == 200, response.text
        return response.json()["price_signal"]

    def alerts(self, **body) -> list[dict]:
        response = self.client.post("/api/price-alerts", json=body)
        assert response.status_code == 200, response.text
        return response.json()["items"]


@pytest.fixture
def eci(shop: Shop) -> dict:
    shop.client.app.dependency_overrides[get_today] = lambda: date(2026, 12, 27)
    shop.client.app.dependency_overrides[alert_time] = lambda: datetime(
        2026, 12, 27, 12, tzinfo=UTC
    )
    chain, zone = shop.session.execute(
        text(
            "select c.id, z.id from chain c join zone z on z.chain_id = c.id "
            "where c.code = 'elcorteingles' and z.code = '24001'"
        )
    ).one()
    shop.session.execute(
        text(
            "insert into store (chain_id, zone_id, name, geom) values "
            "(:chain, :zone, 'ECI', st_setsrid(st_makepoint(-5.57, 42.6), 4326)::geography)"
        ),
        {"chain": chain, "zone": zone},
    )
    product = _product(
        shop.session,
        chain_id=chain,
        zone_id=zone,
        chain_category_id=_chain_category(shop.session, chain, "ECI-FRUIT", "platano"),
        canonical_id=shop.catalog.canonicals["platano"],
        sku="eci-fruit",
        name="Plátano",
        price="0.50",
    )
    row = {"id": product, "zone_id": zone}
    shop.set(row, "0.50")
    shop.session.execute(
        text(
            "update price_current set valid_from = '2026-12-23 06:00+00', "
            "last_seen_at = case when chain_product_id = :eci then '2026-12-26 10:00+00' "
            "else '2026-12-27 06:00+00' end::timestamptz"
        ),
        {"eci": product},
    )
    return row


def test_an_unverified_low_price_cannot_silence_a_local_alert(shop: Shop, eci: dict) -> None:
    local = shop.products[0]
    shop.set(local, "0.60")
    for product in [eci, local]:
        shop.before(product, "1.20", "2026-12-01", "2026-12-23 06:00+00")
    assert shop.alerts(products=[eci["id"]]) == []
    assert shop.signal(eci)["drop"] is None
    (alert,) = shop.alerts(canonicals=[shop.catalog.canonicals["platano"]])
    assert alert["product_id"] == local["id"]


def test_eci_needs_a_verified_baseline_as_well_as_a_verified_price(shop: Shop, eci: dict):
    shop.session.execute(
        text(
            "update price_current set valid_from = '2026-12-27 06:00+00', "
            "last_seen_at = '2026-12-27 06:00+00' where chain_product_id = :id"
        ),
        {"id": eci["id"]},
    )
    shop.before(eci, "1.20", "2026-12-01", "2026-12-26 23:00+00")
    assert shop.signal(eci)["drop"] is None
    assert shop.signal(eci)["lowest_since"] is None
    assert shop.alerts(products=[eci["id"]]) == []
    shop.before(eci, "0.90", "2026-12-26 23:00+00", "2026-12-27 06:00+00")
    (alert,) = shop.alerts(products=[eci["id"]])
    assert alert["signal"]["drop"] == {"previous_price": "0.90", "changed_on": "2026-12-27"}
    assert alert["signal"]["lowest_since"] is None


def test_a_product_without_history_says_nothing(shop: Shop) -> None:
    assert shop.signal(shop.products[0]) == {
        "drop": None,
        "lowest_since": None,
        "offer_ends_on": None,
        "after_offer": None,
        "upcoming": None,
    }
    assert shop.alerts(canonicals=[shop.catalog.canonicals["platano"]]) == []
    assert shop.alerts() == []


@pytest.mark.parametrize(
    ("confirmed", "current", "expected"),
    [(False, "1.00", None), (False, "0.80", "1.00"), (True, "1.00", "1.50")],
)
def test_a_temporary_price_at_midnight_is_not_an_observed_discount(
    shop: Shop, confirmed, current, expected
):
    product = shop.products[0]
    shop.set(product, current)
    shop.before(product, "1.00", "2026-10-10", "2026-11-13 00:00+01")
    shop.before(product, "1.50", "2026-11-13 00:00+01", "2026-11-13 05:00+00")
    shop.offer(product, "2026-11-01", "2026-11-13", "1.00", applied=True)
    params = {"pid": product["id"], "zone": product["zone_id"]}
    promo = shop.session.execute(
        text(
            "update promotion set reference_price = 1.50 where id in "
            "(select promotion_id from promotion_target where chain_product_id = :pid) "
            "and upper(valid) = '2026-11-13' returning id"
        ),
        params,
    ).scalar_one()
    shop.session.execute(
        text("insert into promotion_zone (promotion_id, zone_id) values (:promo, :zone)"),
        {**params, "promo": promo},
    )
    hours = (2, 5) if confirmed else (5,)
    for hour in hours:
        closing = shop.session.execute(
            text(
                "insert into ingest_run (chain_id, zone_id, kind, started_at, finished_at, "
                "status, products_seen) select chain_id, :zone, 'catalog', "
                "cast(:at as timestamptz), cast(:at as timestamptz) + interval '10 min', "
                "'succeeded', 1 from chain_product where id = :pid returning id"
            ),
            {**params, "at": f"2026-11-13 0{hour}:00+01"},
        ).scalar_one()
    shop.session.execute(
        text(
            "update price_history set run_id = :closing where chain_product_id = :pid "
            "and valid_from = '2026-11-13 00:00+01'"
        ),
        {**params, "closing": closing},
    )
    signal = shop.signal(product)
    if expected is None:
        assert signal["drop"] is None
        assert signal["lowest_since"] is None
    else:
        assert signal["drop"]["previous_price"] == expected


def test_a_drop_to_the_lowest_price_with_the_end_of_its_offer(shop: Shop) -> None:
    product = shop.products[0]
    shop.set(product, "1.00")
    shop.before(product, "1.40", "2026-10-10", "2026-11-13 05:00+00")
    shop.offer(product, "2026-11-10", "2026-11-20", "1.00", applied=True)
    assert shop.signal(product) == {
        "drop": {"previous_price": "1.40", "changed_on": "2026-11-13"},
        "lowest_since": "2026-10-10",
        "offer_ends_on": "2026-11-19",
        "after_offer": None,
        "upcoming": None,
    }


def test_the_lowest_price_needs_three_weeks_of_history(shop: Shop) -> None:
    product = shop.products[0]
    shop.set(product, "1.00")
    shop.before(product, "1.40", "2026-11-01", "2026-11-13 05:00+00")
    assert shop.signal(product)["lowest_since"] is None


def test_a_smaller_package_is_not_a_drop(shop: Shop) -> None:
    product = shop.products[0]
    shop.set(product, "1.00", "2.00")
    shop.before(product, "1.60", "2026-10-10", "2026-11-13 05:00+00", unit="1.60")
    assert shop.signal(product)["drop"] is None


def test_a_general_product_is_told_only_when_the_drop_is_its_best_buy(shop: Shop) -> None:
    cheap, dear = shop.products[0], shop.products[-1]
    assert cheap["id"] != dear["id"]
    shop.set(cheap, "1.00")
    shop.set(dear, "3.00")
    shop.before(dear, "4.00", "2026-10-10", "2026-11-13 05:00+00")
    canonical = shop.catalog.canonicals["platano"]
    assert shop.alerts(canonicals=[canonical]) == []
    # The shopper who buys that very product does want to know.
    assert [a["product_id"] for a in shop.alerts(products=[dear["id"]])] == [dear["id"]]
    shop.set(dear, "0.90")
    (alert,) = shop.alerts(canonicals=[canonical])
    assert (alert["kind"], alert["product_id"], alert["price"]) == ("drop", dear["id"], "0.90")
    assert shop.alerts(canonicals=[canonical], chains=["dia"]) == []


def test_stale_price_cannot_displace_a_visible_alert_at_the_48_hour_boundary(shop: Shop):
    cheap, other = shop.products[:2]
    canonical = shop.catalog.canonicals["platano"]
    for product, price in ((cheap, "0.60"), (other, "0.80")):
        shop.set(product, price)
        shop.before(product, "1.20", "2026-10-10", "2026-11-11 05:00+00")
    shop.session.execute(
        text(
            "update price_current set last_seen_at = '2026-11-11 12:00+00', "
            "valid_from = '2026-11-11 05:00+00' where chain_product_id = :id"
        ),
        {"id": cheap["id"]},
    )
    (first,) = shop.alerts(canonicals=[canonical])
    assert first["product_id"] == cheap["id"]
    shop.client.app.dependency_overrides[alert_time] = lambda: datetime(
        2026, 11, 13, 12, 0, 1, tzinfo=UTC
    )
    assert shop.alerts(products=[cheap["id"]]) == []
    (fresh,) = shop.alerts(canonicals=[canonical])
    assert fresh["product_id"] == other["id"]


def test_a_rounded_zero_cannot_win_or_silence_a_better_drop(shop: Shop) -> None:
    cheaper, rounded = shop.products[:2]
    canonical = shop.catalog.canonicals["platano"]
    shop.session.execute(
        text(
            "update chain_product set base_unit = 'ud', "
            "base_quantity = case when id = :cheap then 325 else 850 end, "
            "pack_count = case when id = :cheap then 2 else 1 end "
            "where id in (:cheap, :rounded)"
        ),
        {"cheap": cheaper["id"], "rounded": rounded["id"]},
    )
    shop.set(cheaper, "0.85", "0.0013")
    shop.set(rounded, "1.15", "0")
    shop.before(rounded, "1.70", "2026-10-10", "2026-11-13 05:00+00", unit="0")
    assert shop.alerts(canonicals=[canonical]) == []
    assert shop.alerts(products=[rounded["id"]])[0]["price"] == "1.15"
    shop.before(cheaper, "1.10", "2026-10-10", "2026-11-13 05:00+00", unit="0.0017")
    (alert,) = shop.alerts(canonicals=[canonical])
    assert alert["product_id"] == cheaper["id"]


def test_upcoming_prices_compete_on_the_whole_pack_even_if_unit_prices_round_to_zero(shop: Shop):
    cheap, other = shop.products[:2]
    canonical = shop.catalog.canonicals["platano"]
    shop.session.execute(
        text(
            "update chain_product set base_unit = 'ud', base_quantity = 100, "
            "pack_count = case when id = :cheap then 3 else 2 end "
            "where id in (:cheap, :other)"
        ),
        {"cheap": cheap["id"], "other": other["id"]},
    )
    shop.set(cheap, "1.15", "0")
    shop.set(other, "0.99", "0")
    shop.offer(other, "2026-11-16", "2026-11-23", "0.77", applied=True)
    assert shop.alerts(canonicals=[canonical]) == []
    shop.offer(other, "2026-11-23", "2026-11-30", "0.76", applied=True)
    (alert,) = shop.alerts(canonicals=[canonical])
    assert alert["signal"]["upcoming"]["price"] == "0.76"


def test_an_announced_offer_is_told_before_it_starts(shop: Shop) -> None:
    product = shop.products[0]
    shop.set(product, "1.00")
    shop.offer(product, "2026-11-16", "2026-11-23", "0.70", applied=True)
    (alert,) = shop.alerts(canonicals=[shop.catalog.canonicals["platano"]])
    assert alert["kind"] == "upcoming"
    assert alert["signal"]["upcoming"] == {
        "price": "0.70",
        "starts_on": "2026-11-16",
        "ends_on": "2026-11-22",
        "requires_loyalty": False,
    }


def test_a_future_web_price_is_not_todays_shelf_price_or_an_observed_drop(shop: Shop):
    product = shop.products[0]
    path = f"/api/products/{product['id']}"
    shop.set(product, "0.70")
    shop.before(product, "1.80", "2026-10-10", "2026-11-13 05:00+00")
    shop.offer(product, "2026-11-16", "2026-11-23", "0.70", applied=True)
    shop.session.execute(
        text("insert into promotion_zone (promotion_id, zone_id) select id, :zone from promotion"),
        {"zone": product["zone_id"]},
    )
    assert shop.client.get(path).status_code == 404
    assert not shop.alerts(products=[product["id"]])

    shop.session.execute(text("update promotion set reference_price = 1.20"))
    detail = shop.client.get(path).json()
    assert detail["price"] == "1.2"
    assert not detail["on_promo"]
    signal = detail["price_signal"]
    assert signal["drop"] is None
    assert signal["lowest_since"] is None
    assert signal["upcoming"]["price"] == "0.70"
    (alert,) = shop.alerts(products=[product["id"]])
    assert (alert["kind"], alert["price"]) == ("upcoming", "1.20")

    # A separate current offer at the same price takes precedence over a future window.
    shop.offer(product, "2026-11-12", "2026-11-15", "0.70", applied=True)
    shop.session.execute(
        text(
            "insert into promotion_zone (promotion_id, zone_id) "
            "select max(id), :zone from promotion"
        ),
        {"zone": product["zone_id"]},
    )
    assert shop.client.get(path).json()["price"] == "0.7"
    shop.client.app.dependency_overrides[get_today] = lambda: date(2026, 11, 16)
    started = shop.client.get(path).json()
    assert started["price"] == "0.7"
    assert started["on_promo"]
    assert started["price_signal"]["upcoming"] is None


def _ended(shop: Shop, product: dict, cases: int, rose: int) -> None:
    """Earlier offers of the product's chain, already compared."""
    shop.session.execute(
        text(
            "insert into offer_end_forecast (chain_product_id, zone_id, ends_on, made_on, price, "
            "checked_on, later_price, outcome) select :id, :zone, date '2026-11-01' - n, "
            "date '2026-10-31' - n, 1.00, '2026-11-02', case when n <= :rose then 1.20 else 1.00 "
            "end, case when n <= :rose then 'rose' else 'same' end from generate_series(1, :n) n"
        ),
        {"id": product["id"], "zone": product["zone_id"], "n": cases, "rose": rose},
    )


def test_the_end_of_an_offer_is_told_with_what_followed_the_earlier_ones(shop: Shop) -> None:
    product = shop.products[0]
    shop.set(product, "1.00")
    shop.offer(product, "2026-11-10", "2026-11-18", "1.00", applied=True)
    canonical = shop.catalog.canonicals["platano"]
    assert shop.alerts(canonicals=[canonical]) == []

    _ended(shop, product, cases=60, rose=48)

    (alert,) = shop.alerts(canonicals=[canonical])
    assert (alert["kind"], alert["product_id"]) == ("ending", product["id"])
    assert shop.signal(product)["after_offer"] == {
        "cases": 60,
        "rose": 48,
        "average_change": 16,
        "campaigns": 1,
    }


@pytest.mark.parametrize(("cases", "rose"), [(49, 49), (60, 30)])
def test_few_cases_or_few_rises_say_nothing(shop: Shop, cases: int, rose: int) -> None:
    product = shop.products[0]
    shop.set(product, "1.00")
    shop.offer(product, "2026-11-10", "2026-11-18", "1.00", applied=True)
    _ended(shop, product, cases=cases, rose=rose)
    signal = shop.signal(product)
    assert (signal["offer_ends_on"], signal["after_offer"]) == ("2026-11-17", None)


def test_end_dates_require_the_same_shelf_price_and_both_signals_need_the_right_zone(shop: Shop):
    product = shop.products[0]
    shop.set(product, "1.20")
    shop.offer(product, "2026-11-10", "2026-11-18", "1.00", applied=True)
    shop.offer(product, "2026-11-16", "2026-11-23", "0.70", applied=False)
    assert shop.signal(product)["offer_ends_on"] is None
    shop.set(product, "1.00")
    assert shop.signal(product)["offer_ends_on"] == "2026-11-17"
    assert shop.signal(product)["upcoming"]["price"] == "0.70"
    shop.session.execute(
        text(
            "insert into promotion_zone (promotion_id, zone_id) "
            "select id, (select min(id) from zone where id <> :zone) from promotion"
        ),
        {"zone": product["zone_id"]},
    )
    signal = shop.signal(product)
    assert signal["offer_ends_on"] is None
    assert signal["upcoming"] is None


def test_a_product_no_longer_on_sale_is_neither_told_nor_the_best_buy(shop: Shop) -> None:
    cheapest, other = shop.products[:2]
    canonical = shop.catalog.canonicals["platano"]
    shop.set(cheapest, "0.80")
    shop.set(other, "1.00")
    for product in (cheapest, other):
        shop.before(product, "1.40", "2026-10-10", "2026-11-13 05:00+00")
    assert [a["product_id"] for a in shop.alerts(canonicals=[canonical])] == [cheapest["id"]]

    # A product a flyer added keeps its price when the flyer is over (decision 0033).
    shop.session.execute(
        text("update chain_product_zone set is_available = false where chain_product_id = :id"),
        {"id": cheapest["id"]},
    )

    assert [a["product_id"] for a in shop.alerts(canonicals=[canonical])] == [other["id"]]
    assert shop.alerts(products=[cheapest["id"]]) == []
