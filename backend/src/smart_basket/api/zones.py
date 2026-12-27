"""The shelf prices the catalog can show today in each chain's zone."""

# The old ECI catalog is still browsable. Comparisons require a price seen
# under the reader that checks the delivery postcode.
VERIFIED_ZONE_SQL = "(ch.code <> 'elcorteingles' or pc.last_seen_at >= :eci_start)"

# PostgreSQL can run in UTC. The store prices and the cache must turn over together.
CATALOG_DAY_SQL = "(current_timestamp at time zone 'Europe/Madrid')::date"

# A web catalog can publish next week's offer as the latest observation. The
# discount is unavailable until its first day. Keep a separate current window
# at the same price, otherwise use the published regular price, if any.
_SHELF_CTES = """
pending_prices as materialized (
    select distinct on (pt.chain_product_id, pz.zone_id)
           pt.chain_product_id, pz.zone_id, p.reference_price
    from promotion p
    join promotion_target pt on pt.promotion_id = p.id
    join promotion_zone pz on pz.promotion_id = p.id
    join price_current obs on obs.chain_product_id = pt.chain_product_id
        and obs.zone_id = pz.zone_id and obs.price = p.promo_price
    where p.source = 'web' and p.applied_in_price and p.kind = 'promo_price'
      and lower(p.valid) > (select day from catalog_day)
      and not exists (
          select 1 from promotion_target active_target
          join promotion active on active.id = active_target.promotion_id
          join promotion_zone az on az.promotion_id = active.id and az.zone_id = pz.zone_id
          where active_target.chain_product_id = pt.chain_product_id
            and active.applied_in_price and active.promo_price = obs.price
            and active.valid @> (select day from catalog_day)
      )
    order by pt.chain_product_id, pz.zone_id, lower(p.valid), p.id desc
),
-- The nightly availability update runs hours after midnight. An item made
-- exclusively from a flyer must leave the catalog when its own page ends.
closed_flyer_items as materialized (
    select fp.chain_product_id
    from flyer_product fp
    join flyer f on f.id = fp.flyer_id
    join chain_product item on item.id = fp.chain_product_id
    where not (fp.valid @> (select day from catalog_day)
        and f.valid @> (select day from catalog_day)
        and f.chain_id = item.chain_id and f.applies is not false
        and fp.page between 1 and f.pages)
),
shelf_prices as not materialized (
    select obs.chain_product_id, obs.zone_id, obs.last_seen_run, obs.last_seen_at, obs.valid_from,
           coalesce(pending.reference_price, obs.price) as price, obs.price_per_unit,
           pending.chain_product_id is not null as is_reference
    from price_current obs
    left join pending_prices pending using (chain_product_id, zone_id)
    where (pending.chain_product_id is null or pending.reference_price > 0)
      and not exists (
          select 1 from closed_flyer_items closed
          where closed.chain_product_id = obs.chain_product_id
      )
)
"""
SHELF_PRICES_SQL = f"with catalog_day as (select {CATALOG_DAY_SQL} as day), " + _SHELF_CTES

#: The zone of each chain's active stores in León; ties keep the lowest zone id.
_CHOSEN_ZONE = """,
store_zone as (
    select s.chain_id, s.zone_id, count(*) as stores
    from store s
    where s.is_active
    group by s.chain_id, s.zone_id
),
chosen as materialized (
    select distinct on (chain_id) chain_id, zone_id
    from store_zone
    order by chain_id, stores desc, zone_id
)
"""

_CHAIN_ZONE = SHELF_PRICES_SQL + _CHOSEN_ZONE
_CHAIN_ZONE_ON_DAY = (
    "with catalog_day as (select cast(:today as date) as day), " + _SHELF_CTES + _CHOSEN_ZONE
)
