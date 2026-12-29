"""Reconstruct Dia coverage across partial runs and the next complete catalog.

PowerShell with the local archives and the backend environment:
Get-Content -Raw scripts/check_dia_coverage.py | docker compose exec -T worker python -B - `
    --since 130 --run 279

The starting run must represent the full zone. The last run may be the first full
recovery or a partial run treated as complete for a comparison. No store requests,
writes, product IDs or prices.
"""

import argparse
import gzip
import hashlib
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import text

from smart_basket.config import get_settings
from smart_basket.db.engine import session_scope
from smart_basket.ingestion.dia import (
    _SKU_KEYS,
    _embedded_listing,
    _first,
    _payload,
    _product_rows,
)
from smart_basket.ingestion.store import (
    CATEGORY_HOLD,
    MIN_CATEGORY_SEEN_SHARE,
    MIN_CATEGORY_SIZE,
    MIN_SEEN_SHARE,
)


@dataclass
class Archive:
    observed: datetime
    expected: int
    status: str
    products: dict[str, str] = field(default_factory=dict)
    categories: set[str] = field(default_factory=set)
    zero: set[str] = field(default_factory=set)
    positive: set[str] = field(default_factory=set)
    declared: set[str] = field(default_factory=set)
    unavailable: set[str] = field(default_factory=set)

    def read(self, category: str, path: Path, digest: str) -> None:
        with gzip.open(path) as source:
            body = source.read()
        if hashlib.sha256(body).hexdigest() != digest:
            raise SystemExit("Unexpected Dia archive content")
        payload = _payload(body) or _embedded_listing(body)
        if not payload:
            return
        self.categories.add(category)
        for row in _product_rows(payload):
            if (value := _first(row, _SKU_KEYS)) is None:
                continue
            sku = str(value)
            units = row.get("units_in_stock")
            if type(units) is int and units == 0:
                self.zero.add(sku)
            elif type(units) is int and units > 0:
                self.positive.add(sku)
            if "stock_availability" in row:
                self.declared.add(sku)
            if row.get("stock_availability") is False:
                self.unavailable.add(sku)
            else:
                # As in collect(), a repeated product belongs to the first listing.
                self.products.setdefault(sku, category)


def listing_category(url: str) -> str:
    """API listings carry a navigation key. HTML page links end in /c/<key>."""
    parts = urlsplit(url)
    codes = parse_qs(parts.query).get("navigation")
    if codes:
        return codes[0]
    parent, separator, code = parts.path.rpartition("/c/")
    if separator and "/pag-" in parent and code and "/" not in code:
        return code
    raise SystemExit("Unrecognized Dia listing URL")


def load(since: int, run: int) -> dict[int, Archive]:
    # Do not silently add an HTML page that the historical adapter explicitly rejected.
    sql = text("""
        select r.id, r.status, r.products_seen, b.fetched_at, b.url, b.path, b.sha256
        from ingest_run r join chain c on c.id = r.chain_id
        join raw_response b on b.run_id = r.id
        where c.code = 'dia' and r.kind = 'catalog' and r.id between :since and :run
          and r.zone_id = (select zone_id from ingest_run where id = :run)
          and r.status in ('succeeded', 'partial')
          and b.status_code = 200
          and (b.url like '%plp-back/reduced/%' or b.url ~ '/pag-[0-9]+/c/[A-Za-z0-9_-]+$')
          and not exists (
              select 1 from jsonb_array_elements(r.errors) e
              where e->>'error' = 'invalid JSON' and e->>'url' = b.url
          )
        order by r.id, b.id
    """)
    with session_scope() as session:
        session.execute(text("set transaction isolation level repeatable read, read only"))
        rows = session.execute(sql, {"since": since, "run": run}).all()
    root = get_settings().data_dir.resolve()
    archives: dict[int, Archive] = {}
    for row in rows:
        path = (root / row.path).resolve()
        if not path.is_relative_to(root / "raw" / "dia"):
            raise SystemExit("Unexpected archive path")
        if row.id not in archives:
            archives[row.id] = Archive(row.fetched_at, row.products_seen, row.status)
        category = listing_category(row.url)
        archives[row.id].read(category, path, row.sha256)
    validate(archives, since, run)
    return archives


def validate(archives: dict[int, Archive], since: int, run: int) -> None:
    if since not in archives or run not in archives or since >= run:
        raise SystemExit("Choose two archived Dia runs for the same zone in chronological order")
    if archives[since].status != "succeeded":
        raise SystemExit("Choose a complete baseline")
    for number, archive in archives.items():
        if since < number < run and archive.status != "partial":
            raise SystemExit(f"Run {number} resets the baseline. Start there or end earlier")
        if len(archive.products) != archive.expected:
            raise SystemExit(f"Run {number}: reconstructed and recorded product counts differ")


def report(archives: dict[int, Archive]) -> None:
    last_seen: dict[str, Archive] = {}
    current = archives[max(archives)]
    previous = archives[sorted(archives)[-2]]
    for number, archive in sorted(archives.items()):
        if archive is current:
            # Equal page totals can conceal entirely different shelf changes.
            then = previous.products.keys()
            now = current.products.keys()
            print(
                f"previous_only={len(then - now)} current_only={len(now - then)} "
                f"new_in_window={len(now - last_seen.keys())} "
                f"returned={len((now - then) & last_seen.keys())}"
            )
        last_seen.update(dict.fromkeys(archive.products, archive))
        print(
            f"run={number} recorded={archive.status} products={len(archive.products)} "
            f"zero_units={len(archive.zero)} "
            f"zero_and_positive={len(archive.zero & archive.positive)} "
            f"stock_availability_present={len(archive.declared)} "
            f"explicitly_unavailable={len(archive.unavailable)}"
        )
    print(
        f"min_catalog_share={MIN_SEEN_SHARE} min_category_size={MIN_CATEGORY_SIZE} "
        f"min_category_share={MIN_CATEGORY_SEEN_SHARE} hold_days={CATEGORY_HOLD.days}"
    )
    if len(current.products) < len(last_seen) * MIN_SEEN_SHARE:
        raise SystemExit("Below the minimum catalog share: no withdrawals permitted")
    sizes = Counter(source.products[sku] for sku, source in last_seen.items())
    seen = Counter(current.products.values())
    held_categories = {
        category
        for category, size in sizes.items()
        if size >= MIN_CATEGORY_SIZE and seen[category] < size * MIN_CATEGORY_SEEN_SHARE
    }
    absent = last_seen.keys() - current.products.keys()
    held = {
        sku
        for sku in absent
        if last_seen[sku].products[sku] in held_categories
        and current.observed - last_seen[sku].observed <= CATEGORY_HOLD
    }
    removed = absent - held
    categories = Counter(last_seen[sku].products[sku] for sku in removed)
    older = sum(current.observed - last_seen[s].observed > CATEGORY_HOLD for s in removed)
    print(
        f"baseline_plus_partials={len(last_seen)} absent={len(absent)} held={len(held)} "
        f"would_be_unavailable={len(removed)} categories={len(categories)} "
        f"missing_categories={len(categories.keys() - current.categories)}"
    )
    print(
        f"absent_without_explicit_notice={len(removed - current.unavailable)} "
        f"last_zero={sum(s in last_seen[s].zero for s in removed)} "
        f"last_positive={sum(s in last_seen[s].positive for s in removed)} "
        f"older_than_hold={older}"
    )
    for number, archive in archives.items():
        count = sum(last_seen[s] is archive for s in removed)
        if count:
            print(f"last_seen_run={number} would_be_unavailable={count}")
    for code, count in sorted(categories.items(), key=lambda pair: (-pair[1], pair[0]))[:10]:
        print(f"category={code} seen={seen[code]}/{sizes[code]} would_be_unavailable={count}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", type=int, required=True)
    parser.add_argument("--run", type=int, required=True)
    args = parser.parse_args()
    report(load(args.since, args.run))
