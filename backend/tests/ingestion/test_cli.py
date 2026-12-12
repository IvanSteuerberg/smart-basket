"""The manual ingestion CLI: argument validation, the adapter registry and per-zone failures."""

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from smart_basket.config import Settings
from smart_basket.ingestion import ImageBackfillSummary, IngestSetupError
from smart_basket.ingestion import __main__ as cli
from smart_basket.ingestion.__main__ import ChainEntry
from smart_basket.ingestion.backfill import PromotionBackfillSummary, RunPromotionBackfill
from smart_basket.ingestion.resize import ResizeSummary


class FakeAdapter:
    """A chain adapter that never touches the network."""

    def __init__(self, *, delay: float) -> None:
        self.delay = delay

    def crawl(self, zone_code, *, max_categories=None):
        return iter(())

    def close(self) -> None:
        pass


def configure(
    monkeypatch,
    warehouses: str = "W1,W2",
    *,
    chains: tuple[str, ...] = ("mercadona",),
) -> None:
    """Replace the registry with fake chains and the settings with fake zones."""
    settings = Settings(
        _env_file=None,
        mercadona_warehouses=warehouses,
        dia_zones="24001",
        ingest_delay_seconds=0,
    )
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    entries = {
        "mercadona": ChainEntry(FakeAdapter, zones=lambda s: s.mercadona_warehouse_codes),
    }
    if "dia" in chains:
        entries["dia"] = ChainEntry(FakeAdapter, zones=lambda s: s.dia_zone_codes)
    monkeypatch.setattr(cli, "ADAPTERS", entries)


def record_ingest(monkeypatch) -> list[str]:
    """Patch the store with a recorder and return the zones it was called with, in order."""
    calls: list[str] = []

    def fake_ingest(adapter, zone, *, data_dir, max_categories=None):
        calls.append(zone)
        return SimpleNamespace(
            run_id=1,
            chain_code="mercadona",
            zone_code=zone,
            status="succeeded",
            products_seen=1,
            prices_changed=0,
            errors=(),
        )

    monkeypatch.setattr(cli, "ingest_catalog", fake_ingest)
    return calls


def test_negative_max_categories_is_rejected(monkeypatch):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["mercadona", "--max-categories", "-1"])

    assert exit_info.value.code == 2


@pytest.mark.parametrize("conflict", [["--max-categories", "2"], ["--dry-run"]])
def test_backfill_images_is_exclusive_with_the_crawl_modes(monkeypatch, conflict):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["mercadona", "--backfill-images", *conflict])

    assert exit_info.value.code == 2


def test_backfill_images_prints_the_summary_without_creating_an_adapter(monkeypatch, capsys):
    calls = []

    def fake_backfill(chain, *, data_dir):
        calls.append((chain, data_dir))
        return ImageBackfillSummary(updated=3, unchanged=1, missing=0, responses_skipped=0)

    def no_adapter(**kwargs):
        raise AssertionError("the backfill must not build a network adapter")

    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None, data_dir="data"))
    monkeypatch.setattr(cli, "backfill_images", fake_backfill)
    monkeypatch.setattr(cli, "ADAPTERS", {"mercadona": ChainEntry(no_adapter, lambda s: [])})

    assert cli.main(["mercadona", "--backfill-images"]) == 0
    assert calls[0][0] == "mercadona"
    assert capsys.readouterr().out.strip() == "images: 3 updated, 1 unchanged, 0 without image"


def test_setup_error_prints_one_line_and_exits_with_code_two(monkeypatch, capsys):
    configure(monkeypatch, "W1")

    def fake_ingest(adapter, zone, *, data_dir, max_categories=None):
        raise IngestSetupError("chain 'mercadona' not found; run `smart-basket-seed` first")

    monkeypatch.setattr(cli, "ingest_catalog", fake_ingest)

    assert cli.main(["mercadona"]) == 2
    captured = capsys.readouterr()
    assert captured.err.strip() == (
        "error: chain 'mercadona' not found; run `smart-basket-seed` first"
    )


def test_a_failing_zone_does_not_stop_the_next(monkeypatch):
    configure(monkeypatch)
    calls = []

    def fake_ingest(adapter, zone, *, data_dir, max_categories=None):
        calls.append(zone)
        if zone == "W1":
            raise RuntimeError("boom")
        return SimpleNamespace(
            run_id=2,
            chain_code="mercadona",
            zone_code=zone,
            status="succeeded",
            products_seen=1,
            prices_changed=0,
            errors=(),
        )

    monkeypatch.setattr(cli, "ingest_catalog", fake_ingest)

    assert cli.main(["mercadona"]) == 1
    assert calls == ["W1", "W2"]


@pytest.mark.parametrize("flag", ["--zone", "--warehouse"])
def test_zone_and_warehouse_flags_are_aliases(monkeypatch, flag):
    configure(monkeypatch)
    calls = record_ingest(monkeypatch)

    assert cli.main(["mercadona", flag, "3683"]) == 0
    assert calls == ["3683"]


def test_chain_choices_and_zones_come_from_the_registry(monkeypatch):
    configure(monkeypatch, chains=("mercadona", "dia"))
    calls = record_ingest(monkeypatch)

    assert cli.main(["dia"]) == 0
    assert calls == ["24001"]

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["alcampo"])

    assert exit_info.value.code == 2


def test_resize_prints_the_summary_without_creating_an_adapter(monkeypatch, capsys):
    summary = ResizeSummary(filled={"lupa": 2}, rejected={"lupa": 1}, still_missing={"lupa": 3})
    calls = []

    def fake_resize(database_url, *, dry_run=False):
        calls.append((database_url, dry_run))
        return summary

    def no_adapter(**kwargs):
        raise AssertionError("resize must not build a network adapter")

    monkeypatch.setattr(
        cli, "get_settings", lambda: Settings(_env_file=None, database_url="postgresql://test/db")
    )
    monkeypatch.setattr(cli, "resize_missing_sizes", fake_resize)
    monkeypatch.setattr(cli, "resize_count_sizes", fake_resize)
    monkeypatch.setattr(cli, "resize_weight_ranges", fake_resize)
    monkeypatch.setattr(cli, "resize_packs", fake_resize)
    monkeypatch.setattr(cli, "resize_sold_by_kilo", fake_resize)
    monkeypatch.setattr(cli, "_sync_comparable_sizes", lambda url: calls.append((url, "sync")))
    monkeypatch.setattr(cli, "ADAPTERS", {"mercadona": ChainEntry(no_adapter, lambda s: [])})

    assert cli.main(["--resize"]) == 0
    # The comparable sizes are derived again once the repairs changed the stated ones.
    assert calls == [("postgresql://test/db", False)] * 5 + [("postgresql://test/db", "sync")]
    assert capsys.readouterr().out == (summary.message() + "\n") * 5


def test_resize_dry_run_passes_the_flag_without_creating_an_adapter(monkeypatch, capsys):
    summary = ResizeSummary(filled={"lupa": 1}, dry_run=True)
    calls = []

    def fake_resize(database_url, *, dry_run=False):
        calls.append((database_url, dry_run))
        return summary

    def no_adapter(**kwargs):
        raise AssertionError("resize must not build a network adapter")

    monkeypatch.setattr(
        cli, "get_settings", lambda: Settings(_env_file=None, database_url="postgresql://test/db")
    )
    monkeypatch.setattr(cli, "resize_missing_sizes", fake_resize)
    monkeypatch.setattr(cli, "resize_count_sizes", fake_resize)
    monkeypatch.setattr(cli, "resize_weight_ranges", fake_resize)
    monkeypatch.setattr(cli, "resize_packs", fake_resize)
    monkeypatch.setattr(cli, "resize_sold_by_kilo", fake_resize)
    monkeypatch.setattr(cli, "ADAPTERS", {"mercadona": ChainEntry(no_adapter, lambda s: [])})

    assert cli.main(["--resize-dry-run"]) == 0
    assert calls == [("postgresql://test/db", True)] * 5
    assert capsys.readouterr().out == (summary.message() + "\n") * 5


@pytest.mark.parametrize(
    "conflict", [["--max-categories", "2"], ["--dry-run"], ["--backfill-images"]]
)
def test_backfill_promotions_is_exclusive_with_the_other_modes(monkeypatch, conflict):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["mercadona", "--backfill-promotions", *conflict])

    assert exit_info.value.code == 2


@pytest.mark.parametrize("chain", ["mercadona", "carrefour"])
def test_backfill_promotions_refuses_a_chain_without_an_archived_parser(monkeypatch, capsys, chain):
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None, data_dir="data"))

    assert cli.main([chain, "--backfill-promotions"]) == 2
    assert (
        capsys.readouterr()
        .err.strip()
        .startswith(f"error: no archived offer parser for chain '{chain}'")
    )


@pytest.mark.parametrize("chain", ["lupa", "alimerka", "elcorteingles"])
def test_backfill_promotions_accepts_the_html_chains(monkeypatch, capsys, chain):
    calls = []

    def fake_backfill(chain, *, data_dir, zone_code=None):
        calls.append((chain, data_dir, zone_code))
        return PromotionBackfillSummary(runs=(), skipped_runs=0)

    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None, data_dir="data"))
    monkeypatch.setattr(cli, "backfill_promotions", fake_backfill)

    assert cli.main([chain, "--backfill-promotions"]) == 0
    assert calls == [(chain, Path("data"), None)]
    assert "promotions: 0 runs" in capsys.readouterr().out


def test_backfill_promotions_prints_a_line_per_run_and_the_total(monkeypatch, capsys):
    summary = PromotionBackfillSummary(
        runs=(
            RunPromotionBackfill(
                run_id=7,
                zone_code="24001",
                day=date(2026, 11, 20),
                status="succeeded",
                files=2,
                inserted=1,
            ),
        ),
        skipped_runs=1,
    )
    calls = []

    def fake_backfill(chain, *, data_dir, zone_code=None):
        calls.append((chain, data_dir, zone_code))
        return summary

    def no_adapter(**kwargs):
        raise AssertionError("the backfill must not build a network adapter")

    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None, data_dir="data"))
    monkeypatch.setattr(cli, "backfill_promotions", fake_backfill)
    monkeypatch.setattr(cli, "ADAPTERS", {"dia": ChainEntry(no_adapter, lambda s: [])})

    assert cli.main(["dia", "--backfill-promotions", "--zone", "24001"]) == 0
    assert calls == [("dia", Path("data"), "24001")]
    printed = capsys.readouterr().out.splitlines()
    assert printed == [summary.runs[0].message(), summary.message()]
    assert "1 windows inserted" in printed[-1]
    assert "1 runs skipped" in printed[-1]


def test_dry_run_prints_each_zone_without_persisting(monkeypatch, capsys):
    configure(monkeypatch, "W1,W2")
    monkeypatch.setattr(
        cli, "ingest_catalog", lambda *args, **kwargs: pytest.fail("dry run must not persist")
    )

    assert cli.main(["mercadona", "--dry-run"]) == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed == [
        "W1: categories=0 products=0 responses=0 errors=0 status=succeeded complete=False",
        "W2: categories=0 products=0 responses=0 errors=0 status=succeeded complete=False",
    ]
