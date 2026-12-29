"""Refresh the BI fact tables and check them against the transactional schema (FR-29, FR-31..35).

Every `refresh_*` function deletes the facts of the date range and recomputes them inside the
caller's transaction, so running a range twice leaves exactly the same rows (idempotent and
atomic). The SQL is explicit, in the style of `smart_basket.bi.dimensions`. Money stays in
`Decimal`; day boundaries are those of `Europe/Madrid`.
"""

from __future__ import annotations

import logging
import re
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.bi.dimensions import seed_reference_baskets, sync_dimensions
from smart_basket.bi.models import BIValidationIssue, FactsReport, RefreshReport
from smart_basket.brands import brands_for
from smart_basket.preprocessor.text import words

log = logging.getLogger(__name__)

TIMEZONE = "Europe/Madrid"
DEFAULT_DAYS = 3

#: A date_key is the day as yyyymmdd.
_DATE_KEY = "to_char(({column} at time zone 'Europe/Madrid')::date, 'YYYYMMDD')::integer"


def date_key(day: date) -> int:
    return day.year * 10000 + day.month * 100 + day.day


def _range_params(start_date: date, end_date: date) -> dict[str, object]:
    if end_date < start_date:
        raise ValueError(f"end date {end_date} is before start date {start_date}")
    return {
        "start_date": start_date,
        "end_date": end_date,
        "start_key": date_key(start_date),
        "end_key": date_key(end_date),
    }


def today_madrid(session: Session) -> date:
    return session.execute(text(f"select (now() at time zone '{TIMEZONE}')::date")).scalar_one()


def ensure_dates(session: Session, start_date: date, end_date: date) -> None:
    """Make sure `bi.dim_date` covers the range (the migration fills 2025-2030)."""
    session.execute(
        text("select bi.fill_dim_date(:start_date, :end_date)"),
        {"start_date": start_date, "end_date": end_date},
    )


# -- brand type of products without brand_id ----------------------------------------------------


def _alternation(terms: set[tuple[str, ...]]) -> re.Pattern[str] | None:
    """One compiled regex matching any term as whole tokens of a space-joined token string."""
    cleaned = sorted({" ".join(term) for term in terms if term}, key=lambda t: (-len(t), t))
    if not cleaned:
        return None
    body = "|".join(re.escape(term) for term in cleaned)
    return re.compile(rf"(?:^| )(?:{body})(?: |$)")


def classify_brand_types(session: Session) -> dict[int, str]:
    """`private_label` / `manufacturer` / `unknown` for chain products without `brand_id`.

    The live catalog leaves `chain_product.brand_id` empty and the brand is deduced from the
    folded name: a private label of the product's chain wins, any other known brand (or alias)
    is a manufacturer, no match is `unknown`. One regex per chain and one global regex keep it
    linear in the number of products.
    """
    private_by_chain = {
        chain_id: _alternation(set(labels))
        for chain_id, labels in brands_for(session).private_label_terms().items()
    }
    brand_terms: set[tuple[str, ...]] = set()
    columns = set(
        session.execute(
            text(
                "select column_name from information_schema.columns "
                "where table_schema = 'public' and table_name = 'brand'"
            )
        ).scalars()
    )
    alias = "aliases" if "aliases" in columns else "null::text[] as aliases"
    match = "match_name" if "match_name" in columns else "true as match_name"
    for row in session.execute(text(f"select name, {alias}, {match} from brand")).mappings():
        if row["match_name"]:
            brand_terms.add(words(row["name"]))
        for value in row["aliases"] or ():
            brand_terms.add(words(value))
    known = _alternation(brand_terms)

    types: dict[int, str] = {}
    products = session.execute(
        text("select id, chain_id, name from chain_product where brand_id is null")
    ).all()
    for product_id, chain_id, name in products:
        haystack = " ".join(words(name))
        private = private_by_chain.get(chain_id)
        if private is not None and private.search(haystack):
            types[product_id] = "private_label"
        elif known is not None and known.search(haystack):
            types[product_id] = "manufacturer"
        else:
            types[product_id] = "unknown"
    return types


def _load_brand_types(session: Session) -> None:
    """Fill the session temp table `_bi_brand_types` with the inferred brand types."""
    session.execute(
        text(
            "create temp table if not exists _bi_brand_types ("
            "chain_product_id bigint primary key, brand_type text not null)"
        )
    )
    session.execute(text("truncate _bi_brand_types"))
    types = classify_brand_types(session)
    if not types:
        return
    session.execute(
        text(
            "insert into _bi_brand_types (chain_product_id, brand_type) "
            "select * from unnest(cast(:pids as bigint[]), cast(:types as text[]))"
        ),
        {"pids": list(types), "types": list(types.values())},
    )


# -- promotions resolved to chain products -------------------------------------------------------

#: Estimated discount in percent of the base price, NULL when it cannot be computed.
_DEPTH = """
case p.kind
    when 'percent_off' then p.percent
    when 'coupon' then p.percent
    when 'second_unit' then p.percent / coalesce(p.buy_n, 2)
    when 'nxm' then (p.buy_n - p.pay_m)::numeric / p.buy_n * 100
    when 'promo_price' then
        case when p.reference_price > 0
             then (p.reference_price - p.promo_price) / p.reference_price * 100 end
    when 'loyalty_price' then
        case when p.reference_price > 0
             then (p.reference_price - p.promo_price) / p.reference_price * 100 end
end
"""

#: CTEs `pt` (promotion x day x target) and `pp` (promotion x day x chain product reached).
_PROMOTION_PAIRS = f"""
pt as (
    select d.date_key, p.id as promotion_id, p.kind, p.requires_loyalty, p.chain_id,
           least(100, greatest(0, {_DEPTH})) as depth,
           t.chain_product_id, t.canonical_id, t.category_id, t.brand_id
    from bi.dim_date d
    join public.promotion p on p.valid @> d.date
    join public.promotion_target t on t.promotion_id = p.id
    where d.date between :start_date and :end_date
),
pp as (
    select distinct date_key, promotion_id, kind, requires_loyalty, depth, chain_product_id
    from (
        select pt.date_key, pt.promotion_id, pt.kind, pt.requires_loyalty, pt.depth,
               pt.chain_product_id
        from pt
        where pt.chain_product_id is not null
        union all
        select pt.date_key, pt.promotion_id, pt.kind, pt.requires_loyalty, pt.depth, cp.id
        from pt
        join public.chain_product cp
            on cp.canonical_id = pt.canonical_id and cp.chain_id = pt.chain_id
        where pt.canonical_id is not null
        union all
        select pt.date_key, pt.promotion_id, pt.kind, pt.requires_loyalty, pt.depth, cp.id
        from pt
        join public.chain_product cp
            on cp.brand_id = pt.brand_id and cp.chain_id = pt.chain_id
        where pt.brand_id is not null
        union all
        select pt.date_key, pt.promotion_id, pt.kind, pt.requires_loyalty, pt.depth, cp.id
        from pt
        join public.category_closure cc on cc.ancestor_id = pt.category_id
        join public.canonical_product c on c.category_id = cc.descendant_id
        join public.chain_product cp on cp.canonical_id = c.id and cp.chain_id = pt.chain_id
        where pt.category_id is not null
    ) reached
)
"""


# -- fact_price_category_daily -----------------------------------------------------------------

_PRICE_CATEGORY = f"""
with {_PROMOTION_PAIRS},
promoted as (select distinct date_key, chain_product_id from pp)
insert into bi.fact_price_category_daily
    (date_key, category_key, chain_key, brand_type, zone_key, base_unit,
     mean_price_per_unit, median_price_per_unit, min_price_per_unit, max_price_per_unit,
     products, products_on_promotion)
select v.date_key, dcat.category_key, dch.chain_key,
       case when cp.brand_id is not null
            then case when b.is_private_label then 'private_label' else 'manufacturer' end
            else coalesce(bt.brand_type, 'unknown') end as brand_type,
       dz.zone_key, cp.base_unit,
       round(avg(v.price_per_unit), 4),
       round((percentile_cont(0.5) within group (order by v.price_per_unit))::numeric, 4),
       min(v.price_per_unit), max(v.price_per_unit),
       count(*), count(pr.chain_product_id)
from bi.v_price_asof v
join public.chain_product cp on cp.id = v.chain_product_id
join public.canonical_product c on c.id = v.canonical_id
join bi.dim_category dcat on dcat.category_id = c.category_id
join bi.dim_chain dch on dch.chain_id = cp.chain_id
join bi.dim_zone dz on dz.zone_id = v.zone_id
left join public.brand b on b.id = cp.brand_id
left join _bi_brand_types bt on bt.chain_product_id = cp.id
left join promoted pr on pr.date_key = v.date_key and pr.chain_product_id = v.chain_product_id
where v.date between :start_date and :end_date
  and v.price_per_unit is not null and cp.base_unit is not null
group by v.date_key, dcat.category_key, dch.chain_key, 4, dz.zone_key, cp.base_unit
"""


def refresh_price_category_daily(session: Session, start_date: date, end_date: date) -> int:
    """Price per base unit by category, chain, brand type and zone (FR-31, FR-32)."""
    params = _range_params(start_date, end_date)
    session.execute(
        text(
            "delete from bi.fact_price_category_daily "
            "where date_key between :start_key and :end_key"
        ),
        params,
    )
    _load_brand_types(session)
    return session.execute(text(_PRICE_CATEGORY), params).rowcount


# -- fact_price_index_daily --------------------------------------------------------------------

_PRICE_INDEX = """
with items as (
    select rb.id as basket_id, rbi.canonical_id, rbi.quantity,
           count(*) over (partition by rb.id) as total_items
    from public.reference_basket rb
    join public.reference_basket_item rbi on rbi.basket_id = rb.id
),
cheapest as (
    select v.date_key, v.chain_id, i.basket_id, i.canonical_id, i.quantity, i.total_items,
           min(v.price_per_unit) as min_ppu
    from items i
    join bi.v_price_asof v on v.canonical_id = i.canonical_id
    where v.date between :start_date and :end_date and v.price_per_unit is not null
    group by v.date_key, v.chain_id, i.basket_id, i.canonical_id, i.quantity, i.total_items
),
calc as (
    select c.date_key, dch.chain_key, drb.basket_key,
           sum(c.quantity * c.min_ppu) as basket_cost,
           count(*) as items,
           count(*)::numeric / max(c.total_items) as coverage
    from cheapest c
    join bi.dim_chain dch on dch.chain_id = c.chain_id
    join bi.dim_reference_basket drb on drb.basket_id = c.basket_id
    group by c.date_key, dch.chain_key, drb.basket_key
),
earlier as (
    select distinct on (chain_key, basket_key) chain_key, basket_key, basket_cost
    from bi.fact_price_index_daily
    where date_key < :start_key and coverage > 0
    order by chain_key, basket_key, date_key
),
based as (
    select c.*, coalesce(e.basket_cost,
               first_value(c.basket_cost) over (
                   partition by c.chain_key, c.basket_key order by c.date_key)) as base_cost
    from calc c
    left join earlier e on e.chain_key = c.chain_key and e.basket_key = c.basket_key
)
insert into bi.fact_price_index_daily
    (date_key, chain_key, basket_key, index_value, basket_cost, coverage, items)
select date_key, chain_key, basket_key,
       case when base_cost > 0
            then least(999999.99, round(100 * basket_cost / base_cost, 2)) else 100.00 end,
       round(basket_cost, 2), round(coverage, 4), items
from based
"""


def refresh_price_index_daily(session: Session, start_date: date, end_date: date) -> int:
    """Reference basket cost and index per chain and day (FR-33).

    The cost of a day is `sum(quantity * cheapest price_per_unit)` over the basket items the
    chain sells that day; an item the chain lacks is never priced with another chain's price,
    it only lowers `coverage = items / basket items`. The line `weight` is not part of the
    cost (it is money); it is reserved for aggregating the index across items. `index_value` is
    100 on the first day with data of the (chain, basket) and `100 * cost / base cost` after.
    The base is read from the facts before the range, so refreshing a recent window is stable.
    """
    params = _range_params(start_date, end_date)
    session.execute(
        text(
            "delete from bi.fact_price_index_daily where date_key between :start_key and :end_key"
        ),
        params,
    )
    return session.execute(text(_PRICE_INDEX), params).rowcount


# -- fact_promotion_daily ----------------------------------------------------------------------

_PROMOTION_DAILY = f"""
with {_PROMOTION_PAIRS}
insert into bi.fact_promotion_daily
    (date_key, chain_key, category_key, promotion_kind_key, promotions, products,
     mean_depth, max_depth, loyalty_share)
select pp.date_key, dch.chain_key, dcat.category_key, dpk.promotion_kind_key,
       count(distinct pp.promotion_id), count(distinct pp.chain_product_id),
       round(avg(pp.depth), 2), round(max(pp.depth), 2),
       round(avg(case when pp.requires_loyalty then 1.0 else 0.0 end), 4)
from pp
join public.chain_product cp on cp.id = pp.chain_product_id
join public.canonical_product c on c.id = cp.canonical_id
join bi.dim_category dcat on dcat.category_id = c.category_id
join bi.dim_chain dch on dch.chain_id = cp.chain_id
join bi.dim_promotion_kind dpk on dpk.kind = pp.kind
group by pp.date_key, dch.chain_key, dcat.category_key, dpk.promotion_kind_key
"""


def refresh_promotion_daily(session: Session, start_date: date, end_date: date) -> int:
    """Active promotions per chain, category and kind (FR-34).

    Depth and loyalty share are averaged over the (promotion, product) pairs of the group.
    """
    params = _range_params(start_date, end_date)
    session.execute(
        text("delete from bi.fact_promotion_daily where date_key between :start_key and :end_key"),
        params,
    )
    return session.execute(text(_PROMOTION_DAILY), params).rowcount


# -- fact_recommendation / fact_recommendation_line ---------------------------------------------

_RECOMMENDATION_DATE = _DATE_KEY.format(column="r.created_at")

_MISSING_LINES = (
    "case when jsonb_typeof(r.result -> 'missing') = 'array'"
    " then jsonb_array_length(r.result -> 'missing') else 0 end"
)

_RECOMMENDATION = f"""
insert into bi.fact_recommendation
    (recommendation_id, date_key, engine_version, travel_mode, priority_mode, max_stores,
     stores, lambda, lines, missing_lines, total_cost, reference_cost, savings, minutes,
     data_age_hours)
select r.id, {_RECOMMENDATION_DATE}, r.engine_version, r.travel_mode, r.priority_mode,
       r.max_stores,
       case when jsonb_typeof(r.result -> 'stores') = 'array'
            then jsonb_array_length(r.result -> 'stores') else 0 end,
       r.lambda,
       coalesce(
           case when jsonb_typeof(r.request -> 'items') = 'array'
                then jsonb_array_length(r.request -> 'items') end,
           (select count(distinct ri.line) from public.recommendation_item ri
            where ri.recommendation_id = r.id) + {_MISSING_LINES}),
       {_MISSING_LINES},
       r.total_cost, r.reference_cost, r.savings, r.minutes,
       round(extract(epoch from (r.created_at - r.data_as_of)) / 3600.0, 2)
from public.recommendation r
where (r.created_at at time zone 'Europe/Madrid')::date between :start_date and :end_date
"""

_RECOMMENDATION_LINE = """
insert into bi.fact_recommendation_line
    (recommendation_id, line, part, date_key, product_key, chain_key, store_key,
     promotion_kind_key, quantity, unit_price, line_total)
select ri.recommendation_id, ri.line, ri.part, f.date_key, dp.product_key, dch.chain_key,
       ds.store_key, coalesce(dpk.promotion_kind_key, 0),
       ri.quantity, ri.unit_price, ri.line_total
from public.recommendation_item ri
join bi.fact_recommendation f on f.recommendation_id = ri.recommendation_id
left join public.store s on s.id = ri.store_id
left join bi.dim_chain dch on dch.chain_id = s.chain_id
left join lateral (
    select store_key from bi.dim_store where store_id = ri.store_id
    order by valid_from desc limit 1) ds on true
left join lateral (
    select product_key from bi.dim_product where canonical_id = ri.canonical_id
    order by valid_from desc limit 1) dp on true
left join public.promotion pr on pr.id = ri.promotion_id
left join bi.dim_promotion_kind dpk on dpk.kind = pr.kind
where f.date_key between :start_key and :end_key
"""


def repair_missing_recommendations(session: Session, before: date) -> list[date]:
    """Catch older omissions outside the rolling refresh without rebuilding price history."""
    days = session.scalars(
        text(
            """
            select distinct (r.created_at at time zone 'Europe/Madrid')::date as day
            from public.recommendation r
            where r.created_at < (cast(:before as date)::timestamp at time zone 'Europe/Madrid')
              and not exists (
                  select 1 from bi.fact_recommendation f where f.recommendation_id = r.id
              )
            order by day
            """
        ),
        {"before": before},
    ).all()
    for day in days:
        refresh_recommendations(session, day, day)
        refresh_usage_daily(session, day, day)
    return list(days)


def refresh_recommendations(session: Session, start_date: date, end_date: date) -> tuple[int, int]:
    """Recommendations and their lines created in the range (FR-29, FR-35)."""
    params = _range_params(start_date, end_date)
    # The lines go with their recommendation through `on delete cascade`.
    session.execute(
        text("delete from bi.fact_recommendation where date_key between :start_key and :end_key"),
        params,
    )
    recommendations = session.execute(text(_RECOMMENDATION), params).rowcount
    lines = session.execute(text(_RECOMMENDATION_LINE), params).rowcount
    return recommendations, lines


# -- fact_usage_daily ---------------------------------------------------------------------------

_USAGE = f"""
insert into bi.fact_usage_daily (date_key, event, events)
select date_key, event, count(*)
from (
    select {_DATE_KEY.format(column="created_at")} as date_key,
           'recommendation_created' as event
    from public.recommendation
    union all
    select {_DATE_KEY.format(column="coalesce(finished_at, updated_at)")}, 'agent_run_completed'
    from public.agent_run where status = 'completed'
    union all
    select {_DATE_KEY.format(column="updated_at")}, 'agent_run_waiting'
    from public.agent_run where status = 'waiting_shopper'
    union all
    select {_DATE_KEY.format(column="reported_at")}, 'not_found_reported'
    from public.not_found_report
    union all
    select {_DATE_KEY.format(column="coalesce(finished_at, started_at)")}, 'ingest_succeeded'
    from public.ingest_run where status = 'succeeded'
    union all
    select {_DATE_KEY.format(column="coalesce(finished_at, started_at)")}, 'ingest_failed'
    from public.ingest_run where status = 'failed'
) events
where date_key between :start_key and :end_key
group by date_key, event
"""


def refresh_usage_daily(session: Session, start_date: date, end_date: date) -> int:
    """Daily counts of the usage events of the application (FR-35)."""
    params = _range_params(start_date, end_date)
    session.execute(
        text("delete from bi.fact_usage_daily where date_key between :start_key and :end_key"),
        params,
    )
    return session.execute(text(_USAGE), params).rowcount


# -- orchestration ------------------------------------------------------------------------------


def refresh_facts(session: Session, start_date: date, end_date: date) -> FactsReport:
    """Recompute the six fact tables for `[start_date, end_date]` (dimensions must be synced)."""
    ensure_dates(session, start_date, end_date)
    recommendations, lines = refresh_recommendations(session, start_date, end_date)
    return FactsReport(
        start_date=start_date,
        end_date=end_date,
        price_category_rows=refresh_price_category_daily(session, start_date, end_date),
        price_index_rows=refresh_price_index_daily(session, start_date, end_date),
        promotion_rows=refresh_promotion_daily(session, start_date, end_date),
        recommendation_rows=recommendations,
        recommendation_line_rows=lines,
        usage_rows=refresh_usage_daily(session, start_date, end_date),
    )


_FIRST_DAY = f"""
select least(
    (select min((valid_from at time zone '{TIMEZONE}')::date) from public.price_history),
    (select min((valid_from at time zone '{TIMEZONE}')::date) from public.price_current),
    (select min((created_at at time zone '{TIMEZONE}')::date) from public.recommendation))
"""


def first_data_day(session: Session) -> date | None:
    """Earliest day with prices or recommendations, or None for an empty database."""
    return session.execute(text(_FIRST_DAY)).scalar_one()


def refresh_bi(
    session: Session,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    days: int = DEFAULT_DAYS,
    backfill: bool = False,
    seed_baskets: bool = False,
    validate: bool = False,
) -> RefreshReport:
    """Sync the dimensions and recompute the facts of a range, optionally validating them.

    The range is `start_date..end_date` when given; `backfill` starts at the first day with
    data; otherwise it is the last `days` days. The end defaults to today in Madrid.
    """
    end = end_date or today_madrid(session)
    if start_date is not None:
        start = start_date
    elif backfill:
        start = first_data_day(session) or end
    else:
        start = end - timedelta(days=max(days, 1) - 1)
    start = min(start, end)

    baskets_seeded = seed_reference_baskets(session) if seed_baskets else 0
    dimensions = sync_dimensions(session)
    facts = refresh_facts(session, start, end)
    issues = validate_bi_consistency(session, end) if validate else ()
    return RefreshReport(
        dimensions=dimensions,
        facts=facts,
        baskets_seeded=baskets_seeded,
        validation_issues=issues,
    )


# -- OLTP / OLAP consistency ---------------------------------------------------------------------


def _row(session: Session, sql: str, **params: object):
    return session.execute(text(sql), params).one()


def _rows(session: Session, sql: str, **params: object) -> dict[str, int]:
    return {str(key): int(value) for key, value in session.execute(text(sql), params).all()}


def validate_bi_consistency(session: Session, sample_date: date) -> tuple[BIValidationIssue, ...]:
    """Cross-check `bi` facts against direct queries on `public` for one day (() = consistent)."""
    key = date_key(sample_date)
    issues: list[BIValidationIssue] = []

    # 1. Recommendations: count and total cost.
    public_count, public_cost = _row(
        session,
        "select count(*), coalesce(sum(total_cost), 0) from public.recommendation "
        "where (created_at at time zone 'Europe/Madrid')::date = :day",
        day=sample_date,
    )
    bi_count, bi_cost = _row(
        session,
        "select count(*), coalesce(sum(total_cost), 0) from bi.fact_recommendation "
        "where date_key = :key",
        key=key,
    )
    if public_count != bi_count:
        issues.append(
            BIValidationIssue(
                "recommendation_count", f"day {sample_date}", str(public_count), str(bi_count)
            )
        )
    if Decimal(public_cost) != Decimal(bi_cost):
        issues.append(
            BIValidationIssue(
                "recommendation_total_cost", f"day {sample_date}", str(public_cost), str(bi_cost)
            )
        )

    # 2. Recommendation lines.
    public_lines = session.execute(
        text(
            "select count(*) from public.recommendation_item ri "
            "join public.recommendation r on r.id = ri.recommendation_id "
            "where (r.created_at at time zone 'Europe/Madrid')::date = :day"
        ),
        {"day": sample_date},
    ).scalar_one()
    bi_lines = session.execute(
        text("select count(*) from bi.fact_recommendation_line where date_key = :key"),
        {"key": key},
    ).scalar_one()
    if public_lines != bi_lines:
        issues.append(
            BIValidationIssue(
                "recommendation_lines", f"day {sample_date}", str(public_lines), str(bi_lines)
            )
        )

    # 3. Priced products per chain: direct query on transactional price tables (not v_price_asof).
    direct = _rows(
        session,
        "with intervals as ("
        "    select chain_product_id, zone_id, price_per_unit, valid_from, valid_to "
        "    from public.price_history "
        "    union all "
        "    select chain_product_id, zone_id, price_per_unit, valid_from, null "
        "    from public.price_current"
        ") "
        "select dch.chain_key, count(*) from intervals i "
        "join public.chain_product cp on cp.id = i.chain_product_id "
        "join public.canonical_product c on c.id = cp.canonical_id "
        "join bi.dim_category dcat on dcat.category_id = c.category_id "
        "join bi.dim_chain dch on dch.chain_id = cp.chain_id "
        "join bi.dim_zone dz on dz.zone_id = i.zone_id "
        "where i.valid_from < ((:day + 1)::timestamp at time zone 'Europe/Madrid') "
        "  and (i.valid_to is null "
        "       or i.valid_to >= ((:day + 1)::timestamp at time zone 'Europe/Madrid')) "
        "  and i.price_per_unit is not null "
        "  and cp.base_unit is not null "
        "group by dch.chain_key",
        day=sample_date,
    )
    stored = _rows(
        session,
        "select chain_key, sum(products) from bi.fact_price_category_daily "
        "where date_key = :key group by chain_key",
        key=key,
    )
    for chain_key in sorted(direct.keys() | stored.keys()):
        if direct.get(chain_key, 0) != stored.get(chain_key, 0):
            issues.append(
                BIValidationIssue(
                    "price_products",
                    f"day {sample_date}, chain_key {chain_key}",
                    str(direct.get(chain_key, 0)),
                    str(stored.get(chain_key, 0)),
                )
            )

    # 3b. Usage events: recommendation_created matches public.recommendation count for the day.
    bi_usage_recs = (
        session.execute(
            text(
                "select events from bi.fact_usage_daily "
                "where date_key = :key and event = 'recommendation_created'"
            ),
            {"key": key},
        ).scalar_one_or_none()
        or 0
    )
    if public_count != bi_usage_recs:
        issues.append(
            BIValidationIssue(
                "usage_recommendations",
                f"day {sample_date}",
                str(public_count),
                str(bi_usage_recs),
            )
        )

    # 4. Active promotions per chain: a fact row never counts more promotions than exist, and
    # there are no rows for a chain without active promotions.
    active = _rows(
        session,
        "select dch.chain_key, count(*) from public.promotion p "
        "join bi.dim_chain dch on dch.chain_id = p.chain_id "
        "where p.valid @> cast(:day as date) group by dch.chain_key",
        day=sample_date,
    )
    biggest = _rows(
        session,
        "select chain_key, max(promotions) from bi.fact_promotion_daily "
        "where date_key = :key group by chain_key",
        key=key,
    )
    for chain_key, most in sorted(biggest.items()):
        if most > active.get(chain_key, 0):
            issues.append(
                BIValidationIssue(
                    "promotions_active",
                    f"day {sample_date}, chain_key {chain_key}",
                    f"<= {active.get(chain_key, 0)}",
                    str(most),
                )
            )
    return tuple(issues)
