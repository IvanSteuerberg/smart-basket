"""Coverage, provenance and denial handling in the live ECI grid."""

import json
import sys
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from smart_basket.ingestion import __main__ as cli
from smart_basket.ingestion import eci_grid
from smart_basket.ingestion.base import RawResponse, collect
from smart_basket.ingestion.eci_grid import EciGridAdapter, GridTransport
from smart_basket.ingestion.eci_visible import VisibleCatalog
from smart_basket.ingestion.elcorteingles import BASE_URL, DEFAULT_SECTIONS, INITIAL_URL
from smart_basket.worker.catalog_sources import rejected_zone

ROOT = BASE_URL + "/supermercado/"


def _card(i: int) -> list:
    return [f"{ROOT}B{i}-lejia/", "Lejía", "1 l", "1,85 €", "0,19 € / 100ml", [], "", True]


def _listing(slug: str, index: int, zone: str = "28224") -> dict:
    offset = list(dict(DEFAULT_SECTIONS)).index(slug) * 100
    return {
        "section": dict(DEFAULT_SECTIONS)[slug].upper(),
        "zone": zone,
        "url": f"{ROOT}{slug}/" + ("2/" if index else ""),
        "total": 3,
        "count": 2,
        "rows": [_card(offset + index + 1), _card(offset + index + 2)],
        "at": datetime.now(UTC).isoformat(),
    }


@pytest.fixture
def browser():
    transport = Mock(spec=GridTransport)
    transport.open_listing.return_value = RawResponse(
        INITIAL_URL, 200, "<span>Envío a</span><span>28224</span>".encode()
    )
    transport.fragments.side_effect = lambda slug, limit: [_listing(slug, i) for i in range(2)]
    return transport


def test_scheduled_reader_uses_the_open_grid_first_and_keeps_capture_order(browser):
    assert cli.ADAPTERS["elcorteingles"].adapter is EciGridAdapter
    adapter = EciGridAdapter(transport=browser)
    result = collect(adapter, "24001")
    browser.select_delivery.assert_not_called()
    browser.fetch_html.assert_not_called()
    assert browser.fragments.call_args_list[0].args[0] == "alimentacion-general"
    assert result.complete
    assert not result.errors
    assert len(result.products) == 33
    assert result.products[0].sku == "B1"
    assert result.products[0].price == Decimal("1.85")
    assert result.products[0].price_per_unit == Decimal("1.8500")
    assert len(result.raw) == 23
    capture = VisibleCatalog()
    for entry in result.raw[1:]:
        data = json.loads(entry.body)
        assert data["url"] == entry.url
        capture.add(data)
    assert capture.source_zone == "28224"
    assert capture.captured_at == adapter.captured_at
    assert all(report.complete for report in capture.sections)
    assert tuple(capture.products().values()) == result.products


@pytest.mark.parametrize(
    "failure",
    ["stock", "zone", "heading", "repeat", "last", "total", "time", "conflict", "overflow"],
)
def test_incomplete_or_inconsistent_grid_never_leaks_partial_catalog(browser, failure):
    def sections(slug, limit):
        a, b = _listing(slug, 0), _listing(slug, 1)
        if slug == "mascotas":
            match failure:
                case "stock":
                    b["rows"][0].pop()
                case "zone":
                    b["zone"] = "24001"
                case "heading":
                    b["section"] = "Frescos"
                case "repeat":
                    b["rows"] = a["rows"]
                case "last":
                    return [a]
                case "total":
                    b["total"] = 4
                case "overflow":
                    b["rows"].append(_card(10_000))
                    b["count"] = 3
                case "time":
                    b["at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
                case "conflict":
                    b["rows"][1] = _card(1)
                    b["rows"][1][3] = "2,05 €"
        return [a, b]

    browser.fragments.side_effect = sections
    result = collect(EciGridAdapter(transport=browser), "24001")
    assert result.status == "failed"
    assert not result.complete
    assert not result.products
    assert not result.categories
    assert result.errors
    if failure == "zone":
        assert rejected_zone("elcorteingles", result.errors[0].error)
    assert result.raw


def test_one_section_check_does_not_scroll_or_claim_completeness(browser):
    result = collect(EciGridAdapter(transport=browser), "24001", max_categories=1)
    browser.fragments.assert_called_once_with("frescos", 1)
    assert not result.complete
    assert len(result.products) == 2
    assert not result.errors


def test_grid_conservatively_merges_sold_out_product_and_keeps_first_department(browser):
    def sections(slug, limit):
        a, b = _listing(slug, 0), _listing(slug, 1)
        if slug == "mascotas":
            b["rows"][1] = _card(1)
            b["rows"][1][7] = False
        return [a, b]

    browser.fragments.side_effect = sections
    result = collect(EciGridAdapter(transport=browser), "24001")
    assert result.complete
    assert len(result.products) == 32
    first = result.products[0]
    assert first.sku == "B1"
    assert first.category_code == "frescos/general"
    assert not first.price_is_current


def test_refusal_after_scroll_keeps_only_the_safe_route_and_never_switches_reader(browser):
    grid = GridTransport()
    grid._stage = "grid scroll"
    browser.finish_grid.side_effect = grid._check_denial

    def sections(slug, limit):
        yield _listing(slug, 0)
        grid._observe_status(
            SimpleNamespace(
                url=ROOT + "alimentacion-general/2/?private=value",
                status=403,
                request=SimpleNamespace(resource_type="fetch", method="GET", redirected_from=None),
            )
        )
        grid._check_denial()
        pytest.fail("continued after denial")

    browser.fragments.side_effect = sections
    result = collect(EciGridAdapter(transport=browser), "24001")
    assert not result.products
    assert not result.complete
    [error] = result.errors
    assert error.error == "HTTP 403"
    assert error.url == ROOT + "alimentacion-general/2/"
    assert "grid scroll" in error.request_context
    assert "private" not in repr(error.as_record())
    browser.fetch_html.assert_not_called()
    assert browser.fragments.call_count == 1


@pytest.fixture
def grid(monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(Error=TimeoutError))
    transport = GridTransport()
    transport._page = Mock()
    return transport


def _deny(grid):
    grid._observe_status(
        SimpleNamespace(
            url=ROOT + "alimentacion-general/2/",
            status=429,
            request=SimpleNamespace(resource_type="fetch", method="GET", redirected_from=None),
        )
    )


@pytest.mark.parametrize("kind", ["fetch", "xhr"])
def test_refusal_interrupts_a_pending_menu_click_once_and_keeps_first_error(grid, kind):
    grid._stage = "section menu"
    grid._page.close.side_effect = TimeoutError("page already gone")
    grid._observe_status(
        SimpleNamespace(
            url=ROOT + "alimentacion-general/3/?private=value",
            status=403,
            request=SimpleNamespace(resource_type=kind, method="GET", redirected_from=None),
        )
    )
    _deny(grid)
    grid._page.close.assert_called_once_with(run_before_unload=False)
    with pytest.raises(RuntimeError, match="HTTP 403"):
        grid._check_denial()


def test_advertising_failure_does_not_close_the_grid_or_mask_a_catalog_refusal(grid):
    grid._stage = "section menu"
    grid._observe_status(
        SimpleNamespace(
            url=BASE_URL + "/gtgmetrics/gs/ccm/collect",
            status=403,
            request=SimpleNamespace(resource_type="fetch", method="POST", redirected_from=None),
        )
    )
    grid._check_denial()
    grid._page.close.assert_not_called()
    _deny(grid)
    grid._page.close.assert_called_once_with(run_before_unload=False)
    with pytest.raises(RuntimeError, match="HTTP 429"):
        grid._check_denial()


def test_refusal_on_last_poll_takes_precedence_over_grid_timeout(grid, monkeypatch):
    grid._page.locator.return_value.count.return_value = 0
    clock = Mock()
    clock.monotonic.side_effect = [0, 0, eci_grid._WAIT / 1000]
    monkeypatch.setattr(eci_grid, "time", clock)
    grid._page.wait_for_timeout.side_effect = lambda _: _deny(grid)
    with pytest.raises(RuntimeError, match="HTTP 429"):
        grid._read_rows(0, "frescos")
    grid._page.evaluate.assert_not_called()


def test_refusal_survives_browser_closure_during_last_pause(grid):
    grid._last_read = 0, _listing("frescos", 0)

    def close(_):
        _deny(grid)
        raise TimeoutError("closed")

    grid._page.wait_for_timeout.side_effect = close
    with pytest.raises(RuntimeError, match="HTTP 429"):
        grid.finish_grid()
    grid._page.evaluate.assert_not_called()


def test_window_waits_for_a_fresh_url_and_scrolls_only_to_read_cards(grid, monkeypatch):
    grid._page.url = ROOT + "frescos/2/"
    monkeypatch.setattr(eci_grid, "_WINDOW", 2)
    monkeypatch.setattr(grid, "_open_section", Mock())
    batches = [_listing("frescos", i) for i in range(4)]
    read = Mock(side_effect=batches)
    monkeypatch.setattr(grid, "_read_rows", read)
    stream = grid.fragments("frescos", 4)
    for batch in batches:
        assert next(stream) == batch
    with pytest.raises(ValueError, match="page limit"):
        next(stream)
    # Root at the threshold, then a new URL, then that same URL after reload.
    assert read.call_args_list == [
        call(0, "frescos"),
        call(2, "frescos"),
        call(0, "frescos"),
        call(2, "frescos"),
    ]
    grid._page.reload.assert_called_once()
    links = grid._page.locator.return_value
    assert links.nth.call_args_list == [call(1), call(1)]
    assert links.nth.return_value.scroll_into_view_if_needed.call_count == 2


def test_final_read_checks_the_same_suffix_for_stock_changes(grid):
    grid._last_read = 35, _listing("frescos", 1)
    changed = deepcopy(grid._last_read[1])
    changed["rows"][-1][-1] = False
    grid._page.evaluate.return_value = changed
    with pytest.raises(ValueError, match="changed at section end"):
        grid.finish_grid()
    grid._page.evaluate.assert_called_once_with(eci_grid._CARDS, 35)


@pytest.mark.parametrize("eventually_ready", [True, False])
def test_stale_heading_waits_in_the_same_tab(grid, monkeypatch, eventually_ready):
    seconds = 0.0

    def wait(ms):
        nonlocal seconds
        seconds += ms / 1000

    stale = _listing("alimentacion-general", 0)
    current = _listing("frescos", 0)
    stale["url"] = current["url"]
    monkeypatch.setattr(eci_grid, "time", SimpleNamespace(monotonic=lambda: seconds))
    monkeypatch.setattr(grid, "_open_section", Mock())
    grid._page.wait_for_timeout.side_effect = wait
    grid._page.locator.return_value.count.return_value = 2
    grid._page.evaluate.side_effect = lambda *_: (
        current if eventually_ready and seconds >= 2 else stale
    )
    stream = grid.fragments("frescos", 500)
    if eventually_ready:
        fragment = next(stream)
        assert fragment["rows"] == current["rows"]
        assert VisibleCatalog().add(fragment).slug == "frescos"
    else:
        with pytest.raises(ValueError, match="No complete"):
            next(stream)
        assert seconds == eci_grid._WAIT / 1000
    grid._open_section.assert_called_once()
    grid._page.reload.assert_not_called()


PHOTO = "https://cdn.grupoelcorteingles.es/SGFM/media/001.jpg"


def test_settling_keeps_a_newly_loaded_photo(grid):
    initial = _listing("frescos", 0)
    loaded = deepcopy(initial)
    loaded["rows"][0][6] = PHOTO
    grid._page.locator.return_value.count.return_value = 2
    grid._page.evaluate.side_effect = [initial, loaded]
    assert grid._read_rows(0, "frescos")["rows"] == loaded["rows"]
    assert grid._page.evaluate.call_count == 2


def test_postcode_changes_while_settling_stop_without_a_retry(grid):
    initial = _listing("frescos", 0)
    grid._page.locator.return_value.count.return_value = 2
    grid._page.evaluate.side_effect = [initial, dict(initial, zone="24001")]
    with pytest.raises(ValueError, match="Unverified delivery postcode") as error:
        grid._read_rows(0, "frescos")
    assert rejected_zone("elcorteingles", str(error.value))
    assert grid._page.evaluate.call_count == 2


@pytest.mark.parametrize("stage", ["first", "settle", "finish"])
@pytest.mark.parametrize("outcome", ["ready", "missing", "incomplete", "denied"])
def test_unverified_destination_uses_the_existing_grid_deadline(grid, monkeypatch, stage, outcome):
    seconds = 0.0
    deadline = eci_grid._WAIT / 1000
    card = _listing("frescos", 0)
    calls = 0

    def read(*_):
        nonlocal calls
        calls += 1
        if (stage == "settle" and calls == 1) or (outcome == "ready" and seconds >= 3):
            return card
        if outcome == "incomplete":
            return None
        return dict(card, zone=None)

    def wait(ms):
        nonlocal seconds
        seconds += ms / 1000
        if outcome == "denied" and seconds >= deadline:
            _deny(grid)

    monkeypatch.setattr(eci_grid, "time", SimpleNamespace(monotonic=lambda: seconds))
    grid._page.wait_for_timeout.side_effect = wait
    grid._page.locator.return_value.count.return_value = 2
    grid._page.evaluate.side_effect = read
    grid._last_read = 0, card

    def check():
        if stage == "finish":
            grid.finish_grid()
        else:
            assert grid._read_rows(0, "frescos")["zone"] == card["zone"]

    if outcome == "ready":
        check()
        assert 3 <= seconds < deadline
    elif outcome == "denied":
        with pytest.raises(RuntimeError, match="HTTP 429"):
            check()
    else:
        expected = "Unverified delivery" if outcome == "missing" else "No complete|grid changed"
        with pytest.raises(ValueError, match=expected) as error:
            check()
        assert rejected_zone("elcorteingles", str(error.value)) is (outcome == "missing")
        if outcome == "missing":
            assert deadline <= seconds < deadline + 0.25
    grid._page.reload.assert_not_called()


@pytest.mark.parametrize("change", ["photo", "host", "swap", "stock", "price", "identity", "zone"])
def test_only_a_missing_photo_can_finish_loading_at_section_end(grid, change):
    initial = _listing("frescos", 1)
    grid._last_read = 35, initial
    final = deepcopy(initial)
    card = final["rows"][0]
    card[6] = PHOTO
    match change:
        case "host":
            card[6] = "https://example.org/001.jpg"
        case "swap":
            initial["rows"][0][6] = PHOTO.replace("001", "002")
        case "stock":
            card[7] = False
        case "price":
            card[3] = "1,99 €"
        case "identity":
            card[0] = _card(999)[0]
        case "zone":
            final["zone"] = "24001"
    grid._page.evaluate.return_value = final
    if change == "photo":
        grid.finish_grid()
        assert not initial["rows"][0][6]
    elif change == "zone":
        with pytest.raises(ValueError, match="Unverified delivery postcode") as error:
            grid.finish_grid()
        assert rejected_zone("elcorteingles", str(error.value))
    else:
        with pytest.raises(ValueError, match="changed at section end"):
            grid.finish_grid()
