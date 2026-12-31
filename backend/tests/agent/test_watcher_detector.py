"""SQL detector of the price watcher (ADR 0022, iteration 19 E1a).

Skipped unless TEST_DATABASE_URL points at a disposable database. Every test runs inside a
transaction that is rolled back, and every world is synthetic: invented chains, products and
prices, never a real collected catalog.
"""

from __future__ import annotations

import itertools
import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.agent.core import ScriptedPolicy
from smart_basket.agent.watcher_agent import (
    WatcherActionKind,
    WatcherObservationKind,
    WatcherSeverity,
    forbidden_watcher_actions,
)
from smart_basket.agent.watcher_detector import (
    _SHRINKFLATION_SQL,
    _normal_in_its_segment,
    _title_net_content,
    _unit_eur,
    collect_watcher_observations,
    detect_ingest_drops,
    detect_price_jumps,
    detect_promo_anomalies,
    detect_shrinkflation,
    detect_unit_price_outliers,
    measurement_review_fields,
)
from smart_basket.agent.watcher_executors import _review_batch, run_watcher_agent
from smart_basket.config import Settings
from smart_basket.db.migrate import alembic_config
from smart_basket.price_quality import ECI_ZONE_CHECK_START

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("title", "unit", "total"),
    [
        ("Cola 20 Cl.pack-4Unds.", "l", Decimal("0.8")),
        ("Yogur alto en proteínas (40 g) 500 g.", "kg", Decimal("0.5")),
        ("Mantequilla 10 pastillas x 11,5 g", "kg", Decimal("0.115")),
        ("Tortitas 123, 5g.", "kg", Decimal("0.1235")),
        ("Pastillas de caldo 32 pastillas x 128 g.", "kg", Decimal("0.128")),
        ("Cola 20 Cl.pack-4Unds.", "kg", None),
        ("Sopa sobre 2x71g + 1 sobre gratis", "kg", Decimal("0.213")),
    ],
)
def test_title_evidence_describes_the_whole_package(title, unit, total):
    assert _title_net_content(title, unit) == total


@pytest.fixture(scope="module")
def engine():
    cfg = alembic_config(URL)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine) -> Iterator[Session]:
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection) as db:
            yield db
        transaction.rollback()


def settings() -> Settings:
    """Fixed thresholds so an environment variable cannot change what the tests assert."""
    return Settings(
        watcher_price_spike_pct=40.0,
        watcher_price_drop_pct=40.0,
        watcher_unit_outlier_high=3.5,
        watcher_unit_outlier_low=0.25,
        watcher_shrinkflation_min_drop_pct=5.0,
        watcher_promo_max_discount_pct=75.0,
        watcher_ingest_drop_pct=15.0,
        watcher_ingest_stale_hours=48,
        watcher_peer_window_days=7,
        watcher_peer_move_pct=10.0,
        watcher_max_observations=200,
    )


# -- seed helpers -------------------------------------------------------------------------


def scalar(session: Session, sql: str, **params):
    return session.execute(text(sql), params).scalar_one()


def run(session: Session, sql: str, **params) -> None:
    session.execute(text(sql), params)


def category(session: Session, key: str, name: str = "Categoría") -> int:
    return scalar(
        session,
        "insert into category (key, name, level) values (:key, :name, 2) returning id",
        key=key,
        name=name,
    )


def chain(session: Session, code: str) -> int:
    return scalar(
        session,
        "insert into chain (code, name) values (:code, :code) returning id",
        code=code,
    )


def zone(session: Session, chain_id: int, code: str = "z", *, kind: str = "chain") -> int:
    return scalar(
        session,
        "insert into zone (chain_id, kind, code) values (:chain, :kind, :code) returning id",
        chain=chain_id,
        kind=kind,
        code=code,
    )


def canonical(session: Session, category_id: int, name: str, unit: str) -> int:
    return scalar(
        session,
        "insert into canonical_product (category_id, name, base_unit) "
        "values (:category, :name, :unit) returning id",
        category=category_id,
        name=name,
        unit=unit,
    )


def brand(session: Session, name: str, *, private: bool = False, owner: int | None = None) -> int:
    return scalar(
        session,
        "insert into brand (name, is_private_label, owner_chain_id) "
        "values (:name, :private, :owner) returning id",
        name=name,
        private=private,
        owner=owner,
    )


def product(
    session: Session,
    chain_id: int,
    canonical_id: int,
    sku: str,
    name: str,
    quantity: str,
    unit: str,
    *,
    pack: int = 1,
    brand_id: int | None = None,
    last_seen: datetime = NOW,
    active: bool = True,
) -> int:
    return scalar(
        session,
        "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit, "
        "pack_count, canonical_id, match_method, brand_id, last_seen, is_active) "
        "values (:chain, :sku, :name, :quantity, :unit, :pack, :canonical, 'rule', :brand, "
        ":last_seen, :active) returning id",
        chain=chain_id,
        sku=sku,
        name=name,
        quantity=Decimal(quantity),
        unit=unit,
        pack=pack,
        canonical=canonical_id,
        brand=brand_id,
        last_seen=last_seen,
        active=active,
    )


def price(
    session: Session,
    product_id: int,
    zone_id: int,
    value: str,
    price_per_unit: str | None = None,
    *,
    valid_from: datetime = NOW - timedelta(hours=1),
    announced_previous_price: str | None = None,
) -> None:
    run(
        session,
        "insert into price_current (chain_product_id, zone_id, price, price_per_unit, "
        "announced_previous_price, valid_from, last_seen_at) values "
        "(:product, :zone, :price, :ppu, :previous, :valid_from, :now)",
        product=product_id,
        zone=zone_id,
        price=Decimal(value),
        ppu=Decimal(price_per_unit if price_per_unit is not None else value),
        previous=None if announced_previous_price is None else Decimal(announced_previous_price),
        valid_from=valid_from,
        now=NOW,
    )


def history(
    session: Session,
    product_id: int,
    zone_id: int,
    value: str,
    price_per_unit: str,
    valid_from: datetime,
    valid_to: datetime,
) -> None:
    run(
        session,
        "insert into price_history (chain_product_id, zone_id, price, price_per_unit, "
        "valid_from, valid_to) values (:product, :zone, :price, :ppu, :valid_from, :valid_to)",
        product=product_id,
        zone=zone_id,
        price=Decimal(value),
        ppu=Decimal(price_per_unit),
        valid_from=valid_from,
        valid_to=valid_to,
    )


def web_offer(
    session: Session,
    chain_id: int,
    product_id: int,
    zone_id: int,
    *,
    promo_price: str,
    reference_price: str | None,
    first: datetime,
    last: datetime | None,
) -> int:
    """A web offer window of the product in the zone, closed or open, with or without reference."""
    bounds = "[]" if last is not None else "[)"
    promotion_id = scalar(
        session,
        "insert into promotion (chain_id, kind, promo_price, reference_price, "
        "applied_in_price, source, valid) values (:chain, 'promo_price', :promo, :reference, "
        "true, 'web', daterange(:first, :last, cast(:bounds as text))) returning id",
        chain=chain_id,
        promo=Decimal(promo_price),
        reference=None if reference_price is None else Decimal(reference_price),
        first=first.date(),
        last=None if last is None else last.date(),
        bounds=bounds,
    )
    run(
        session,
        "insert into promotion_target (promotion_id, chain_product_id) values (:promo, :product)",
        promo=promotion_id,
        product=product_id,
    )
    run(
        session,
        "insert into promotion_zone (promotion_id, zone_id) values (:promo, :zone)",
        promo=promotion_id,
        zone=zone_id,
    )
    return promotion_id


def ingest(
    session: Session,
    chain_id: int,
    zone_id: int,
    *,
    started: datetime,
    products_seen: int,
    status: str = "succeeded",
    finished: datetime | None = None,
) -> int:
    return scalar(
        session,
        "insert into ingest_run (chain_id, zone_id, kind, started_at, finished_at, status, "
        "products_seen) values (:chain, :zone, 'catalog', :started, :finished, :status, :seen) "
        "returning id",
        chain=chain_id,
        zone=zone_id,
        started=started,
        finished=finished if finished is not None else started + timedelta(minutes=10),
        status=status,
        seen=products_seen,
    )


def _rank(severity: WatcherSeverity) -> int:
    order = (
        WatcherSeverity.LOW,
        WatcherSeverity.MEDIUM,
        WatcherSeverity.HIGH,
        WatcherSeverity.CRITICAL,
    )
    return order.index(severity)


def assert_decimal_details(details: dict) -> None:
    """No float may travel in `details`; amounts are decimal strings, counts int, flags bool."""
    for value in details.values():
        if isinstance(value, list):
            assert all(isinstance(item, str) for item in value), f"bad list item: {value!r}"
            continue
        assert not isinstance(value, float), f"float leaked into details: {value!r}"
        assert isinstance(value, (str, int, bool)), f"unexpected detail type: {value!r}"
        assert value is not None


# -- jumps --------------------------------------------------------------------------------


def test_price_jumps_flag_spike_and_drop_and_ignore_the_product_below_threshold(session):
    dia = chain(session, "dia")
    z = zone(session, dia)
    cat = category(session, "jumps", "Despensa")
    can = canonical(session, cat, "Café molido", "kg")

    spike = product(session, dia, can, "spike", "Café molido 1 kg", "1", "kg")
    history(
        session,
        spike,
        z,
        "8.00",
        "8.0000",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, spike, z, "11.60", "11.6000")

    drop = product(session, dia, can, "drop", "Café molido 1 kg", "1", "kg")
    history(
        session,
        drop,
        z,
        "2.99",
        "2.9900",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, drop, z, "0.30", "0.3000")

    below = product(session, dia, can, "below", "Café molido 1 kg", "1", "kg")
    history(
        session,
        below,
        z,
        "8.00",
        "8.0000",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, below, z, "10.00", "10.0000")

    observations = detect_price_jumps(session, settings(), now=NOW)
    by_product = {observation.product_id: observation for observation in observations}

    assert set(by_product) == {spike, drop}
    spike_observation = by_product[spike]
    assert spike_observation.kind is WatcherObservationKind.PRICE_SPIKE
    assert spike_observation.severity is WatcherSeverity.MEDIUM
    assert spike_observation.observed_value == Decimal("11.60")
    assert spike_observation.baseline_value == Decimal("8.00")
    assert spike_observation.delta_pct == Decimal("45.00")
    assert spike_observation.summary == (
        f"Subida de +45,00 % del producto {spike} en dia sin intervalo de lectura confirmado "
        "(8,00 € → 11,60 €)."
    )
    assert set(spike_observation.details) == {
        "previous_price",
        "current_price",
        "peer_chains_checked",
        "peer_chains_moved",
        "peer_count",
        "backing",
    }
    assert spike_observation.details == {
        "previous_price": "8.00",
        "current_price": "11.60",
        "peer_chains_checked": 0,
        "peer_chains_moved": 0,
        "peer_count": 2,
        "backing": [],
    }
    assert_decimal_details(spike_observation.details)

    drop_observation = by_product[drop]
    assert drop_observation.kind is WatcherObservationKind.PRICE_DROP
    assert drop_observation.severity is WatcherSeverity.HIGH
    assert drop_observation.delta_pct == Decimal("-89.97")
    assert drop_observation.summary == (
        f"Bajada de -89,97 % del producto {drop} en dia sin intervalo de lectura confirmado "
        "(2,99 € → 0,30 €)."
    )


def test_flyer_shelf_price_needs_a_printed_amount_for_the_product_and_zone(session):
    shop = chain(session, "lidl")
    area = zone(session, shop)
    cat = category(session, "flyer_test", "Café")
    can = canonical(session, cat, "Café en grano", "kg")
    target = product(session, shop, can, "test", "Café en grano 1 kg", "1", "kg")
    history(
        session, target, area, "8.00", "8.0000", NOW - timedelta(days=3), NOW - timedelta(hours=1)
    )
    price(session, target, area, "11.60", "11.6000")
    pid = scalar(
        session,
        "insert into promotion (chain_id, kind, promo_price, source, source_ref, "
        "applied_in_price, valid) values (:chain, 'promo_price', 11.60, 'flyer', "
        "'sku-11.60', true, daterange(:day - 2, :day + 1, '[)')) returning id",
        chain=shop,
        day=NOW.date(),
    )
    run(
        session,
        "insert into promotion_target (promotion_id, chain_product_id) values (:p, :t)",
        p=pid,
        t=target,
    )

    def evidence():
        (jump,) = detect_price_jumps(session, settings(), now=NOW)
        return jump.details.get("flyer_evidence")

    run(session, "insert into promotion_zone (promotion_id,zone_id) values (:p,:z)", p=pid, z=area)
    assert evidence() is None
    run(session, "update promotion set raw_text='11,60' where id=:p", p=pid)
    assert evidence() == "11,60"
    # This flyer expires at Madrid midnight, an hour before UTC midnight.
    (before,) = detect_price_jumps(session, settings(), now=NOW.replace(hour=22, minute=59))
    assert before.details["observed_on"] == NOW.date().isoformat()
    (after,) = detect_price_jumps(session, settings(), now=NOW.replace(hour=23))
    assert "flyer_evidence" not in after.details
    assert after.details["backing"] == []
    run(session, "update promotion set requires_loyalty=true where id=:p", p=pid)
    assert evidence() is None
    run(session, "update promotion set requires_loyalty=false, promo_price=5 where id=:p", p=pid)
    assert evidence() is None
    run(session, "update promotion set promo_price=11.60 where id=:p", p=pid)
    run(session, "delete from promotion_zone where promotion_id=:p", p=pid)
    assert evidence() is None


def test_price_jump_keeps_the_worst_zone_and_carries_peer_flyer_and_previous_promo_evidence(
    session,
):
    dia = chain(session, "dia")
    carrefour = chain(session, "carrefour")
    lidl = chain(session, "lidl")
    eroski = chain(session, "eroski")
    z_dia = zone(session, dia)
    z_carrefour = zone(session, carrefour)
    z_lidl = zone(session, lidl)
    z_eroski = zone(session, eroski)
    cat = category(session, "corroboration", "Café")
    can = canonical(session, cat, "Café en grano", "kg")

    target = product(session, dia, can, "target", "Café en grano 1 kg", "1", "kg")
    history(
        session,
        target,
        z_dia,
        "8.00",
        "8.0000",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, target, z_dia, "11.60", "11.6000")

    for code, chain_id, zone_id, ppu in (
        ("peer1", carrefour, z_carrefour, "12.0000"),
        ("peer2", lidl, z_lidl, "12.0000"),
        ("peer3", eroski, z_eroski, "12.0000"),
    ):
        peer = product(session, chain_id, can, code, "Café en grano 1 kg", "1", "kg")
        history(
            session,
            peer,
            zone_id,
            "10.00",
            "10.0000",
            NOW - timedelta(days=3),
            NOW - timedelta(hours=1),
        )
        price(session, peer, zone_id, "12.00", ppu)

    # a flyer published by dia mentions the product today
    flyer = scalar(
        session,
        "insert into promotion (chain_id, kind, percent, source, raw_text, valid) "
        "values (:chain, 'percent_off', 10, 'flyer', 'Folleto semanal: café a 11,60 €', "
        "daterange(:day, :day + 1, '[)')) returning id",
        chain=dia,
        day=NOW.date(),
    )
    run(
        session,
        "insert into promotion_target (promotion_id, chain_product_id) values (:promo, :product)",
        promo=flyer,
        product=target,
    )

    # the previous price period overlapped an applied promotion whose reference price is regular
    previous = scalar(
        session,
        "insert into promotion (chain_id, kind, promo_price, reference_price, applied_in_price, "
        "source, valid) values (:chain, 'promo_price', 8.00, 9.99, true, 'web', "
        "daterange(:first, :last, '[]')) returning id",
        chain=dia,
        first=(NOW - timedelta(days=3)).date(),
        last=(NOW - timedelta(days=1)).date(),
    )
    run(
        session,
        "insert into promotion_target (promotion_id, canonical_id) values (:promo, :canonical)",
        promo=previous,
        canonical=can,
    )

    observations = detect_price_jumps(session, settings(), now=NOW)
    assert len(observations) == 1
    observation = observations[0]
    assert observation.product_id == target
    details = observation.details
    assert details["previous_price"] == "8.00"
    assert details["current_price"] == "11.60"
    assert details["peer_count"] == 3
    assert details["peer_median_price"] == "12.00"
    assert details["peer_chains_checked"] == 3
    assert details["peer_chains_moved"] == 3
    assert details["flyer_evidence"] == "Folleto semanal: café a 11,60 €"
    assert details["previous_was_promo"] is True
    assert details["regular_price_before_promo"] == "9.99"
    assert details["backing"] == ["peer_moved", "flyer"]
    assert_decimal_details(details)


# -- offer end, backing and age of the previous price -------------------------------------


def _jump_world(session: Session, *, previous: str, current: str, sku: str = "target"):
    dia = chain(session, "dia")
    z = zone(session, dia, "24001", kind="postal_code")
    cat = category(session, f"jump_{sku}", "Café")
    can = canonical(session, cat, "Café molido", "kg")
    product_id = product(session, dia, can, sku, "Café molido 1 kg", "1", "kg")
    history(
        session,
        product_id,
        z,
        previous,
        f"{Decimal(previous):.4f}",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, product_id, z, current, f"{Decimal(current):.4f}")
    return dia, z, can, product_id


@pytest.mark.parametrize("open_ended", [False, True])
def test_an_offer_starting_between_crawls_is_evidence_for_the_price_it_quotes(session, open_ended):
    dia, z, _can, target = _jump_world(session, previous="2.09", current="1.00")
    web_offer(
        session,
        dia,
        target,
        z,
        promo_price="1.00",
        reference_price="2.09",
        first=NOW - timedelta(days=1),
        last=None if open_ended else NOW + timedelta(days=4),
    )

    (jump,) = detect_price_jumps(session, settings(), now=NOW)

    assert "previous_was_promo" not in jump.details
    assert "regular_price_before_promo" not in jump.details
    assert jump.details["backing"] == ["web_offer"]
    assert jump.details["web_offer_prices_match"] is True


@pytest.mark.parametrize(
    ("regular", "start_days", "end_days"),
    [("2.89", 2, 1), ("2.99", 2, -1), ("2.99", 0, 1)],
)
def test_a_matching_offer_must_cover_both_dates_and_quote_both_prices(
    session, regular, start_days, end_days
):
    dia, z, _can, target = _jump_world(session, previous="2.99", current="1.49")
    # Keep the new price from the previous day, so a sale starting today cannot confirm it.
    run(
        session,
        "update price_current set valid_from = :start where chain_product_id = :target",
        start=NOW - timedelta(days=1),
        target=target,
    )
    run(
        session,
        "update price_history set valid_to = :start where chain_product_id = :target",
        start=NOW - timedelta(days=1),
        target=target,
    )
    web_offer(
        session,
        dia,
        target,
        z,
        promo_price="1.49",
        reference_price=regular,
        first=NOW - timedelta(days=start_days),
        last=NOW + timedelta(days=end_days),
    )

    (jump,) = detect_price_jumps(session, settings(), now=NOW)

    assert jump.details["backing"] == ["web_offer"]
    assert "web_offer_prices_match" not in jump.details


@pytest.mark.parametrize("wrong_zone", [False, True])
def test_an_unrelated_promotion_neither_backs_nor_suppresses_the_jump(session, wrong_zone):
    dia, z, _can, target = _jump_world(session, previous="1.00", current="2.00")
    web_offer(
        session,
        dia,
        target,
        zone(session, dia, "24002", kind="postal_code") if wrong_zone else z,
        promo_price="1.00" if wrong_zone else "1.20",
        reference_price="2.00",
        first=NOW - timedelta(days=4),
        last=NOW - timedelta(days=1),
    )

    (jump,) = detect_price_jumps(session, settings(), now=NOW)

    assert "previous_was_promo" not in jump.details
    assert jump.details["backing"] == []


def test_a_matching_previous_offer_and_a_current_offer_can_coexist(session):
    dia, z, _can, target = _jump_world(session, previous="1.99", current="1.00")
    for value, reference, start, end in (
        ("1.00", "2.50", NOW - timedelta(days=1), None),
        ("1.99", "3.75", NOW - timedelta(days=5), NOW - timedelta(days=1)),
    ):
        web_offer(
            session,
            dia,
            target,
            z,
            promo_price=value,
            reference_price=reference,
            first=start,
            last=end,
        )

    (jump,) = detect_price_jumps(session, settings(), now=NOW)

    assert jump.details["previous_was_promo"] is True
    assert jump.details["regular_price_before_promo"] == "3.75"
    assert jump.details["backing"] == ["web_offer"]


def test_a_closed_web_offer_that_returns_to_its_reference_is_a_promo_end(session):
    dia, z, _can, target = _jump_world(session, previous="1.00", current="2.00")
    web_offer(
        session,
        dia,
        target,
        z,
        promo_price="1.00",
        reference_price="2.00",
        first=NOW - timedelta(days=4),
        last=NOW - timedelta(days=1),
    )

    stats: dict[str, int] = {}
    observations = detect_price_jumps(session, settings(), now=NOW, stats=stats)

    assert observations == []
    assert stats["promo_ended"] == 1


def test_a_closed_web_offer_without_reference_is_also_a_promo_end(session):
    dia, z, _can, target = _jump_world(session, previous="1.00", current="2.00")
    web_offer(
        session,
        dia,
        target,
        z,
        promo_price="1.00",
        reference_price=None,
        first=NOW - timedelta(days=4),
        last=NOW - timedelta(days=1),
    )

    stats: dict[str, int] = {}
    observations = detect_price_jumps(session, settings(), now=NOW, stats=stats)

    assert observations == []
    assert stats["promo_ended"] == 1


def test_collect_watcher_observations_aggregates_promo_ended(session):
    dia, z, _can, target = _jump_world(session, previous="1.00", current="2.00")
    web_offer(
        session,
        dia,
        target,
        z,
        promo_price="1.00",
        reference_price="2.00",
        first=NOW - timedelta(days=4),
        last=NOW - timedelta(days=1),
    )

    stats: dict[str, int] = {}
    observations = collect_watcher_observations(session, settings(), now=NOW, stats=stats)

    assert observations == []
    assert stats["promo_ended"] == 1


def test_a_rise_without_any_evidence_is_emitted_with_empty_backing(session):
    _dia, _z, _can, target = _jump_world(session, previous="8.00", current="11.60")

    observations = detect_price_jumps(session, settings(), now=NOW)

    assert [observation.product_id for observation in observations] == [target]
    assert observations[0].details["backing"] == []


def test_a_rise_backed_by_a_moving_peer_carries_peer_moved(session):
    dia = chain(session, "dia")
    carrefour = chain(session, "carrefour")
    z_dia = zone(session, dia)
    z_carrefour = zone(session, carrefour)
    cat = category(session, "backing_peer", "Café")
    can = canonical(session, cat, "Café en grano", "kg")
    target = product(session, dia, can, "target", "Café en grano 1 kg", "1", "kg")
    history(
        session,
        target,
        z_dia,
        "8.00",
        "8.0000",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, target, z_dia, "11.60", "11.6000")
    peer = product(session, carrefour, can, "peer", "Café en grano 1 kg", "1", "kg")
    history(
        session,
        peer,
        z_carrefour,
        "10.00",
        "10.0000",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, peer, z_carrefour, "12.00", "12.0000")

    observations = detect_price_jumps(session, settings(), now=NOW)
    by_product = {observation.product_id: observation for observation in observations}

    assert by_product[target].details["backing"] == ["peer_moved"]


def test_a_drop_backed_by_the_announced_previous_price_carries_it(session):
    _dia, z, _can, target = _jump_world(session, previous="2.00", current="0.50")
    run(
        session,
        "update price_current set announced_previous_price = 1.20 "
        "where chain_product_id = :product and zone_id = :zone",
        product=target,
        zone=z,
    )

    observations = detect_price_jumps(session, settings(), now=NOW)
    by_product = {observation.product_id: observation for observation in observations}

    assert by_product[target].kind is WatcherObservationKind.PRICE_DROP
    assert by_product[target].details["backing"] == ["announced_previous"]


def test_an_ended_offer_that_does_not_match_its_reference_is_still_a_rise_with_web_offer(
    session,
):
    dia, z, _can, target = _jump_world(session, previous="1.00", current="2.50")
    web_offer(
        session,
        dia,
        target,
        z,
        promo_price="1.00",
        reference_price="2.00",
        first=NOW - timedelta(days=4),
        last=NOW - timedelta(days=1),
    )

    stats: dict[str, int] = {}
    observations = detect_price_jumps(session, settings(), now=NOW, stats=stats)

    assert [observation.product_id for observation in observations] == [target]
    assert observations[0].details["backing"] == ["web_offer"]
    assert stats["promo_ended"] == 0


def test_previous_seen_days_dates_and_lowered_severity(session):
    dia, z, _can, target = _jump_world(session, previous="8.00", current="11.60")
    ingest(
        session,
        dia,
        z,
        started=NOW - timedelta(days=10),
        products_seen=100,
        finished=NOW - timedelta(days=10) + timedelta(minutes=5),
    )
    ingest(
        session,
        dia,
        z,
        started=NOW - timedelta(hours=2),
        products_seen=100,
        finished=NOW - timedelta(hours=1),
    )

    observations = detect_price_jumps(session, settings(), now=NOW)

    assert len(observations) == 1
    observation = observations[0]
    assert observation.details["previous_seen_days"] == 10
    assert observation.severity is WatcherSeverity.LOW
    assert observation.details["previous_catalog_date"] == "2026-11-20"
    assert "current_price_seen_on" not in observation.details
    previous_date = (NOW - timedelta(days=3)).strftime("%d/%m/%Y")
    current_date = (NOW - timedelta(hours=2)).strftime("%d/%m/%Y")
    assert observation.summary == (
        f"Subida de +45,00 % del producto {target} en dia con precio anterior registrado "
        f"desde el {previous_date} y nuevo precio registrado desde el {current_date} "
        "(8,00 € → 11,60 €)."
    )


@pytest.mark.parametrize("status", ["succeeded", "partial"])
def test_jump_uses_the_capture_that_closed_history_even_if_imported_later(session, status):
    chain_id, area, _, target = _jump_world(session, previous="8.00", current="11.60")
    for day in (12, 4):
        ingest(session, chain_id, area, started=NOW - timedelta(days=day), products_seen=100)
    observed = NOW - timedelta(days=1, hours=1)
    elapsed = NOW - timedelta(minutes=10)
    closing = ingest(session, chain_id, area, started=elapsed, products_seen=1, status=status)
    run(
        session,
        "update price_current set valid_from = :stamp where chain_product_id = :target",
        stamp=observed,
        target=target,
    )
    run(
        session,
        "update price_history set valid_to = :stamp, run_id = :closing "
        "where chain_product_id = :target",
        stamp=observed,
        closing=closing,
        target=target,
    )
    [result] = detect_price_jumps(session, settings(), now=NOW)
    assert result.details["previous_seen_days"] == 3
    assert result.details["previous_catalog_date"] == (NOW - timedelta(days=4)).date().isoformat()
    assert result.details["current_price_seen_on"] == observed.date().isoformat()
    assert f"nuevo precio observado el {observed:%d/%m/%Y}" in result.summary
    assert result.details["backing"] == []


@pytest.mark.parametrize("earlier_catalog", [False, True])
def test_a_same_day_catalog_does_not_date_the_previous_price_of_a_returning_sku(
    session, earlier_catalog
):
    shop, area, _, target = _jump_world(session, previous="4.99", current="6.99")
    if earlier_catalog:
        ingest(session, shop, area, started=NOW - timedelta(hours=5), products_seen=100)
    closing = ingest(session, shop, area, started=NOW - timedelta(hours=1), products_seen=101)
    run(
        session,
        "update price_history set valid_from = :start, run_id = :closing "
        "where chain_product_id = :target",
        start=NOW - timedelta(days=29),
        closing=closing,
        target=target,
    )
    [result] = detect_price_jumps(session, settings(), now=NOW)
    assert result.details["previous_price_from"] == "2026-11-01"
    assert result.details["current_price_seen_on"] == "2026-11-30"
    assert result.details.get("previous_seen_days") == (0 if earlier_catalog else None)
    assert result.severity is WatcherSeverity.MEDIUM
    assert result.details["backing"] == []
    assert "registrado desde el 01/11/2026 y nuevo precio observado el 30/11/2026" in result.summary


def test_expiry_copying_the_last_run_id_does_not_prove_a_reading_at_midnight(session):
    shop, area, _, target = _jump_world(session, previous="8.00", current="11.60")
    ingest(session, shop, area, started=NOW - timedelta(days=2), products_seen=100)
    old_run = ingest(session, shop, area, started=NOW - timedelta(days=1), products_seen=100)
    midnight = NOW - timedelta(hours=13)
    run(
        session,
        "update price_history set valid_to = :stamp, run_id = :old where chain_product_id = :pid",
        stamp=midnight,
        old=old_run,
        pid=target,
    )
    run(
        session,
        "update price_current set valid_from = :stamp where chain_product_id = :pid",
        stamp=midnight,
        pid=target,
    )
    [result] = detect_price_jumps(session, settings(), now=NOW)
    assert "current_price_seen_on" not in result.details
    assert "sin intervalo de lectura confirmado" in result.summary


def test_two_older_catalogs_cannot_date_a_later_jump_without_a_closing_run(session):
    shop, area, _, _ = _jump_world(session, previous="8.00", current="11.60")
    for day in (12, 4):
        ingest(session, shop, area, started=NOW - timedelta(days=day), products_seen=100)

    [result] = detect_price_jumps(session, settings(), now=NOW)

    assert "previous_seen_days" not in result.details
    assert "current_price_seen_on" not in result.details
    assert "sin intervalo de lectura confirmado" in result.summary
    assert result.details["backing"] == []


def test_a_catalog_crossing_midnight_uses_the_madrid_date_of_the_price(session):
    shop, area, _, target = _jump_world(session, previous="8.00", current="11.60")
    # 23:00 UTC on 29 November is the start of 30 November in Madrid.
    stamp = NOW - timedelta(hours=13)
    ingest(session, shop, area, started=NOW - timedelta(days=2), products_seen=100)
    ingest(session, shop, area, started=stamp - timedelta(minutes=5), products_seen=100)
    run(
        session,
        "update price_current set valid_from = :stamp where chain_product_id = :target",
        stamp=stamp,
        target=target,
    )
    run(
        session,
        "update price_history set valid_to = :stamp where chain_product_id = :target",
        stamp=stamp,
        target=target,
    )

    [result] = detect_price_jumps(session, settings(), now=NOW)

    assert result.details["previous_seen_days"] == 2
    assert result.details["previous_catalog_date"] == "2026-11-28"
    assert result.details["current_price_from"] == "2026-11-30"
    assert "current_price_seen_on" not in result.details
    assert "nuevo precio registrado desde el 30/11/2026" in result.summary


# -- unit price outliers ------------------------------------------------------------------


def _unit_group(
    session: Session,
    ids: dict[str, int],
    *,
    cat_key: str,
    canonical_name: str,
    unit: str,
    target_name: str,
    target_ppu: str,
    target_qty: str = "1",
    peer_name: str,
    peer_ppu: str,
    peer_qty: str = "1",
    brand_id: int | None = None,
) -> int:
    """One canonical with an expensive target in dia and two peers in carrefour and lidl."""
    cat = category(session, cat_key, canonical_name)
    can = canonical(session, cat, canonical_name, unit)
    spec = (
        ("dia", ids["dia"], ids["z_dia"], "target", target_name, target_qty, target_ppu),
        ("carrefour", ids["carrefour"], ids["z_carrefour"], "peer1", peer_name, peer_qty, peer_ppu),
        ("lidl", ids["lidl"], ids["z_lidl"], "peer2", peer_name, peer_qty, peer_ppu),
    )
    target_id = 0
    for _code, chain_id, zone_id, sku, name, quantity, ppu in spec:
        product_id = product(
            session,
            chain_id,
            can,
            f"{cat_key}-{sku}",
            name,
            quantity,
            unit,
            brand_id=brand_id,
        )
        total = Decimal(ppu) * Decimal(quantity)
        price(session, product_id, zone_id, str(total.quantize(Decimal("0.01"))), ppu)
        if sku == "target":
            target_id = product_id
    return target_id


def _chains(session: Session) -> dict[str, int]:
    ids: dict[str, int] = {}
    for code, key in (("dia", "dia"), ("carrefour", "carrefour"), ("lidl", "lidl")):
        ids[key] = chain(session, code)
    ids["z_dia"] = zone(session, ids["dia"])
    ids["z_carrefour"] = zone(session, ids["carrefour"])
    ids["z_lidl"] = zone(session, ids["lidl"])
    return ids


def test_pocket_price_is_not_compared_with_individual_tissues(session):
    pid = _unit_group(
        session,
        _chains(session),
        cat_key="panuelos",
        canonical_name="Pañuelos de papel 4 capas",
        unit="ud",
        target_name="Pañuelos de bolsillo 4 capas SCOTTEX 15 paquetes",
        target_ppu="0.1700",
        target_qty="15",
        peer_name="Caja de pañuelos 4 capas",
        peer_ppu="0.0200",
        peer_qty="90",
    )
    assert [o.product_id for o in detect_unit_price_outliers(session, settings())] == [pid]
    session.execute(
        text("update chain_product set base_quantity=1, pack_count=15 where id=:pid"),
        {"pid": pid},
    )
    assert detect_unit_price_outliers(session, settings()) == []


@pytest.mark.parametrize("reason", ["restored", "unavailable"])
def test_unconfirmed_unit_prices_cannot_signal_bad_data_or_a_smaller_pack(session, reason):
    ids = _chains(session)
    pid = _unit_group(
        session,
        ids,
        cat_key="milk",
        canonical_name="Leche entera",
        unit="l",
        target_name="Leche entera 1 l",
        target_ppu="8.0000",
        peer_name="Leche entera 1 l",
        peer_ppu="2.0000",
    )
    history(
        session,
        pid,
        ids["z_dia"],
        "8.00",
        "4.0000",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    assert len(detect_unit_price_outliers(session, settings())) == 1
    assert len(detect_shrinkflation(session, settings())) == 1
    if reason == "restored":
        run(
            session,
            "update price_current set last_seen_at = :seen where chain_product_id = :pid",
            seen=NOW - timedelta(days=1),
            pid=pid,
        )
    else:
        run(
            session,
            "insert into chain_product_zone (chain_product_id, zone_id, is_available) "
            "values (:pid, :zone, false)",
            zone=ids["z_dia"],
            pid=pid,
        )
    assert detect_unit_price_outliers(session, settings()) == []
    assert detect_shrinkflation(session, settings()) == []


def test_subcent_unit_price_does_not_read_as_free():
    assert _unit_eur(Decimal("0.003833")) == "0,0038 €"
    assert _unit_eur(Decimal("0.01")) == "0,01 €"


def test_unit_price_outlier_flags_the_ratio_and_ignores_the_one_below_the_threshold(session):
    ids = _chains(session)
    outlier = _unit_group(
        session,
        ids,
        cat_key="unit_high",
        canonical_name="Aceite de oliva",
        unit="l",
        target_name="Aceite de oliva 1 l",
        target_ppu="8.0000",
        peer_name="Aceite de oliva 1 l",
        peer_ppu="2.0000",
    )
    _unit_group(
        session,
        ids,
        cat_key="unit_below",
        canonical_name="Leche entera",
        unit="l",
        target_name="Leche entera 1 l",
        target_ppu="3.0000",
        peer_name="Leche entera 1 l",
        peer_ppu="1.0000",
    )

    observations = detect_unit_price_outliers(session, settings())
    assert len(observations) == 1
    observation = observations[0]
    assert observation.kind is WatcherObservationKind.UNIT_PRICE_OUTLIER
    assert observation.product_id == outlier
    assert observation.severity is WatcherSeverity.MEDIUM
    assert observation.observed_value == Decimal("8.0000")
    assert observation.baseline_value == Decimal("2")
    assert observation.delta_pct == Decimal("300.00")
    assert observation.summary == (
        f"Precio por l del producto {outlier} en dia: 8,00 €/l, 4,00 veces la mediana de su "
        "canónico (2,00 €/l, 2 productos)."
    )
    assert set(observation.details) == {
        "base_unit",
        "current_price",
        "current_net_content",
        "title_net_content",
        "peer_count",
        "peer_chain_count",
    }
    assert observation.details["base_unit"] == "l"
    assert observation.details["current_price"] == "8.00"
    assert observation.details["current_net_content"] == "1"
    assert observation.details["title_net_content"] == "1"
    assert observation.details["peer_count"] == 2
    assert observation.details["peer_chain_count"] == 3
    assert_decimal_details(observation.details)

    only_dia = detect_unit_price_outliers(session, settings(), chain_code="dia")
    assert [item.product_id for item in only_dia] == [outlier]
    assert only_dia[0].baseline_value == Decimal("2")
    assert detect_unit_price_outliers(session, settings(), chain_code="carrefour") == []


@pytest.mark.parametrize(
    ("price", "details", "normal"),
    [
        ("5.71", {"segment_median": "5.60"}, True),
        ("5.71", {"segment_median": "1.50"}, False),
        ("5.71", {}, False),
        (
            "5.71",
            {
                "segment_median": "5.60",
                "title_net_content": "0.75",
                "current_net_content": "0.075",
            },
            False,
        ),
    ],
)
def test_a_price_ordinary_in_its_own_segment_is_no_observation(price, details, normal):
    found = _normal_in_its_segment(Decimal(price), details, Decimal("0.33"), Decimal("3"))
    assert found is normal


def test_unit_price_outlier_segment_markers(session):
    ids = _chains(session)
    brand_id = brand(session, "Marca del fabricante")
    cases = (
        (
            "seg_eco",
            "Aceite de oliva",
            "l",
            "Aceite de oliva ecológico 1 l",
            "Aceite de oliva ecológico 1 l",
            "1",
            "1",
            "ecológico",
            None,
        ),
        (
            "seg_bellota",
            "Jamón",
            "kg",
            "Jamón ibérico de bellota 100 g",
            "Jamón ibérico de bellota 100 g",
            "0.1",
            "0.1",
            "ibérico de bellota",
            None,
        ),
        (
            "seg_capsulas",
            "Café",
            "kg",
            "Café en cápsulas 100 g",
            "Café en cápsulas 100 g",
            "0.1",
            "0.1",
            "cápsulas",
            None,
        ),
        (
            "seg_bulk",
            "Arroz",
            "kg",
            "Arroz 5 kg",
            "Arroz 10 kg",
            "5",
            "10",
            "formato 5 kg o más",
            None,
        ),
        (
            "seg_brand",
            "Aceite suave",
            "l",
            "Aceite suave 1 l",
            "Aceite suave 1 l",
            "1",
            "1",
            "misma marca",
            brand_id,
        ),
    )
    targets: dict[int, str] = {}
    for (
        cat_key,
        canon,
        unit,
        target_name,
        peer_name,
        target_qty,
        peer_qty,
        marker,
        brand_ref,
    ) in cases:
        target = _unit_group(
            session,
            ids,
            cat_key=cat_key,
            canonical_name=canon,
            unit=unit,
            target_name=target_name,
            target_qty=target_qty,
            target_ppu="12.0000" if unit == "l" or marker != "formato 5 kg o más" else "0.2000",
            peer_name=peer_name,
            peer_qty=peer_qty,
            peer_ppu="3.0000" if marker != "formato 5 kg o más" else "1.8000",
            brand_id=brand_ref,
        )
        targets[target] = marker

    observations = detect_unit_price_outliers(session, settings())
    assert {observation.product_id for observation in observations} >= set(targets)
    for observation in observations:
        if observation.product_id not in targets:
            continue
        marker = targets[observation.product_id]
        assert observation.details["segment_marker"] == marker
        assert observation.details["segment_peer_count"] == 2
        expected_median = "1.80" if marker == "formato 5 kg o más" else "3.00"
        assert observation.details["segment_median"] == expected_median
        assert_decimal_details(observation.details)


# -- shrinkflation ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "sku", "name", "quantity", "packs", "old_price", "old_rate", "new_rate", "basis"),
    [
        (
            "carrefour",
            "caramelos-sabor-fresa-smint-pack-de-2-paquetes-de-50-ud-carrefour",
            "Caramelos sabor fresa Smint pack de 2 paquetes de 50 ud.",
            "0.035",
            2,
            "4.55",
            "0.0910",
            "65",
            "reviewed_input",
        ),
        (
            "alcampo",
            "cut",
            "Chorizo ibérico - Loncha fina 1 mm",
            "0.150",
            1,
            "2.54",
            "2.54",
            "16.90",
            "counter_portion",
        ),
        (
            "dia",
            "infusion",
            "Té 20 bolsitas 35 g",
            "0.035",
            1,
            "3.13",
            "0.1565",
            "89.4286",
            "secondary_count",
        ),
        # The same package title does not explain an unrelated historical rate.
        (
            "carrefour",
            "panuelo-hot-dog-1-ud-carrefour",
            "Pañuelo Hot Dog 1 ud.",
            "0.1",
            1,
            "1.85",
            "9.25",
            "18.5",
            None,
        ),
        ("alcampo", "packet", "Lonchas de jamón 150 g", "0.150", 1, "2.54", "2.54", "16.90", None),
        ("dia", "ambiguous", "Té 20 bolsitas 35 g", "0.035", 1, "3.13", "0.1565", "82", None),
    ],
)
def test_content_comparison_retains_signal_but_distinguishes_units(
    session, code, sku, name, quantity, packs, old_price, old_rate, new_rate, basis
):
    shop = chain(session, code)
    z = zone(session, shop)
    can = canonical(session, category(session, "units"), "Producto", "kg")
    target = product(session, shop, can, sku, name, quantity, "kg", pack=packs)
    if code == "dia":
        run(
            session,
            "update chain_product set measures=cast(:m as jsonb) where id=:p",
            p=target,
            m='{"ud":"20.0000","kg":"0.0350"}',
        )
    history(
        session, target, z, old_price, old_rate, NOW - timedelta(days=3), NOW - timedelta(hours=1)
    )
    price(session, target, z, old_price, new_rate)
    (signal,) = detect_shrinkflation(session, settings())
    assert signal.details.get("measurement_basis") == basis
    assert (signal.delta_pct is None) is (basis is not None)
    if basis:
        assert "Posible cambio de medida" in signal.summary
        assert "50 kg" not in signal.summary
        assert "20 kg" not in signal.summary
        assert signal.baseline_value is not None
        assert WatcherActionKind.REGISTRAR_ALERTA in forbidden_watcher_actions(signal)
        assert WatcherActionKind.MARCAR_ERROR_DATO not in forbidden_watcher_actions(signal)
    else:
        assert WatcherActionKind.REGISTRAR_ALERTA not in forbidden_watcher_actions(signal)


def test_different_measure_does_not_hide_an_actual_price_increase(session):
    shop = chain(session, "carrefour")
    z = zone(session, shop)
    can = canonical(session, category(session, "dough"), "Pañuelo", "kg")
    target = product(
        session, shop, can, "panuelo-hot-dog-1-ud-carrefour", "Pañuelo Hot Dog 1 ud.", "0.1", "kg"
    )
    history(session, target, z, "0.95", "0.95", NOW - timedelta(days=3), NOW - timedelta(hours=1))
    price(session, target, z, "1.85", "18.50")
    (jump,) = detect_price_jumps(session, settings(), now=NOW)
    assert jump.kind is WatcherObservationKind.PRICE_SPIKE
    assert jump.delta_pct == Decimal("94.74")
    assert jump.details["measurement_basis"] == "reviewed_input"
    assert jump.details["possible_previous_unit"] == "ud"
    assert jump.details["backing"] == []


@pytest.mark.parametrize(
    "change",
    [
        "update price_current set price_per_unit = 3.1482",
        "update price_history set price_per_unit = 2.8332",
        "update price_current set valid_from = valid_from + interval '1 minute'",
        "update chain_product set packaging = 'Botella nueva'",
        "update chain_product set pack_count = 2",
        "update price_anomaly set status = 'resolved', resolved_at = now()",
        "update price_anomaly set classification = 'needs_review'",
    ],
)
def test_checked_measurement_applies_only_to_the_original_tariff_pair(session, change):
    shop = chain(session, "dia")
    z = zone(session, shop)
    can = canonical(session, category(session, "tinned"), "Aceite", "l")
    target = product(session, shop, can, "review", "Aceite 1.35 l", "1.35", "l")
    history(session, target, z, "4.25", "2.8333", NOW - timedelta(days=3), NOW - timedelta(hours=1))
    price(session, target, z, "4.25", "3.1481")
    (signal,) = detect_shrinkflation(session, settings())
    row = (
        session.execute(text(_SHRINKFLATION_SQL), {"min_drop_pct": 5, "chain_code": None})
        .mappings()
        .one()
    )
    with pytest.raises(ValueError, match="SHA-256"):
        measurement_review_fields(row, "article title")
    review = measurement_review_fields(row, "a" * 64)
    recorded = replace(signal, details={**signal.details, **review}, delta_pct=None)
    summary = run_watcher_agent(
        session,
        policy=ScriptedPolicy(["marcar_error_dato"]),
        observations=[recorded],
        settings=settings(),
    )
    assert summary["written"] == 1
    run(session, "update price_current set last_seen_at = last_seen_at + interval '1 hour'")
    (replayed,) = detect_shrinkflation(session, settings())
    assert replayed.details == recorded.details
    assert replayed.delta_pct is None
    assert "Tarifas no comparables" in replayed.summary
    assert WatcherActionKind.REGISTRAR_ALERTA in forbidden_watcher_actions(replayed)
    for rules in (True, False):
        assert _review_batch(session, [replayed], 1, rules_only=rules) == []

    run(session, change)
    (fresh,) = detect_shrinkflation(session, settings())
    assert fresh.delta_pct is not None
    assert "measurement_evidence" not in fresh.details
    assert WatcherActionKind.REGISTRAR_ALERTA not in forbidden_watcher_actions(fresh)
    for rules in (True, False):
        assert _review_batch(session, [fresh], 1, rules_only=rules) == [fresh]


def test_shrinkflation_compares_implied_content(session):
    dia = chain(session, "dia")
    z = zone(session, dia)
    cat = category(session, "shrink", "Aceite")
    can = canonical(session, cat, "Aceite de girasol", "l")
    target = product(session, dia, can, "shrink", "Aceite de girasol 1.35 l", "1.35", "l")
    history(
        session,
        target,
        z,
        "4.25",
        "2.8333",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, target, z, "4.25", "3.1481")

    observations = detect_shrinkflation(session, settings())
    assert len(observations) == 1
    observation = observations[0]
    assert observation.kind is WatcherObservationKind.SHRINKFLATION
    assert observation.severity is WatcherSeverity.MEDIUM
    assert observation.observed_value == Decimal("1.35")
    assert observation.baseline_value == Decimal("1.5")
    assert observation.delta_pct == Decimal("-10.00")
    assert observation.summary == (
        f"Contenido neto del producto {target} en dia de 1.5 l a 1.35 l con precio 4,25 € → 4,25 €."
    )
    assert observation.details == {
        "previous_net_content": "1.5",
        "current_net_content": "1.35",
        "previous_price": "4.25",
        "current_price": "4.25",
        "title_net_content": "1.35",
        "base_unit": "l",
    }
    assert_decimal_details(observation.details)


@pytest.mark.parametrize(
    ("old_price", "old_rate", "new_price", "new_rate", "keep"),
    [
        ("1.40", "0.0350", "1.40", "0.0400", False),  # computed to displayed
        ("1.30", "0.0300", "1.30", "0.0325", False),  # displayed to computed
        ("1.30", "0.0300", "1.50", "0.0400", False),  # both displayed, price up
        ("1.40", "0.0349", "1.40", "0.0400", True),  # old rate unexplained
        ("1.40", "0.0350", "1.40", "0.0401", True),  # new rate unexplained
        ("1.40", "0.0280", "1.40", "0.0350", True),  # 50 to 40 units
    ],
)
def test_shrinkflation_requires_both_rates_to_match_the_whole_pack(
    session, old_price, old_rate, new_price, new_rate, keep
):
    dia = chain(session, "dia")
    z = zone(session, dia)
    cat = category(session, "bags", "Bolsas")
    can = canonical(session, cat, "Bolsas", "ud")
    target = product(session, dia, can, "bags", "Bolsas 2 x 20 uds", "20", "ud", pack=2)
    history(
        session, target, z, old_price, old_rate, NOW - timedelta(days=3), NOW - timedelta(hours=1)
    )
    price(session, target, z, new_price, new_rate)

    observations = detect_shrinkflation(session, settings())
    assert [row.product_id for row in observations] == ([target] if keep else [])


def test_shrinkflation_ignores_numeric_rounding_noise_and_a_price_that_also_falls(session):
    dia = chain(session, "dia")
    z = zone(session, dia)
    cat = category(session, "shrink_noise", "Harina")
    can = canonical(session, cat, "Harina de trigo", "kg")

    noisy = product(session, dia, can, "noisy", "Harina de trigo 1.5 kg", "1.5", "kg")
    history(
        session,
        noisy,
        z,
        "10.00",
        "6.6667",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, noisy, z, "10.00", "6.6666")

    cheaper = product(session, dia, can, "cheaper", "Harina de trigo 1 kg", "1", "kg")
    history(
        session,
        cheaper,
        z,
        "5.00",
        "5.0000",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, cheaper, z, "2.00", "12.0000")

    assert detect_shrinkflation(session, settings()) == []


# -- promotions ---------------------------------------------------------------------------


def test_promo_anomaly_requires_an_active_product_in_an_applicable_zone(session):
    store = chain(session, "dia")
    first = zone(session, store, "24001", kind="postal_code")
    second = zone(session, store, "24002", kind="postal_code")
    cat = category(session, "promo", "Yogur")
    card = canonical(session, cat, "Yogur", "kg")
    gone = product(session, store, card, "gone", "Yogur", "1", "kg", active=False)
    item = product(session, store, card, "item", "Yogur", "1", "kg")
    for pid in (gone, item):
        offer = web_offer(
            session,
            store,
            pid,
            first,
            promo_price="1",
            reference_price="6",
            first=NOW,
            last=None,
        )
    for zid, available in ((first, False), (second, True)):
        run(
            session,
            "insert into chain_product_zone (chain_product_id, zone_id, is_available) "
            "values (:pid, :zone, :active)",
            pid=item,
            zone=zid,
            active=available,
        )
    assert not detect_promo_anomalies(session, settings(), now=NOW)
    run(
        session,
        "insert into promotion_zone (promotion_id, zone_id) values (:promo, :zone)",
        promo=offer,
        zone=second,
    )
    (obs,) = detect_promo_anomalies(session, settings(), now=NOW)
    assert obs.product_id == item


def test_promo_anomalies_flag_impossible_and_excessive_discounts(session):
    lidl = chain(session, "lidl")
    cat = category(session, "promo", "Yogur")
    can = canonical(session, cat, "Yogur natural", "kg")

    impossible = product(session, lidl, can, "impossible", "Yogur natural pack 4", "1", "kg")
    excessive = product(session, lidl, can, "excessive", "Yogur natural pack 4", "1", "kg")
    normal = product(session, lidl, can, "normal", "Yogur natural pack 4", "1", "kg")
    peer = product(session, lidl, can, "peer", "Yogur natural pack 4", "1", "kg")
    z = zone(session, lidl)
    price(session, peer, z, "3.90", "3.9000")
    # A single tub and a price restored by the calendar cannot set the pack minimum.
    small = product(session, lidl, can, "small", "Yogur 250 g", "0.25", "kg")
    price(session, small, z, "0.90", "3.6000")
    restored = product(session, lidl, can, "restored", "Yogur 1 kg", "1", "kg")
    price(session, restored, z, "1.50")
    run(
        session,
        "update price_current set last_seen_at = :seen where chain_product_id = :pid",
        seen=NOW - timedelta(days=1),
        pid=restored,
    )

    def promotion(product_id: int, promo: str, reference: str) -> None:
        promo_id = scalar(
            session,
            "insert into promotion (chain_id, kind, promo_price, reference_price, source, valid) "
            "values (:chain, 'promo_price', :promo, :reference, 'web', daterange(:day, :day + 1)) "
            "returning id",
            chain=lidl,
            promo=Decimal(promo),
            reference=Decimal(reference),
            day=NOW.date(),
        )
        run(
            session,
            "insert into promotion_target (promotion_id, chain_product_id) "
            "values (:promo, :product)",
            promo=promo_id,
            product=product_id,
        )

    promotion(impossible, "2.49", "2.49")
    promotion(excessive, "1.20", "6.00")
    promotion(normal, "5.00", "6.00")

    observations = detect_promo_anomalies(session, settings(), now=NOW)
    by_product = {observation.product_id: observation for observation in observations}
    assert set(by_product) == {impossible, excessive}

    zero = by_product[impossible]
    assert zero.severity is WatcherSeverity.HIGH
    assert zero.summary == (
        f"Promoción del producto {impossible} en lidl: oferta 2,49 € frente a precio habitual "
        "2,49 € (+0,00 %)."
    )
    assert zero.details["discount_pct"] == "0.00"
    assert zero.delta_pct == Decimal("0.00")

    deep = by_product[excessive]
    assert deep.observed_value == Decimal("1.20")
    assert deep.baseline_value == Decimal("6.00")
    assert deep.delta_pct == Decimal("-80.00")
    assert deep.details["discount_pct"] == "80.00"
    assert deep.details["peer_count"] == 1
    assert deep.details["min_peer_price"] == "3.90"
    assert_decimal_details(deep.details)


# -- ingest drops -------------------------------------------------------------------------


@pytest.mark.parametrize("old_zone", [True, False])
def test_eci_price_and_size_changes_include_older_online_prices(session, old_zone):
    eci = chain(session, "elcorteingles")
    z = zone(session, eci, "24001", kind="postal_code")
    can = canonical(session, category(session, "oil", "Aceite"), "Aceite de girasol", "l")
    start = ECI_ZONE_CHECK_START
    earlier = start - timedelta(days=2) if old_zone else start
    seen = start + timedelta(days=1)
    spike = product(session, eci, can, "spike", "Aceite 1 l", "1", "l", last_seen=seen)
    history(session, spike, z, "2", "2", earlier, seen)
    price(session, spike, z, "4", "4", valid_from=seen)
    shrink = product(session, eci, can, "shrink", "Aceite 0.8 l", "0.8", "l", last_seen=seen)
    history(session, shrink, z, "4", "4", earlier, seen)
    price(session, shrink, z, "4", "5", valid_from=seen)
    run(session, "update price_current set last_seen_at = :seen where zone_id = :z", seen=seen, z=z)
    jumps = detect_price_jumps(session, settings(), now=seen + timedelta(hours=1))
    changes = detect_shrinkflation(session, settings())
    assert [row.product_id for row in jumps] == [spike]
    assert [row.product_id for row in changes] == [shrink]


def test_a_capture_is_seen_in_its_import_even_before_the_worker_started(session):
    eci = chain(session, "elcorteingles")
    z = zone(session, eci)
    before, last = NOW - timedelta(days=1), NOW - timedelta(hours=1)
    older = ingest(session, eci, z, started=before, products_seen=1000)
    latest = ingest(session, eci, z, started=last, products_seen=700)
    shelf = category(session, "oil", "Aceite")
    run(
        session,
        "insert into category_closure (ancestor_id, descendant_id, depth) values (:c, :c, 0)",
        c=shelf,
    )
    oil = canonical(session, shelf, "Aceite de girasol", "l")
    other = canonical(session, category(session, "coffee", "Café"), "Café", "kg")
    # Only the first product is missing. Both imports observed products before loading.
    for sku, card, run_id, at in (
        ("gone", oil, older, before),
        ("listed", oil, latest, last),
        ("coffee", other, latest, last),
    ):
        captured = at - timedelta(minutes=45)
        pid = product(session, eci, card, sku, sku, "1", "ud", last_seen=captured)
        price(session, pid, z, "5", valid_from=captured)
        run(
            session,
            "update price_current set last_seen_at = :at, last_seen_run = :run "
            "where chain_product_id = :p",
            at=captured,
            run=run_id,
            p=pid,
        )
    (drop,) = detect_ingest_drops(session, settings(), now=NOW)
    assert drop.details["removed_products_top_category"] == "Aceite"
    assert Decimal(drop.details["removed_products_top_category_share"]) == 1
    assert drop.details["category_still_listed"] is True


def test_ingest_drop_by_count_reports_the_removed_category(session):
    dia = chain(session, "dia")
    z = zone(session, dia)
    previous_started = NOW - timedelta(hours=2)
    latest_started = NOW - timedelta(hours=1, minutes=10)
    ingest(
        session,
        dia,
        z,
        started=previous_started,
        finished=previous_started + timedelta(minutes=10),
        products_seen=1000,
    )
    ingest(
        session,
        dia,
        z,
        started=latest_started,
        finished=NOW - timedelta(hours=1),
        products_seen=780,
    )

    # a chain that shrank by 10 % stays below the 15 % threshold
    eroski = chain(session, "eroski")
    z_eroski = zone(session, eroski)
    ingest(
        session,
        eroski,
        z_eroski,
        started=previous_started,
        finished=previous_started + timedelta(minutes=10),
        products_seen=1000,
    )
    ingest(
        session,
        eroski,
        z_eroski,
        started=latest_started,
        finished=NOW - timedelta(hours=1),
        products_seen=900,
    )

    perfumery = category(session, "perfumery", "Perfumería")
    other = category(session, "other", "Otros")
    can_perfumery = canonical(session, perfumery, "Colonia", "ud")
    can_other = canonical(session, other, "Jabón", "ud")
    for index in range(19):
        product(
            session,
            dia,
            can_perfumery,
            f"perf-{index}",
            "Colonia 100 ml",
            "1",
            "ud",
            last_seen=NOW - timedelta(minutes=90),
        )
    product(
        session,
        dia,
        can_other,
        "jabon",
        "Jabón 1 ud",
        "1",
        "ud",
        last_seen=NOW - timedelta(minutes=90),
    )

    observations = detect_ingest_drops(session, settings(), now=NOW)
    assert len(observations) == 1
    observation = observations[0]
    assert observation.kind is WatcherObservationKind.INGEST_DROP
    assert observation.chain_code == "dia"
    assert observation.product_id is None
    assert observation.severity is WatcherSeverity.HIGH
    assert observation.observed_value == Decimal(780)
    assert observation.baseline_value == Decimal(1000)
    assert observation.delta_pct == Decimal("-22.00")
    assert observation.summary == (
        "Lectura completa de dia hace 1 h con 780 productos leídos. "
        "Mediana anterior de 1000 (-22,00 %)."
    )
    assert observation.details == {
        "previous_active_products": 1000,
        "current_active_products": 780,
        "last_ingest_status": "succeeded",
        "hours_since_last_ingest": 1,
        "removed_products_top_category": "Perfumería",
        "removed_products_top_category_share": "0.95",
        "category_still_listed": False,
    }
    assert_decimal_details(observation.details)


def test_ingest_drop_by_failure_and_by_staleness(session):
    carrefour = chain(session, "carrefour")
    lidl = chain(session, "lidl")
    z_carrefour = zone(session, carrefour)
    z_lidl = zone(session, lidl)

    previous_started = NOW - timedelta(hours=2)
    ingest(
        session,
        carrefour,
        z_carrefour,
        started=previous_started,
        finished=previous_started + timedelta(minutes=10),
        products_seen=500,
    )
    ingest(
        session,
        carrefour,
        z_carrefour,
        started=NOW - timedelta(hours=1),
        finished=NOW - timedelta(minutes=50),
        products_seen=500,
        status="failed",
    )

    ingest(
        session,
        lidl,
        z_lidl,
        started=NOW - timedelta(hours=60),
        finished=NOW - timedelta(hours=59),
        products_seen=400,
    )
    ingest(
        session,
        lidl,
        z_lidl,
        started=NOW - timedelta(hours=51),
        finished=NOW - timedelta(hours=50),
        products_seen=400,
    )

    observations = detect_ingest_drops(session, settings(), now=NOW)
    by_chain = {observation.chain_code: observation for observation in observations}
    assert set(by_chain) == {"carrefour", "lidl"}

    failed = by_chain["carrefour"]
    assert failed.severity is WatcherSeverity.HIGH
    assert failed.details["last_ingest_status"] == "failed"
    assert failed.details["hours_since_last_ingest"] == 0
    assert "removed_products_top_category" not in failed.details
    assert failed.delta_pct == Decimal("0.00")
    assert failed.summary == (
        "Lectura fallida de carrefour hace menos de una hora con 500 productos leídos."
    )

    stale = by_chain["lidl"]
    assert stale.severity is WatcherSeverity.HIGH
    assert stale.details["hours_since_last_ingest"] == 50
    assert stale.summary == (
        "Lectura completa de lidl hace 50 h con 400 productos leídos. "
        "Mediana anterior de 400 (+0,00 %)."
    )


def test_ingest_baseline_is_the_median_and_ignores_a_tiny_test_run(session):
    dia = chain(session, "dia")
    z = zone(session, dia)
    for hours in (8, 7, 6, 5, 4):
        ingest(
            session,
            dia,
            z,
            started=NOW - timedelta(hours=hours),
            products_seen=1000,
        )
    # A 12-second test run with 43 products sits right before the real ingestion.
    ingest(session, dia, z, started=NOW - timedelta(hours=3), products_seen=43)
    ingest(
        session,
        dia,
        z,
        started=NOW - timedelta(hours=2),
        finished=NOW - timedelta(hours=1),
        products_seen=700,
    )

    observations = detect_ingest_drops(session, settings(), now=NOW)
    assert len(observations) == 1
    observation = observations[0]
    assert observation.severity is WatcherSeverity.HIGH
    assert observation.observed_value == Decimal(700)
    assert observation.baseline_value == Decimal(1000)
    assert observation.delta_pct == Decimal("-30.00")
    assert observation.summary == (
        "Lectura completa de dia hace 1 h con 700 productos leídos. "
        "Mediana anterior de 1000 (-30,00 %)."
    )
    assert observation.details["previous_active_products"] == 1000


# -- collection ---------------------------------------------------------------------------


def test_collect_deduplicates_orders_filters_and_truncates(session):
    ids = _chains(session)
    cat = category(session, "collect", "Despensa")
    can_spike = canonical(session, cat, "Café molido", "kg")
    can_drop = canonical(session, cat, "Café soluble", "kg")

    spike = product(session, ids["dia"], can_spike, "collect-spike", "Café 1 kg", "1", "kg")
    history(
        session,
        spike,
        ids["z_dia"],
        "8.00",
        "8.0000",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, spike, ids["z_dia"], "11.60", "11.6000")

    drop = product(session, ids["carrefour"], can_drop, "collect-drop", "Café 1 kg", "1", "kg")
    history(
        session,
        drop,
        ids["z_carrefour"],
        "2.99",
        "2.9900",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, drop, ids["z_carrefour"], "0.30", "0.3000")

    ingest(
        session,
        ids["dia"],
        ids["z_dia"],
        started=NOW - timedelta(hours=2),
        finished=NOW - timedelta(hours=1, minutes=50),
        products_seen=1000,
    )
    ingest(
        session,
        ids["dia"],
        ids["z_dia"],
        started=NOW - timedelta(hours=1),
        finished=NOW - timedelta(minutes=50),
        products_seen=500,
    )

    observations = collect_watcher_observations(session, settings(), now=NOW)
    keys = [
        (observation.kind.value, observation.chain_id, observation.product_id or 0)
        for observation in observations
    ]
    assert len(keys) == len(set(keys))
    assert observations[0].kind is WatcherObservationKind.INGEST_DROP
    assert observations[0].severity is WatcherSeverity.CRITICAL

    assert [observation.kind for observation in observations] == [
        WatcherObservationKind.INGEST_DROP,
        WatcherObservationKind.PRICE_SPIKE,
        WatcherObservationKind.PRICE_DROP,
    ]
    for previous, current in itertools.pairwise(observations):
        if previous.kind is current.kind and previous.severity is current.severity:
            assert abs(previous.delta_pct or 0) >= abs(current.delta_pct or 0)

    assert len(collect_watcher_observations(session, settings(), limit=2, now=NOW)) == 2

    carrefour = collect_watcher_observations(session, settings(), chain_code="carrefour", now=NOW)
    assert carrefour
    assert {observation.chain_code for observation in carrefour} == {"carrefour"}


def test_collect_orders_market_kinds_before_higher_severity_catalog_outliers(session):
    ids = _chains(session)
    outlier = _unit_group(
        session,
        ids,
        cat_key="order_outlier",
        canonical_name="Aceite de oliva",
        unit="l",
        target_name="Aceite de oliva 1 l",
        target_ppu="10.0000",
        peer_name="Aceite de oliva 1 l",
        peer_ppu="1.0000",
    )
    cat = category(session, "order_spike", "Café")
    can = canonical(session, cat, "Café molido", "kg")
    spike = product(session, ids["dia"], can, "order-spike", "Café 1 kg", "1", "kg")
    history(
        session,
        spike,
        ids["z_dia"],
        "8.00",
        "8.0000",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, spike, ids["z_dia"], "11.60", "11.6000")

    observations = collect_watcher_observations(session, settings(), now=NOW)
    kinds = [observation.kind for observation in observations]
    spike_observation = observations[kinds.index(WatcherObservationKind.PRICE_SPIKE)]
    outlier_observation = observations[kinds.index(WatcherObservationKind.UNIT_PRICE_OUTLIER)]
    assert spike_observation.product_id == spike
    assert outlier_observation.product_id == outlier
    # The catalog outlier is the louder one; the market event still goes first.
    assert _rank(outlier_observation.severity) > _rank(spike_observation.severity)
    assert kinds.index(WatcherObservationKind.PRICE_SPIKE) < kinds.index(
        WatcherObservationKind.UNIT_PRICE_OUTLIER
    )


def test_collect_returns_nothing_for_an_empty_catalog(session):
    assert collect_watcher_observations(session, settings()) == []


# -- review corrections -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("quantity", "packs", "old_price", "old_rate", "new_price", "new_rate", "contents"),
    [
        ("0.9", 1, "4.99", "5.5400", "6.99", "7.7700", None),
        ("1.7988", 1, "1.60", "0.8900", "3.04", "1.6900", None),
        ("0.3", 2, "1.75", "2.9200", "1.02", "1.7000", None),
        ("0.45", 2, "4.99", "5.5444", "6.99", "7.7700", None),
        # A current 900 g pack cannot explain a historical kilo.
        ("0.45", 2, "4.99", "4.9900", "6.99", "7.7700", ("1", "0.8996")),
        # Even a close rate must match exactly at one of the two published precisions.
        ("0.9", 1, "4.99", "5.5400", "6.99", "7.7701", ("0.9007", "0.8996")),
    ],
)
def test_price_jump_omits_content_change_only_when_both_rates_fit_the_pack(
    session, quantity, packs, old_price, old_rate, new_price, new_rate, contents
):
    shop = chain(session, "shop")
    z = zone(session, shop)
    can = canonical(session, category(session, "baking"), "Bizcocho", "kg")
    target = product(session, shop, can, "cake", "Bizcocho", quantity, "kg", pack=packs)
    history(
        session, target, z, old_price, old_rate, NOW - timedelta(days=3), NOW - timedelta(hours=1)
    )
    price(session, target, z, new_price, new_rate)

    (jump,) = detect_price_jumps(session, settings(), now=NOW)
    assert jump.baseline_value == Decimal(old_price)
    assert jump.observed_value == Decimal(new_price)
    if contents is None:
        assert "previous_net_content" not in jump.details
        assert "current_net_content" not in jump.details
    else:
        assert jump.details["previous_net_content"] == contents[0]
        assert jump.details["current_net_content"] == contents[1]
        assert jump.details["base_unit"] == "kg"
    if old_rate == "4.9900":
        (reduction,) = detect_shrinkflation(session, settings())
        assert reduction.product_id == target


def test_price_jump_compares_the_total_content_in_the_same_unit(session):
    chain_id = chain(session, "shop")
    zone_id = zone(session, chain_id)
    can = canonical(session, category(session, "lager"), "Cerveza lager", "l")
    target = product(session, chain_id, can, "a", "Lata de 33 cl x 12", "0.33", "l", pack=12)
    start, end = NOW - timedelta(days=3), NOW - timedelta(hours=1)
    history(session, target, zone_id, "7.75", "1.9571", start, end)
    price(session, target, zone_id, "10.89", "2.7500")

    # The same 3.96 litres can be sold as six bottles or twelve cans.
    for index, (quantity, packs, value) in enumerate(
        (("0.66", 6, "9.00"), ("0.33", 12, "9.35"), ("0.33", 12, "10.00"))
    ):
        other = chain(session, f"same{index}")
        pid = product(session, other, can, "beer", "Cerveza", quantity, "l", pack=packs)
        price(session, pid, zone(session, other), value, str(Decimal(value) / Decimal("3.96")))

    for index, (quantity, packs, unit) in enumerate(
        (("0.33", 1, "l"), ("0.33", 6, "l"), ("3.96", 1, "kg"))
    ):
        other = chain(session, f"different{index}")
        z = zone(session, other)
        pid = product(session, other, can, "beer", "Cerveza", quantity, unit, pack=packs)
        history(session, pid, z, "1.00", "1.0000", start, end)
        price(session, pid, z, "1.20", "1.2000")

    (jump,) = detect_price_jumps(session, settings(), now=NOW)
    assert jump.details["peer_count"] == 3
    assert jump.details["peer_median_price"] == "9.35"
    assert jump.details["peer_chains_checked"] == 3
    assert jump.details["peer_chains_moved"] == 0
    assert jump.details["backing"] == []


def test_a_zone_that_no_longer_sells_the_product_cannot_report_or_back_a_jump(session):
    can = canonical(session, category(session, "water"), "Agua", "l")
    for shop in ("available", "gone"):
        chain_id = chain(session, shop)
        zone_id = zone(session, chain_id)
        pid = product(session, chain_id, can, "water", "Agua 1 l", "1", "l")
        run(
            session,
            "insert into chain_product_zone (chain_product_id, zone_id, is_available) "
            "values (:pid, :zone, :active)",
            pid=pid,
            zone=zone_id,
            active=shop == "available",
        )
        history(
            session,
            pid,
            zone_id,
            "1.00",
            "1.0000",
            NOW - timedelta(days=3),
            NOW - timedelta(hours=1),
        )
        price(session, pid, zone_id, "1.50", "1.5000")

    (jump,) = detect_price_jumps(session, settings(), now=NOW)
    assert jump.chain_code == "available"
    assert jump.details["peer_count"] == 0
    assert jump.details["peer_chains_checked"] == 0
    assert jump.details["backing"] == []


def test_expiring_a_flyer_price_cannot_report_or_back_a_jump_until_seen(session):
    can = canonical(session, category(session, "cheese"), "Queso fresco", "kg")
    targets = []
    for shop in ("seen", "restored"):
        chain_id = chain(session, shop)
        z = zone(session, chain_id)
        pid = product(session, chain_id, can, "roll", "Rulo 150 g", "0.15", "kg")
        history(
            session, pid, z, "1.49", "9.9333", NOW - timedelta(days=3), NOW - timedelta(hours=1)
        )
        price(session, pid, z, "2.29", "15.2667")
        targets.append(pid)

    # The calendar restored a price, but the last sighting is still yesterday's.
    run(
        session,
        "update price_current set last_seen_at = :seen where chain_product_id = :target",
        seen=NOW - timedelta(days=1),
        target=targets[1],
    )
    (jump,) = detect_price_jumps(session, settings(), now=NOW)
    assert jump.product_id == targets[0]
    assert jump.details["peer_count"] == 0
    assert jump.details["peer_chains_checked"] == 0
    assert jump.details["backing"] == []

    run(
        session,
        "update price_current set last_seen_at = :seen where chain_product_id = :target",
        seen=NOW,
        target=targets[1],
    )
    jumps = detect_price_jumps(session, settings(), now=NOW)
    assert {j.product_id for j in jumps} == set(targets)
    assert all(j.details["peer_chains_moved"] == 1 for j in jumps)


def test_price_jump_counts_every_active_peer_even_outside_the_peer_window(session):
    dia = chain(session, "dia")
    carrefour = chain(session, "carrefour")
    lidl = chain(session, "lidl")
    z_dia = zone(session, dia)
    z_carrefour = zone(session, carrefour)
    z_lidl = zone(session, lidl)
    cat = category(session, "jump_all_peers", "Arroz")
    can = canonical(session, cat, "Arroz redondo", "kg")

    target = product(session, dia, can, "target", "Arroz redondo 1 kg", "1", "kg")
    history(
        session,
        target,
        z_dia,
        "8.00",
        "8.0000",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, target, z_dia, "11.60", "11.6000")

    # eight stable peers whose current price predates the seven-day peer window
    old = NOW - timedelta(days=10)
    for index, (chain_id, zone_id) in enumerate(((carrefour, z_carrefour), (lidl, z_lidl)) * 4):
        peer = product(session, chain_id, can, f"stable-{index}", "Arroz redondo 1 kg", "1", "kg")
        price(session, peer, zone_id, "3.00", "3.0000", valid_from=old)

    observations = detect_price_jumps(session, settings(), now=NOW)
    by_product = {observation.product_id: observation for observation in observations}
    assert set(by_product) == {target}
    details = by_product[target].details
    assert details["peer_count"] == 8
    assert details["peer_chains_checked"] == 2
    assert details["peer_chains_moved"] == 0
    assert details["peer_median_price"] == "3.00"
    assert_decimal_details(details)


def test_price_jumps_ignore_inactive_products(session):
    dia = chain(session, "dia")
    z = zone(session, dia)
    cat = category(session, "jump_inactive", "Despensa")
    can = canonical(session, cat, "Café molido", "kg")

    retired = product(session, dia, can, "retired", "Café molido 1 kg", "1", "kg", active=False)
    history(
        session,
        retired,
        z,
        "8.00",
        "8.0000",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, retired, z, "11.60", "11.6000")

    assert detect_price_jumps(session, settings(), now=NOW) == []


def test_drop_from_a_promotion_starting_that_day_has_no_previous_promo(session):
    dia = chain(session, "dia")
    z = zone(session, dia)
    cat = category(session, "jump_promo_day", "Café")
    can = canonical(session, cat, "Café molido", "kg")

    target = product(session, dia, can, "drop", "Café molido 1 kg", "1", "kg")
    history(
        session,
        target,
        z,
        "8.00",
        "8.0000",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, target, z, "0.30", "0.3000")

    # the applied promotion starts the day of the change, so it does not overlap the previous
    # closed-open price period that ended the hour before
    promotion_id = scalar(
        session,
        "insert into promotion (chain_id, kind, promo_price, reference_price, applied_in_price, "
        "source, valid) values (:chain, 'promo_price', 4.00, 9.99, true, 'web', "
        "daterange(:day, :day + 1, '[)')) returning id",
        chain=dia,
        day=NOW.date(),
    )
    run(
        session,
        "insert into promotion_target (promotion_id, canonical_id) values (:promo, :canonical)",
        promo=promotion_id,
        canonical=can,
    )

    observations = detect_price_jumps(session, settings(), now=NOW)
    assert len(observations) == 1
    assert "previous_was_promo" not in observations[0].details


def test_price_jump_needs_a_recent_contiguous_previous_period(session):
    dia = chain(session, "dia")
    z = zone(session, dia)
    cat = category(session, "jump_stale_prev", "Café")
    can = canonical(session, cat, "Café molido", "kg")

    target = product(session, dia, can, "target", "Café molido 1 kg", "1", "kg")
    # the product was out of stock for months: its old price is not "yesterday's"
    history(
        session,
        target,
        z,
        "8.00",
        "8.0000",
        NOW - timedelta(days=120),
        NOW - timedelta(days=90),
    )
    price(session, target, z, "11.60", "11.6000")

    assert detect_price_jumps(session, settings(), now=NOW) == []


def test_flyer_on_a_parent_category_reaches_a_spike_in_a_child_category(session):
    dia = chain(session, "dia")
    z = zone(session, dia)
    parent = scalar(
        session,
        "insert into category (key, name, level) values ('beverages', 'Bebidas', 1) returning id",
    )
    child = scalar(
        session,
        "insert into category (key, name, level, parent_id) "
        "values ('coffee', 'Café', 2, :parent) returning id",
        parent=parent,
    )
    run(
        session,
        "insert into category_closure (ancestor_id, descendant_id, depth) "
        "values (:parent, :parent, 0), (:parent, :child, 1), (:child, :child, 0)",
        parent=parent,
        child=child,
    )
    can = canonical(session, child, "Café molido", "kg")

    target = product(session, dia, can, "target", "Café molido 1 kg", "1", "kg")
    history(
        session,
        target,
        z,
        "8.00",
        "8.0000",
        NOW - timedelta(days=3),
        NOW - timedelta(hours=1),
    )
    price(session, target, z, "11.60", "11.6000")

    flyer = scalar(
        session,
        "insert into promotion (chain_id, kind, percent, source, raw_text, valid) "
        "values (:chain, 'percent_off', 10, 'flyer', 'Folleto: café', "
        "daterange(:day, :day + 1, '[)')) returning id",
        chain=dia,
        day=NOW.date(),
    )
    run(
        session,
        "insert into promotion_target (promotion_id, category_id) values (:promo, :category)",
        promo=flyer,
        category=parent,
    )

    observations = detect_price_jumps(session, settings(), now=NOW)
    assert len(observations) == 1
    assert observations[0].details["flyer_evidence"] == "Folleto: café"


# -- unit price outliers (review corrections) ---------------------------------------------


def test_unit_outlier_ignores_zero_price_per_unit_in_the_group_but_reports_it(session):
    dia = chain(session, "dia")
    carrefour = chain(session, "carrefour")
    lidl = chain(session, "lidl")
    eroski = chain(session, "eroski")
    z_dia = zone(session, dia)
    z_carrefour = zone(session, carrefour)
    z_lidl = zone(session, lidl)
    z_eroski = zone(session, eroski)
    cat = category(session, "unit_zero", "Aceite")
    can = canonical(session, cat, "Aceite de oliva", "l")

    target = product(session, dia, can, "zero", "Aceite de oliva 1 l", "1", "l")
    price(session, target, z_dia, "5.00", "0.0000")
    for code, chain_id, zone_id, ppu in (
        ("peer1", carrefour, z_carrefour, "2.0000"),
        ("peer2", lidl, z_lidl, "4.0000"),
        ("peer3", eroski, z_eroski, "6.0000"),
    ):
        peer = product(session, chain_id, can, code, "Aceite de oliva 1 l", "1", "l")
        price(session, peer, zone_id, ppu, ppu)

    observations = detect_unit_price_outliers(session, settings())
    target_observations = [
        observation for observation in observations if observation.product_id == target
    ]
    assert len(target_observations) == 1
    observation = target_observations[0]
    assert observation.observed_value == Decimal("0.0000")
    assert observation.baseline_value == Decimal("4")
    assert observation.details["peer_count"] == 3
    assert_decimal_details(observation.details)


def test_unit_segment_lexicon_splits_punctuation_and_keeps_small_median_precision(session):
    ids = _chains(session)
    target = _unit_group(
        session,
        ids,
        cat_key="unit_eco_small",
        canonical_name="Aceite de oliva",
        unit="l",
        target_name="Aceite (eco) 1 l",
        target_ppu="0.0500",
        peer_name="Aceite (eco) 1 l",
        peer_ppu="0.0040",
    )

    observations = detect_unit_price_outliers(session, settings())
    target_observations = [
        observation for observation in observations if observation.product_id == target
    ]
    assert len(target_observations) == 1
    details = target_observations[0].details
    assert details["segment_marker"] == "ecológico"
    assert details["segment_median"] == "0.0040"
    assert_decimal_details(details)


# -- promotions (review corrections) ------------------------------------------------------


def test_promo_anomalies_keep_the_most_severe_promotion_per_product(session):
    lidl = chain(session, "lidl")
    cat = category(session, "promo_severity", "Yogur")
    can = canonical(session, cat, "Yogur natural", "kg")
    target = product(session, lidl, can, "target", "Yogur natural pack 4", "1", "kg")

    def add(promo: str, reference: str) -> None:
        promo_id = scalar(
            session,
            "insert into promotion (chain_id, kind, promo_price, reference_price, source, valid) "
            "values (:chain, 'promo_price', :promo, :reference, 'web', "
            "daterange(:day, :day + 1, '[)')) returning id",
            chain=lidl,
            promo=Decimal(promo),
            reference=Decimal(reference),
            day=NOW.date(),
        )
        run(
            session,
            "insert into promotion_target (promotion_id, chain_product_id) "
            "values (:promo, :product)",
            promo=promo_id,
            product=target,
        )

    add("5.00", "6.00")  # normal discount, lower id
    add("2.49", "2.49")  # impossible promotion, higher id

    observations = detect_promo_anomalies(session, settings(), now=NOW)
    assert len(observations) == 1
    observation = observations[0]
    assert observation.product_id == target
    assert observation.observed_value == Decimal("2.49")
    assert observation.baseline_value == Decimal("2.49")
    assert observation.details["discount_pct"] == "0.00"
    assert_decimal_details(observation.details)


# -- ingest drops (review corrections) ----------------------------------------------------


def test_ingest_ignores_a_running_run_when_choosing_the_latest(session):
    dia = chain(session, "dia")
    z = zone(session, dia)
    ingest(
        session,
        dia,
        z,
        started=NOW - timedelta(hours=3),
        finished=NOW - timedelta(hours=2, minutes=50),
        products_seen=1000,
    )
    ingest(
        session,
        dia,
        z,
        started=NOW - timedelta(hours=2),
        finished=NOW - timedelta(hours=1, minutes=50),
        products_seen=900,
    )
    ingest(
        session,
        dia,
        z,
        started=NOW - timedelta(hours=1),
        products_seen=5,
        status="running",
    )

    assert detect_ingest_drops(session, settings(), now=NOW) == []


def test_ingest_reports_a_zone_without_a_previous_succeeded_run(session):
    carrefour = chain(session, "carrefour")
    lidl = chain(session, "lidl")
    z_carrefour = zone(session, carrefour)
    z_lidl = zone(session, lidl)

    ingest(
        session,
        carrefour,
        z_carrefour,
        started=NOW - timedelta(hours=1),
        products_seen=300,
        status="failed",
    )
    ingest(
        session,
        lidl,
        z_lidl,
        started=NOW - timedelta(hours=60),
        finished=NOW - timedelta(hours=59),
        products_seen=400,
    )

    observations = detect_ingest_drops(session, settings(), now=NOW)
    by_chain = {observation.chain_code: observation for observation in observations}
    assert set(by_chain) == {"carrefour", "lidl"}

    failed = by_chain["carrefour"]
    assert failed.observed_value == Decimal(300)
    assert failed.baseline_value is None
    assert failed.delta_pct is None
    assert failed.summary == (
        "Lectura fallida de carrefour hace menos de una hora con 300 productos leídos. "
        "Sin lectura completa anterior."
    )
    assert failed.details == {
        "current_active_products": 300,
        "last_ingest_status": "failed",
        "hours_since_last_ingest": 0,
    }
    assert_decimal_details(failed.details)

    stale = by_chain["lidl"]
    assert stale.summary == (
        "Lectura completa de lidl hace 59 h con 400 productos leídos. "
        "Sin lectura completa anterior."
    )


# -- error propagation --------------------------------------------------------------------


def test_collect_propagates_query_errors():
    class BrokenSession:
        def execute(self, *_args, **_kwargs):
            raise RuntimeError("database unavailable")

    with pytest.raises(RuntimeError):
        collect_watcher_observations(BrokenSession(), settings())


def _earlier(session: Session, target: int, z: int, value: str, days: int) -> None:
    end = NOW - timedelta(days=3)
    history(session, target, z, value, f"{Decimal(value):.4f}", end - timedelta(days=days), end)


def test_a_rise_back_to_its_own_earlier_price_is_no_news(session):
    _dia, z, _can, target = _jump_world(session, previous="1.00", current="2.00")
    _earlier(session, target, z, "1.99", 12)

    stats: dict[str, int] = {}
    assert detect_price_jumps(session, settings(), now=NOW, stats=stats) == []
    assert stats["price_returned"] == 1


def test_a_short_or_only_similar_earlier_price_is_told_as_evidence(session):
    _dia, z, _can, target = _jump_world(session, previous="1.00", current="2.00")
    _earlier(session, target, z, "1.92", 12)

    (observation,) = detect_price_jumps(session, settings(), now=NOW)
    assert observation.details["own_earlier_price"] == "1.92"
    assert observation.details["own_earlier_days"] == 12


def test_a_price_held_one_day_does_not_make_it_the_usual_one(session):
    _dia, z, _can, target = _jump_world(session, previous="1.00", current="2.00")
    _earlier(session, target, z, "2.00", 1)

    (observation,) = detect_price_jumps(session, settings(), now=NOW)
    assert observation.details["own_earlier_days"] == 1


def test_neighbouring_prices_do_not_extend_the_duration_of_the_closest_price(session):
    _dia, z, _can, target = _jump_world(session, previous="1.00", current="2.00")
    end = NOW - timedelta(days=4)
    history(session, target, z, "1.92", "1.9200", end - timedelta(days=2), end)
    _earlier(session, target, z, "2.00", 1)

    (observation,) = detect_price_jumps(session, settings(), now=NOW)

    assert observation.details["own_earlier_price"] == "2.00"
    assert observation.details["own_earlier_days"] == 1
    assert observation.details["backing"] == []


@pytest.mark.parametrize("hours", [60, 72])
def test_a_return_needs_three_full_days_at_the_same_price(session, hours):
    _dia, z, _can, target = _jump_world(session, previous="1.00", current="2.00")
    end = NOW - timedelta(days=3)
    history(session, target, z, "2.00", "2.0000", end - timedelta(hours=hours), end)
    stats: dict[str, int] = {}

    jumps = detect_price_jumps(session, settings(), now=NOW, stats=stats)

    if hours == 72:
        assert not jumps
        assert stats["price_returned"] == 1
    else:
        (jump,) = jumps
        assert jump.details["own_earlier_days"] == 2
        assert stats["price_returned"] == 0
