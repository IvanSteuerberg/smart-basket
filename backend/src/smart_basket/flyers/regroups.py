"""Audit flyer products reset by replaying an offer older than a verified regroup.

Run python -m smart_basket.flyers.regroups [--ids ID ...] on a disposable catalog copy.
To restore the selected IDs, repeat with --apply FINGERPRINT --journal NEW_FILE.
Use --undo FILE to reverse the same batch before any subsequent edits.
Only the assignment changes. The printed choice, SKU, product ID and price history stay put.
"""

import argparse
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.db import session_scope
from smart_basket.flyers.reader import FlyerOffer
from smart_basket.flyers.service import flyer_product_name
from smart_basket.flyers.twins import canonical_variety_name, offer_measure

# Only a unique, still available printed item whose last assignment matches the old
# choice. Neither a newer catalog decision nor a later change of the offer is overridden.
_CANDIDATES = text(
    """
    with latest as (
        select distinct on (m.chain_product_id) m.*, r.created_at
        from canonical_regroup_move m join canonical_regroup r on r.id = m.regroup_id
        where r.undone_at is null
        order by m.chain_product_id, m.regroup_id desc
    )
    select p.id, p.xmin::text as version, p.name, p.base_unit, p.base_quantity, p.pack_count,
           p.chain_sku, m.regroup_id, m.from_canonical_id as original,
           m.to_canonical_id as target, src.name as choice_name, dest.name as target_name,
           fo.offer, fo.choices -> 0 as choice, fp.decided_at as refreshed
    from latest m join chain_product p on p.id = m.chain_product_id
    join canonical_product src on src.id = m.from_canonical_id
    join canonical_product dest on dest.id = m.to_canonical_id
    join flyer_product fp on fp.chain_product_id = p.id
    join flyer f on f.id = fp.flyer_id and f.chain_id = p.chain_id
    join flyer_offer fo on fo.flyer_id = fp.flyer_id and fo.page = fp.page
                        and fo.position = fp.position
    where (:all_ids or p.id = any(:ids)) and p.match_method = 'flyer'
      and p.canonical_id = case when :undo then dest.id else src.id end
      and p.is_active and fp.valid @> current_date
      and exists (select 1 from chain_product_zone z where z.chain_product_id = p.id
                  and z.is_available)
      and src.merged_into is null and dest.merged_into is null and dest.id <> src.id
      and p.base_unit = dest.base_unit
      and fo.status = 'matched' and fo.decided_at < m.created_at and m.created_at < fp.decided_at
      and jsonb_array_length(fo.choices) = 1 and fo.choices -> 0 ->> 'canonical_id' = src.id::text
      and p.chain_sku = concat('flyer:', fp.flyer_id, ':', 'p', fp.page, ':',
                               fp.position, ':', src.id)
      and not exists (select 1 from product_match pm where pm.chain_product_id = p.id
                      and pm.decided_at >= m.created_at)
      and not exists (select 1 from catalog_entry e where e.undone_at is null
                      and e.decided_at >= m.created_at and (e.chain_product_id = p.id
                      or e.flyer_ref like concat(fp.flyer_id, ':', fp.page, ':',
                                                 fp.position, ':%')))
      and not exists (select 1 from canonical_split s where s.undone_at is null
                      and s.source_canonical_id in (src.id, dest.id)
                      and s.created_at >= m.created_at)
    order by p.id
    """
)


@dataclass(frozen=True)
class Repair:
    product: int
    original: int
    target: int
    regroup: int
    evidence: str


def _digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def candidates(
    session: Session, ids: list[int] | None = None, *, undo: bool = False
) -> list[Repair]:
    """Require the same option, name and pack that the retained offer would create."""
    result = []
    for row in session.execute(
        _CANDIDATES, {"all_ids": ids is None, "ids": ids or [], "undo": undo}
    ):
        offer = FlyerOffer.from_reading(row.offer)
        index = int(row.choice.get("option") or 0)
        if not 0 <= index < len(offer.options):
            continue
        option = offer.options[index]
        measure = offer_measure(offer, option)
        if not measure or (measure.unit, measure.quantity, measure.pack_count) != (
            row.base_unit,
            row.base_quantity,
            row.pack_count,
        ):
            continue
        variety = row.choice.get("name") or canonical_variety_name(offer, option, row.choice_name)
        if flyer_product_name(offer, index, variety) != row.name:
            continue
        result.append(Repair(row.id, row.original, row.target, row.regroup_id, _digest(tuple(row))))
    return result


def fingerprint(rows: list[Repair]) -> str:
    return _digest([r.evidence for r in rows])


def _change(session: Session, ids: list[int], expected: str, *, undo: bool) -> str:
    if not ids or len(ids) != len(set(ids)) or any(type(i) is not int or i <= 0 for i in ids):
        raise ValueError("Select distinct product IDs.")
    session.execute(text("lock table chain_product in share row exclusive mode nowait"))
    session.execute(
        text(
            "lock table canonical_regroup, canonical_regroup_move, canonical_product, "
            "chain_product_zone, flyer_product, flyer, flyer_offer, product_match, "
            "catalog_entry, canonical_split in share mode nowait"
        )
    )
    rows = candidates(session, ids, undo=undo)
    if [r.product for r in rows] != sorted(ids) or fingerprint(rows) != expected:
        raise ValueError("Selection or evidence changed. Run the report again.")
    for row in rows:
        updated = session.execute(
            text(
                "update chain_product set canonical_id = :target where id = :id "
                "and canonical_id = :current and match_method = 'flyer'"
            ),
            {
                "id": row.product,
                "target": row.original if undo else row.target,
                "current": row.target if undo else row.original,
            },
        )
        if updated.rowcount != 1:
            raise ValueError("Assignment changed during repair.")
    after = candidates(session, ids, undo=not undo)
    if len(after) != len(rows):
        raise ValueError("Cannot verify the changed batch.")
    return fingerprint(after)


def restore(session: Session, ids: list[int], expected: str, journal: Path) -> int:
    """Save a private undo record before committing a selected batch."""
    with session.begin_nested():
        after = _change(session, ids, expected, undo=False)
        with journal.open("x", encoding="utf-8") as output:
            json.dump({"ids": ids, "before": expected, "after": after}, output)
            output.flush()
            os.fsync(output.fileno())
    return len(ids)


def undo_restore(session: Session, journal: Path) -> int:
    """Only reopen an unchanged batch, including each product's row version."""
    record = json.loads(journal.read_text(encoding="utf-8"))
    _change(session, record["ids"], record["after"], undo=True)
    return len(record["ids"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ids", nargs="+", type=int)
    parser.add_argument("--apply", metavar="FINGERPRINT")
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--undo", type=Path)
    args = parser.parse_args()
    if args.undo and (args.ids or args.apply or args.journal):
        parser.error("--undo takes only the journal path")
    if (args.apply is not None) != bool(args.journal) or (args.apply and not args.ids):
        parser.error("--apply requires explicit --ids and a new --journal")
    with session_scope() as session:
        if args.undo:
            changed = undo_restore(session, args.undo)
        elif args.apply:
            changed = restore(session, args.ids, args.apply, args.journal)
        else:
            session.execute(text("set transaction isolation level repeatable read, read only"))
            rows = candidates(session, args.ids)
            print("product | original | target | regroup")
            for row in rows:
                print(f"{row.product} | {row.original} | {row.target} | {row.regroup}")
            print(f"eligible={len(rows)} fingerprint={fingerprint(rows)}")
            return
    print(f"changed={changed}")


if __name__ == "__main__":
    main()
