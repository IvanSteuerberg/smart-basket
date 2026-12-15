"""`smart-basket-ingest`: crawl one chain manually, optionally without touching the database."""

import argparse
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass

from smart_basket.config import Settings, get_settings
from smart_basket.ingestion.alcampo import AlcampoAdapter
from smart_basket.ingestion.aldi import AldiAdapter
from smart_basket.ingestion.alimerka import AlimerkaAdapter
from smart_basket.ingestion.backfill import (
    PromotionBackfillError,
    backfill_catalog_quality,
    backfill_images,
    backfill_promotions,
)
from smart_basket.ingestion.base import ChainAdapter, collect
from smart_basket.ingestion.carrefour import CarrefourAdapter
from smart_basket.ingestion.dia import DiaAdapter
from smart_basket.ingestion.elcorteingles import ElCorteInglesAdapter
from smart_basket.ingestion.eleclerc import ELeclercAdapter
from smart_basket.ingestion.froiz import FroizAdapter
from smart_basket.ingestion.gadis import GadisAdapter
from smart_basket.ingestion.lidl import LidlAdapter
from smart_basket.ingestion.lupa import LupaAdapter
from smart_basket.ingestion.mercadona import MercadonaAdapter
from smart_basket.ingestion.resize import (
    resize_count_sizes,
    resize_missing_sizes,
    resize_packs,
    resize_sold_by_kilo,
    resize_weight_ranges,
)
from smart_basket.ingestion.store import (
    IngestSetupError,
    expire_offers,
    ingest_catalog,
    log_ingest_summary,
)

log = logging.getLogger("smart_basket.ingestion")


@dataclass(frozen=True, slots=True)
class ChainEntry:
    """How to build one chain's adapter and which zones it crawls when none is given."""

    adapter: Callable[..., ChainAdapter]
    zones: Callable[[Settings], list[str]]


#: Every chain the CLI and the worker can ingest; supporting a chain is adding one entry here.
ADAPTERS: dict[str, ChainEntry] = {
    "mercadona": ChainEntry(
        adapter=MercadonaAdapter,
        zones=lambda settings: settings.mercadona_warehouse_codes,
    ),
    "dia": ChainEntry(
        adapter=DiaAdapter,
        zones=lambda settings: settings.dia_zone_codes,
    ),
    "gadis": ChainEntry(
        adapter=GadisAdapter,
        zones=lambda settings: settings.gadis_zone_codes,
    ),
    "alimerka": ChainEntry(
        adapter=AlimerkaAdapter,
        zones=lambda settings: settings.alimerka_zone_codes,
    ),
    "lupa": ChainEntry(
        adapter=LupaAdapter,
        zones=lambda settings: settings.lupa_zone_codes,
    ),
    "froiz": ChainEntry(
        adapter=FroizAdapter,
        zones=lambda settings: settings.froiz_zone_codes,
    ),
    "aldi": ChainEntry(
        adapter=AldiAdapter,
        zones=lambda settings: settings.aldi_zone_codes,
    ),
    "elcorteingles": ChainEntry(
        adapter=ElCorteInglesAdapter,
        zones=lambda settings: settings.elcorteingles_zone_codes,
    ),
    "lidl": ChainEntry(
        adapter=LidlAdapter,
        zones=lambda settings: settings.lidl_zone_codes,
    ),
    "eleclerc": ChainEntry(
        adapter=ELeclercAdapter,
        zones=lambda settings: settings.eleclerc_zone_codes,
    ),
    "carrefour": ChainEntry(
        adapter=CarrefourAdapter,
        zones=lambda settings: settings.carrefour_zone_codes,
    ),
    "alcampo": ChainEntry(
        adapter=AlcampoAdapter,
        zones=lambda settings: settings.alcampo_zone_codes,
    ),
}


def _non_negative_int(value: str) -> int:
    """Argparse type for counts that cannot be negative."""
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return number


def _sync_comparable_sizes(database_url: str) -> None:
    """Derive again the comparable sizes after a repair changed the stated ones."""
    from smart_basket.db import session_scope
    from smart_basket.matching.comparable import sync_comparable_sizes

    with session_scope(database_url) as session:
        print(sync_comparable_sizes(session).message())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="smart-basket-ingest")
    parser.add_argument(
        "chain",
        nargs="?",
        choices=sorted(ADAPTERS),
        help="chain to crawl; not needed with --backfill-quality, --resize or --resize-dry-run",
    )
    parser.add_argument(
        "--zone",
        "--warehouse",
        dest="zone",
        help="zone code (warehouse, postal code, sale point); defaults to the chain's zones",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--max-categories",
        type=_non_negative_int,
        default=None,
        help="crawl only the first N level 2 categories (the run is then incomplete)",
    )
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="crawl and parse without touching the database",
    )
    mode.add_argument(
        "--backfill-images",
        action="store_true",
        help="fill product photos from the saved raw responses, without crawling",
    )
    mode.add_argument(
        "--backfill-promotions",
        action="store_true",
        help="write the web offer windows the saved raw responses show, without crawling",
    )
    mode.add_argument(
        "--backfill-quality",
        action="store_true",
        help="reparse multipacks, sanitize unit prices and fill dietary tags, without crawling",
    )
    mode.add_argument(
        "--expire-offers",
        action="store_true",
        help="end the dated offers whose last day has passed, without crawling",
    )
    mode.add_argument(
        "--resize",
        action="store_true",
        help="fill missing product sizes and unit prices, without crawling",
    )
    mode.add_argument(
        "--resize-dry-run",
        action="store_true",
        help="show what --resize would fill without writing anything",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.resize or args.resize_dry_run:
        summary = resize_missing_sizes(settings.database_url, dry_run=args.resize_dry_run)
        print(summary.message())
        counts = resize_count_sizes(settings.database_url, dry_run=args.resize_dry_run)
        print(counts.message())
        ranges = resize_weight_ranges(settings.database_url, dry_run=args.resize_dry_run)
        print(ranges.message())
        packs = resize_packs(settings.database_url, dry_run=args.resize_dry_run)
        print(packs.message())
        kilos = resize_sold_by_kilo(settings.database_url, dry_run=args.resize_dry_run)
        print(kilos.message())
        if not args.resize_dry_run:
            _sync_comparable_sizes(settings.database_url)
        return 0
    if args.expire_offers:
        print(expire_offers(settings.database_url, timezone=settings.timezone).message())
        return 0
    if args.backfill_quality:
        print(backfill_catalog_quality(settings.database_url).message())
        _sync_comparable_sizes(settings.database_url)
        return 0
    if args.chain is None:
        parser.error(
            "a chain is required unless --backfill-quality, --expire-offers, --resize or "
            "--resize-dry-run is used"
        )
    if args.backfill_images:
        summary = backfill_images(args.chain, data_dir=settings.data_dir)
        print(summary.message())
        return 0
    if args.backfill_promotions:
        try:
            summary = backfill_promotions(
                args.chain, data_dir=settings.data_dir, zone_code=args.zone
            )
        except PromotionBackfillError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        for line in summary.lines():
            print(line)
        return 0
    entry = ADAPTERS[args.chain]
    zones = [args.zone] if args.zone else entry.zones(settings)
    adapter = entry.adapter(delay=settings.ingest_delay_seconds)
    failed = False
    try:
        for zone in zones:
            try:
                if args.dry_run:
                    result = collect(adapter, zone, max_categories=args.max_categories)
                    print(
                        f"{zone}: categories={len(result.categories)} "
                        f"products={len(result.products)} responses={len(result.raw)} "
                        f"errors={len(result.errors)} status={result.status} "
                        f"complete={result.complete}"
                    )
                    failed = failed or result.status == "failed"
                    continue
                summary = ingest_catalog(
                    adapter,
                    zone,
                    data_dir=settings.data_dir,
                    max_categories=args.max_categories,
                )
                log_ingest_summary(summary)
                failed = failed or summary.status == "failed"
            except IngestSetupError:
                raise
            except Exception:
                log.exception(
                    "catalog ingestion failed for zone %s of chain %s; continuing with the rest",
                    zone,
                    args.chain,
                )
                failed = True
    except IngestSetupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        adapter.close()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
