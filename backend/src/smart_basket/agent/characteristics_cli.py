"""`python -m smart_basket.agent.characteristics_cli`: import agreed values, report coverage.

`import` stores what the two models agree on and writes the pairs the tiebreak has to settle, so
the batch round on the free models can continue without the paid API. `report` shows, family by
family, how many applicable pairs are filled and which separating characteristics are still
missing: what a schema fix or another extraction has to close before E2 is done.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from smart_basket.agent.characteristic_import import (
    ImportReport,
    coverage,
    import_answers,
)
from smart_basket.agent.characteristic_review import apply_corrections, undo_corrections
from smart_basket.db import session_scope

#: Column labels of the coverage table, in the order the rows print them.
_COVERAGE_HEADERS = (
    "family",
    "products",
    "pairs",
    "filled",
    "missing",
    "value",
    "n/a",
    "unknown",
    "rule",
    "agreed",
    "tie",
    "author",
    "separating missing",
)
#: Columns printed left-aligned: the family key and the free text at the end.
_LEFT_ALIGNED = (0, len(_COVERAGE_HEADERS) - 1)


def build_parser() -> argparse.ArgumentParser:
    """The command-line parser, also used by the tests to check every option parses."""
    parser = argparse.ArgumentParser(
        prog="python -m smart_basket.agent.characteristics_cli",
        description="Characteristics of the families: import what two models agree on and "
        "report the coverage (decision 0031).",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    importer = commands.add_parser("import", help="store what the two models agree on")
    importer.add_argument("--a", type=Path, required=True, help="answers of the first model")
    importer.add_argument("--b", type=Path, required=True, help="answers of the second model")
    importer.add_argument("--tiebreak", type=Path, default=None, help="answers of the third model")
    importer.add_argument("--dry-run", action="store_true", help="write and roll everything back")
    importer.add_argument(
        "--pending", type=Path, default=None, help="write the pairs the tiebreak must settle"
    )
    importer.add_argument("--report", type=Path, default=None, help="write the import report")

    corrector = commands.add_parser("correct", help="correct the values a reviewer found false")
    corrector.add_argument("file", type=Path, help='JSON list of {"id", "c", "v"}')
    corrector.add_argument("--model", required=True, help="who reviewed them")
    corrector.add_argument("--undo-file", type=Path, required=True, help="the rows as they were")
    corrector.add_argument("--dry-run", action="store_true", help="write and roll everything back")
    undo = commands.add_parser("undo-correct", help="put back the rows of an undo file")
    undo.add_argument("file", type=Path)

    reporter = commands.add_parser("report", help="coverage of the characteristics per family")
    reporter.add_argument("--family", default=None, help="only this family key")
    reporter.add_argument("--json", type=Path, default=None, help="write the coverage as JSON")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Command line entry point of the characteristics import and report."""
    args = build_parser().parse_args(argv)
    if args.command == "import":
        return _import(args)
    if args.command == "correct":
        return _correct(args)
    if args.command == "undo-correct":
        with session_scope() as session:
            restored = undo_corrections(session, json.loads(args.file.read_text(encoding="utf-8")))
        print(f"characteristics: restored={restored}")
        return 0
    return _report(args)


def _correct(args: argparse.Namespace) -> int:
    corrections = json.loads(args.file.read_text(encoding="utf-8"))
    with session_scope() as session:
        report = apply_corrections(session, corrections, args.model)
        # Before the commit: a review that cannot be undone is not applied.
        _write_json(args.undo_file, report.before)
        if args.dry_run:
            session.rollback()
    for (key, old, new), count in report.changes.most_common(40):
        print(f"{count:6} {key}: {old} -> {new}")
    refused = ", ".join(f"{count} {why}" for why, count in report.refused.items()) or "none"
    print(
        f"characteristics: corrected={report.corrected}, unchanged={report.unchanged}, "
        f"refused: {refused}" + (" (dry run)" if args.dry_run else "")
    )
    return 0


def _import(args: argparse.Namespace) -> int:
    with session_scope() as session:
        try:
            report = import_answers(session, args.a, args.b, args.tiebreak, dry_run=args.dry_run)
        except (OSError, ValueError) as error:
            raise SystemExit(str(error)) from error
    # Written once the transaction has closed: a failed commit leaves no files behind.
    if args.pending is not None:
        _write_lines(args.pending, report.pending_items)
    if args.report is not None:
        _write_json(args.report, _import_payload(report, dry_run=args.dry_run))
    print(_import_line(report, dry_run=args.dry_run))
    return 0


def _report(args: argparse.Namespace) -> int:
    with session_scope() as session:
        try:
            rows = coverage(session, args.family)
        except ValueError as error:
            raise SystemExit(str(error)) from error
    if args.json is not None:
        _write_json(args.json, rows)
    _print_coverage(rows)
    return 0


def _import_line(report: ImportReport, *, dry_run: bool) -> str:
    line = (
        f"characteristics: stored={report.stored} "
        f"(agreed={report.agreed}, tiebreak={report.tiebreak}, rule={report.rule}), "
        f"pending={report.pending}, invalid={report.invalid}, "
        f"skipped={report.skipped_products}"
    )
    return line + (" (dry run)" if dry_run else "")


def _import_payload(report: ImportReport, *, dry_run: bool) -> dict[str, Any]:
    return {
        "dry_run": dry_run,
        "stored": report.stored,
        "rule": report.rule,
        "agreed": report.agreed,
        "tiebreak": report.tiebreak,
        "pending": report.pending,
        "invalid": report.invalid,
        "skipped_products": report.skipped_products,
        "new_values": [
            {"family": family, "characteristic": characteristic, "text": text, "answers": count}
            for (family, characteristic, text), count in sorted(report.new_values.items())
        ],
        "pending_items": report.pending_items,
    }


def _print_coverage(rows: Sequence[dict]) -> None:
    if not rows:
        print("characteristics: no family with a schema")
        return
    table = [_coverage_cells(row) for row in rows]
    widths = [
        max([len(header), *(len(line[index]) for line in table)])
        for index, header in enumerate(_COVERAGE_HEADERS)
    ]
    print(_aligned(_COVERAGE_HEADERS, widths))
    for line in table:
        print(_aligned(line, widths))


def _coverage_cells(row: dict) -> tuple[str, ...]:
    return (
        str(row["family"]),
        str(row["products"]),
        str(row["pairs"]),
        str(row["filled"]),
        str(row["missing"]),
        str(row["by_status"]["value"]),
        str(row["by_status"]["not_applicable"]),
        str(row["by_status"]["unknown"]),
        str(row["by_source"]["rule"]),
        str(row["by_source"]["agreed"]),
        str(row["by_source"]["tiebreak"]),
        str(row["by_source"]["author"]),
        ", ".join(row["missing_separating"]) or "-",
    )


def _aligned(cells: Sequence[str], widths: Sequence[int]) -> str:
    return "  ".join(
        cell.ljust(width) if index in _LEFT_ALIGNED else cell.rjust(width)
        for index, (cell, width) in enumerate(zip(cells, widths, strict=True))
    )


def _write_lines(path: Path, items: Sequence[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in items), encoding="utf-8"
    )


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":  # pragma: no cover - console entry point
    raise SystemExit(main())
