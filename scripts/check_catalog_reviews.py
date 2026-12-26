"""Compare live review assignments with catalog entry decisions without closing any reviews.

Run from backend/ with `uv run python ../scripts/check_catalog_reviews.py`. Prints counts only.
"""

from collections import Counter

from sqlalchemy import text

from smart_basket.agent.catalog_entry import RETRY_DAYS
from smart_basket.db.engine import session_scope
from smart_basket.matching.catalog import SplitRoutes, split_routes

_REVIEWS = text(
    """
    with latest as (
        select distinct on (chain_product_id)
               chain_product_id, canonical_id, item_name, decided_at
        from catalog_entry
        where undone_at is null and chain_product_id is not null
        order by chain_product_id, decided_at desc, id desc
    ), available as (
        select p.id, p.canonical_id, p.name, p.base_unit,
               p.chain_sku like 'flyer:%' as flyer,
               exists (select 1 from product_match m where m.chain_product_id = p.id
                       and m.canonical_id = p.canonical_id and m.method = 'flyer') as flyer_match,
               exists (select 1 from match_review r
                       where r.chain_product_id = p.id and r.status = 'pending') as pending
        from chain_product p
        where p.is_active and exists (
            select 1 from chain_product_zone z where z.chain_product_id = p.id and z.is_available
        )
    )
    select p.*, e.canonical_id as original, e.item_name <> p.name as renamed,
           e.chain_product_id is not null as recorded,
           e.decided_at > now() - make_interval(days => :days) as recent
    from available p left join latest e on e.chain_product_id = p.id
    where p.pending or p.canonical_id is null
    """
)


def main() -> None:
    counts: Counter[tuple[str, str]] = Counter()
    renamed: Counter[tuple[str, str]] = Counter()
    flyers: Counter[tuple[str, str]] = Counter()
    with session_scope() as session:
        session.execute(text("set transaction isolation level repeatable read, read only"))
        routes = split_routes(session)
        merges = SplitRoutes({}, {}, merged=routes.merged)
        for row in session.execute(_REVIEWS, {"days": RETRY_DAYS}):
            if not row.recorded:
                outcome = "flyer only" if row.flyer_match else "no entry"
            elif row.original is None:
                if row.canonical_id is None and not row.renamed and row.recent and not row.flyer:
                    outcome = "deferred"
                else:
                    outcome = "unassigned at entry"
            elif row.original == row.canonical_id:
                outcome = "direct match"
            elif merges.follow(row.original, row.id, row.base_unit) == row.canonical_id:
                outcome = "match after merges"
                if routes.follow(row.original, row.id, row.base_unit) != row.canonical_id:
                    # The matcher checks the current regroup before replaying unit splits.
                    if routes.pinned(row.id, row.canonical_id) and (
                        routes.regrouped.get(row.id) == row.canonical_id
                    ):
                        outcome = "merge and explicit regroup agree, replay differs"
                    else:
                        outcome = "merge matches, full route differs"
            elif routes.follow(row.original, row.id, row.base_unit) == row.canonical_id:
                outcome = "match after split or regroup"
            elif row.flyer_match:
                outcome = "different, matches flyer"
            else:
                outcome = "different"
            key = ("pending" if row.pending else "outside queue", outcome)
            counts[key] += 1
            renamed[key] += int(bool(row.renamed))
            flyers[key] += int(row.flyer)
    print("queue | entry comparison | products | renamed | flyers")
    for key in sorted(counts):
        print(f"{key[0]} | {key[1]} | {counts[key]} | {renamed[key]} | {flyers[key]}")


if __name__ == "__main__":
    main()
