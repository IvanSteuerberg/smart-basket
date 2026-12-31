"""Local ECI selection in the manual and scheduled jobs, without HTTP or PostgreSQL."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from smart_basket.config import Settings
from smart_basket.ingestion import __main__ as cli
from smart_basket.worker import jobs

CAPTURE = datetime(2026, 12, 27, 23, 10, tzinfo=UTC)  # December 28 in Madrid.
CHAIN = "elcorteingles"
ZONE = "24001"


@pytest.fixture
def source(monkeypatch, tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, match_after_ingest=False)
    clock = Mock()
    clock.now.side_effect = lambda tz: CAPTURE.astimezone(tz) + timedelta(minutes=5)
    monkeypatch.setattr(cli, "datetime", clock)
    folder = tmp_path / "eci-visible" / ZONE / "2026-12-28"
    folder.mkdir(parents=True)
    live = Mock()
    entries = {CHAIN: cli.ChainEntry(live, lambda _: [ZONE])}
    local = Mock(
        return_value=SimpleNamespace(captured_at=CAPTURE, sections=(), source_zone="24001")
    )
    monkeypatch.setattr(cli, "EciVisibleAdapter", local)
    store = Mock(return_value=SimpleNamespace(status="succeeded", complete=True, errors=()))
    for module in (cli, jobs):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
        monkeypatch.setattr(module, "ADAPTERS", entries)
        monkeypatch.setattr(module, "ingest_catalog", store)
        monkeypatch.setattr(module, "log_ingest_summary", lambda _: None)
    monkeypatch.setattr(jobs, "_follow_merges_step", lambda: None)
    return SimpleNamespace(folder=folder, live=live, local=local, store=store, settings=settings)


@pytest.mark.parametrize("scheduled", [True, False])
def test_capture_time_is_preserved_in_both_jobs(source, scheduled):
    (source.folder / "page.json").touch()
    if scheduled:
        jobs.ingest_catalogs()
    else:
        assert cli.main([CHAIN]) == 0
    source.local.assert_called_once_with(source.folder, require_stock=True)
    source.live.assert_not_called()
    source.store.assert_called_once()
    assert source.store.call_args.args == (source.local.return_value, ZONE)
    assert source.store.call_args.kwargs["now"] == CAPTURE


@pytest.mark.parametrize("failure", ["invalid", "stale", "partial", "database"])
def test_failed_capture_never_triggers_a_live_run_or_retry(source, failure):
    (source.folder / "page.json").touch()
    if failure == "invalid":
        source.local.side_effect = ValueError("invalid capture")
    elif failure == "stale":
        source.local.return_value.captured_at = CAPTURE - timedelta(days=1)
    elif failure == "partial":
        source.store.return_value = SimpleNamespace(complete=False, status="failed")
    else:
        source.store.side_effect = RuntimeError("persistence failed")
    jobs.ingest_catalogs()
    source.local.assert_called_once_with(source.folder, require_stock=True)
    source.live.assert_not_called()
    assert source.store.call_count == int(failure in {"partial", "database"})


def test_only_yesterdays_files_leave_the_live_reader_enabled(source):
    yesterday = source.folder.parent / "2026-12-27"
    yesterday.mkdir()
    (yesterday / "page.json").touch()
    assert jobs._ingest_zone(source.settings, CHAIN, ZONE, refused=set())
    source.live.assert_called_once()
    source.live.return_value.close.assert_called_once()
    source.local.assert_not_called()
    assert "now" not in source.store.call_args.kwargs


@pytest.mark.parametrize("scheduled", [True, False])
def test_live_coverage_rejection_is_not_success_or_a_retry(source, scheduled):
    source.store.return_value = SimpleNamespace(status="partial", complete=False, errors=())
    if scheduled:
        assert jobs._ingest_zone(source.settings, CHAIN, ZONE, refused=set()) is None
    else:
        assert cli.main([CHAIN]) == 1
    source.store.assert_called_once()
    source.live.return_value.close.assert_called_once()


def test_partial_catalog_that_keeps_observations_in_another_chain_still_counts(source):
    jobs.ADAPTERS["other"] = cli.ChainEntry(source.live, lambda _: [ZONE])
    source.store.return_value = SimpleNamespace(status="partial", complete=False, errors=())
    assert jobs._ingest_zone(source.settings, "other", ZONE, refused=set()) is True
    assert cli.main(["other"]) == 0


def test_cli_can_require_local_files_even_when_todays_folder_is_missing(source):
    source.folder.rmdir()
    assert cli.main([CHAIN, "--require-captures"]) == 1
    source.live.assert_not_called()
    source.store.assert_not_called()


def test_local_dry_run_reports_incomplete_sections_without_persisting(source, monkeypatch, capsys):
    (source.folder / "page.json").touch()
    source.local.return_value.sections = (
        SimpleNamespace(slug="fruit", distinct=1, total=3, fragments=1, complete=False),
    )
    result = SimpleNamespace(
        categories=(), products=(), raw=(), errors=("missing",), status="failed", complete=False
    )
    monkeypatch.setattr(cli, "collect", Mock(return_value=result))
    assert cli.main([CHAIN, "--require-captures", "--dry-run"]) == 1
    assert "fruit: 1/3" in capsys.readouterr().out
    source.live.assert_not_called()
    source.store.assert_not_called()
