"""`smart-basket-bi`: CLI entrypoint for the BI star-schema refresh (FR-29, FR-31 to FR-35)."""

from __future__ import annotations

import argparse
import logging
from datetime import date

from smart_basket.bi.facts import DEFAULT_DAYS, refresh_bi
from smart_basket.db import session_scope

log = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smart-basket-bi",
        description="Refresh the Smart Basket BI star schema (dimensions and facts).",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=DEFAULT_DAYS,
        help=f"recompute the last N days up to today (default {DEFAULT_DAYS})",
    )
    parser.add_argument(
        "--backfill", action="store_true", help="recompute from the first day with data"
    )
    parser.add_argument("--start", type=date.fromisoformat, help="first day, YYYY-MM-DD")
    parser.add_argument(
        "--end", type=date.fromisoformat, help="last day, YYYY-MM-DD (default today)"
    )
    parser.add_argument(
        "--seed-baskets", action="store_true", help="load the reference baskets seed first"
    )
    parser.add_argument(
        "--validate", action="store_true", help="cross-check bi against public; exit 1 on issues"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    with session_scope() as session:
        report = refresh_bi(
            session,
            start_date=args.start,
            end_date=args.end,
            days=args.days,
            backfill=args.backfill,
            seed_baskets=args.seed_baskets,
            validate=args.validate,
        )
    print(f"dimensions: {report.dimensions}")
    print(f"facts: {report.facts}")
    if args.seed_baskets:
        print(f"baskets seeded: {report.baskets_seeded}")
    if args.validate:
        for issue in report.validation_issues:
            print(
                f"INCONSISTENT {issue.check} ({issue.detail}): "
                f"expected {issue.expected}, got {issue.actual}"
            )
        if report.validation_issues:
            return 1
        print("validation: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
