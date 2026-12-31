"""`smart-basket-ingest`: crawl one chain manually, optionally without touching the database."""

import argparse
import logging
import re
import sys
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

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
from smart_basket.ingestion.eci_grid import EciGridAdapter
from smart_basket.ingestion.eci_visible import EciVisibleAdapter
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
        adapter=EciGridAdapter,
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


def eci_profile_options(settings: Settings, zone: str) -> dict[str, Path]:
    """Bind the scheduled reader and manual checks to the same guest per postcode."""
    root = settings.eci_guest_profile_root
    if root is None:
        return {}
    if not root.is_absolute() or not re.fullmatch(r"[0-9]{5}", zone):
        raise ValueError("Expected an absolute ECI guest root and a five-digit postcode")
    profile = root / zone
    if profile.is_symlink():
        raise ValueError("ECI guest profile must be a dedicated directory")
    return {"profile_dir": profile}


def visible_catalog(data_dir: Path, zone: str) -> EciVisibleAdapter | None:
    """Only an absent or empty daily folder permits a live ECI read."""
    if zone != "24001":
        return None
    madrid = ZoneInfo("Europe/Madrid")
    today = datetime.now(madrid).date()
    folder = data_dir / "eci-visible" / zone / today.isoformat()
    try:
        if not any(folder.iterdir()):
            return None
    except FileNotFoundError:
        return None
    adapter = EciVisibleAdapter(folder, require_stock=True)
    stamp = adapter.captured_at
    if stamp is None or stamp.astimezone(madrid).date() != today:
        raise ValueError(f"expected ECI captures from {today} in {folder}")
    log.info(
        "using ECI captures in %s, source %s, observed at %s", folder, adapter.source_zone, stamp
    )
    return adapter


def stage_eci_captures(source: Path, data_dir: Path) -> Path:
    """Validate a private copy and expose all eleven sections to the worker in one rename."""
    today = datetime.now(ZoneInfo("Europe/Madrid")).date().isoformat()
    relative = Path("eci-visible") / "24001" / today
    target = data_dir / relative
    if target.exists():
        raise ValueError(f"ECI capture folder already exists for {today}")
    if not source.is_dir() or source.is_symlink():
        raise ValueError("Expected a directory of ECI product fragments")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent, prefix=".staging-") as root:
        staged = Path(root) / relative
        staged.mkdir(parents=True)
        for file in source.iterdir():
            if file.suffix != ".json" or file.is_symlink() or not file.is_file():
                raise ValueError("Only regular JSON fragments belong in an ECI capture")
            copyfile(file, staged / file.name)
        # Reuse the scheduled reader, including its Madrid date and postcode checks.
        catalog = visible_catalog(Path(root), "24001")
        if catalog is None or not catalog.complete:
            raise ValueError("Expected all eleven ECI sections captured today")
        if datetime.now(ZoneInfo("Europe/Madrid")).date().isoformat() != today:
            raise ValueError("Madrid date changed during ECI validation")
        staged.rename(target)
    return target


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
    parser.add_argument(
        "--require-captures",
        action="store_true",
        help="only use today's local ECI captures, even when the folder is missing",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check-eci-profile",
        action="store_true",
        help="read one live listing with the worker guest, ignoring captures, without DB writes",
    )
    mode.add_argument(
        "--stage-captures",
        type=Path,
        metavar="DIR",
        help="validate and stage today's guest ECI listings for the worker without ingesting",
    )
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
    if args.require_captures and (
        args.chain != "elcorteingles"
        or args.max_categories is not None
        or args.stage_captures is not None
        or args.backfill_images
        or args.backfill_promotions
        or args.backfill_quality
        or args.expire_offers
        or args.resize
        or args.resize_dry_run
    ):
        parser.error("--require-captures requires an ECI catalog run or dry run")

    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.check_eci_profile:
        if (
            args.chain != "elcorteingles"
            or args.require_captures
            or args.zone not in settings.elcorteingles_zone_codes
            or settings.eci_guest_profile_root is None
        ):
            parser.error("profile check requires elcorteingles, a configured --zone and guest root")
        args.dry_run = True
        args.max_categories = 1
    if args.stage_captures is not None:
        if args.chain != "elcorteingles" or args.zone not in (None, "24001"):
            parser.error("--stage-captures requires elcorteingles and zone 24001")
        try:
            staged = stage_eci_captures(args.stage_captures, settings.data_dir)
        except (OSError, ValueError) as exc:
            print(f"ECI capture rejected: {exc}", file=sys.stderr)
            return 1
        print(f"Validated ECI files for the scheduled job in {staged}")
        return 0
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
    if args.require_captures and not zones:
        parser.error("no ECI delivery postcode configured")
    live = None
    failed = False
    with ExitStack() as stack:
        for zone in zones:
            adapter = None
            try:
                local = (
                    visible_catalog(settings.data_dir, zone)
                    if args.chain == "elcorteingles" and not args.check_eci_profile
                    else None
                )
                if local is not None:
                    if args.max_categories is not None:
                        parser.error("ECI captures require a full run without --max-categories")
                    adapter = local
                    for section in local.sections:
                        print(
                            f"{section.slug}: {section.distinct}/{section.total} "
                            f"fragments={section.fragments} complete={section.complete}"
                        )
                else:
                    if args.require_captures:
                        print(f"{zone}: no ECI captures for today", file=sys.stderr)
                        failed = True
                        continue
                    if args.chain == "elcorteingles":
                        adapter = entry.adapter(
                            delay=settings.ingest_delay_seconds,
                            **eci_profile_options(settings, zone),
                        )
                    else:
                        if live is None:
                            live = entry.adapter(delay=settings.ingest_delay_seconds)
                            stack.callback(live.close)
                        adapter = live
                if args.dry_run:
                    result = collect(adapter, zone, max_categories=args.max_categories)
                    print(
                        f"{zone}: categories={len(result.categories)} "
                        f"products={len(result.products)} responses={len(result.raw)} "
                        f"errors={len(result.errors)} status={result.status} "
                        f"complete={result.complete}"
                    )
                    failed |= result.status == "failed" or (
                        local is not None and not result.complete
                    )
                    if args.check_eci_profile:
                        failed |= bool(result.errors) or not result.products
                    continue
                summary = ingest_catalog(
                    adapter,
                    zone,
                    data_dir=settings.data_dir,
                    max_categories=args.max_categories,
                    **({"now": local.captured_at} if local is not None else {}),
                )
                log_ingest_summary(summary)
                failed |= (
                    summary.status == "failed"
                    or (local is not None and not summary.complete)
                    or (args.chain == "elcorteingles" and summary.status == "partial")
                )
            except IngestSetupError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            except Exception:
                log.exception(
                    "catalog ingestion failed for zone %s of chain %s; continuing with the rest",
                    zone,
                    args.chain,
                )
                failed = True
            finally:
                if args.chain == "elcorteingles" and adapter is not None and local is None:
                    adapter.close()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
