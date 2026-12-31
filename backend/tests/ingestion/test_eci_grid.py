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


def test_refusal_on_last_poll_takes_precedence_over_grid_timeout(grid, monkeypatch):
    grid._page.locator.return_value.count.return_value = 0
    clock = Mock()
    clock.monotonic.side_effect = [0, 0, eci_grid._WAIT / 1000]
    monkeypatch.setattr(eci_grid, "time", clock)
    grid._page.wait_for_timeout.side_effect = lambda _: _deny(grid)
    with pytest.raises(RuntimeError, match="HTTP 429"):
        grid._read_rows(0)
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
    assert read.call_args_list == [call(0), call(2), call(0), call(2)]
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
