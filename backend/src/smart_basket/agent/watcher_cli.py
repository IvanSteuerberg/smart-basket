"""Command line of the price watcher (ADR 0022, iteration 19). Implemented in E1."""

from __future__ import annotations

import argparse
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    """Command line entry point of `smart-basket-watcher`."""
    parser = argparse.ArgumentParser(
        prog="smart-basket-watcher",
        description="Ejecuta el agente vigilante de precios (ADR 0022).",
    )
    parser.parse_args(argv)
    print("smart-basket-watcher: todavia no implementado (I19 E1)")
    return 1


if __name__ == "__main__":  # pragma: no cover - console entry point
    raise SystemExit(main())
