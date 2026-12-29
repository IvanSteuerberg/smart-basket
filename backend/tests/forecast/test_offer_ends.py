"""An offer is written down while it is on and compared once it is over (FR-45)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.db.migrate import alembic_config
from smart_basket.forecast.offer_ends import backfill, chain_records, check, record

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


class Chain:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.id = self.one("insert into chain (code, name) values ('fin', 'Fin') returning id")
        self.zone = self.one(
            "insert into zone (chain_id, kind, code) values (:c, 'postal_code', '24001') "
            "returning id",
            c=self.id,
        )

    def one(self, sql: str, **params: Any) -> Any:
        return self.session.execute(text(sql), params).scalar_one()

    def run(self, sql: str, **params: Any) -> None:
        self.session.execute(text(sql), params)

    def product(self, sku: str, price: str, seen: str, since: str = "2026-11-01") -> int:
        product = self.one(
            "insert into chain_product (chain_id, chain_sku, name) values (:c, :s, :s) "
            "returning id",
            c=self.id,
            s=sku,
        )
        self.run(
            "insert into price_current (chain_product_id, zone_id, price, price_per_unit, "
            "valid_from, last_seen_at) values (:p, :z, cast(:price as numeric), "
            "cast(:price as numeric), cast(:since as timestamptz), cast(:seen as timestamptz))",
            p=product,
            z=self.zone,
            price=price,
            since=since,
            seen=f"{seen} 10:00+01",
        )
        return product

    def offer(self, product: int, end: str | None, created: str, source: str = "web") -> None:
        """An offer whose last day is the one before `end`."""
        promotion = self.one(
            "insert into promotion (chain_id, kind, promo_price, applied_in_price, valid, source, "
            "created_at) values (:c, 'promo_price', 1, true, daterange('2026-11-01', "
            "cast(:end as date)), :source, cast(:created as timestamptz)) returning id",
            c=self.id,
            end=end,
            source=source,
            created=f"{created} 10:00+01",
        )
        self.run(
            "insert into promotion_target (promotion_id, chain_product_id) values (:p, :c)",
            p=promotion,
            c=product,
        )

    def crawl(
        self, day: str, status: str = "succeeded", products: int = 5, zone: int | None = None
    ) -> None:
        self.run(
            "insert into ingest_run (chain_id, zone_id, kind, started_at, finished_at, status, "
            "products_seen) values (:c, :z, 'catalog', cast(:a as timestamptz), "
            "cast(:b as timestamptz), :status, :n)",
            c=self.id,
            z=zone or self.zone,
            a=f"{day} 09:00+01",
            b=f"{day} 11:00+01",
            status=status,
            n=products,
        )

    def now(self, product: int, price: str, day: str) -> None:
        """The product read on `day` at `price`, the old price closed."""
        self.run(
            "insert into price_history (chain_product_id, zone_id, price, price_per_unit, "
            "valid_from, valid_to) select chain_product_id, zone_id, price, price_per_unit, "
            "valid_from, cast(:at as timestamptz) from price_current where chain_product_id = :p "
            "and price <> cast(:price as numeric)",
            p=product,
            at=f"{day} 10:00+01",
            price=price,
        )
        self.run(
            "update price_current set valid_from = case when price = cast(:price as numeric) then "
            "valid_from else cast(:at as timestamptz) end, price = cast(:price as numeric), "
            "price_per_unit = cast(:price as numeric), last_seen_at = cast(:at as timestamptz) "
            "where chain_product_id = :p",
            p=product,
            at=f"{day} 10:00+01",
            price=price,
        )

    def outcomes(self) -> dict[str, tuple[Any, ...]]:
        return {
            row.sku: (str(row.ends_on), row.outcome, row.later and str(row.later))
            for row in self.session.execute(
                text(
                    "select cp.chain_sku sku, f.ends_on, f.outcome, f.later_price later "
                    "from offer_end_forecast f join chain_product cp on cp.id = f.chain_product_id"
                )
            )
        }


@pytest.fixture
def chain() -> Iterator[Chain]:
    command.upgrade(alembic_config(URL), "head")
    engine = create_engine(str(URL))
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection) as session:
            yield Chain(session)
        transaction.rollback()
    engine.dispose()


def test_only_an_offer_read_today_with_a_published_end_is_written_down(chain: Chain) -> None:
    chain.offer(chain.product("published", "1.00", "2026-11-13"), "2026-11-18", "2026-11-13")
    chain.offer(chain.product("open", "1.00", "2026-11-13"), None, "2026-11-13")
    chain.offer(chain.product("old", "1.00", "2026-11-12"), "2026-11-18", "2026-11-12")
    chain.offer(chain.product("flyer", "1.00", "2026-11-13"), "2026-11-18", "2026-11-13", "flyer")
    chain.offer(chain.product("year", "1.00", "2026-11-13"), "2027-11-18", "2026-11-13")
    today = date(2026, 11, 13)

    assert record(chain.session, today) == 1
    assert record(chain.session, today) == 0
    assert chain.outcomes() == {"published": ("2026-11-17", None, None)}


@pytest.mark.parametrize("historical", [False, True])
def test_the_end_must_belong_to_the_observed_price_and_zone(chain: Chain, historical: bool) -> None:
    day = "2026-11-13"
    other = chain.one(
        "insert into zone (chain_id, kind, code) values (:c, 'postal_code', '24002') returning id",
        c=chain.id,
    )
    product = chain.product("scoped", "1.00", day)
    chain.offer(product, "2026-11-18", day)
    chain.offer(product, "2026-11-21", day)
    chain.offer(chain.product("regular", "1.40", day), "2026-11-23", day)
    chain.run(
        "insert into promotion_zone (promotion_id, zone_id) "
        "select id, case when upper(valid) = '2026-11-21' then cast(:other as bigint) "
        "else cast(:local as bigint) end from promotion where chain_id = :chain",
        other=other,
        local=chain.zone,
        chain=chain.id,
    )

    if historical:
        assert backfill(chain.session, date(2026, 11, 24)) == 1
    else:
        assert record(chain.session, date(2026, 11, 13)) == 1
    assert chain.outcomes() == {"scoped": ("2026-11-17", None, None)}


def test_expiry_without_a_new_sighting_cannot_confirm_a_rise(chain: Chain) -> None:
    product = chain.product("restored", "1.00", "2026-11-13")
    chain.offer(product, "2026-11-18", "2026-11-13")
    assert record(chain.session, date(2026, 11, 13)) == 1
    chain.run(
        "update price_current set price = 1.50, price_per_unit = 1.50, "
        "valid_from = '2026-11-18 00:00+01' where chain_product_id = :p",
        p=product,
    )
    assert check(chain.session, date(2026, 11, 18)) == 0
    chain.crawl("2026-11-18", status="partial")
    assert check(chain.session, date(2026, 11, 18)) == 0
    chain.crawl("2026-11-19")
    chain.now(product, "1.50", "2026-11-19")
    assert check(chain.session, date(2026, 11, 19)) == 1
    assert chain.outcomes()["restored"][1:] == ("rose", "1.50")


def test_an_offer_is_compared_with_the_first_price_read_after_it(chain: Chain) -> None:
    skus = ("up", "bit", "down", "away")
    products = {sku: chain.product(sku, "1.00", "2026-11-13") for sku in skus}
    for product in products.values():
        chain.offer(product, "2026-11-18", "2026-11-13")
    record(chain.session, date(2026, 11, 13))
    # Read again on the last day itself: nothing is over yet.
    chain.crawl("2026-11-17")
    assert check(chain.session, date(2026, 11, 17)) == 0
    # A crawl the site refused says nothing either.
    chain.crawl("2026-11-18", status="failed", products=0)
    assert check(chain.session, date(2026, 11, 18)) == 0

    chain.crawl("2026-11-19")
    chain.now(products["up"], "1.30", "2026-11-19")
    chain.now(products["bit"], "1.03", "2026-11-19")
    chain.now(products["down"], "0.80", "2026-11-19")
    # A later change is another story.
    chain.crawl("2026-11-21")
    chain.now(products["up"], "0.50", "2026-11-21")

    assert check(chain.session, date(2026, 11, 21)) == 4
    assert chain.outcomes() == {
        "up": ("2026-11-17", "rose", "1.30"),
        "bit": ("2026-11-17", "same", "1.03"),
        "down": ("2026-11-17", "fell", "0.80"),
        "away": ("2026-11-17", "gone", None),
    }


def test_an_observation_can_precede_the_run_that_imports_it(chain: Chain) -> None:
    seen = chain.product("seen", "1.00", "2026-11-13")
    absent = chain.product("absent", "1.00", "2026-11-13")
    for product in (seen, absent):
        chain.offer(product, "2026-11-18", "2026-11-13")
    record(chain.session, date(2026, 11, 13))
    chain.crawl("2026-11-17")
    chain.crawl("2026-11-18")
    chain.run(
        "update price_current set last_seen_at = '2026-11-18 07:55+01', "
        "last_seen_run = (select max(id) from ingest_run where zone_id = :z), "
        "price = 1.20, price_per_unit = 1.20 where chain_product_id = :p",
        z=chain.zone,
        p=seen,
    )
    assert check(chain.session, date(2026, 11, 18)) == 2
    assert chain.outcomes() == {
        "seen": ("2026-11-17", "rose", "1.20"),
        "absent": ("2026-11-17", "gone", None),
    }


def test_a_partial_crawl_that_misses_a_product_leaves_it_for_the_next_one(chain: Chain) -> None:
    products = {sku: chain.product(sku, "1.00", "2026-11-13") for sku in ("read", "next", "never")}
    for product in products.values():
        chain.offer(product, "2026-11-18", "2026-11-13")
    record(chain.session, date(2026, 11, 13))

    chain.crawl("2026-11-18", status="partial")
    chain.now(products["read"], "1.30", "2026-11-18")
    assert check(chain.session, date(2026, 11, 18)) == 1
    chain.crawl("2026-11-19", status="partial")
    chain.now(products["next"], "1.40", "2026-11-19")
    assert check(chain.session, date(2026, 11, 19)) == 1
    assert chain.outcomes() == {
        "read": ("2026-11-17", "rose", "1.30"),
        "next": ("2026-11-17", "rose", "1.40"),
        "never": ("2026-11-17", None, None),
    }

    # Nobody read it within ten days of its end.
    assert check(chain.session, date(2026, 11, 28)) == 1
    assert chain.outcomes()["never"][1:] == ("unread", None)


def test_the_crawl_of_another_zone_says_nothing_of_the_price(chain: Chain) -> None:
    product = chain.product("p", "1.00", "2026-11-13")
    chain.offer(product, "2026-11-18", "2026-11-13")
    record(chain.session, date(2026, 11, 13))
    other = chain.one(
        "insert into zone (chain_id, kind, code) values (:c, 'postal_code', '24002') returning id",
        c=chain.id,
    )

    chain.crawl("2026-11-18", zone=other)
    assert check(chain.session, date(2026, 11, 18)) == 0
    chain.crawl("2026-11-19")
    chain.now(product, "1.30", "2026-11-19")
    assert check(chain.session, date(2026, 11, 19)) == 1
    assert chain.outcomes()["p"][1:] == ("rose", "1.30")


def test_a_price_read_too_late_does_not_count(chain: Chain) -> None:
    product = chain.product("late", "1.00", "2026-11-13")
    chain.offer(product, "2026-11-18", "2026-11-13")
    record(chain.session, date(2026, 11, 13))
    assert check(chain.session, date(2026, 11, 27)) == 0
    chain.crawl("2026-11-29")
    chain.now(product, "1.30", "2026-11-29")
    assert check(chain.session, date(2026, 11, 29)) == 1
    assert chain.outcomes()["late"][1:] == ("unread", None)


def test_the_past_counts_only_ends_the_chain_published(chain: Chain) -> None:
    published = chain.product("published", "1.00", "2026-11-13")
    chain.offer(published, "2026-11-18", "2026-11-13")
    # Closed by the crawl of the 20th, that no longer saw it.
    chain.offer(chain.product("closed", "1.00", "2026-11-13"), "2026-11-20", "2026-11-13")
    chain.crawl("2026-11-20")
    chain.now(published, "1.30", "2026-11-20")

    assert backfill(chain.session, date(2026, 11, 21)) == 1
    assert chain.outcomes() == {"published": ("2026-11-17", "rose", "1.30")}


def test_eci_campaigns_never_mix_the_previous_postcode_with_leon(chain: Chain) -> None:
    # Other test modules may have seeded the directory in this disposable database.
    chain.run("update chain set code = 'previous_eci' where code = 'elcorteingles'")
    chain.run("update chain set code = 'elcorteingles' where id = :id", id=chain.id)
    product = chain.product("old", "1.00", "2026-12-26")
    chain.offer(product, "2026-12-28", "2026-12-26")
    assert record(chain.session, date(2026, 12, 26)) == 0
    assert backfill(chain.session, date(2026, 12, 29)) == 0
    chain.now(product, "1.00", "2026-12-27")
    assert record(chain.session, date(2026, 12, 27)) == 1
    # Even a successful check in the new zone cannot validate an old starting price.
    chain.run(
        "insert into offer_end_forecast (chain_product_id, zone_id, ends_on, made_on, "
        "price, checked_on, later_price, outcome) select :p, :z, date '2026-12-28' + n, "
        "'2026-12-26', 1, date '2026-12-29' + n, 1.50, 'rose' from generate_series(1,50) n",
        p=product,
        z=chain.zone,
    )
    assert chain.id not in chain_records(chain.session, date(2027, 3, 1))
    chain.run(
        "update offer_end_forecast set made_on = '2026-12-27' where chain_product_id = :p",
        p=product,
    )
    assert chain_records(chain.session, date(2027, 3, 1))[chain.id].cases == 50


def test_a_chain_needs_every_big_campaign_to_agree(chain: Chain) -> None:
    product = chain.product("p", "1.00", "2026-11-13")

    def campaign(first: int, cases: int, rose: int) -> None:
        for n in range(cases):
            other = chain.product(f"c{first}-{n}", "1.00", "2026-11-13")
            up = n < rose
            chain.run(
                "insert into offer_end_forecast (chain_product_id, zone_id, ends_on, made_on, "
                "price, checked_on, later_price, outcome) values (:p, :z, date '2026-11-01' + :d, "
                "'2026-10-31', 1, '2026-11-12', :later, :outcome)",
                p=other,
                z=chain.zone,
                d=first,
                later=1.5 if up else 1,
                outcome="rose" if up else "same",
            )

    assert product
    campaign(1, cases=80, rose=72)
    (found,) = [chain_records(chain.session, date(2026, 11, 13))[chain.id]]
    assert (found.cases, found.rose, found.campaigns) == (80, 72, 1)
    assert float(found.average_change) == pytest.approx(72 * 0.5 / 80)

    campaign(2, cases=30, rose=5)
    assert chain.id not in chain_records(chain.session, date(2026, 11, 13))
