"""The scheduled ECI reader and the live diagnostic share one guest per delivery area."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from smart_basket.config import Settings
from smart_basket.ingestion import __main__ as cli
from smart_basket.ingestion.elcorteingles import PlaywrightElCorteInglesTransport
from smart_basket.worker import jobs


def test_locked_profile_never_falls_back_to_a_disposable_browser(monkeypatch, tmp_path):
    api = Mock()
    driver = api.sync_playwright().start()
    driver.chromium.launch_persistent_context.side_effect = RuntimeError("private detail")
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
    guest = PlaywrightElCorteInglesTransport(profile_dir=tmp_path / "24001")
    with pytest.raises(RuntimeError, match="ECI guest profile unavailable or in use") as exc:
        guest.open_listing()
    assert "private detail" not in str(exc.value)
    driver.chromium.launch.assert_not_called()
    driver.stop.assert_called_once()


def test_failed_tab_creation_releases_persistent_context(monkeypatch, tmp_path):
    api = Mock()
    driver = api.sync_playwright().start()
    context = driver.chromium.launch_persistent_context.return_value
    context.pages = []
    context.new_page.side_effect = RuntimeError("no tab")
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
    guest = PlaywrightElCorteInglesTransport(profile_dir=tmp_path / "24001")
    with pytest.raises(RuntimeError, match="no tab"):
        guest.open_listing()
    guest.close()
    context.close.assert_called_once()
    driver.stop.assert_called_once()


@pytest.fixture
def guest(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, data_dir=tmp_path / "data", eci_guest_profile_root=tmp_path)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    factory = Mock()
    monkeypatch.setitem(cli.ADAPTERS, "elcorteingles", cli.ChainEntry(factory, lambda _: ["24001"]))
    return settings, factory


def test_scheduled_profile_is_per_postcode(guest, monkeypatch, tmp_path):
    settings, factory = guest
    ingest = Mock(return_value=SimpleNamespace(status="succeeded", errors=[]))
    monkeypatch.setattr(jobs, "ingest_catalog", ingest)
    monkeypatch.setattr(jobs, "log_ingest_summary", Mock())
    for zone in ("24001", "28001"):
        assert jobs._ingest_zone(settings, "elcorteingles", zone, refused=set())
        assert factory.call_args.kwargs["profile_dir"] == tmp_path / zone
        ingest.assert_called_with(factory.return_value, zone, data_dir=settings.data_dir)
        factory.return_value.close.assert_called_once()
        factory.reset_mock()


@pytest.mark.parametrize("zone", ["", "../24001", "２４００１", "24001/..", "2400"])
def test_profile_requires_one_postcode(guest, zone):
    settings, _ = guest
    with pytest.raises(ValueError, match="five-digit postcode"):
        cli.eci_profile_options(settings, zone)


@pytest.mark.parametrize(
    ("products", "errors", "expected"), [([1], [], 0), ([], [], 1), ([1], [1], 1)]
)
def test_check_reads_live_even_with_files_and_never_ingests(
    guest, monkeypatch, tmp_path, products, errors, expected
):
    settings, factory = guest
    monkeypatch.setattr(cli, "visible_catalog", lambda *_: pytest.fail("capture read"))
    monkeypatch.setattr(cli, "ingest_catalog", lambda *a, **k: pytest.fail("database write"))
    collect = Mock(
        return_value=SimpleNamespace(
            status="succeeded",
            complete=False,
            products=products,
            errors=errors,
            categories=[],
            raw=[],
        )
    )
    monkeypatch.setattr(cli, "collect", collect)
    assert cli.main(["elcorteingles", "--zone", "24001", "--check-eci-profile"]) == expected
    factory.assert_called_once_with(
        delay=settings.ingest_delay_seconds, profile_dir=tmp_path / "24001"
    )
    collect.assert_called_once_with(factory.return_value, "24001", max_categories=1)
    factory.return_value.close.assert_called_once()


@pytest.mark.parametrize(
    "extra", [[], ["--zone", "28001"], ["--zone", "24001", "--require-captures"]]
)
def test_check_rejects_missing_or_unconfigured_zone_and_capture_mode(guest, extra):
    _, factory = guest
    with pytest.raises(SystemExit):
        cli.main(["elcorteingles", "--check-eci-profile", *extra])
    factory.assert_not_called()
