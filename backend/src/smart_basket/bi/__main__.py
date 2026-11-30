"""`smart-basket-bi`: CLI entrypoint for the BI star-schema refresh (wired in delivery E4)."""

from __future__ import annotations

import argparse


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="smart-basket-bi",
        description="Refresh the Smart Basket BI star schema (dimensions and facts).",
    )
    parser.parse_args(argv)
    raise SystemExit("smart-basket-bi refresh is not wired yet (delivery E4).")


if __name__ == "__main__":
    raise SystemExit(main())
