"""Deterministic SQL detector of the price watcher (ADR 0022, iteration 19 E1a).

The detector reads the catalog and price tables and returns typed `WatcherObservation`s; it
never writes. Each detector is one set-based statement (CTEs, window functions,
`percentile_cont`) over the live catalog, so it scales to the ~96 000 active products without
per-product queries. `details` carry the evidence keys the frozen scenarios in
`backend/tests/agent/watcher_scenarios/` use; amounts are decimal strings, counts are `int`,
flags are `bool` and every missing value is omitted instead of stored as `None`.

The module is read-only: it only calls `session.execute(text(sql), params).mappings()`.
"""

from __future__ import annotations

import hashlib
import json
import re
import statistics
import unicodedata
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.agent.watcher_agent import (
    WatcherObservation,
    WatcherObservationKind,
    WatcherSeverity,
)
from smart_basket.config import Settings, get_settings
from smart_basket.ingestion.carrefour import is_counter_sale
from smart_basket.ingestion.sizes import parse_size, whole_pack_size
from smart_basket.ingestion.verified_sizes import reviewed_input_size
from smart_basket.packet_counts import PACKETS_SQL
from smart_basket.price_quality import OBSERVED_HISTORY_SQL

#: Decimal step of money.
_CENT = Decimal("0.01")
#: Decimal step the implied contents are rounded to before comparing.
_MILLI = Decimal("0.001")

_SEVERITY_ORDER: dict[WatcherSeverity, int] = {
    WatcherSeverity.LOW: 0,
    WatcherSeverity.MEDIUM: 1,
    WatcherSeverity.HIGH: 2,
    WatcherSeverity.CRITICAL: 3,
}

#: One level down, never below the lowest.
_LOWER_SEVERITY: dict[WatcherSeverity, WatcherSeverity] = {
    WatcherSeverity.CRITICAL: WatcherSeverity.HIGH,
    WatcherSeverity.HIGH: WatcherSeverity.MEDIUM,
    WatcherSeverity.MEDIUM: WatcherSeverity.LOW,
    WatcherSeverity.LOW: WatcherSeverity.LOW,
}

#: Collection order by phenomenon: market events go before the bulk catalog outliers.
_KIND_ORDER: dict[WatcherObservationKind, int] = {
    WatcherObservationKind.INGEST_DROP: 0,
    WatcherObservationKind.PROMO_ANOMALY: 1,
    WatcherObservationKind.PRICE_SPIKE: 2,
    WatcherObservationKind.PRICE_DROP: 3,
    WatcherObservationKind.SHRINKFLATION: 4,
    WatcherObservationKind.UNIT_PRICE_OUTLIER: 5,
}

#: Small lexicon of legitimate price segments, checked in this order on the folded name.
_SEGMENT_LEXICON: tuple[tuple[str, frozenset[str]], ...] = (
    ("ecológico", frozenset({"ecologico", "eco", "bio", "organico"})),
    ("ibérico de bellota", frozenset({"bellota"})),
    ("cápsulas", frozenset({"capsula", "capsulas"})),
)
#: A rise back to a price the product held this many days, this near, is no news: an offer
#: nobody announced has ended.
_OWN_PRICE_DAYS = 3
_OWN_PRICE_SLACK = Decimal("0.02")
_BULK_MARKER = "formato 5 kg o más"
_BRAND_MARKER = "misma marca"


# -- public detectors ---------------------------------------------------------------------


def detect_price_jumps(
    session: Session,
    settings: Settings,
    *,
    chain_code: str | None = None,
    now: datetime | None = None,
    stats: dict[str, int] | None = None,
) -> list[WatcherObservation]:
    """Day-over-day spikes and drops per active product, keeping the worst zone of each kind.

    A rise that only returns to the reference price of a web offer whose window applied to the
    previous period and ended before the current one is the end of that offer, not a market
    event: it is not emitted and is counted as `promo_ended` (in `stats` when one is passed).
    Neither is a rise back to a price the product itself already had (`price_returned`).
    Compare prices and corroborating moves only for the same article, unit and total content.
    A regular price restored when an offer expires needs a fresh sighting before it can count.
    """
    now = now or datetime.now(UTC)
    trading_date = now.astimezone(ZoneInfo("Europe/Madrid")).date()
    window_start = now - timedelta(days=settings.watcher_peer_window_days)
    rows = session.execute(
        text(_PRICE_JUMPS_SQL),
        {
            "window_start": window_start,
            "spike_pct": _decimal(settings.watcher_price_spike_pct),
            "drop_pct": _decimal(settings.watcher_price_drop_pct),
            "peer_move_pct": _decimal(settings.watcher_peer_move_pct),
            "now_date": trading_date,
            "chain_code": chain_code,
        },
    ).mappings()
    observations: list[WatcherObservation] = []
    promo_ended = returned = 0
    for row in rows:
        kind = WatcherObservationKind(row["kind"])
        observed = _dec(row["price"])
        baseline = _dec(row["previous_price"])
        if observed is None or baseline is None or baseline <= 0:
            continue
        if kind is WatcherObservationKind.PRICE_SPIKE and bool(row["web_offer_ended"]):
            promo_ended += 1
            continue
        if kind is WatcherObservationKind.PRICE_SPIKE and _was_its_price(row, observed):
            returned += 1
            continue
        delta = _delta_pct(observed, baseline)
        details = _jump_details(row)
        if "flyer_evidence" in details:
            details["observed_on"] = trading_date.isoformat()
        severity = _severity_jump(kind, delta)
        seen_days = details.get("previous_seen_days")
        if isinstance(seen_days, int) and seen_days > 2:
            severity = _lower_severity(severity)
        direction = "Subida" if kind is WatcherObservationKind.PRICE_SPIKE else "Bajada"
        observations.append(
            WatcherObservation(
                kind=kind,
                summary=(
                    f"{direction} de {_fmt_pct(delta)} del producto {row['product_id']} en "
                    f"{row['chain_code']} {_seen_window(row)} "
                    f"({_eur(baseline)} → {_eur(observed)})."
                ),
                chain_code=row["chain_code"],
                severity=severity,
                chain_id=row["chain_id"],
                zone_id=row["zone_id"],
                product_id=row["product_id"],
                canonical_id=row["canonical_id"],
                product_name=row["product_name"],
                canonical_name=row["canonical_name"],
                observed_value=observed,
                baseline_value=baseline,
                delta_pct=delta,
                details=details,
            )
        )
    if stats is not None:
        stats["promo_ended"] = promo_ended
        stats["price_returned"] = returned
    return observations


def detect_unit_price_outliers(
    session: Session,
    settings: Settings,
    *,
    chain_code: str | None = None,
    now: datetime | None = None,
) -> list[WatcherObservation]:
    """Active products priced far from the median of their canonical and base unit."""
    del now
    # The median and the peers span every chain; `chain_code` only filters the reported products.
    rows = list(session.execute(text(_UNIT_OUTLIERS_SQL)).mappings())
    high = _decimal(settings.watcher_unit_outlier_high)
    low = _decimal(settings.watcher_unit_outlier_low)
    groups: dict[tuple[int, str, bool], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[(row["canonical_id"], row["base_unit"], row["packets_only"])].append(dict(row))

    observations: list[WatcherObservation] = []
    for members in groups.values():
        brands = [item["brand_id"] for item in members if item["brand_id"] is not None]
        markers = [_segment_marker(item, members, brands) for item in members]
        for item, marker in zip(members, markers, strict=True):
            if chain_code is not None and item["chain_code"] != chain_code:
                continue
            median = _dec(item["median_ppu"])
            price_per_unit = _dec(item["price_per_unit"])
            if median is None or median <= 0 or price_per_unit is None:
                continue
            ratio = price_per_unit / median
            if low <= ratio <= high:
                continue
            details = _unit_details(item, members, markers, marker)
            if _normal_in_its_segment(price_per_unit, details, low, high):
                continue
            severity = (
                WatcherSeverity.HIGH
                if ratio > Decimal("8") or ratio < Decimal("0.12")
                else WatcherSeverity.MEDIUM
            )
            peer_count = _unit_peer_count(item)
            label = "paquete" if item["packets_only"] else item["base_unit"]
            observations.append(
                WatcherObservation(
                    kind=WatcherObservationKind.UNIT_PRICE_OUTLIER,
                    summary=(
                        f"Precio por {label} del producto {item['product_id']} en "
                        f"{item['chain_code']}: {_unit_eur(price_per_unit)}/{label}, "
                        f"{_ratio(ratio).replace('.', ',')} veces la mediana de su canónico "
                        f"({_unit_eur(median)}/{label}, {peer_count} productos)."
                    ),
                    chain_code=item["chain_code"],
                    severity=severity,
                    chain_id=item["chain_id"],
                    zone_id=item["zone_id"],
                    product_id=item["product_id"],
                    canonical_id=item["canonical_id"],
                    product_name=item["product_name"],
                    canonical_name=item["canonical_name"],
                    observed_value=price_per_unit,
                    baseline_value=median,
                    delta_pct=_delta_pct(price_per_unit, median),
                    details=details,
                )
            )
    return observations


def _matches_rate(amount: Decimal, rate: Decimal, size: Decimal) -> bool:
    """Match printed and recomputed tariffs, including rounded prices for loose goods."""
    if size <= 0 or rate <= 0 or amount <= 0:
        return False
    return rate in (_quantize(amount / size), _quantize(amount / size, Decimal("0.0001")))


def _measurement_basis(row: Mapping[str, Any]) -> dict[str, str]:
    """Recognise incompatible bases without assigning today's unit to an older rate.

    Price history does not identify a unit. Retain the observation for review
    even when its old tariff matches an earlier parser input or a piece count.
    A verified format alone never proves that an earlier package was identical.
    """
    size = _dec(row.get("pack_size"))
    unit = row.get("base_unit")
    if not size or size <= 0 or not unit:
        return {}
    amount, rate = _dec(row["price"]), _dec(row["price_per_unit"])
    old, old_rate = _dec(row["previous_price"]), _dec(row["previous_ppu"])
    if not amount or not rate or not old or not old_rate:
        return {}
    if not _matches_rate(amount, rate, size) and _quantize(rate * size) != amount:
        return {}
    chain, name = row["chain_code"], row["product_name"]
    prior = reviewed_input_size(
        chain,
        row["chain_sku"],
        name,
        row["packaging"],
        (row["base_quantity"], unit, row["pack_count"]),
        row["image_url"],
    )
    if prior:
        qty, before_unit, count = prior
        if qty is None and before_unit is None and count == 1 and old == old_rate:
            return {"measurement_basis": "whole_item"}
        if qty and before_unit and _matches_rate(old, old_rate, qty * count):
            return {"measurement_basis": "reviewed_input", "possible_previous_unit": before_unit}
    pieces = _dec((row.get("measures") or {}).get("ud"))
    if (
        unit in ("kg", "l")
        and pieces
        and pieces > 1
        and pieces == pieces.to_integral_value()
        and _matches_rate(old, old_rate, pieces)
    ):
        return {"measurement_basis": "secondary_count", "possible_previous_unit": "ud"}
    if chain == "alcampo" and unit == "kg" and old == old_rate and is_counter_sale(name):
        return {"measurement_basis": "counter_portion"}
    return {}


def measurement_review_fields(row: Mapping[str, Any], digest: str) -> dict[str, str]:
    """Bind an offline review to one exact pair of tariffs and one shelf presentation.

    The digest identifies a separate journal with the reviewed source material. It is
    supplied by the reviewer, never derived from product text or a model response.
    Re-reading an unchanged price does not create a new interval. Repackaging or a
    correction to either recorded rate does invalidate the review.
    """
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Expected the SHA-256 of the reviewed evidence")
    fields = (
        "chain_id",
        "zone_id",
        "product_id",
        "chain_sku",
        "product_name",
        "packaging",
        "base_quantity",
        "base_unit",
        "pack_count",
        "image_url",
        "measures",
        "previous_history_id",
        "previous_price",
        "previous_ppu",
        "price",
        "price_per_unit",
    )
    values = [row[name] for name in fields]
    values.append(row["valid_from"].astimezone(UTC).isoformat())
    payload = json.dumps(values, sort_keys=True, default=str).encode()
    return {
        "measurement_basis": "archived_inputs",
        "measurement_pair": hashlib.sha256(payload).hexdigest(),
        "measurement_evidence": digest,
    }


def _archived_basis(row: Mapping[str, Any]) -> dict[str, str]:
    """Use only the review on an open data error, for the precise pair it covered."""
    source = row.get("review_evidence")
    if not isinstance(source, str) or not re.fullmatch(r"[a-f0-9]{64}", source):
        return {}
    review = measurement_review_fields(row, source)
    return review if review["measurement_pair"] == row.get("review_pair") else {}


def detect_shrinkflation(
    session: Session,
    settings: Settings,
    *,
    chain_code: str | None = None,
    now: datetime | None = None,
) -> list[WatcherObservation]:
    """Net content that falls while the price does not, from `price / price_per_unit`."""
    del now
    rows = session.execute(
        text(_SHRINKFLATION_SQL),
        {
            "min_drop_pct": _decimal(settings.watcher_shrinkflation_min_drop_pct),
            "chain_code": chain_code,
        },
    ).mappings()
    observations: list[WatcherObservation] = []
    for row in rows:
        previous = _dec(row["previous_net_content"])
        current = _dec(row["current_net_content"])
        if previous is None or current is None or previous <= 0:
            continue
        delta = _delta_pct(current, previous)
        details: dict[str, Any] = {
            "previous_net_content": _content(previous),
            "current_net_content": _content(current),
            "previous_price": _price(row["previous_price"]),
            "current_price": _price(row["price"]),
        }
        title = _title_net_content(row["product_name"], row["base_unit"])
        if title is not None:
            details["title_net_content"] = _content(title)
        if row["base_unit"] is not None:
            details["base_unit"] = row["base_unit"]
        checked = _archived_basis(row)
        details.update(checked or _measurement_basis(row))
        if checked:
            delta = None
            summary = (
                f"Tarifas no comparables en {row['chain_code']} (producto {row['product_id']}). "
                "Las lecturas originales muestran un cambio en el cálculo. "
                f"Precio {_eur(row['previous_price'])} → {_eur(row['price'])}."
            )
        elif details.get("measurement_basis"):
            delta = None
            summary = (
                f"Posible cambio de medida en {row['chain_code']} (producto {row['product_id']}). "
                f"Cantidad actual {_content(row['pack_size'])} {row['base_unit']}. "
                f"Precio {_eur(row['previous_price'])} → {_eur(row['price'])}."
            )
        else:
            summary = (
                f"Contenido neto del producto {row['product_id']} en {row['chain_code']} de "
                f"{_content(previous)} {row['base_unit']} a {_content(current)} "
                f"{row['base_unit']} con precio {_eur(row['previous_price'])} → "
                f"{_eur(row['price'])}."
            )
        observations.append(
            WatcherObservation(
                kind=WatcherObservationKind.SHRINKFLATION,
                summary=summary,
                chain_code=row["chain_code"],
                severity=WatcherSeverity.MEDIUM,
                chain_id=row["chain_id"],
                zone_id=row["zone_id"],
                product_id=row["product_id"],
                canonical_id=row["canonical_id"],
                product_name=row["product_name"],
                canonical_name=row["canonical_name"],
                observed_value=current,
                baseline_value=previous,
                delta_pct=delta,
                details=details,
            )
        )
    return observations


def detect_promo_anomalies(
    session: Session,
    settings: Settings,
    *,
    chain_code: str | None = None,
    now: datetime | None = None,
) -> list[WatcherObservation]:
    """Promotions that are impossible or implausibly deep, valid the day of the sweep."""
    now = now or datetime.now(UTC)
    rows = session.execute(
        text(_PROMO_ANOMALIES_SQL),
        {
            "now_date": now.date(),
            "chain_code": chain_code,
            "max_discount": _decimal(settings.watcher_promo_max_discount_pct),
        },
    ).mappings()
    max_discount = _decimal(settings.watcher_promo_max_discount_pct)
    observations: list[WatcherObservation] = []
    for row in rows:
        promo = _dec(row["promo_price"])
        regular = _dec(row["reference_price"])
        if promo is None or regular is None or regular <= 0:
            continue
        discount = (regular - promo) / regular * 100
        impossible = promo >= regular
        if not impossible and discount <= max_discount:
            continue
        delta = _delta_pct(promo, regular)
        details: dict[str, Any] = {
            "promo_price": _price(promo),
            "regular_price": _price(regular),
            "discount_pct": _ratio(discount),
        }
        if row["peer_count"] is not None:
            details["peer_count"] = int(row["peer_count"])
        if row["min_peer_price"] is not None:
            details["min_peer_price"] = _price(row["min_peer_price"])
        if row["source"] == "flyer":
            evidence = row["raw_text"] or row["source_ref"]
            if evidence:
                details["flyer_evidence"] = str(evidence)
                details["observed_on"] = now.date().isoformat()
        observations.append(
            WatcherObservation(
                kind=WatcherObservationKind.PROMO_ANOMALY,
                summary=(
                    f"Promoción del producto {row['product_id']} en {row['chain_code']}: oferta "
                    f"{_eur(promo)} frente a precio habitual {_eur(regular)} ({_fmt_pct(delta)})."
                ),
                chain_code=row["chain_code"],
                severity=WatcherSeverity.HIGH,
                chain_id=row["chain_id"],
                product_id=row["product_id"],
                canonical_id=row["canonical_id"],
                product_name=row["product_name"],
                canonical_name=row["canonical_name"],
                observed_value=promo,
                baseline_value=regular,
                delta_pct=delta,
                details=details,
            )
        )
    return observations


def detect_ingest_drops(
    session: Session,
    settings: Settings,
    *,
    chain_code: str | None = None,
    now: datetime | None = None,
) -> list[WatcherObservation]:
    """Catalog ingest runs that shrank, failed or went stale, keeping the worst zone per chain."""
    now = now or datetime.now(UTC)
    rows = list(
        session.execute(
            text(_INGEST_DROPS_SQL),
            {
                "now": now,
                "chain_code": chain_code,
            },
        ).mappings()
    )
    max_drop = _decimal(settings.watcher_ingest_drop_pct)
    stale_hours = int(settings.watcher_ingest_stale_hours)

    worst: dict[int, WatcherObservation] = {}
    for row in rows:
        current = int(row["current_active_products"])
        status = str(row["last_ingest_status"])
        hours = int(row["hours_since_last_ingest"])
        # Preserve the trace keys for compatibility. Counts come from ingest_run.products_seen.
        # A failed crawl may read nothing while the prior stock stays available.
        previous_raw = row["previous_active_products"]
        timing = "hace menos de una hora" if hours == 0 else f"hace {hours} h"
        label = {"failed": "fallida", "partial": "parcial", "succeeded": "completa"}.get(
            status, "sin confirmar"
        )
        summary = f"Lectura {label} de {row['chain_code']} {timing} con {current} productos leídos."
        if previous_raw is None:
            failed = status == "failed"
            stale = hours > stale_hours
            if not (failed or stale):
                continue
            severity = WatcherSeverity.CRITICAL if hours > 72 else WatcherSeverity.HIGH
            observation = WatcherObservation(
                kind=WatcherObservationKind.INGEST_DROP,
                summary=f"{summary} Sin lectura completa anterior.",
                chain_code=row["chain_code"],
                severity=severity,
                chain_id=row["chain_id"],
                zone_id=row["zone_id"],
                product_id=None,
                canonical_id=None,
                observed_value=Decimal(current),
                baseline_value=None,
                delta_pct=None,
                details={
                    "current_active_products": current,
                    "last_ingest_status": status,
                    "hours_since_last_ingest": hours,
                },
            )
        else:
            previous = int(_decimal(previous_raw).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            if previous <= 0:
                continue
            change = (Decimal(current) - Decimal(previous)) / Decimal(previous) * 100
            dropped = change < 0 and -change > max_drop
            failed = status == "failed"
            stale = hours > stale_hours
            if not (dropped or failed or stale):
                continue
            severity = (
                WatcherSeverity.CRITICAL
                if (-change > 40 if change < 0 else False) or hours > 72
                else WatcherSeverity.HIGH
            )
            details: dict[str, Any] = {
                "previous_active_products": previous,
                "current_active_products": current,
                "last_ingest_status": status,
                "hours_since_last_ingest": hours,
            }
            if not failed and current < previous and row["removed_category"] is not None:
                details["removed_products_top_category"] = str(row["removed_category"])
                if row["removed_share"] is not None:
                    details["removed_products_top_category_share"] = _ratio(row["removed_share"])
                if row["category_still_listed"] is not None:
                    details["category_still_listed"] = bool(row["category_still_listed"])
            observation = WatcherObservation(
                kind=WatcherObservationKind.INGEST_DROP,
                summary=(
                    summary
                    if failed
                    else f"{summary} Mediana anterior de {previous} ({_fmt_pct(change)})."
                ),
                chain_code=row["chain_code"],
                severity=severity,
                chain_id=row["chain_id"],
                zone_id=row["zone_id"],
                product_id=None,
                canonical_id=None,
                observed_value=Decimal(current),
                baseline_value=Decimal(previous),
                delta_pct=_quantize(change),
                details=details,
            )
        chain_id = int(row["chain_id"])
        current_worst = worst.get(chain_id)
        if current_worst is None or _ingest_rank(observation) > _ingest_rank(current_worst):
            worst[chain_id] = observation
    return list(worst.values())


def collect_watcher_observations(
    session: Session,
    settings: Settings | None = None,
    *,
    chain_code: str | None = None,
    limit: int | None = None,
    now: datetime | None = None,
    stats: dict[str, int] | None = None,
) -> list[WatcherObservation]:
    """All current observations, deduplicated and ordered by kind, then severity and change.

    `limit=None` returns the whole sweep; a limit truncates it to the first `limit` items.
    `now` fixes the instant every detector measures its windows from (the clock by default).
    `stats`, when passed, receives the run counters the detectors produce (`promo_ended`,
    `price_returned`).
    """
    active = settings or get_settings()
    now = now or datetime.now(UTC)
    collected: list[WatcherObservation] = []
    jump_stats: dict[str, int] = {}
    collected.extend(
        detect_price_jumps(session, active, chain_code=chain_code, now=now, stats=jump_stats)
    )
    for detector in (
        detect_unit_price_outliers,
        detect_shrinkflation,
        detect_promo_anomalies,
        detect_ingest_drops,
    ):
        collected.extend(detector(session, active, chain_code=chain_code, now=now))
    if stats is not None:
        stats["promo_ended"] = jump_stats.get("promo_ended", 0)
        stats["price_returned"] = jump_stats.get("price_returned", 0)

    deduped: dict[tuple[str, int, int], WatcherObservation] = {}
    for observation in collected:
        key = (
            observation.kind.value,
            observation.chain_id or 0,
            observation.product_id or 0,
        )
        current = deduped.get(key)
        if current is None or _severity_rank(observation.severity) > _severity_rank(
            current.severity
        ):
            deduped[key] = observation

    ordered = sorted(deduped.values(), key=_observation_order)
    if limit is None:
        return ordered
    return ordered[: max(limit, 0)]


# -- SQL ----------------------------------------------------------------------------------

# A shelf rate in cents and a computed four-decimal rate can describe the same pack.
# Suppress only the apparent content change, never the price jump. A match at just
# one end tells us nothing about the content at the other end.
_BOTH_RATES_FIT_PACK_SQL = """
    pack_size is not null
    and price_per_unit in (round(price / pack_size, 2), round(price / pack_size, 4))
    and previous_ppu in (round(previous_price / pack_size, 2),
                         round(previous_price / pack_size, 4))
"""

_PRICE_JUMPS_SQL = f"""
with cur_all as (
    select pc.chain_product_id as product_id, pc.zone_id, pc.price, pc.price_per_unit,
           pc.valid_from, pc.announced_previous_price
    from price_current pc
    join zone z on z.id = pc.zone_id
    join chain ch on ch.id = z.chain_id
    left join chain_product_zone cpz
      on cpz.chain_product_id = pc.chain_product_id and cpz.zone_id = pc.zone_id
    -- Midnight expiry and flyer rotation can restore a regular price without a store reading.
    where pc.valid_from >= :window_start and pc.last_seen_at >= pc.valid_from
      and cpz.is_available is distinct from false
),
prev_all as (
    select c.product_id, c.zone_id, h.price as previous_price,
           h.price_per_unit as previous_ppu, h.valid_from as previous_from,
           h.valid_to as previous_to, h.run_id as closing_run
    from cur_all c
    cross join lateral (
        select h.price, h.price_per_unit, h.valid_from, h.valid_to, h.run_id
        from price_history h
        where h.chain_product_id = c.product_id
          and h.zone_id = c.zone_id
          and h.valid_from < c.valid_from
          and ({OBSERVED_HISTORY_SQL.format(alias="h")})
          and h.valid_from >= c.valid_from - interval '90 days'
          and h.valid_to >= c.valid_from - interval '2 days'
        order by h.valid_from desc
        limit 1
    ) h
),
moves_all as (
    select c.product_id, c.zone_id, c.price, c.price_per_unit, c.valid_from,
           c.announced_previous_price,
           p.previous_price, p.previous_ppu, p.previous_from, p.previous_to, p.closing_run,
           c.price / nullif(p.previous_price, 0) - 1 as change
    from cur_all c
    join prev_all p on p.product_id = c.product_id and p.zone_id = c.zone_id
    where p.previous_price > 0
),
peer_moves as (
    select cp.canonical_id, cp.chain_id, cp.base_unit,
           {PACKETS_SQL} as packets_only, cp.base_quantity * cp.pack_count as content,
           bool_or(m.change * 100 >= :peer_move_pct) as moved_up,
           bool_or(m.change * 100 <= -:peer_move_pct) as moved_down
    from moves_all m
    join chain_product cp on cp.id = m.product_id and cp.is_active
    where cp.canonical_id is not null and cp.base_quantity > 0
    group by cp.canonical_id, cp.chain_id, cp.base_unit, {PACKETS_SQL},
             cp.base_quantity * cp.pack_count
),
peer_price as (
    select distinct on (cp.canonical_id, cp.id)
           cp.canonical_id, cp.chain_id, cp.id as product_id, cp.base_unit,
           {PACKETS_SQL} as packets_only, cp.base_quantity * cp.pack_count as content, pc.price
    from chain_product cp
    join price_current pc on pc.chain_product_id = cp.id
    left join chain_product_zone cpz
      on cpz.chain_product_id = cp.id and cpz.zone_id = pc.zone_id
    where cp.is_active and cp.canonical_id is not null and cp.base_quantity > 0
      and pc.last_seen_at >= pc.valid_from and cpz.is_available is distinct from false
    order by cp.canonical_id, cp.id, pc.price, pc.zone_id
),
picked as (
    select distinct on (kind, product_id) *
    from (
        select m.*,
               case when m.change * 100 >= :spike_pct then 'price_spike'
                    when m.change * 100 <= -:drop_pct then 'price_drop' end as kind
        from moves_all m
    ) classified
    where kind is not null
    order by kind, product_id, abs(change) desc, zone_id
),
enriched as (
    select p.*, cp.chain_id, c.code as chain_code, cp.name as product_name, cp.brand_id,
           cp.base_unit, {PACKETS_SQL} as packets_only,
           cp.chain_sku, cp.packaging, cp.base_quantity, cp.pack_count, cp.image_url, cp.measures,
           case when cp.base_unit is not null and cp.base_quantity > 0 and cp.pack_count > 0
                then cp.base_quantity * cp.pack_count end as pack_size,
           cp.canonical_id, can.name as canonical_name, can.category_id as canonical_category_id
    from picked p
    join chain_product cp on cp.id = p.product_id and cp.is_active
    join chain c on c.id = cp.chain_id
    left join canonical_product can on can.id = cp.canonical_id
    where (cast(:chain_code as text) is null or c.code = :chain_code)
)
select e.*,
       ({_BOTH_RATES_FIT_PACK_SQL}) as both_rates_fit_pack,
       peers.checked as peer_chains_checked,
       ps.moved as peer_chains_moved,
       peers.peer_count,
       case when peers.peer_count >= 3 then peers.peer_median end as peer_median_price,
       fly.evidence as flyer_evidence,
       promo.regular_price_before_promo,
       coalesce(offer.registered, false) as web_offer_registered,
       coalesce(offer.prices_match, false) as web_offer_prices_match,
       coalesce(offer.ended, false) as web_offer_ended,
       own.earlier_price as own_earlier_price,
       own.earlier_days as own_earlier_days,
       seen.previous_seen_days,
       seen.previous_catalog_date,
       (e.previous_from at time zone 'Europe/Madrid')::date as previous_price_from,
       seen.current_price_from,
       seen.observed_change
from enriched e
left join lateral (
    select case when e.canonical_id is null then null
                else count(*) filter (
                    where pm.chain_id <> e.chain_id
                      and case when e.kind = 'price_spike' then pm.moved_up else pm.moved_down end
                ) end as moved
    from peer_moves pm
    where pm.canonical_id = e.canonical_id
      and pm.base_unit = e.base_unit and pm.content = e.pack_size
      and pm.packets_only = e.packets_only
) ps on true
left join lateral (
    select case when e.canonical_id is null then null else count(*) end as peer_count,
           -- A chain with a stable price is still selling the product.
           case when e.canonical_id is null then null
                else count(distinct pp.chain_id) filter (where pp.chain_id <> e.chain_id)
           end as checked,
           (percentile_cont(0.5) within group (order by pp.price))::numeric as peer_median
    from peer_price pp
    where pp.canonical_id = e.canonical_id and pp.product_id <> e.product_id
      and pp.base_unit = e.base_unit and pp.content = e.pack_size
      and pp.packets_only = e.packets_only
) peers on true
left join lateral (
    select p.raw_text as evidence
    from promotion p
    join promotion_target t on t.promotion_id = p.id
    where p.source = 'flyer' and p.valid @> :now_date and p.chain_id = e.chain_id
      and nullif(trim(p.raw_text), '') is not null
      -- A SKU is not flyer text. A shelf price from a flyer must match the
      -- observed item, date and zone, and must be available without a card.
      and (not p.applied_in_price or (
          t.chain_product_id = e.product_id and not p.requires_loyalty
          and p.promo_price = e.price
          and p.valid @> cast(e.valid_from at time zone 'Europe/Madrid' as date)
          and exists (select 1 from promotion_zone z
                      where z.promotion_id = p.id and z.zone_id = e.zone_id)))
      and (t.chain_product_id = e.product_id
           or t.canonical_id = e.canonical_id
           or (t.category_id is not null and exists (
               select 1 from category_closure cc
               where cc.ancestor_id = t.category_id
                 and cc.descendant_id = e.canonical_category_id))
           or (e.brand_id is not null and t.brand_id = e.brand_id))
    order by p.applied_in_price desc, p.id
    limit 1
) fly on true
left join lateral (
    select p.reference_price as regular_price_before_promo
    from promotion p
    join promotion_target t on t.promotion_id = p.id
    where p.applied_in_price and p.reference_price is not null and p.chain_id = e.chain_id
      -- A campaign can start between two crawls. Overlap alone cannot make the OLD price
      -- a promotional one when the chain gives the discount on a different price.
      and (p.promo_price is null or p.promo_price = e.previous_price)
      and (not exists (select 1 from promotion_zone z where z.promotion_id = p.id)
           or exists (select 1 from promotion_zone z
                      where z.promotion_id = p.id and z.zone_id = e.zone_id))
      and lower(p.valid) < (coalesce(e.previous_to, e.previous_from + interval '1 day')
                            at time zone 'Europe/Madrid')::date
      and (upper_inf(p.valid)
           or upper(p.valid) > (e.previous_from at time zone 'Europe/Madrid')::date)
      and (t.chain_product_id = e.product_id
           or t.canonical_id = e.canonical_id
           or (t.category_id is not null and exists (
               select 1 from category_closure cc
               where cc.ancestor_id = t.category_id
                 and cc.descendant_id = e.canonical_category_id))
           or (e.brand_id is not null and t.brand_id = e.brand_id))
    order by p.id
    limit 1
) promo on true
left join lateral (
    select bool_or(
               ((p.valid @> :now_date
                 or p.valid @> (e.valid_from at time zone 'Europe/Madrid')::date)
                and (p.promo_price is null or p.promo_price = e.price))
               or ((p.promo_price is null or p.promo_price = e.previous_price)
                   and lower(p.valid) < (coalesce(e.previous_to, e.previous_from + interval '1 day')
                                         at time zone 'Europe/Madrid')::date
                   and (upper_inf(p.valid)
                        or upper(p.valid) > (e.previous_from at time zone 'Europe/Madrid')::date))
           ) as registered,
           bool_or(
               e.kind = 'price_drop' and p.kind = 'promo_price'
               and p.valid @> :now_date
               and p.valid @> (e.valid_from at time zone 'Europe/Madrid')::date
               and p.reference_price = e.previous_price and p.promo_price = e.price
           ) as prices_match,
           bool_or(
               (p.promo_price is null or p.promo_price = e.previous_price)
               and not upper_inf(p.valid)
               and upper(p.valid) <= (e.valid_from at time zone 'Europe/Madrid')::date
               and lower(p.valid) < (coalesce(e.previous_to, e.previous_from + interval '1 day')
                                     at time zone 'Europe/Madrid')::date
               and upper(p.valid) > (e.previous_from at time zone 'Europe/Madrid')::date
               and (p.reference_price is null
                    or abs(e.price - p.reference_price) <= 0.01)
           ) as ended
    from promotion p
    join promotion_target t on t.promotion_id = p.id
    join promotion_zone pz on pz.promotion_id = p.id
    where p.applied_in_price and p.source = 'web' and p.chain_id = e.chain_id
      and t.chain_product_id = e.product_id and pz.zone_id = e.zone_id
) offer on true
left join lateral (
    -- Report only time spent at the selected price. Neighbouring prices in the
    -- search band and partial days cannot establish a three-day return.
    select h.price as earlier_price,
           floor(extract(epoch from sum(h.valid_to - h.valid_from)) / 86400)::int as earlier_days
    from price_history h
    where h.chain_product_id = e.product_id and h.zone_id = e.zone_id
      and h.valid_from < e.previous_from
      and ({OBSERVED_HISTORY_SQL.format(alias="h")})
      and h.valid_from >= e.valid_from - interval '90 days'
      and abs(h.price - e.price) <= 0.05 * e.price
    group by h.price
    order by abs(h.price - e.price), max(h.valid_from) desc, h.price
    limit 1
) own on true
left join lateral (
    select (cur.observed_at at time zone 'Europe/Madrid')::date as current_price_from,
           cur.observed_change,
           (prev.started_at at time zone 'Europe/Madrid')::date as previous_catalog_date,
           ((cur.observed_at at time zone 'Europe/Madrid')::date
            - (prev.started_at at time zone 'Europe/Madrid')::date) as previous_seen_days
    from (
        -- The run closing the previous interval observed the change. A guest
        -- capture can predate its import, and even a partial run can observe
        -- this particular product. Expiry can copy the last catalog run id
        -- into history even though that run finished before the price changed.
        select e.valid_from as observed_at, ir.started_at,
               (ir.id = e.closing_run and e.previous_to = e.valid_from) as observed_change
        from ingest_run ir
        where ir.chain_id = e.chain_id
          and ir.zone_id is not distinct from e.zone_id
          and ir.kind = 'catalog'
          and ir.finished_at >= e.valid_from and ir.products_seen > 0
          and (
              (ir.id = e.closing_run and e.previous_to = e.valid_from
               and ir.status in ('succeeded', 'partial'))
              -- Without a closing run, only a crawl covering the change can
              -- anchor it. An older success may have seen the previous price.
              or ((e.closing_run is null or e.previous_to <> e.valid_from)
                  and ir.status = 'succeeded'
                  and e.valid_from between ir.started_at and ir.finished_at)
          )
        order by ir.started_at desc, ir.id desc
        limit 1
    ) cur
    -- A catalog gap informs severity only. A successful crawl need not have
    -- included this SKU, and a first crawl can already confirm the new price.
    left join lateral (
        select ir.started_at
        from ingest_run ir
        where ir.chain_id = e.chain_id
          and ir.zone_id is not distinct from e.zone_id
          and ir.kind = 'catalog' and ir.status = 'succeeded'
          and ir.started_at < least(cur.started_at, cur.observed_at)
        order by ir.started_at desc, ir.id desc
        limit 1
    ) prev on true
) seen on true
order by e.kind, e.product_id
"""

_UNIT_OUTLIERS_SQL = f"""
with current_price as (
    select distinct on (pc.chain_product_id)
           pc.chain_product_id as product_id, pc.zone_id, pc.price, pc.price_per_unit, pc.valid_from
    from price_current pc
    left join chain_product_zone cpz
      on cpz.chain_product_id = pc.chain_product_id and cpz.zone_id = pc.zone_id
    where pc.price_per_unit is not null and pc.last_seen_at >= pc.valid_from
      and cpz.is_available is distinct from false
    order by pc.chain_product_id, pc.valid_from desc, pc.zone_id
),
candidates as (
    select cp.id as product_id, cp.chain_id, c.code as chain_code, cp.canonical_id,
           can.name as canonical_name, cp.base_unit, cp.name as product_name, cp.brand_id,
           b.is_private_label, cp.base_quantity, cp.pack_count, cp.packaging,
           {PACKETS_SQL} as packets_only,
           current_price.zone_id, current_price.price, current_price.price_per_unit
    from chain_product cp
    join canonical_product can on can.id = cp.canonical_id
    join chain c on c.id = cp.chain_id
    join current_price on current_price.product_id = cp.id
    left join brand b on b.id = cp.brand_id
    where cp.is_active and cp.base_unit is not null
),
grouped as (
    select canonical_id, base_unit, packets_only, count(*) as group_size,
           count(distinct chain_id) as group_chains,
           (percentile_cont(0.5) within group (order by price_per_unit))::numeric as median_ppu
    from candidates
    where price_per_unit > 0
    group by canonical_id, base_unit, packets_only
)
select c.*, g.group_size, g.group_chains, g.median_ppu
from candidates c
join grouped g on g.canonical_id = c.canonical_id and g.base_unit = c.base_unit
              and g.packets_only = c.packets_only
where g.group_size >= 3 and g.group_chains >= 2
order by c.canonical_id, c.base_unit, c.product_id
"""

_SHRINKFLATION_SQL = f"""
with cur as (
    select pc.chain_product_id as product_id, pc.zone_id, pc.price, pc.price_per_unit,
           pc.valid_from,
           case when cp.base_unit is not null and cp.base_quantity > 0 and cp.pack_count > 0
                then cp.base_quantity * cp.pack_count end as pack_size
    from price_current pc
    join chain_product cp on cp.id = pc.chain_product_id and cp.is_active
    join chain c on c.id = cp.chain_id
    left join chain_product_zone cpz
      on cpz.chain_product_id = pc.chain_product_id and cpz.zone_id = pc.zone_id
    where pc.price_per_unit > 0 and pc.last_seen_at >= pc.valid_from
      and cpz.is_available is distinct from false
      and (cast(:chain_code as text) is null or c.code = :chain_code)
),
prev as (
    select c.product_id, c.zone_id, h.id as previous_history_id,
           h.price as previous_price, h.price_per_unit as previous_ppu
    from cur c
    cross join lateral (
        select h.id, h.price, h.price_per_unit
        from price_history h
        where h.chain_product_id = c.product_id
          and h.zone_id = c.zone_id
          and h.valid_from < c.valid_from
          and ({OBSERVED_HISTORY_SQL.format(alias="h")})
          and h.valid_from >= c.valid_from - interval '90 days'
          and h.valid_to >= c.valid_from - interval '2 days'
        order by h.valid_from desc
        limit 1
    ) h
),
content as (
    select c.*, p.previous_history_id, p.previous_price, p.previous_ppu,
           round(p.previous_price / nullif(p.previous_ppu, 0), 3) as previous_net_content,
           round(c.price / nullif(c.price_per_unit, 0), 3) as current_net_content
    from cur c
    join prev p on p.product_id = c.product_id and p.zone_id = c.zone_id
    where p.previous_ppu > 0
),
shrinking as (
    select *,
           (current_net_content / nullif(previous_net_content, 0) - 1) * 100 as content_pct
    from content
    where previous_net_content > 0 and current_net_content > 0
      and current_net_content <= previous_net_content * (1 - :min_drop_pct / 100)
      and price >= previous_price
      and not ({_BOTH_RATES_FIT_PACK_SQL})
),
picked as (
    select distinct on (product_id) *
    from shrinking
    order by product_id, content_pct asc, zone_id
)
select p.*, cp.chain_id, c.code as chain_code, cp.name as product_name, cp.base_unit,
       cp.chain_sku, cp.packaging, cp.base_quantity, cp.pack_count, cp.image_url, cp.measures,
       cp.canonical_id, can.name as canonical_name,
       a.evidence_json ->> 'measurement_pair' as review_pair,
       a.evidence_json ->> 'measurement_evidence' as review_evidence
from picked p
join chain_product cp on cp.id = p.product_id
join chain c on c.id = cp.chain_id
left join canonical_product can on can.id = cp.canonical_id
left join price_anomaly a
  on a.anomaly_kind = 'shrinkflation' and a.chain_id = cp.chain_id
 and a.product_id = p.product_id and a.zone_id = p.zone_id
 and a.status = 'open' and a.classification = 'data_error'
 and a.evidence_json ->> 'measurement_basis' = 'archived_inputs'
order by p.product_id
"""

_PROMO_ANOMALIES_SQL = """
with promo as (
    select p.id as promotion_id, p.chain_id, c.code as chain_code, p.promo_price,
           p.reference_price, p.source, p.raw_text, p.source_ref,
           t.chain_product_id as product_id,
           (p.promo_price >= p.reference_price) as impossible,
           (p.reference_price - p.promo_price) / p.reference_price * 100 as discount_pct
    from promotion p
    join chain c on c.id = p.chain_id
    join promotion_target t on t.promotion_id = p.id
    join chain_product target on target.id = t.chain_product_id and target.is_active
    where p.valid @> :now_date
      and p.promo_price is not null and p.reference_price is not null
      -- A live offer may outlast its product or apply only where it was withdrawn.
      -- Keep unscoped offers and zones for which availability is still unknown.
      and (
          not exists (select 1 from promotion_zone z where z.promotion_id = p.id)
          or exists (
              select 1 from promotion_zone z
              left join chain_product_zone stock
                on stock.zone_id = z.zone_id and stock.chain_product_id = target.id
              where z.promotion_id = p.id and stock.is_available is distinct from false
          )
      )
      and p.reference_price > 0
      and t.chain_product_id is not null
      and (cast(:chain_code as text) is null or c.code = :chain_code)
),
anomalous as (
    select *
    from promo
    where impossible or discount_pct > :max_discount
),
picked as (
    select distinct on (product_id) *
    from anomalous
    order by product_id, impossible desc, discount_pct desc, promotion_id
)
select p.*, cp.name as product_name, cp.canonical_id, can.name as canonical_name,
       peers.peer_count, peers.min_peer_price
from picked p
join chain_product cp on cp.id = p.product_id
left join canonical_product can on can.id = cp.canonical_id
left join lateral (
    select case when cp.canonical_id is null then null else count(*) end as peer_count,
           min(pp.price) as min_peer_price
    from (
        select distinct on (pc.chain_product_id) pc.chain_product_id, pc.price
        from price_current pc
        join chain_product other on other.id = pc.chain_product_id and other.is_active
        left join chain_product_zone cpz
          on cpz.chain_product_id = pc.chain_product_id and cpz.zone_id = pc.zone_id
        where other.canonical_id = cp.canonical_id
          and other.base_unit = cp.base_unit and other.base_quantity > 0
          and other.base_quantity * other.pack_count = cp.base_quantity * cp.pack_count
          and pc.chain_product_id <> cp.id and pc.last_seen_at >= pc.valid_from
          and cpz.is_available is distinct from false
        order by pc.chain_product_id, pc.valid_from desc, pc.zone_id
    ) pp
) peers on true
order by p.product_id
"""

_INGEST_DROPS_SQL = """
with latest as (
    select distinct on (ir.chain_id, ir.zone_id)
           ir.id, ir.chain_id, ir.zone_id, ir.started_at, ir.finished_at, ir.status,
           ir.products_seen
    from ingest_run ir
    join chain c on c.id = ir.chain_id
    where ir.kind = 'catalog'
      and ir.status <> 'running'
      and (cast(:chain_code as text) is null or c.code = :chain_code)
    order by ir.chain_id, ir.zone_id, ir.started_at desc, ir.id desc
),
prev as (
    select distinct on (l.chain_id, l.zone_id)
           l.chain_id, l.zone_id, p.id as previous_run, p.started_at as previous_started_at
    from latest l
    join ingest_run p
      on p.chain_id = l.chain_id
     and p.zone_id is not distinct from l.zone_id
     and p.kind = 'catalog' and p.status = 'succeeded'
     and p.started_at < l.started_at
    order by l.chain_id, l.zone_id, p.started_at desc, p.id desc
),
prev_median as (
    select l.chain_id, l.zone_id,
           percentile_cont(0.5) within group (order by p.products_seen)
               as previous_products_seen
    from latest l
    join lateral (
        select p.products_seen
        from ingest_run p
        where p.chain_id = l.chain_id
          and p.zone_id is not distinct from l.zone_id
          and p.kind = 'catalog' and p.status = 'succeeded'
          and p.products_seen > 0
          and p.started_at < l.started_at
        order by p.started_at desc, p.id desc
        limit 5
    ) p on true
    group by l.chain_id, l.zone_id
),
runs as (
    select l.*, c.code as chain_code, l.products_seen as current_active_products,
           l.status as last_ingest_status, p.previous_run, p.previous_started_at,
           m.previous_products_seen as previous_active_products
    from latest l
    left join prev p on p.chain_id = l.chain_id and p.zone_id is not distinct from l.zone_id
    left join prev_median m on m.chain_id = l.chain_id
        and m.zone_id is not distinct from l.zone_id
    join chain c on c.id = l.chain_id
),
removed as (
    select r.chain_id, r.zone_id, cp.id as product_id, can.category_id
    from runs r
    join chain_product cp
      on cp.chain_id = r.chain_id
     and cp.last_seen < r.started_at
    left join price_current pc on pc.chain_product_id = cp.id and pc.zone_id = r.zone_id
    left join canonical_product can on can.id = cp.canonical_id
    -- A capture is dated when it was seen. Its run id still identifies the import.
    where (cp.last_seen >= r.previous_started_at or pc.last_seen_run = r.previous_run)
      and pc.last_seen_run is distinct from r.id
),
cat_counts as (
    select chain_id, zone_id, category_id, count(*) as removed_count,
           sum(count(*)) over (partition by chain_id, zone_id) as removed_total
    from removed
    where category_id is not null
    group by chain_id, zone_id, category_id
),
top as (
    select distinct on (chain_id, zone_id)
           chain_id, zone_id, category_id, removed_count, removed_total
    from cat_counts
    order by chain_id, zone_id, removed_count desc, category_id
)
select r.*, top.category_id as removed_category_id, cat.name as removed_category,
       case when top.removed_total > 0
            then top.removed_count::numeric / top.removed_total end as removed_share,
       case when top.category_id is not null then exists (
           select 1
           from chain_product seen
           join canonical_product seen_can on seen_can.id = seen.canonical_id
           join category_closure cc
             on cc.ancestor_id = top.category_id and cc.descendant_id = seen_can.category_id
           where seen.chain_id = r.chain_id
             and (seen.last_seen >= r.started_at or exists (
                 select 1 from price_current pc
                 where pc.chain_product_id = seen.id and pc.zone_id = r.zone_id
                   and pc.last_seen_run = r.id
             ))
       ) end as category_still_listed,
       floor(extract(epoch from (:now - coalesce(r.finished_at, r.started_at))) / 3600)::int
           as hours_since_last_ingest
from runs r
left join top on top.chain_id = r.chain_id and top.zone_id is not distinct from r.zone_id
left join category cat on cat.id = top.category_id
order by r.chain_id, r.zone_id
"""


# -- row shaping --------------------------------------------------------------------------


def _was_its_price(row: Any, observed: Decimal) -> bool:
    """Whether a rise only takes the product back to the price it already had for days."""
    earlier, days = _dec(row["own_earlier_price"]), row["own_earlier_days"]
    if earlier is None or days is None or int(days) < _OWN_PRICE_DAYS:
        return False
    return abs(observed - earlier) <= _OWN_PRICE_SLACK * earlier


def _jump_details(row: Any) -> dict[str, Any]:
    details: dict[str, Any] = {
        "previous_price": _price(row["previous_price"]),
        "current_price": _price(row["price"]),
    }
    if row["peer_chains_checked"] is not None:
        details["peer_chains_checked"] = int(row["peer_chains_checked"])
    if row["peer_chains_moved"] is not None:
        details["peer_chains_moved"] = int(row["peer_chains_moved"])
    if row["peer_count"] is not None:
        details["peer_count"] = int(row["peer_count"])
    if row["peer_median_price"] is not None:
        details["peer_median_price"] = _price(row["peer_median_price"])
    if row["flyer_evidence"] is not None:
        details["flyer_evidence"] = str(row["flyer_evidence"])
    if row["regular_price_before_promo"] is not None:
        details["previous_was_promo"] = True
        details["regular_price_before_promo"] = _price(row["regular_price_before_promo"])
    if row["own_earlier_price"] is not None:
        details["own_earlier_price"] = _price(row["own_earlier_price"])
        details["own_earlier_days"] = int(row["own_earlier_days"] or 0)
    if row["previous_seen_days"] is not None:
        details["previous_seen_days"] = int(row["previous_seen_days"])
        details["previous_catalog_date"] = row["previous_catalog_date"].isoformat()
    if row["current_price_from"] is not None:
        details["previous_price_from"] = row["previous_price_from"].isoformat()
        details["current_price_from"] = row["current_price_from"].isoformat()
        if row["observed_change"]:
            details["current_price_seen_on"] = row["current_price_from"].isoformat()
    backing: list[str] = []
    if row["peer_chains_moved"] is not None and int(row["peer_chains_moved"]) >= 1:
        backing.append("peer_moved")
    if row["flyer_evidence"] is not None:
        backing.append("flyer")
    if row["web_offer_registered"]:
        backing.append("web_offer")
        if row["web_offer_prices_match"]:
            details["web_offer_prices_match"] = True
    if row["kind"] == "price_drop":
        announced = _dec(row["announced_previous_price"])
        current = _dec(row["price"])
        if announced is not None and current is not None and announced > current:
            backing.append("announced_previous")
    details["backing"] = backing
    previous_content = _implied_content(row["previous_price"], row["previous_ppu"])
    current_content = _implied_content(row["price"], row["price_per_unit"])
    if (
        previous_content is not None
        and current_content is not None
        and not row["both_rates_fit_pack"]
        and _quantize(previous_content, _MILLI) != _quantize(current_content, _MILLI)
    ):
        details["previous_net_content"] = _content(previous_content)
        details["current_net_content"] = _content(current_content)
        details.update(_measurement_basis(row))
        title = _title_net_content(row["product_name"], row["base_unit"])
        if title is not None:
            details["title_net_content"] = _content(title)
        if row["base_unit"] is not None:
            details["base_unit"] = row["base_unit"]
    return details


def _unit_peer_count(item: Mapping[str, Any]) -> int:
    """Other products in the group: the product itself only counts in it when its ppu is > 0."""
    own = _dec(item["price_per_unit"])
    in_group = 1 if own is not None and own > 0 else 0
    return max(int(item["group_size"]) - in_group, 0)


def _unit_details(
    item: dict[str, Any],
    members: list[dict[str, Any]],
    markers: list[str | None],
    marker: str | None,
) -> dict[str, Any]:
    details: dict[str, Any] = {
        "base_unit": item["base_unit"],
        "current_price": _price(item["price"]),
        "peer_count": _unit_peer_count(item),
        "peer_chain_count": int(item["group_chains"]),
    }
    net_content = _net_content(item)
    if net_content is not None:
        details["current_net_content"] = _content(net_content)
    title = _title_net_content(item["product_name"], item["base_unit"])
    if title is not None:
        details["title_net_content"] = _content(title)
    if marker is not None:
        peers = _segment_peers(item, members, markers, marker)
        details["segment_marker"] = marker
        details["segment_peer_count"] = len(peers)
        # Package comparisons require corroboration from two independent chains.
        cross_chain = (
            marker not in {"agua en vidrio", "cepillo dental individual"}
            or len({peer["chain_id"] for peer in peers}) >= 2
        )
        if len(peers) >= 2 and cross_chain:
            prices = [
                price
                for peer in peers
                if (price := _dec(peer["price_per_unit"])) is not None and price > 0
            ]
            if prices:
                median = _median(prices)
                step = Decimal("0.0001") if median < _CENT else _CENT
                details["segment_median"] = _price(median, step)
    return details


def _normal_in_its_segment(
    price_per_unit: Decimal, details: Mapping[str, Any], low: Decimal, high: Decimal
) -> bool:
    """Whether the price is an ordinary one among the products of its own segment.

    An organic oil three times dearer than the median of all oils, and priced like the other
    organic ones, is neither an error nor news: figures settle it and no model is asked. A size
    that contradicts the title is still reported.
    """
    median = _dec(details.get("segment_median"))
    if median is None or median <= 0:
        return False
    title = details.get("title_net_content")
    if title is not None and title != details.get("current_net_content"):
        return False
    return low <= price_per_unit / median <= high


def _segment_peers(
    item: dict[str, Any],
    members: list[dict[str, Any]],
    markers: list[str | None],
    marker: str,
) -> list[dict[str, Any]]:
    peers: list[dict[str, Any]] = []
    for peer, peer_marker in zip(members, markers, strict=True):
        if peer["product_id"] == item["product_id"]:
            continue
        if peer_marker != marker:
            continue
        if marker == _BRAND_MARKER and peer["brand_id"] != item["brand_id"]:
            continue
        if marker == "agua en vidrio" and _net_content(item) != _net_content(peer):
            continue
        peers.append(peer)
    return peers


def _pack_segment(item: dict[str, Any], tokens: set[str]) -> str | None:
    """Compare single brushes with singles and glass mineral water with glass.

    Accept only an internally consistent single pack. For water require an
    independently printed volume in the name or the package declaration.
    """
    unit = item["base_unit"]
    if (
        unit == "l"
        and "agua" in tokens
        and tokens & {"vidrio", "cristal"}
        and "mineral" in _fold(item["canonical_name"] or "")
    ):
        label = "agua en vidrio"
    elif (
        unit == "ud"
        and "cepillo" in tokens
        and "cepillo" in _fold(item["canonical_name"] or "")
        and tokens & {"dental", "dientes"}
        and not tokens & {"pack", "duo", "lote", "recambio", "electrico", "kit"}
    ):
        label = "cepillo dental individual"
    else:
        return None
    if item["pack_count"] != 1 or item["packets_only"]:
        return None
    amount = _net_content(item)
    price, rate = _dec(item["price"]), _dec(item["price_per_unit"])
    if amount is None or amount <= 0 or price is None or rate is None or rate <= 0:
        return None
    if abs(price - amount * rate) > _CENT:
        return None
    sizes = [
        size
        for field in ("product_name", "packaging")
        if (size := _title_net_content(item.get(field), unit)) is not None
    ]
    if any(size != amount for size in sizes):
        return None
    if unit == "l":
        return label if sizes and amount < 5 else None
    return label if amount == 1 else None


def _segment_marker(
    item: dict[str, Any], members: list[dict[str, Any]], brands: list[int]
) -> str | None:
    """The legitimate segment that explains a high unit price, if any, in fixed priority."""
    tokens = set(re.findall(r"[a-z0-9]+", _fold(item["product_name"])))
    for label, keywords in _SEGMENT_LEXICON:
        if tokens & keywords:
            return label
    net_content = _net_content(item)
    if item["base_unit"] in ("kg", "l") and net_content is not None and net_content >= 5:
        return _BULK_MARKER
    brand_id = item["brand_id"]
    if brand_id is not None and not item["is_private_label"] and brands.count(brand_id) >= 2:
        return _BRAND_MARKER
    return _pack_segment(item, tokens)


# -- formatting helpers -------------------------------------------------------------------


def _dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except ArithmeticError, TypeError, ValueError:
        return None


def _decimal(value: Any) -> Decimal:
    return Decimal(str(value))


def _quantize(value: Decimal, step: Decimal = _CENT) -> Decimal:
    return value.quantize(step, rounding=ROUND_HALF_UP)


def _price(value: Any, step: Decimal = _CENT) -> str | None:
    number = _dec(value)
    if number is None:
        return None
    return format(_quantize(number, step), "f")


def _ratio(value: Any) -> str:
    return format(_quantize(_decimal(value), _CENT), "f")


def _content(value: Any) -> str:
    number = _quantize(_decimal(value), Decimal("0.0001"))
    rendered = format(number, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered or "0"


def _eur(value: Any, step: Decimal = _CENT) -> str:
    number = _quantize(_decimal(value), step)
    return format(number, "f").replace(".", ",") + " €"


def _unit_eur(value: Decimal) -> str:
    """Keep sub-cent rates visible when a pack contains hundreds of units."""
    return _eur(value, Decimal("0.0001") if value < _CENT else _CENT)


def _fmt_pct(value: Any) -> str:
    number = _quantize(_decimal(value), _CENT)
    sign = "+" if number >= 0 else "-"
    return f"{sign}{format(abs(number), '.2f').replace('.', ',')} %"


def _delta_pct(observed: Any, baseline: Any) -> Decimal | None:
    observed_number = _dec(observed)
    baseline_number = _dec(baseline)
    if observed_number is None or baseline_number is None or baseline_number == 0:
        return None
    return _quantize((observed_number / baseline_number - 1) * 100)


def _implied_content(price: Any, price_per_unit: Any) -> Decimal | None:
    total = _dec(price)
    unit = _dec(price_per_unit)
    if total is None or unit is None or unit <= 0:
        return None
    return total / unit


def _net_content(item: dict[str, Any]) -> Decimal | None:
    quantity = _dec(item["base_quantity"])
    pack = item["pack_count"]
    if quantity is None or pack is None:
        return None
    return quantity * int(pack)


def _title_net_content(name: str | None, base_unit: str | None) -> Decimal | None:
    if not name or base_unit is None:
        return None
    # Compare independent title evidence with the stored size, including explicit packs.
    parsed = parse_size(name)
    quantity, unit, pack = whole_pack_size(name, parsed) or parsed
    if quantity is None or unit != base_unit:
        return None
    return quantity * pack


def _median(values: list[Decimal]) -> Decimal:
    result = statistics.median(sorted(values))
    return result if isinstance(result, Decimal) else Decimal(str(result))


def _fold(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _severity_rank(severity: WatcherSeverity) -> int:
    return _SEVERITY_ORDER[severity]


def _severity_jump(kind: WatcherObservationKind, delta: Decimal) -> WatcherSeverity:
    if kind is WatcherObservationKind.PRICE_SPIKE:
        return WatcherSeverity.HIGH if delta >= 80 else WatcherSeverity.MEDIUM
    return WatcherSeverity.HIGH if delta <= -70 else WatcherSeverity.LOW


def _lower_severity(severity: WatcherSeverity) -> WatcherSeverity:
    return _LOWER_SEVERITY[severity]


def _seen_window(row: Any) -> str:
    """History retains each price's start, not the last sighting of the old price."""
    current = row["current_price_from"]
    if current is None:
        return "sin intervalo de lectura confirmado"
    previous = row["previous_price_from"]
    change = "observado el" if row["observed_change"] else "registrado desde el"
    return (
        f"con precio anterior registrado desde el {_fmt_date(previous)} "
        f"y nuevo precio {change} {_fmt_date(current)}"
    )


def _fmt_date(value: Any) -> str:
    """A calendar date as `dd/mm/yyyy`; a missing or unparsable value is rendered as is."""
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    try:
        return date.fromisoformat(str(value)[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return str(value)


def _ingest_rank(observation: WatcherObservation) -> tuple[int, Decimal, int]:
    return (
        _severity_rank(observation.severity),
        abs(observation.delta_pct or Decimal(0)),
        observation.zone_id or 0,
    )


def _observation_order(
    observation: WatcherObservation,
) -> tuple[int, int, Decimal, str, int, int]:
    return (
        _KIND_ORDER[observation.kind],
        -_severity_rank(observation.severity),
        -abs(observation.delta_pct or Decimal(0)),
        observation.kind.value,
        observation.chain_id or 0,
        observation.product_id or 0,
    )
