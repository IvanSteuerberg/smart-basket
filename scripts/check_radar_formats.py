"""Compare RadarSuper archives with the current catalog in a read-only snapshot per run.

Get-Content -Raw scripts/check_radar_formats.py | docker compose exec -T worker python -B - 288 289

Supply catalog IDs from the worker log. The worker must include format_audit.
Exit 1 for differences or incomplete catalog evidence. Offer coverage is reported
separately. Web offers exclude flyers and price windows. A missing linked page
may hide further pages, so the count is a lower bound. No fallback to other runs.
"""

import argparse
import json
from collections import Counter, defaultdict
from datetime import UTC

from sqlalchemy import text

from smart_basket.config import get_settings
from smart_basket.db import session_scope
from smart_basket.ingestion.carrefour_offers import BASE_URL as OFFERS
from smart_basket.ingestion.carrefour_offers import build_offer_index
from smart_basket.ingestion.format_audit import Archive, differences, web_offers

RUN = text("""
    select r.id, c.code, r.chain_id, r.zone_id, r.started_at, r.finished_at,
           coalesce(r.errors, '[]'::jsonb) as errors,
           r.status, r.products_seen,
           (select max(n.id) from ingest_run n
            where n.chain_id = r.chain_id and n.zone_id = r.zone_id and n.kind = 'catalog'
              and n.status in ('succeeded','partial') and n.finished_at > r.finished_at
           ) as newer_run
    from ingest_run r join chain c on c.id = r.chain_id
    where r.id = :id and r.kind = 'catalog' and c.code in ('carrefour','alcampo')
""")
PAGES = text("""
    select url, path, sha256, status_code from raw_response where run_id = :id order by id
""")
STOCK = text("""
    select p.id, p.chain_sku, p.base_quantity, p.base_unit, p.pack_count, p.measures,
           p.stated_quantity, p.stated_unit, p.stated_pack_count, c.base_unit as canonical_unit,
           z.is_available, z.last_seen, p.last_seen as product_seen,
           pc.price, pc.price_per_unit, pc.announced_previous_price, pc.last_seen_run
    from chain_product p join chain_product_zone z on z.chain_product_id = p.id
    left join canonical_product c on c.id = p.canonical_id
    left join price_current pc on pc.chain_product_id = p.id and pc.zone_id = z.zone_id
    where p.chain_id = :chain and z.zone_id = :zone
""")
PROMOTIONS = text("""
    select t.chain_product_id, p.kind, p.promo_price, p.percent, p.buy_n, p.pay_m,
           p.requires_loyalty, lower(p.valid), upper(p.valid) - 1
    from promotion p join promotion_target t on t.promotion_id = p.id
    join promotion_zone z on z.promotion_id = p.id
    where p.chain_id = :chain and z.zone_id = :zone and p.source = 'web'
          and not p.applied_in_price and p.flyer_id is null
""")


def load(run_id):
    with session_scope() as session:
        session.execute(text("set transaction isolation level repeatable read, read only"))
        run = session.execute(RUN, {"id": run_id}).one_or_none()
        if not run or not run.finished_at:
            raise SystemExit(f"{run_id}: expected a closed Carrefour or Alcampo catalog run")
        scope = {"chain": run.chain_id, "zone": run.zone_id}
        pages = session.execute(PAGES, {"id": run_id}).all()
        # A later withdrawal changes availability without advancing the product's last_seen.
        if run.newer_run:
            return run, pages, {}, {}
        stock = {row.chain_sku: row for row in session.execute(STOCK, scope)}
        offers = defaultdict(Counter)
        for product_id, *values in session.execute(PROMOTIONS, scope):
            offers[product_id][tuple(values)] += 1
    return run, pages, stock, offers


def check(run_id):
    run, pages, stock, offers = load(run_id)
    root = get_settings().data_dir
    archive = Archive(run.code)
    for page in pages:
        archive.read(root, *page)
    counts = archive.counts
    counts["listing_pages"] = len(archive.found)
    counts["missing_linked_pages"] = len(archive.expected - archive.found)
    counts["unique_products"] = len(archive.products)
    counts["unresolved_cards"] = len(archive.skipped - archive.products.keys())
    if run.newer_run:
        return {
            "run": run_id,
            "chain": run.code,
            "status": run.status,
            "products_seen": run.products_seen,
            "superseded_by": run.newer_run,
            "catalog_complete": False,
            "web_offers_comparable": False,
            "counts": counts,
            "differences": None,
        }
    counts["run_prices_without_card"] = sum(
        row.last_seen_run == run.id and sku not in archive.products for sku, row in stock.items()
    )
    index = build_offer_index(archive.items)
    offer_errors = sum((e.get("url") or "").startswith(OFFERS + "/") for e in run.errors)
    compare_offers = (
        counts["offer_pages"] > 0
        and not offer_errors
        and counts["verified_files"] == len(pages)
        and not counts["invalid_offer_pages"]
        and not counts["http_errors"]
    )
    changed = Counter()
    examples = defaultdict(list)
    for sku, product in archive.products.items():
        row = stock.get(sku)
        if row is None or row.last_seen < run.started_at:
            counts["not_in_run_stock"] += 1
            continue
        if max(row.last_seen, row.product_seen) > run.finished_at:
            counts["superseded"] += 1
            continue
        counts["formats_checked"] += 1
        check_price = row.last_seen_run == run.id
        if not product.price_is_current:
            counts["historical_cards"] += 1
        elif check_price:
            counts["prices_checked"] += 1
        else:
            counts["missing_or_other_price_run"] += 1
        delta = differences(run.code, product, row, check_price=check_price)
        if check_price and product.price_is_current and compare_offers:
            observed = row.last_seen.astimezone(UTC).date()
            replayed = web_offers(index.attach(product), observed)
            counts["web_offers_checked"] += sum(replayed.values())
            if replayed != offers.get(row.id, Counter()):
                delta.append("web_promotions")
        if delta:
            counts["changed_products"] += 1
            changed.update(delta)
            for key in delta:
                if len(examples[key]) < 10:
                    examples[key].append(row.id)
    complete = (
        run.status == "succeeded"
        and counts["indexes"] == 1
        and counts["verified_files"] == len(pages)
        and not counts["missing_linked_pages"]
        and not counts["run_prices_without_card"]
        and not counts["unresolved_cards"]
        and counts["formats_checked"] == run.products_seen == counts["unique_products"]
        and not counts["missing_or_other_price_run"]
    )
    return {
        "run": run_id,
        "chain": run.code,
        "status": run.status,
        "products_seen": run.products_seen,
        "catalog_complete": complete,
        "web_offers_comparable": compare_offers,
        "offer_errors": offer_errors,
        "counts": counts,
        "differences": changed,
        "sample_product_ids": examples,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_ids", type=int, nargs="+")
    args = parser.parse_args()
    reports = [check(run_id) for run_id in args.run_ids]
    print(json.dumps(reports, indent=2))
    raise SystemExit(int(any(not r["catalog_complete"] or r["differences"] for r in reports)))
