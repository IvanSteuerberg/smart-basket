"""What a price does when its offer is over (FR-45, decision 0039).

Some chains publish the last day of their offers. Every offer that is on with such a day is written
down once, with its price, and compared with the first price read after that day. The share of the
offers of a chain that went up is the only thing the app says of the next ones: there is no model,
and nothing is said of a chain with few cases.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.price_quality import ECI_ZONE_CHECK_START

#: A price that moves less than this did not really change.
CHANGE = Decimal("0.05")
#: An offer is compared with a price read within these days of its end, or not at all.
CHECK_DAYS = 10
#: Offers that last longer than this are everyday prices with a date on them.
HORIZON_DAYS = 45
#: A chain is spoken of from this many compared offers and this share of rises.
MIN_CASES = 50
MIN_SHARE = Decimal("0.60")
#: The offers that end on one day are one campaign from this size, and none may contradict the rest.
CAMPAIGN_CASES = 30
MIN_CAMPAIGN_SHARE = Decimal("0.50")

# `upper(valid)` in the future was published by the chain: an offer that just disappears is closed
# the day before the crawl that misses it, which is always a past day.
_OPEN_SQL = """
insert into offer_end_forecast
    (chain_product_id, zone_id, ends_on, made_on, price, price_per_unit, expected_share)
select cp.id, pc.zone_id, max(upper(p.valid) - 1), :today, pc.price, pc.price_per_unit,
       cast(cast(:shares as jsonb) ->> cp.chain_id::text as numeric)
from promotion p
join promotion_target pt on pt.promotion_id = p.id
join chain_product cp on cp.id = pt.chain_product_id and cp.is_active and cp.chain_id = p.chain_id
join chain c on c.id = cp.chain_id
join price_current pc on pc.chain_product_id = cp.id and pc.price > 0
where p.applied_in_price and p.kind = 'promo_price' and p.source = 'web'
  and p.valid @> cast(:today as date) and upper(p.valid) is not null
  and pc.price = p.promo_price and pc.last_seen_at >= pc.valid_from
  and (not exists (select 1 from promotion_zone z where z.promotion_id = p.id)
       or exists (select 1 from promotion_zone z
                  where z.promotion_id = p.id and z.zone_id = pc.zone_id))
  and (c.code <> 'elcorteingles' or pc.last_seen_at >= :eci_start)
  and (pc.last_seen_at at time zone 'Europe/Madrid')::date = :today
group by cp.id, pc.zone_id, pc.price, pc.price_per_unit
having max(upper(p.valid) - 1) <= cast(:today as date) + :horizon
on conflict (chain_product_id, zone_id, ends_on) do nothing
"""

# The first crawl of the chain in the zone after the last day, that brought products. A partial
# one that did not reach the product says nothing of it and only counts while it is the last one,
# because from the next one on there is no telling which of the two read the product.
_CHECK_SQL = """
with crawl as (
    select r.*, lead(r.id) over (partition by r.chain_id, r.zone_id order by r.started_at) as next
    from ingest_run r
    where r.kind = 'catalog' and r.products_seen > 0
      and r.status in ('succeeded', 'partial') and r.finished_at is not null
      and (r.started_at at time zone 'Europe/Madrid')::date <= :today
), due as (
    select f.id, f.chain_product_id, f.zone_id, f.price, f.price_per_unit, f.ends_on,
           run.id as run_id, run.started_at, run.finished_at, run.status
    from offer_end_forecast f
    join chain_product cp on cp.id = f.chain_product_id
    left join lateral (
        select r.id, r.started_at, r.finished_at, r.status
        from crawl r
        where r.chain_id = cp.chain_id and r.zone_id = f.zone_id
          and (r.status = 'succeeded' or r.next is null)
          and (r.started_at at time zone 'Europe/Madrid')::date > f.ends_on
        order by r.started_at
        limit 1
    ) run on true
    where f.outcome is null and f.ends_on < :today
), read as (
    select due.*, coalesce(old.price, now_.price) as later,
           coalesce(old.price_per_unit, now_.price_per_unit) as later_unit,
           (due.started_at at time zone 'Europe/Madrid')::date as read_on,
           -- A validated guest capture predates the worker that imported it.
           old.price is not null or now_.last_seen_run = due.run_id
               or now_.last_seen_at >= due.started_at as seen
    from due
    left join price_current now_ on now_.chain_product_id = due.chain_product_id
         and now_.zone_id = due.zone_id
    left join lateral (
        select h.price, h.price_per_unit from price_history h
        where h.chain_product_id = due.chain_product_id and h.zone_id = due.zone_id
          and h.valid_from <= due.finished_at and h.valid_to > due.finished_at
        order by h.valid_from desc
        limit 1
    ) old on true
), judged as (
    select id, later, read_on,
        case
            when read_on is null and ends_on + cast(:check_days as int) < :today then 'unread'
            when read_on is null then null
            when read_on > ends_on + cast(:check_days as int) then 'unread'
            when not coalesce(seen, false) and status = 'partial' then
                case when ends_on + cast(:check_days as int) < :today then 'unread' end
            when not coalesce(seen, false) then 'gone'
            when price_per_unit > 0 and later_unit > 0
                 and abs((later / later_unit) / (price / price_per_unit) - 1) >= 0.03 then 'gone'
            when later >= price * (1 + :change) then 'rose'
            when later <= price * (1 - :change) then 'fell'
            else 'same'
        end as outcome
    from read
)
update offer_end_forecast f
set outcome = j.outcome, checked_on = coalesce(j.read_on, :today),
    later_price = case when j.outcome in ('rose', 'same', 'fell') then j.later end
from judged j
where j.id = f.id and j.outcome is not null
"""

# Offers that ended before this table existed. An end that is the day before a crawl may have been
# set by that crawl when it missed the offer, so it proves nothing and is left out.
_BACKFILL_SQL = """
insert into offer_end_forecast
    (chain_product_id, zone_id, ends_on, made_on, price, price_per_unit, backfilled)
select distinct on (cp.id, pc.zone_id, upper(p.valid) - 1)
       cp.id, pc.zone_id, upper(p.valid) - 1, (p.created_at at time zone 'Europe/Madrid')::date,
       coalesce(h.price, pc.price), coalesce(h.price_per_unit, pc.price_per_unit), true
from promotion p
join promotion_target pt on pt.promotion_id = p.id
join chain_product cp on cp.id = pt.chain_product_id
join chain c on c.id = cp.chain_id
join price_current pc on pc.chain_product_id = cp.id
left join lateral (
    select ph.price, ph.price_per_unit from price_history ph
    where ph.chain_product_id = cp.id and ph.zone_id = pc.zone_id
      and ph.valid_from <= p.created_at + interval '1 hour'
      and ph.valid_to > p.created_at + interval '1 hour'
    order by ph.valid_from desc
    limit 1
) h on true
where p.applied_in_price and p.kind = 'promo_price' and p.source = 'web'
  and (c.code <> 'elcorteingles' or p.created_at >= :eci_start)
  and upper(p.valid) <= :today
  and (p.created_at at time zone 'Europe/Madrid')::date <= upper(p.valid) - 1
  and (h.price is not null or pc.valid_from <= p.created_at + interval '1 hour')
  and coalesce(h.price, pc.price) > 0
  and p.chain_id = cp.chain_id and p.promo_price = coalesce(h.price, pc.price)
  and (not exists (select 1 from promotion_zone z where z.promotion_id = p.id)
       or exists (select 1 from promotion_zone z
                  where z.promotion_id = p.id and z.zone_id = pc.zone_id))
  and not exists (
      select 1 from ingest_run r
      where r.chain_id = cp.chain_id and r.kind = 'catalog'
        and (r.started_at at time zone 'Europe/Madrid')::date = upper(p.valid)
  )
order by cp.id, pc.zone_id, upper(p.valid) - 1, p.created_at
on conflict (chain_product_id, zone_id, ends_on) do nothing
"""

_CASES_SQL = """
select cp.chain_id, f.ends_on, count(*) as cases,
       count(*) filter (where f.outcome = 'rose') as rose,
       sum(f.later_price / f.price - 1) as change
from offer_end_forecast f
join chain_product cp on cp.id = f.chain_product_id
join chain c on c.id = cp.chain_id
where f.outcome in ('rose', 'same', 'fell') and f.checked_on <= :today
  and (c.code <> 'elcorteingles' or
       f.made_on >= (cast(:eci_start as timestamptz) at time zone 'Europe/Madrid')::date)
group by cp.chain_id, f.ends_on
"""


@dataclass(frozen=True, slots=True)
class ChainRecord:
    """What happened to the prices of a chain when their offers were over."""

    cases: int
    rose: int
    #: Days on which many of its offers ended: the prices of one campaign move together, so
    #: this, and not the cases, says how much the share can be trusted.
    campaigns: int
    #: Mean change of all the cases, the ones that did not go up included.
    average_change: Decimal

    @property
    def share(self) -> Decimal:
        return Decimal(self.rose) / self.cases


def chain_records(session: Session, today: date) -> dict[int, ChainRecord]:
    """The record of each chain by `chain_id`, only when it is enough to speak of it."""
    campaigns: dict[int, list[tuple[int, int, Decimal]]] = defaultdict(list)
    params = {"today": today, "eci_start": ECI_ZONE_CHECK_START}
    for row in session.execute(text(_CASES_SQL), params):
        campaigns[row.chain_id].append((row.cases, row.rose, row.change))
    records: dict[int, ChainRecord] = {}
    for chain_id, ends in campaigns.items():
        cases = sum(n for n, _, _ in ends)
        record = ChainRecord(
            cases=cases,
            rose=sum(rose for _, rose, _ in ends),
            campaigns=max(1, sum(n >= CAMPAIGN_CASES for n, _, _ in ends)),
            average_change=sum((change for _, _, change in ends), Decimal(0)) / cases,
        )
        steady = all(
            Decimal(rose) / n >= MIN_CAMPAIGN_SHARE for n, rose, _ in ends if n >= CAMPAIGN_CASES
        )
        if cases >= MIN_CASES and record.share >= MIN_SHARE and steady:
            records[chain_id] = record
    return records


@dataclass(frozen=True, slots=True)
class ForecastSummary:
    checked: int
    recorded: int

    def message(self) -> str:
        return f"{self.checked} offers compared after their end, {self.recorded} written down"


def check(session: Session, today: date) -> int:
    """Fill in the offers that are over with the first price read since."""
    result = session.execute(
        text(_CHECK_SQL), {"today": today, "check_days": CHECK_DAYS, "change": CHANGE}
    )
    return int(result.rowcount or 0)


def record(session: Session, today: date) -> int:
    """Write down the offers that are on, read today and with a published last day."""
    shares = {str(k): float(round(v.share, 3)) for k, v in chain_records(session, today).items()}
    result = session.execute(
        text(_OPEN_SQL),
        {
            "today": today,
            "horizon": HORIZON_DAYS,
            "shares": json.dumps(shares),
            "eci_start": ECI_ZONE_CHECK_START,
        },
    )
    return int(result.rowcount or 0)


def backfill(session: Session, today: date) -> int:
    """Add the offers that ended before the table existed, and compare them."""
    params = {"today": today, "eci_start": ECI_ZONE_CHECK_START}
    result = session.execute(text(_BACKFILL_SQL), params)
    check(session, today)
    return int(result.rowcount or 0)


def refresh(session: Session, today: date) -> ForecastSummary:
    """The daily step: first what is over, so that today's forecasts already count it."""
    checked = check(session, today)
    return ForecastSummary(checked=checked, recorded=record(session, today))
