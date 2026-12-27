"""Checks shared by the catalog, price signals and shopping plans."""

from datetime import UTC, datetime

# ECI's last pre-I25 pages served 28224. From midnight in Madrid on December 27
# the deployed reader requires the requested postcode. See web/src/priceQuality.ts.
ECI_ZONE_CHECK_START = datetime(2026, 12, 26, 23, tzinfo=UTC)

# NFR-02. Keep older prices visible, with their dates, but prefer a fresh quote
# at the same price and do not spend a home alert slot on a stale observation.
FRESH_HOURS = 48
FRESH_PRICE_SQL = f"(pc.last_seen_at >= current_timestamp - interval '{FRESH_HOURS} hours')"

# Legacy E.Leclerc and Carrefour rows record credit for a later purchase as an
# immediate discount. Exclude the two labels emitted by those adapters until the
# next full rotation replaces them. Other loyalty discounts still apply (ADR 0033).
CHECKOUT_OFFER_SQL = """
not ({alias}.requires_loyalty and not {alias}.applied_in_price and (
    coalesce({alias}.raw_text, '') like '% a tu tarjeta E.Leclerc'
    or coalesce({alias}.raw_text, '') like '% acumulado en tu ChequeAhorro (Club Carrefour)'
))
"""

# A flyer can print a regular price and a cheaper, separate price (e.g. Lidl Plus).
# The window on that regular price controls shelf expiry. Its first day applies
# only to the discount. Require both rows to describe the very same observation.
# The outer query joins promotion p, promotion_target pt and price_current pc.
FLYER_REGULAR_PRICE_SQL = """
p.source = 'flyer' and p.applied_in_price and p.reference_price is null
and p.run_id = pc.last_seen_run and exists (
    select 1
    from promotion_target other_target
    join promotion other on other.id = other_target.promotion_id
    join promotion_zone oz on oz.promotion_id = other.id and oz.zone_id = pc.zone_id
    where other_target.chain_product_id = pt.chain_product_id
      and other.source = 'flyer' and other.chain_id = p.chain_id
      and other.run_id = p.run_id and other.source_ref = p.source_ref
      and not other.applied_in_price and other.kind in ('promo_price', 'loyalty_price')
      and other.valid = p.valid and other.promo_price < pc.price
)
"""
