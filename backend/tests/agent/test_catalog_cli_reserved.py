"""I21 reserved CLI subcommands: they parse, and the pending ones say so."""

from __future__ import annotations

import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from smart_basket.agent import catalog_cli
from smart_basket.agent.catalog_metrics import CatalogMetrics, Ratio
from smart_basket.matching.attributes import ClassificationReport

RESERVED = [
    ("centroids", ["--dry-run", "--limit", "5"]),
    ("audit-auto", ["--dry-run", "--sample", "10", "--window-days", "2"]),
]


@pytest.mark.parametrize(("command", "options"), RESERVED)
def test_parser_accepts_options(command: str, options: list[str]) -> None:
    args = catalog_cli.build_parser().parse_args([command, *options])

    assert args.command == command


@pytest.mark.parametrize(
    ("command", "options", "delivery"),
    [
        ("audit-auto", [], "E4"),
    ],
)
def test_main_reports_not_implemented(
    command: str, options: list[str], delivery: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert catalog_cli.main([command, *options]) == 2
    captured = capsys.readouterr()
    assert f"{command}: not implemented yet (I21 {delivery})" in captured.err


def test_metrics_prints_the_measured_json(monkeypatch, capsys: pytest.CaptureFixture[str]) -> None:
    measured = CatalogMetrics(
        r1=Ratio(1.0, 2, 2),
        r2=Ratio(0.5, 1, 2),
        r4_top8=None,
        r4_top1=None,
        r4_skipped=0,
        r5=None,
        r6_auto=Ratio(1.0, 1, 1),
        r6_review=Ratio(0.0, 0, 1),
        new_products=1,
        measured_at="2026-12-06T12:00:00+00:00",
    )
    session = object()
    calls = []
    monkeypatch.setattr(catalog_cli, "session_scope", lambda: nullcontext(session))
    monkeypatch.setattr(
        catalog_cli,
        "catalog_metrics",
        lambda s, *, gold=None: calls.append((s, gold)) or measured,
    )

    assert catalog_cli.main(["metrics", "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["r1"] == {"value": 1.0, "numerator": 2, "denominator": 2}
    assert payload["r5"] is None
    assert calls == [(session, None)]


def test_classify_attributes_writes_a_report(
    tmp_path, monkeypatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report = ClassificationReport(
        tokens_total=3,
        by_rule=2,
        by_llm=1,
        unclassified=0,
        by_class={"identity": 2, "preference": 1},
        llm_calls=1,
        dry_run=True,
    )
    monkeypatch.setattr(catalog_cli, "get_settings", lambda: SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(catalog_cli, "provider_from_settings", lambda settings: None)
    monkeypatch.setattr(catalog_cli, "session_scope", lambda: nullcontext(object()))
    monkeypatch.setattr(catalog_cli, "classify_variant_tokens", lambda *args, **kwargs: report)

    target = tmp_path / "reports" / "r.json"
    assert catalog_cli.main(["classify-attributes", "--dry-run", "--report", str(target)]) == 0

    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["tokens_total"] == 3
    assert payload["dry_run"] is True
    assert "attributes: tokens=3" in capsys.readouterr().out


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
