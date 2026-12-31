"""Check pending catalog reviews against live entry decisions. Default: read-only counts.

From backend/: uv run python ../scripts/check_catalog_reviews.py
Append --unassigned ../data/unassigned.json to include cases outside the review queue.
Append --missing-photos ../data/missing-photos.json to include missing or blank photo URLs.
To close the eligible batch, append --apply FINGERPRINT --journal ../data/reviews.json.
To reopen the same unchanged batch, append --undo ../data/reviews.json.
Keep the journal private. It contains review IDs, the evidence fingerprint and closing time.
"""

import argparse
import json
from collections import Counter
from pathlib import Path

from sqlalchemy import text

from smart_basket.db.engine import session_scope
from smart_basket.matching.reviews import reconcile, review_report, undo_reconciliation
from smart_basket.photos import USABLE_PHOTO_SQL

# Use the same URL exclusions as the catalog. A saved white image is still a gap.
# Availability is per zone, but each chain product needs its photo only once.
_PHOTO_GAPS = text(
    f"""
    select cp.id as product_id, c.code as chain, cp.chain_sku as sku, cp.name,
           cp.canonical_id, cp.base_quantity, cp.base_unit, cp.pack_count,
           case when cp.image_url is null then 'missing' else 'placeholder' end as reason
    from chain_product cp
    join chain c on c.id = cp.chain_id
    where cp.is_active and not {USABLE_PHOTO_SQL}
      and exists (
          select 1 from chain_product_zone z
          where z.chain_product_id = cp.id and z.is_available
      )
    order by c.code, cp.id
    """
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", metavar="FINGERPRINT", help="accept exactly the reported batch")
    action.add_argument("--undo", type=Path, help="reopen a batch using its journal")
    action.add_argument(
        "--manual", type=Path, help="export outstanding cases except deferred retries"
    )
    action.add_argument(
        "--unassigned",
        type=Path,
        help="export labels, retry dates and same-chain references for inspection only",
    )
    action.add_argument(
        "--missing-photos",
        type=Path,
        help="export available products without a usable photo URL, including placeholders",
    )
    parser.add_argument("--journal", type=Path, help="new local undo file, required with --apply")
    args = parser.parse_args()
    if (args.apply is not None) != (args.journal is not None):
        parser.error("--apply and --journal must be supplied together")

    with session_scope() as session:
        if args.undo is not None:
            changed = undo_reconciliation(session, args.undo)
        elif args.apply is not None:
            changed = reconcile(session, args.apply, args.journal)
        else:
            session.execute(text("set transaction isolation level repeatable read, read only"))
            if args.missing_photos:
                gaps = [dict(row) for row in session.execute(_PHOTO_GAPS).mappings()]
                counts = Counter((row["chain"], row["reason"]) for row in gaps)
                for (chain, reason), count in sorted(counts.items()):
                    print(f"{chain} | {reason} | {count}")
                print(f"missing_photos={len(gaps)}")
                with args.missing_photos.open("x", encoding="utf-8") as output:
                    json.dump(gaps, output, ensure_ascii=False, indent=2, default=str)
                return
            report = review_report(session)
            print("queue | entry comparison | disposition | products")
            for key, count in sorted(report.counts.items()):
                print(" | ".join((*key, str(count))))
            total = sum(n for (queue, _, _), n in report.counts.items() if queue == "pending")
            print(f"pending={total} eligible={len(report.ids)} remaining={total - len(report.ids)}")
            outside = sum(item["queue"] == "outside queue" for item in report.unassigned)
            print(f"unassigned={len(report.unassigned)} outside_queue={outside}")
            statuses = Counter(item["entry_status"] for item in report.unassigned)
            print(
                f"entry_ready={statuses['ready']} deferred={statuses['deferred']} "
                f"flyer={statuses['flyer']} reviewed_groups={statuses['reviewed options']}"
            )
            print(
                "reviewed_options="
                f"{sum(len(row.get('reviewed_options', [])) for row in report.unassigned)}"
            )
            for key in ("possible_alternatives", "unknown_attributes", "same_label_references"):
                print(f"{key}={sum(bool(item[key]) for item in report.unassigned)}")
            print(f"fingerprint={report.fingerprint}")
            if args.unassigned:
                with args.unassigned.open("x", encoding="utf-8") as output:
                    json.dump(report.unassigned, output, indent=2, ensure_ascii=False)
            if args.manual:
                with args.manual.open("x", encoding="utf-8") as output:
                    json.dump(report.manual, output, indent=2)
                print(f"manual={len(report.manual)}")
            return
    print(f"{'reopened' if args.undo else 'accepted'}={changed}")


if __name__ == "__main__":
    main()
