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
) -> None:
    run(
        session,
        "insert into price_current (chain_product_id, zone_id, price, price_per_unit, "
        "valid_from, last_seen_at) values (:product, :zone, :price, :ppu, :valid_from, :now)",
        product=product_id,
        zone=zone_id,
        price=Decimal(value),
        ppu=Decimal(price_per_unit if price_per_unit is not None else value),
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
    }
    assert spike_observation.details == {
        "previous_price": "8.00",
        "current_price": "11.60",
        "peer_chains_checked": 0,
        "peer_chains_moved": 0,
        "peer_count": 2,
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
    assert_decimal_details(details)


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

    observations = collect_watcher_observations(session, settings())
    keys = [
        (observation.kind.value, observation.chain_id, observation.product_id or 0)
        for observation in observations
    ]
    assert len(keys) == len(set(keys))
    assert observations[0].kind is WatcherObservationKind.INGEST_DROP
    assert observations[0].severity is WatcherSeverity.CRITICAL

    severities = [_rank(observation.severity) for observation in observations]
    assert severities == sorted(severities, reverse=True)
    for previous, current in itertools.pairwise(observations):
        if previous.severity is current.severity:
            assert abs(previous.delta_pct or 0) >= abs(current.delta_pct or 0)

    assert len(collect_watcher_observations(session, settings(), limit=2)) == 2

    carrefour = collect_watcher_observations(session, settings(), chain_code="carrefour")
    assert carrefour
    assert {observation.chain_code for observation in carrefour} == {"carrefour"}


def test_collect_returns_nothing_for_an_empty_catalog(session):
    assert collect_watcher_observations(session, settings()) == []
