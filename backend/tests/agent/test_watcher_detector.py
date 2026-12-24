"""SQL detector of the price watcher (ADR 0022, iteration 19 E1a).

Skipped unless TEST_DATABASE_URL points at a disposable database. Every test runs inside a
transaction that is rolled back, and every world is synthetic: invented chains, products and
prices, never a real collected catalog.
"""

from __future__ import annotations

import itertools
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.agent.watcher_agent import WatcherObservationKind, WatcherSeverity
from smart_basket.agent.watcher_detector import (
    _normal_in_its_segment,
    collect_watcher_observations,
    detect_ingest_drops,
    detect_price_jumps,
    detect_promo_anomalies,
    detect_shrinkflation,
    detect_unit_price_outliers,
)
from smart_basket.config import Settings
from smart_basket.db.migrate import alembic_config

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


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


def zone(session: Session, chain_id: int, code: str = "z") -> int:
    return scalar(
        session,
        "insert into zone (chain_id, kind, code) values (:chain, 'chain', :code) returning id",
        chain=chain_id,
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
        f"Subida de +45,00 % del producto {spike} en dia en un día (8,00 € → 11,60 €)."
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
        f"Bajada de -89,97 % del producto {drop} en dia en un día (2,99 € → 0,30 €)."
    )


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
    z = zone(session, dia)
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
    previous_date = (NOW - timedelta(days=10)).strftime("%d/%m/%Y")
    current_date = (NOW - timedelta(hours=2)).strftime("%d/%m/%Y")
    assert observation.summary == (
        f"Subida de +45,00 % del producto {target} en dia entre el {previous_date} "
        f"y el {current_date} (8,00 € → 11,60 €)."
    )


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
        "Productos activos de dia: 1000 → 780 (-22,00 %); última ingesta succeeded hace 1 h."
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

    stale = by_chain["lidl"]
    assert stale.severity is WatcherSeverity.HIGH
    assert stale.details["hours_since_last_ingest"] == 50
    assert stale.summary == (
        "Productos activos de lidl: 400 → 400 (+0,00 %); última ingesta succeeded hace 50 h."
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
        "Productos activos de dia: 1000 → 700 (-30,00 %); última ingesta succeeded hace 1 h."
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
        "Productos activos de carrefour: 300 (sin ingesta previa correcta); "
        "última ingesta failed hace 0 h."
    )
    assert failed.details == {
        "current_active_products": 300,
        "last_ingest_status": "failed",
        "hours_since_last_ingest": 0,
    }
    assert_decimal_details(failed.details)

    stale = by_chain["lidl"]
    assert stale.summary == (
        "Productos activos de lidl: 400 (sin ingesta previa correcta); "
        "última ingesta succeeded hace 59 h."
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
