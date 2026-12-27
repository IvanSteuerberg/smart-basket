"""Reconcile stale review rows with recorded catalog entries, never change assignments."""

import hashlib
import json
import os
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import Row, text
from sqlalchemy.orm import Session

from smart_basket.agent.catalog_entry import RETRY_DAYS
from smart_basket.matching.catalog import SplitRoutes, split_routes

# The entry agent records a decision even when it did not win the conditional assignment.
# Only a successful assignment leaves the corresponding product_match in that transaction.
_REVIEWS = text(
    """
    with latest as (
        select distinct on (chain_product_id)
               id, chain_product_id, canonical_id, item_name, decided_at,
               count(*) over (partition by chain_product_id, decided_at) as simultaneous
        from catalog_entry
        where undone_at is null and chain_product_id is not null
        order by chain_product_id, decided_at desc, id desc
    )
    select p.id, p.canonical_id, p.match_method, p.base_unit, p.stated_unit,
           p.chain_sku like 'flyer:%' as flyer,
           exists (select 1 from product_match m where m.chain_product_id = p.id
                   and m.canonical_id = p.canonical_id and m.method = 'flyer') as flyer_match,
           exists (select 1 from product_match m where m.chain_product_id = p.id
                   and m.canonical_id = p.canonical_id and m.method = 'flyer'
                   and m.decided_at > r.created_at) as later_flyer_match,
           exists (
               select 1 from flyer_product fp join flyer_offer fo using (flyer_id, page, position)
               where fp.chain_product_id = p.id and fp.decided_at > r.created_at
               and fp.valid @> current_date and fo.status = 'matched'
               and p.chain_sku = concat('flyer:', fp.flyer_id, ':', 'p', fp.page, ':',
                                        fp.position, ':', p.canonical_id)
               and jsonb_array_length(fo.choices) = 1
               and fo.choices -> 0 ->> 'canonical_id' = p.canonical_id::text
           ) as traced_flyer,
           r.id as review_id, r.created_at < e.decided_at as newer,
           e.id as entry_id, e.canonical_id as original, e.item_name <> p.name as renamed,
           e.decided_at as entry_at,
           e.decided_at > now() - make_interval(days => :days) as recent,
           e.simultaneous = 1 and proof.n = 1 and proof.matches as confirmed,
           jsonb_build_array(r.id, extract(epoch from r.created_at), r.candidates,
               p.id, p.chain_id, p.chain_sku, p.name, p.base_unit, p.stated_unit,
               p.canonical_id, e.id, e.canonical_id, extract(epoch from e.decided_at),
               proof.match_id) as evidence
    from chain_product p
    left join match_review r on r.chain_product_id = p.id and
        (case when :specific then r.id = any(:ids) else r.status = 'pending' end)
    left join latest e on e.chain_product_id = p.id
    left join lateral (
        select count(*) as n, min(m.id) as match_id,
               bool_and(m.method = 'entry' and m.canonical_id = e.canonical_id
                        and m.decided_at = e.decided_at) as matches
        from product_match m
        where m.chain_product_id = p.id and m.decided_at >= e.decided_at
    ) proof on true
    where p.is_active and exists (
        select 1 from chain_product_zone z where z.chain_product_id = p.id and z.is_available
    ) and (r.id is not null or (not :specific and p.canonical_id is null))
    order by r.id, p.id
    """
)


@dataclass(frozen=True)
class ReviewReport:
    counts: Counter[tuple[str, str, str]]
    ids: tuple[int, ...]
    fingerprint: str
    manual: tuple[dict[str, int | str | None], ...]
    unassigned: tuple[dict[str, int | str | None], ...]


def _comparison(row: Row, routes: SplitRoutes, merges: SplitRoutes) -> str:
    if row.entry_id is None:
        return "flyer only" if row.flyer_match else "no entry"
    if row.original is None:
        if row.canonical_id is None and not row.renamed and row.recent and not row.flyer:
            return "deferred"
        return "unassigned at entry"
    if row.original == row.canonical_id:
        return "direct match"
    follows = routes.follow(row.original, row.id, row.base_unit) == row.canonical_id
    if merges.follow(row.original, row.id, row.base_unit) == row.canonical_id:
        if follows:
            return "match after merges"
        if (
            routes.pinned(row.id, row.canonical_id)
            and routes.regrouped.get(row.id) == row.canonical_id
        ):
            return "merge and explicit regroup agree, replay differs"
        return "merge matches, full route differs"
    if follows:
        return "match after split or regroup"
    return "different, matches flyer" if row.flyer_match else "different"


def _agrees(row: Row, routes: SplitRoutes, source: int) -> bool:
    # A pinned regroup can disagree with split replay, even on a direct match. Compare
    # both units. Guarding a stale unit route is not independent proof of a match:
    # keep the conflict open if the historical replay disagrees.
    return row.canonical_id not in routes.merged and all(
        routes.follow(source, row.id, unit, historical=historical) == row.canonical_id
        for unit in {row.base_unit, row.stated_unit or row.base_unit}
        for historical in (False, True)
    )


def _hold(row: Row, routes: SplitRoutes) -> str | None:
    if row.review_id is None:
        return "outside queue"
    if row.canonical_id is None:
        return "unassigned"
    if row.flyer and row.match_method == "flyer" and row.traced_flyer:
        # A refreshed flyer_product can replay an older flyer_offer. Report the later
        # assignment evidence separately; neither case authorizes a queue update.
        if not _agrees(row, routes, row.canonical_id):
            return "flyer route conflict"
        if row.later_flyer_match:
            return "later flyer assignment"
        if row.original == row.canonical_id and row.newer and row.confirmed and not row.renamed:
            return "flyer confirms later entry"
    if row.flyer or row.match_method != "entry":
        return "other source"
    if row.original is None or not row.newer:
        return "no later assignment"
    if row.renamed:
        return "renamed"
    if not row.confirmed:
        return "ambiguous assignment"
    if not _agrees(row, routes, row.original):
        return "route conflict"
    return None


def review_report(session: Session, *, ids: list[int] | None = None) -> ReviewReport:
    """Compare available products. A supplied batch also looks up its closed reviews."""
    routes = split_routes(session)
    merges = SplitRoutes({}, {}, merged=routes.merged)
    counts: Counter[tuple[str, str, str]] = Counter()
    eligible = []
    manual = []
    unassigned = {}
    digest = hashlib.sha256()
    rows = session.execute(
        _REVIEWS, {"days": RETRY_DAYS, "specific": ids is not None, "ids": ids or []}
    )
    for row in rows:
        comparison = _comparison(row, routes, merges)
        hold = _hold(row, routes)
        queue = "pending" if row.review_id is not None else "outside queue"
        counts[queue, comparison, hold or "eligible"] += 1
        # A product can be waiting for another classification attempt without
        # ever having had a review. Count products separately from queue markers.
        if row.canonical_id is None:
            unassigned[row.id] = {
                "product_id": row.id,
                "queue": queue,
                "entry_id": row.entry_id,
                "entry_at": row.entry_at.isoformat() if row.entry_at else None,
                "comparison": comparison,
            }
        if hold is None:
            eligible.append(row.review_id)
            digest.update(json.dumps([row.evidence, comparison], sort_keys=True).encode())
        elif row.review_id is not None and comparison != "deferred":
            manual.append(
                {
                    "review_id": row.review_id,
                    "product_id": row.id,
                    "entry_id": row.entry_id,
                    "original_canonical_id": row.original,
                    "current_canonical_id": row.canonical_id,
                    "comparison": comparison,
                    "reason": hold,
                }
            )
    return ReviewReport(
        counts, tuple(eligible), digest.hexdigest(), tuple(manual), tuple(unassigned.values())
    )


def _lock(session: Session) -> None:
    # Freeze all evidence for the short maintenance transaction. Abort rather than wait
    # for an ingestion or regroup in progress. Reports never take these locks.
    session.execute(text("lock table match_review in share row exclusive mode nowait"))
    session.execute(
        text(
            "lock table chain_product, chain_product_zone, catalog_entry, product_match, "
            "canonical_product, canonical_split, canonical_regroup, canonical_regroup_move, "
            "canonical_regroup_canonical in share mode nowait"
        )
    )


def reconcile(session: Session, fingerprint: str, journal: Path) -> int:
    """Accept precisely the reviewed batch, saving its undo record before the caller commits."""
    _lock(session)
    report = review_report(session)
    if not report.ids:
        return 0
    if report.fingerprint != fingerprint:
        raise ValueError("The eligible reviews changed. Run the report again.")
    closed_at = session.scalar(text("select clock_timestamp()"))
    ids = list(report.ids)
    with journal.open("x", encoding="utf-8") as output:
        json.dump(
            {"ids": ids, "fingerprint": fingerprint, "closed_at": closed_at.isoformat()}, output
        )
        output.flush()
        os.fsync(output.fileno())
    result = session.execute(
        text(
            "update match_review set status = 'accepted', resolved_at = :closed "
            "where id = any(:ids) and status = 'pending'"
        ),
        {"ids": ids, "closed": closed_at},
    )
    if result.rowcount != len(ids):
        raise ValueError("The review batch could not be closed in full.")
    return len(ids)


def undo_reconciliation(session: Session, journal: Path) -> int:
    """Reopen only a complete, unchanged batch. A repeated undo does nothing."""
    record = json.loads(journal.read_text(encoding="utf-8"))
    ids = record["ids"]
    closed_at = datetime.fromisoformat(record["closed_at"])
    _lock(session)
    report = review_report(session, ids=ids)
    if list(report.ids) != ids or report.fingerprint != record["fingerprint"]:
        raise ValueError("The reviews or their assignments changed. Cannot undo.")
    states = session.execute(
        text(
            "select r.status, r.resolved_at from match_review r where r.id = any(:ids) "
            "and not exists (select 1 from match_review newer "
            "where newer.chain_product_id = r.chain_product_id and newer.id > r.id)"
        ),
        {"ids": ids},
    ).all()
    if len(states) != len(ids):
        raise ValueError("A newer review exists. Cannot undo.")
    if all(row.status == "pending" for row in states):
        return 0
    if any(row.status != "accepted" or row.resolved_at != closed_at for row in states):
        raise ValueError("The review resolutions changed. Cannot undo.")
    result = session.execute(
        text(
            "update match_review set status = 'pending', resolved_at = null "
            "where id = any(:ids) and status = 'accepted' and resolved_at = :closed"
        ),
        {"ids": ids, "closed": closed_at},
    )
    if result.rowcount != len(ids):
        raise ValueError("The review batch could not be reopened in full.")
    return len(ids)
