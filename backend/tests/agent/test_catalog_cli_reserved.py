"""I21 reserved CLI subcommands: they parse, and the pending ones say so."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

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


def test_centroids_refreshes_the_configured_embedding_model(monkeypatch, capsys):
    session = object()
    calls = []
    monkeypatch.setattr(catalog_cli, "get_settings", lambda: object())
    monkeypatch.setattr(
        catalog_cli,
        "embedding_provider_from_settings",
        lambda settings: SimpleNamespace(model="fake-embedding"),
    )
    monkeypatch.setattr(catalog_cli, "session_scope", lambda: nullcontext(session))
    monkeypatch.setattr(
        catalog_cli,
        "refresh_centroids",
        lambda s, canonical_ids, *, model: calls.append((s, canonical_ids, model)) or 3,
    )

    assert catalog_cli.main(["centroids"]) == 0

    assert calls == [(session, None, "fake-embedding")]
    assert "canonicals updated: 3" in capsys.readouterr().out


def test_centroids_dry_run_rolls_the_savepoint_back(monkeypatch, capsys):
    rolled_back = []
    nested = SimpleNamespace(rollback=lambda: rolled_back.append(True))
    session = SimpleNamespace(begin_nested=lambda: nested)
    monkeypatch.setattr(catalog_cli, "get_settings", lambda: object())
    monkeypatch.setattr(
        catalog_cli,
        "embedding_provider_from_settings",
        lambda settings: SimpleNamespace(model="fake-embedding"),
    )
    monkeypatch.setattr(catalog_cli, "session_scope", lambda: nullcontext(session))
    monkeypatch.setattr(catalog_cli, "_canonical_ids_with_products", lambda s, limit: [1, 2])
    renew = []
    monkeypatch.setattr(
        catalog_cli,
        "refresh_centroids",
        lambda s, canonical_ids, *, model: renew.append(canonical_ids) or 2,
    )

    assert catalog_cli.main(["centroids", "--dry-run", "--limit", "2"]) == 0

    assert renew == [[1, 2]]
    assert rolled_back == [True]
    assert "canonicals that would change: 2" in capsys.readouterr().out
