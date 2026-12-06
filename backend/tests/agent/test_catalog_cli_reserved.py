"""I21 E0b reserved CLI subcommands: they parse and report "not implemented yet"."""

from __future__ import annotations

import pytest

from smart_basket.agent import catalog_cli

RESERVED = [
    ("classify-attributes", ["--dry-run", "--limit", "5", "--batch-size", "10", "--report", "r"]),
    ("merge-keys", ["--dry-run", "--section", "lacteos", "--limit", "5", "--report", "r"]),
    (
        "merge-judged",
        [
            "--dry-run",
            "--section",
            "lacteos",
            "--limit",
            "5",
            "--tau",
            "0.8",
            "--min-trigram",
            "0.3",
        ],
    ),
    ("undo-merge", ["--merge-id", "1"]),
    ("undo-merge", ["--run-id", "00000000-0000-0000-0000-000000000000"]),
    ("centroids", ["--dry-run", "--limit", "5"]),
    ("audit-auto", ["--dry-run", "--sample", "10", "--window-days", "2"]),
    ("metrics", ["--gold", "gold.jsonl", "--json"]),
]


@pytest.mark.parametrize(("command", "options"), RESERVED)
def test_parser_accepts_options(command: str, options: list[str]) -> None:
    args = catalog_cli.build_parser().parse_args([command, *options])

    assert args.command == command


@pytest.mark.parametrize(
    ("command", "options", "delivery"),
    [
        ("classify-attributes", [], "E1"),
        ("merge-keys", [], "E2"),
        ("merge-judged", [], "E2"),
        ("undo-merge", ["--merge-id", "1"], "E2"),
        ("centroids", [], "E3"),
        ("audit-auto", [], "E4"),
        ("metrics", [], "E4"),
    ],
)
def test_main_reports_not_implemented(
    command: str, options: list[str], delivery: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert catalog_cli.main([command, *options]) == 2
    captured = capsys.readouterr()
    assert f"{command}: not implemented yet (I21 {delivery})" in captured.err


def test_undo_merge_needs_an_option() -> None:
    with pytest.raises(SystemExit):
        catalog_cli.build_parser().parse_args(["undo-merge"])
