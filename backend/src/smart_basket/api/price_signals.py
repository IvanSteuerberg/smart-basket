"""What the recorded prices say of a product today (FR-43): a drop, a lowest price, an offer.

Everything here was observed: a price is compared only with prices this system read itself, never
with the «before» a chain prints, and a date is shown only when the chain publishes it. A stretch
of the history in which the package had another size is left out. The only thing said of the future
is what happened when earlier offers of the same chain were over (FR-45), with its cases.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.api.unit_price import PACKAGE_QUANTITY_SQL, UNIT_PRICE_SQL
from smart_basket.api.zones import _CHAIN_ZONE_ON_DAY
from smart_basket.forecast.offer_ends import ChainRecord, chain_records
from smart_basket.price_quality import (
    ECI_ZONE_CHECK_START,
    FLYER_REGULAR_PRICE_SQL,
    OBSERVED_HISTORY_SQL,
)

#: A drop is news for this long.
DROP_DAYS = 14
#: A drop counts from this share of the price before, and from this much money.
DROP_RATIO = Decimal("0.95")
DROP_MIN = Decimal("0.10")
#: «The lowest price» needs at least this many days of history to mean something.
LOWEST_DAYS = 21
#: An offer that has not started is announced this many days ahead.
UPCOMING_DAYS = 10
#: A price not read for longer than this says nothing about today.
FRESH_DAYS = 10

_OFFER_ZONE = """
not exists (select 1 from promotion_zone pz where pz.promotion_id = p.id)
or exists (
    select 1 from promotion_zone pz where pz.promotion_id = p.id and pz.zone_id = pc.zone_id
)
"""

# Compare today's and announced prices at the current pack size. Only the
# historical size check needs the original per-unit observations.
_SIGNALS_SQL = (
    _CHAIN_ZONE_ON_DAY
    + f"""
select cp.id, cp.chain_id, pc.price, {UNIT_PRICE_SQL} as unit_price,
       coming.promo_price / {PACKAGE_QUANTITY_SQL} as coming_unit_price,
       (pc.valid_from at time zone 'Europe/Madrid')::date as changed_on,
       h.previous, h.lowest, h.highest,
       (least(h.since, pc.valid_from) at time zone 'Europe/Madrid')::date as since,
       ending.last_day,
       coming.promo_price as coming_price, coming.first_day, coming.coming_last_day,
       coming.requires_loyalty
from chain_product cp
join chain c on c.id = cp.chain_id
join chosen cz on cz.chain_id = cp.chain_id
join shelf_prices pc on pc.chain_product_id = cp.id and pc.zone_id = cz.zone_id
left join lateral (
    select (array_agg(ph.price order by ph.valid_to desc))[1] as previous,
           min(ph.price) as lowest, max(ph.price) as highest, min(ph.valid_from) as since
    from price_history ph
    where ph.chain_product_id = cp.id and ph.zone_id = pc.zone_id
      and not pc.is_reference and pc.last_seen_at >= pc.valid_from
      and ({OBSERVED_HISTORY_SQL.format(alias="ph")})
      and (c.code <> 'elcorteingles' or ph.valid_from >= :eci_start)
      and (ph.price_per_unit is null or pc.price_per_unit is null or ph.price_per_unit = 0
           or pc.price_per_unit = 0
           or abs((ph.price / ph.price_per_unit) / (pc.price / pc.price_per_unit) - 1) < 0.03)
) h on true
left join lateral (
    select max(upper(p.valid) - 1) as last_day
    from promotion_target pt
    join promotion p on p.id = pt.promotion_id
    where pt.chain_product_id = cp.id and p.applied_in_price and p.valid @> :today
      and p.kind = 'promo_price' and upper(p.valid) is not null
      and p.chain_id = cp.chain_id and p.promo_price = pc.price and ({_OFFER_ZONE})
      and ({FLYER_REGULAR_PRICE_SQL}) is not true
) ending on true
left join lateral (
    select p.promo_price, lower(p.valid) as first_day, upper(p.valid) - 1 as coming_last_day,
           p.requires_loyalty
    from promotion_target pt
    join promotion p on p.id = pt.promotion_id
    where pt.chain_product_id = cp.id and p.kind in ('promo_price', 'loyalty_price')
      and p.chain_id = cp.chain_id and ({_OFFER_ZONE})
      and p.promo_price is not null
      and lower(p.valid) > :today and lower(p.valid) <= :horizon
    order by p.promo_price, lower(p.valid)
    limit 1
) coming on true
where cp.is_active and cp.id = any(cast(:ids as bigint[])) and pc.price > 0
  and (c.code <> 'elcorteingles' or pc.last_seen_at >= :eci_start)
  and pc.last_seen_at > cast(:today as date) - :fresh
"""
)


class PriceDrop(BaseModel):
    previous_price: str
    changed_on: date


class UpcomingOffer(BaseModel):
    price: str
    starts_on: date
    ends_on: date | None
    requires_loyalty: bool


class OfferEnds(BaseModel):
    """What the prices of this chain did when their offers were over (decision 0039)."""

    #: Offers compared, the ones still on sale afterwards.
    cases: int
    #: The ones that went up 5 % or more.
    rose: int
    #: Mean change of all the cases, in whole per cent.
    average_change: int
    #: Big campaigns among them, whose prices move together.
    campaigns: int


class PriceSignal(BaseModel):
    """Null parts are things that cannot be said of this product."""

    #: The price went down lately.
    drop: PriceDrop | None = None
    #: The price is the lowest since this day, the first one with a price recorded.
    lowest_since: date | None = None
    #: Last day of the offer the price includes, when the chain publishes it.
    offer_ends_on: date | None = None
    #: With a last day only, and when enough offers of the chain have been seen to end.
    after_offer: OfferEnds | None = None
    #: A cheaper price the chain has announced and that has not started.
    upcoming: UpcomingOffer | None = None


@dataclass(frozen=True, slots=True)
class Reading:
    """A signal with the figures behind it, for ranking."""

    price: Decimal
    unit_price: Decimal | None
    signal: PriceSignal
    previous: Decimal | None
    coming: Decimal | None
    coming_unit_price: Decimal | None

    @property
    def drop_share(self) -> Decimal:
        if self.signal.drop is None or not self.previous:
            return Decimal(0)
        return 1 - self.price / self.previous


def _reading(row: Any, today: date, record: ChainRecord | None) -> Reading:
    price: Decimal = row["price"]
    previous: Decimal | None = row["previous"]
    dropped = (
        previous is not None
        and row["changed_on"] >= today - timedelta(days=DROP_DAYS)
        and price <= previous * DROP_RATIO
        and previous - price >= DROP_MIN
    )
    lowest = (
        row["lowest"] is not None
        and row["since"] <= today - timedelta(days=LOWEST_DAYS)
        and price <= row["lowest"]
        and price <= row["highest"] * DROP_RATIO
    )
    coming: Decimal | None = row["coming_price"]
    if coming is not None and coming > price * DROP_RATIO:
        coming = None
    return Reading(
        price=price,
        unit_price=row["unit_price"],
        previous=previous,
        coming=coming,
        coming_unit_price=row["coming_unit_price"] if coming is not None else None,
        signal=PriceSignal(
            drop=(
                PriceDrop(previous_price=f"{previous:.2f}", changed_on=row["changed_on"])
                if dropped
                else None
            ),
            lowest_since=row["since"] if lowest else None,
            offer_ends_on=row["last_day"],
            after_offer=(
                OfferEnds(
                    cases=record.cases,
                    rose=record.rose,
                    average_change=round(record.average_change * 100),
                    campaigns=record.campaigns,
                )
                if record is not None and row["last_day"] is not None
                else None
            ),
            upcoming=(
                UpcomingOffer(
                    price=f"{coming:.2f}",
                    starts_on=row["first_day"],
                    ends_on=row["coming_last_day"],
                    requires_loyalty=row["requires_loyalty"],
                )
                if coming is not None
                else None
            ),
        ),
    )


def read_signals(session: Session, product_ids: Collection[int], today: date) -> dict[int, Reading]:
    """What can be said today of each product on sale among `product_ids`."""
    if not product_ids:
        return {}
    rows = (
        session.execute(
            text(_SIGNALS_SQL),
            {
                "ids": sorted(set(product_ids)),
                "today": today,
                "horizon": today + timedelta(days=UPCOMING_DAYS),
                "fresh": FRESH_DAYS,
                "eci_start": ECI_ZONE_CHECK_START,
            },
        )
        .mappings()
        .all()
    )
    records = (
        chain_records(session, today) if any(row["last_day"] is not None for row in rows) else {}
    )
    return {row["id"]: _reading(row, today, records.get(row["chain_id"])) for row in rows}
