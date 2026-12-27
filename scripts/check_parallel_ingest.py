"""Audit one inclusive range of catalog run IDs from the worker log (PowerShell).

Get-Content -Raw scripts/check_parallel_ingest.py | docker compose exec -T worker python -B - `
    278 289 --limit 1

Use the smallest and largest IDs in one batch, including retries. Exclude manual
runs. Add --require-parallel to check for actual overlap. The worker image must
contain the audit module. Expected zones and the default limit come from its
current configuration. Exit 1 means review the issues, including coverage gaps.
Run spans measure collection and persistence together, not concurrent HTTP calls.
Use --current to include today's independent shelf counts for the selected targets.
The live counts describe the current database, even when the batch is historical.
"""

import argparse
import json

from sqlalchemy import text

from smart_basket.config import get_settings
from smart_basket.db import session_scope
from smart_basket.ingestion.__main__ import ADAPTERS
from smart_basket.worker.ingest_audit import Run, audit

CURRENT = text("""
    with selected as (
        select distinct chain_id, zone_id from ingest_run
        where kind = 'catalog' and id between :first and :last
    ), clock as (
        select (now() at time zone :tz)::date as today
    )
    select c.code || '/' || z.code as target, clock.today::text as day,
           count(a.chain_product_id) as available,
           count(*) filter (where (a.last_seen at time zone :tz)::date = clock.today)
               as products_observed_today,
           count(*) filter (where (pc.last_seen_at at time zone :tz)::date = clock.today)
               as prices_recorded_today,
           count(*) filter (where a.chain_product_id is not null and
               (a.last_seen is null or a.last_seen < now() - interval '48 hours'))
               as missing_or_older_than_48h
    from selected s join chain c on c.id = s.chain_id join zone z on z.id = s.zone_id
    cross join clock
    left join chain_product p on p.chain_id = s.chain_id and p.is_active
    left join chain_product_zone a on a.chain_product_id = p.id and a.zone_id = s.zone_id
        and a.is_available
    left join price_current pc on pc.chain_product_id = a.chain_product_id
        and pc.zone_id = a.zone_id
    group by c.code, z.code, clock.today order by c.code, z.code
""")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=int)
    parser.add_argument("last", type=int)
    parser.add_argument("--limit", type=int, choices=(1, 2, 3))
    parser.add_argument("--require-parallel", action="store_true")
    parser.add_argument("--current", action="store_true")
    args = parser.parse_args()
    if not 0 < args.first <= args.last:
        parser.error("expected 0 < first <= last")
    settings = get_settings()
    expected = {
        f"{code}/{zone}" for code, entry in ADAPTERS.items() for zone in entry.zones(settings)
    }
    query = text("""
        select r.id, c.code as chain, z.code as zone, r.started_at, r.finished_at,
               r.status, r.products_seen, coalesce(r.errors, '[]'::jsonb) as errors
        from ingest_run r join chain c on c.id = r.chain_id join zone z on z.id = r.zone_id
        where r.kind = 'catalog' and r.id between :first and :last
    """)
    with session_scope() as session:
        session.execute(text("set transaction isolation level repeatable read, read only"))
        rows = session.execute(query, {"first": args.first, "last": args.last}).mappings()
        runs = [Run(**row) for row in rows]
        if args.current:
            params = {"first": args.first, "last": args.last, "tz": settings.timezone}
            current = [dict(row) for row in session.execute(CURRENT, params).mappings()]
    if not {args.first, args.last} <= {run.id for run in runs}:
        parser.error("both endpoints must be existing catalog run IDs")
    limit = args.limit or settings.ingest_parallel_sources
    report = audit(runs, expected, limit, args.require_parallel)
    if args.current:
        report["current_availability"] = current
    print(json.dumps(report, indent=2))
    return int(bool(report["issues"]))


if __name__ == "__main__":
    raise SystemExit(main())
