"""Audit an ECI HTML run and the latest guest capture locally without changing observations."""

import argparse
import gzip
import hashlib
from collections import Counter
from pathlib import Path

from sqlalchemy import text

from smart_basket.config import get_settings
from smart_basket.db import session_scope
from smart_basket.ingestion.base import CrawlError, ProductObservation, RawResponse, collect
from smart_basket.ingestion.eci_visible import EciVisibleAdapter, replay_grid
from smart_basket.ingestion.elcorteingles import (
    BASE_URL,
    INITIAL_URL,
    ElCorteInglesAdapter,
    eci_delivery_postcode,
)


def historic(session, run):
    records = session.execute(
        text("""
            select b.url, b.path, b.sha256, b.status_code, z.code, r.products_seen
            from raw_response b join ingest_run r on r.id = b.run_id
            join zone z on z.id=r.zone_id join chain c on c.id=r.chain_id
            where c.code='elcorteingles' and r.id=:run and r.status='succeeded'
            order by b.id
        """),
        {"run": run},
    ).all()
    if not records:
        raise ValueError("No complete ECI HTML archive for this run")
    root = get_settings().data_dir.resolve()
    pages = {row.url: row for row in records}
    if len(pages) != len(records):
        raise ValueError("Duplicate archive page")
    labels = Counter()
    seen = set()

    class Archive:
        def open_listing(self):
            # Early runs saved the initial listing as a section, not as a separate visit.
            path = INITIAL_URL if INITIAL_URL in pages else INITIAL_URL.removeprefix(BASE_URL)
            return RawResponse(INITIAL_URL, 200, self.read(path))

        def read(self, url):
            row = pages[url]
            path = (root / row.path).resolve()
            if not path.is_relative_to(root / "raw" / "elcorteingles") or row.status_code != 200:
                raise ValueError("Unexpected archive location or status")
            with gzip.open(path) as file:
                body = file.read()
            if hashlib.sha256(body).hexdigest() != row.sha256:
                raise ValueError("Archived document changed")
            if url not in seen:
                labels[eci_delivery_postcode(body.decode("utf8"))] += 1
                seen.add(url)
            return body

        def check_opening(self):
            pass

        def select_delivery(self, zone_code):
            raise ValueError("An archive must not submit a postcode")

        def fetch_html(self, path_and_query):
            return 200, self.read(path_and_query)

        def close(self):
            pass

    adapter = ElCorteInglesAdapter(transport=Archive())
    products = set()
    errors = Counter()
    for item in adapter.crawl(records[0].code):
        if isinstance(item, ProductObservation):
            products.add(item.sku)
        elif isinstance(item, CrawlError):
            errors[item.error] += 1
    print("HTML pages", len(seen), "declared zone", records[0].code, "labels", dict(labels))
    print("Unique SKUs parsed", len(products), "recorded", records[0].products_seen)
    print("Crawl errors", dict(errors))
    return not errors and seen == pages.keys() and len(products) == records[0].products_seen


def current(session, folder, run):
    if folder is not None:
        reader = EciVisibleAdapter(Path(folder), require_stock=True)
        result = collect(reader, "24001")
        if not result.complete or result.errors or not result.products:
            raise ValueError("Incomplete guest capture")
        expected = {p.sku: p for p in result.products}
    else:
        entries = session.execute(
            text("""
                select b.url, b.path, b.sha256, b.status_code
                from raw_response b join ingest_run r on r.id = b.run_id
                join zone z on z.id=r.zone_id join chain c on c.id=r.chain_id
                where c.code='elcorteingles' and z.code='24001'
                  and r.id=:run and r.status='succeeded' order by b.id
            """),
            {"run": run},
        ).all()
        reader = replay_grid(get_settings().data_dir, entries, "24001")
        expected = reader.products()
        print("Grid source", reader.source_zone, "fragments", len(entries) - 1)
    rows = session.execute(
        text("""
            select p.chain_sku, z.is_available, z.last_seen, pc.price, pc.last_seen_at,
                   pc.last_seen_run, r.products_seen
            from ingest_run r join zone area on area.id=r.zone_id
            join chain c on c.id=r.chain_id join chain_product p on p.chain_id=c.id
            join chain_product_zone z on z.chain_product_id=p.id and z.zone_id=r.zone_id
            left join price_current pc on pc.chain_product_id=p.id and pc.zone_id=z.zone_id
            where c.code='elcorteingles' and area.code='24001' and r.id=:run
              and r.status='succeeded' and (z.last_seen=:stamp or z.is_available)
        """),
        {"run": run, "stamp": reader.captured_at},
    ).all()
    actual = {r.chain_sku: r for r in rows}
    errors = Counter()
    if not rows or rows[0].products_seen != len(expected):
        errors["run_size"] += 1
    for sku in set(expected) | set(actual):
        item = expected.get(sku)
        row = actual.get(sku)
        if item is None or row is None:
            errors["sku"] += 1
            continue
        if row.is_available != item.price_is_current or row.last_seen != reader.captured_at:
            errors["stock_or_date"] += 1
        if item.price_is_current:
            if (
                row.price != item.price
                or row.last_seen_at != reader.captured_at
                or row.last_seen_run != run
            ):
                errors["price_or_provenance"] += 1
        elif row.last_seen_run == run:
            errors["out_of_stock_price"] += 1
    print(
        "Captured", len(expected), "available", sum(p.price_is_current for p in expected.values())
    )
    print("Mismatches", dict(errors))
    return not errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html-run", type=int)
    parser.add_argument("--guest-run", type=int)
    parser.add_argument("--grid-run", type=int)
    parser.add_argument("--folder", type=Path)
    args = parser.parse_args()
    if bool(args.guest_run) != bool(args.folder) or not (
        args.html_run or args.guest_run or args.grid_run
    ):
        parser.error("Choose --html-run, --grid-run or --guest-run with --folder")
    with session_scope() as session:
        session.execute(text("set transaction isolation level repeatable read read only"))
        ok = not args.guest_run or current(session, args.folder, args.guest_run)
        if args.grid_run:
            ok = current(session, None, args.grid_run) and ok
        if args.html_run:
            ok = historic(session, args.html_run) and ok
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
