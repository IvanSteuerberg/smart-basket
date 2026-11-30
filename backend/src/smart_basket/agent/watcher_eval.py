"""Command line of the price watcher evaluator (ADR 0022, iteration 19). Implemented in E2."""

from __future__ import annotations

import argparse
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    """Command line entry point of `smart-basket-watcher-eval`."""
    parser = argparse.ArgumentParser(
        prog="smart-basket-watcher-eval",
        description="Evalua politicas del vigilante sobre los escenarios congelados (ADR 0022).",
    )
    parser.parse_args(argv)
    print("smart-basket-watcher-eval: todavia no implementado (I19 E2)")
    return 1


if __name__ == "__main__":  # pragma: no cover - console entry point
    raise SystemExit(main())
