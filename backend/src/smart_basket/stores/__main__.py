"""`smart-basket-stores`: import the supermarkets of León from OpenStreetMap."""

import argparse
import logging
import sys

from smart_basket.config import get_settings
from smart_basket.stores.directory import run_directory_sync
from smart_basket.stores.osm import BoundingBox, OverpassClient, OverpassError, fetch_stores
from smart_basket.stores.store import (
    StoreSetupError,
    count_by_chain,
    fill_municipalities,
    import_stores,
    log_store_summary,
)

log = logging.getLogger("smart_basket.stores")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="smart-basket-stores")
    commands = parser.add_subparsers(dest="command", required=True)
    importer = commands.add_parser("import", help="fetch the stores and load them")
    importer.add_argument(
        "--dry-run",
        action="store_true",
        help="fetch and parse without touching the database",
    )
    commands.add_parser("municipalities", help="name the town of the stores that have none")
    commands.add_parser(
        "directory", help="match the chains' own store lists, fill addresses, add missing stores"
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        if args.command == "directory":
            with OverpassClient(url=settings.overpass_url) as client:
                summary = run_directory_sync(settings, client)
            print(summary.message())
            for line in summary.added:
                print(f"  added {line}")
            for line in summary.unplaced:
                print(f"  not placed {line}")
            for store_id in summary.unlisted:
                print(f"  ours, not listed: store {store_id}")
            return 1 if summary.errors else 0
        if args.command == "municipalities":
            with OverpassClient(url=settings.overpass_url) as client:
                print(f"towns named: {fill_municipalities(client)}")
            return 0
        bbox = BoundingBox.parse(settings.stores_bbox)
        with OverpassClient(url=settings.overpass_url) as client:
            observations = fetch_stores(client, bbox)
            if args.dry_run:
                for chain_code, count in count_by_chain(observations).items():
                    print(f"{chain_code}: {count}")
                return 0
            summary = import_stores(observations, bbox)
            log_store_summary(summary)
            print(f"towns named: {fill_municipalities(client)}")
        for chain_code, count in summary.per_chain.items():
            print(f"{chain_code}: {count}")
    except StoreSetupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (ValueError, OverpassError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
