"""Dia crawls against a fake transport, never the real site or a real browser."""

import json
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import pytest

from smart_basket.config import Settings
from smart_basket.ingestion import __main__ as cli
from smart_basket.ingestion.base import CrawlError, RawResponse, collect
from smart_basket.ingestion.dia import DiaAdapter, PlaywrightDiaTransport


class FakeDiaTransport:
    """Serves synthetic pages keyed by (`path`, `navigation`, `page`) or (`navigation`, `page`)."""

    def __init__(self, responses: dict[tuple[Any, ...], tuple[int, Any]]) -> None:
        self.responses = responses
        self.postal_codes: list[str] = []
        self.calls: list[str] = []
        self.closed = False

    def set_postal_code(self, postal_code: str) -> None:
        self.postal_codes.append(postal_code)

    def fetch_json(self, path_and_query: str) -> tuple[int, bytes]:
        self.calls.append(path_and_query)
        parsed = urlparse(path_and_query)
        query = parse_qs(parsed.query)
        navigation = query.get("navigation", [""])[0]
        page = int(query.get("page", ["1"])[0])
        status, payload = self.responses.get(
            (parsed.path, navigation, page),
            self.responses.get(
                (navigation, page), (200, {"page_product_analytics": {"products": []}})
            ),
        )
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        return status, body

    def close(self) -> None:
        self.closed = True


def menu_payload() -> dict[str, Any]:
    return {
        "menu_analytics": {
            "menu": [
                {
                    "code": "L1_bebidas",
                    "name": "Bebidas",
                    "children": [
                        {"code": "L2_agua", "name": "Agua"},
                        {"code": "L2_refrescos", "name": "Refrescos"},
                        {"code": "L2_todo_bebidas", "name": "Todo en bebidas"},
                    ],
                },
                {
                    "code": "L1_limpieza",
                    "name": "Limpieza",
                    "children": [{"code": "L2_hogar", "name": "Hogar"}],
                },
            ]
        }
    }


def product(sku: str, name: str, price: str, *, stock: bool = True) -> dict[str, Any]:
    return {
        "object_id": sku,
        "display_name": name,
        "prices_price": price,
        "stock_availability": stock,
        "url": f"/supermercado/{sku}",
    }


def real_menu_payload() -> dict[str, Any]:
    """The dict-keyed `menu_analytics` the live `plp-insight` endpoint returns."""
    return {
        "menu_analytics": {
            "L101": {
                "parameter": "L1_quesos",
                "path": "/quesos/c/L101",
                "children": {
                    "L101": {"parameter": "L2_todo quesos", "path": "/quesos/c/L101"},
                    "L2007": {"parameter": "L2_curado", "path": "/quesos/curado/c/L2007"},
                },
            }
        }
    }


def real_product(sku: str, name: str, price: str, *, stock: bool = True) -> dict[str, Any]:
    """One entry of the dict-keyed `page_product_analytics` of the live endpoint."""
    return {
        "item_id": sku,
        "item_name": name,
        "item_brand": "dia ramblers",
        "price": price,
        "stock_availability": stock,
    }


def pages(
    overrides: dict[tuple[str, int], tuple[int, Any]] | None = None,
) -> dict[tuple[str, int], tuple[int, Any]]:
    responses: dict[tuple[str, int], tuple[int, Any]] = {
        ("L2007", 1): (200, menu_payload()),
        ("L2_agua", 1): (
            200,
            {
                "page_product_analytics": {
                    "products": [
                        product("1", "Agua 1,5 l", "0,65"),
                        product("2", "Agua 33 cl", "0,25"),
                    ]
                }
            },
        ),
        ("L2_agua", 2): (200, {"page_product_analytics": {"products": []}}),
        ("L2_refrescos", 1): (
            200,
            {"page_product_analytics": {"products": [product("3", "Refresco 6 x 33 cl", "1,80")]}},
        ),
        ("L2_hogar", 1): (
            200,
            {"page_product_analytics": {"products": [product("4", "Detergente 1 l", "2,50")]}},
        ),
    }
    if overrides:
        responses.update(overrides)
    return responses


def crawl(
    transport: FakeDiaTransport,
    *,
    max_categories: int | None = None,
    max_pages: int = 50,
):
    adapter = DiaAdapter(transport=transport, delay_seconds=0.0, max_pages=max_pages)
    return collect(adapter, "24001", max_categories=max_categories)


def test_crawl_binds_the_postal_code_and_walks_the_whole_tree():
    transport = FakeDiaTransport(pages())

    result = crawl(transport)

    assert transport.postal_codes == ["24001"]
    assert result.status == "succeeded"
    assert result.complete is True
    assert result.errors == ()
    assert {category.code for category in result.categories} == {
        "bebidas",
        "agua",
        "refrescos",
        "limpieza",
        "hogar",
    }
    prices = {entry.sku: str(entry.price) for entry in result.products}
    assert prices == {"1": "0.65", "2": "0.25", "3": "1.80", "4": "2.50"}
    assert next(raw.url for raw in result.raw) == (
        "/api/v1/plp-insight/initial_analytics/quesos/curado/c/L2007?navigation=L2007&page=1"
    )
    assert len(result.raw) == 7


def test_pagination_stops_on_an_empty_page():
    transport = FakeDiaTransport(pages())

    result = crawl(transport)

    assert any("navigation=L2_agua&page=1" in call for call in transport.calls)
    assert any("navigation=L2_agua&page=2" in call for call in transport.calls)
    assert not any("navigation=L2_agua&page=3" in call for call in transport.calls)
    assert {entry.sku for entry in result.products} == {"1", "2", "3", "4"}


def test_pagination_continues_past_a_page_with_only_out_of_stock_products():
    transport = FakeDiaTransport(
        pages(
            {
                ("L2_agua", 1): (
                    200,
                    {
                        "page_product_analytics": {
                            "products": [
                                product("1", "Agua 1,5 l", "0,65", stock=False),
                                product("2", "Agua 33 cl", "0,25", stock=False),
                            ]
                        }
                    },
                ),
                ("L2_agua", 2): (
                    200,
                    {"page_product_analytics": {"products": [product("5", "Agua 2 l", "0,80")]}},
                ),
            }
        )
    )

    result = crawl(transport)

    assert any("navigation=L2_agua&page=2" in call for call in transport.calls)
    assert "5" in {entry.sku for entry in result.products}
    assert {"1", "2"}.isdisjoint({entry.sku for entry in result.products})


CURO_PATH = "/api/v1/plp-insight/initial_analytics/quesos/curado/c/L2007"
PLP_CURO_PATH = "/api/v1/plp-back/reduced/quesos/curado/c/L2007"


def test_real_dict_keyed_payload_walks_path_based_plp_urls():
    plp_page = {
        "plp_items": [
            {
                "object_id": "263675",
                "display_name": "Queso curado Dia 250 g",
                "prices": {"price": 2.84, "price_per_unit": 11.36, "measure_unit": "KILO"},
                "url": "/quesos/curado/p/263675",
            }
        ]
    }
    transport = FakeDiaTransport(
        {
            (CURO_PATH, "L2007", 1): (200, real_menu_payload()),
            (PLP_CURO_PATH, "L2007", 1): (200, plp_page),
            (PLP_CURO_PATH, "L2007", 2): (200, {"plp_items": []}),
        }
    )

    result = crawl(transport)

    assert result.status == "succeeded"
    found = {(category.code, category.name, category.parent_code) for category in result.categories}
    assert found == {
        ("L101", "quesos", None),
        ("L2007", "curado", "L101"),
    }
    assert {entry.sku for entry in result.products} == {"263675"}
    assert str(result.products[0].price) == "2.84"
    assert transport.calls == [
        f"{CURO_PATH}?navigation=L2007&page=1",
        f"{PLP_CURO_PATH}?navigation=L2007&page=1",
        f"{PLP_CURO_PATH}?navigation=L2007&page=2",
    ]
    assert [raw.url for raw in result.raw] == transport.calls


def test_pagination_stops_when_a_page_repeats_every_sku():
    transport = FakeDiaTransport(
        pages(
            {
                ("L2_agua", 2): (
                    200,
                    {"page_product_analytics": {"products": [product("1", "Agua 1,5 l", "0,65")]}},
                )
            }
        )
    )

    result = crawl(transport)

    assert [call for call in transport.calls if "navigation=L2_agua" in call] == [
        "/api/v1/plp-insight/initial_analytics?navigation=L2_agua&page=1",
        "/api/v1/plp-insight/initial_analytics?navigation=L2_agua&page=2",
    ]
    assert {entry.sku for entry in result.products} == {"1", "2", "3", "4"}


def test_max_pages_caps_a_listing_that_never_ends():
    transport = FakeDiaTransport(
        {
            ("L2007", 1): (200, menu_payload()),
            **{
                ("L2_agua", page): (
                    200,
                    {
                        "page_product_analytics": {
                            "products": [product(str(page), f"Agua {page} l", "1,00")]
                        }
                    },
                )
                for page in range(1, 10)
            },
        }
    )

    result = crawl(transport, max_pages=3)

    agua_calls = [call for call in transport.calls if "navigation=L2_agua" in call]
    assert result.status == "partial"
    assert len(agua_calls) == 3
    assert {entry.sku for entry in result.products} >= {"1", "2", "3"}
    assert "9" not in {entry.sku for entry in result.products}


def test_max_categories_limits_the_level_two_pages():
    transport = FakeDiaTransport(pages())

    result = crawl(transport, max_categories=1)

    assert result.status == "succeeded"
    assert result.complete is False
    assert not any("navigation=L2_refrescos" in call for call in transport.calls)
    assert not any("navigation=L2_hogar" in call for call in transport.calls)
    assert {entry.sku for entry in result.products} == {"1", "2"}
    # The tree is still reported: only the paging is limited.
    assert {category.code for category in result.categories} == {
        "bebidas",
        "agua",
        "refrescos",
        "limpieza",
        "hogar",
    }


def test_a_non_200_menu_ends_the_run_with_a_crawl_error():
    transport = FakeDiaTransport({("L2007", 1): (500, b"")})

    result = crawl(transport)

    assert result.status == "failed"
    assert result.complete is False
    assert result.categories == ()
    assert result.products == ()
    assert len(result.errors) == 1
    assert isinstance(result.errors[0], CrawlError)
    assert "HTTP 500" in result.errors[0].error


def test_a_non_200_listing_page_is_reported_and_the_next_category_continues():
    transport = FakeDiaTransport(pages({("L2_agua", 1): (500, b"")}))

    result = crawl(transport)

    assert result.status == "partial"
    assert result.complete is False
    assert "navigation=L2_agua&page=1" in result.errors[0].url
    assert {entry.sku for entry in result.products} == {"3", "4"}


def test_invalid_json_is_reported_as_a_crawl_error():
    transport = FakeDiaTransport({("L2007", 1): (200, b"not json")})

    result = crawl(transport)

    assert result.status == "failed"
    assert result.errors[0].error == "invalid JSON"


class FlakyDiaTransport(FakeDiaTransport):
    """Answers some listings with a list of bodies, one per call, then the usual pages."""

    def __init__(self, responses, flaky: dict[tuple[str, int], list[tuple[int, Any]]]) -> None:
        super().__init__(responses)
        self.flaky = flaky

    def fetch_json(self, path_and_query: str) -> tuple[int, bytes]:
        query = parse_qs(urlparse(path_and_query).query)
        key = (query.get("navigation", [""])[0], int(query.get("page", ["1"])[0]))
        if self.flaky.get(key):
            self.calls.append(path_and_query)
            status, payload = self.flaky[key].pop(0)
            body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
            return status, body
        return super().fetch_json(path_and_query)


def web_page(items: list[dict[str, Any]]) -> bytes:
    context = {"INITIAL_STATE": {"l2": {"plp_items": items, "total_items": 0}}}
    return (
        b"<!DOCTYPE html><html><body><div>listado</div>"
        b'<script id="vike_pageContext" type="application/json">'
        + json.dumps(context).encode("utf-8")
        + b"</script></body></html>"
    )


def test_a_web_page_instead_of_a_listing_is_asked_again():
    agua = pages()[("L2_agua", 1)]
    transport = FlakyDiaTransport(pages(), {("L2_agua", 1): [(200, web_page([])), agua]})

    result = crawl(transport)

    assert result.status == "succeeded"
    assert result.errors == ()
    assert sum("navigation=L2_agua&page=1" in call for call in transport.calls) == 2
    assert {entry.sku for entry in result.products} == {"1", "2", "3", "4"}


def test_a_page_without_location_and_category_cannot_publish_prices():
    page = web_page([product("1", "Agua 1,5 l", "0,65"), product("2", "Agua 33 cl", "0,25")])
    transport = FlakyDiaTransport(pages(), {("L2_agua", 1): [(200, page), (200, page)]})

    result = crawl(transport)

    assert result.status == "partial"
    assert result.errors[0].error == "unverified listing postal code or category"
    assert {entry.sku for entry in result.products} == {"3", "4"}


def listing(items, *, total=2, page=1, size=20, category="L2_agua"):
    return {
        "selected_category_id": category,
        "total_items": total,
        "plp_items": items,
        "pagination": {
            "page_number": page,
            "page_size": size,
            "total_pages": (total + size - 1) // size,
        },
    }


def embedded(data, postal="24001"):
    state = {
        "header": {
            "cartData": {"postal_code": postal},
            "categoriesData": {"selected_id": data["selected_category_id"]},
        },
        "l2": {"plp_items": data["plp_items"], "total_items": 0},
        "total_items": data["total_items"],
        "pagination": {"pagination": data["pagination"]},
    }
    return (
        b'<script id="vike_pageContext" type="application/json">'
        + json.dumps({"INITIAL_STATE": state}).encode()
        + b"</script>"
    )


@pytest.mark.parametrize(
    ("postal", "category"), [(None, "L2_agua"), ("24001", None), ("", "L2_agua")]
)
def test_a_partial_run_never_keeps_a_price_from_unverified_html(postal, category):
    data = listing([product("1", "Water", "1.00")], total=1, category=category)
    transport = FakeDiaTransport(pages({("L2_agua", 1): (200, embedded(data, postal))}))

    result = crawl(transport)

    assert result.status == "partial"
    assert not result.complete
    assert {entry.sku for entry in result.products} == {"3", "4"}
    assert sum("navigation=L2_agua" in url for url in transport.calls) == 1


def test_a_verified_page_without_totals_can_update_prices_but_not_withdrawals():
    data = listing([product("1", "Water", "1.00")], total=1)
    data["total_items"] = None
    transport = FakeDiaTransport(pages({("L2_agua", 1): (200, embedded(data))}))

    result = crawl(transport)

    assert result.status == "partial"
    assert not result.complete
    assert result.errors[0].error == "missing listing total"
    assert {entry.sku for entry in result.products} == {"1", "3", "4"}


@pytest.mark.parametrize("as_html", [False, True])
def test_a_verified_listing_finishes_without_retry_or_empty_page(as_html):
    data = listing([product("1", "Water", "1.00"), product("2", "Water", "1.50", stock=False)])
    if as_html:
        data["plp_items"].append({"type": "PaginationDivider"})
    transport = FakeDiaTransport(
        pages({("L2_agua", 1): (200, embedded(data) if as_html else data)})
    )

    result = crawl(transport)

    assert result.complete
    assert result.errors == ()
    assert {p.sku for p in result.products} == {"1", "3", "4"}
    assert sum("navigation=L2_agua" in url for url in transport.calls) == 1


def test_a_mixed_listing_requires_every_page_and_counts_each_item_once():
    first = listing([product("1", "Water", "1.00")], size=1)
    second = listing([product("2", "Water", "1.50")], size=1, page=2)
    responses = {("L2_agua", 1): (200, first), ("L2_agua", 2): (200, embedded(second))}
    transport = FakeDiaTransport(pages(responses))

    result = crawl(transport)

    assert result.complete
    assert sum("navigation=L2_agua" in url for url in transport.calls) == 2
    assert {p.sku for p in result.products} == {"1", "2", "3", "4"}

    responses["L2_agua", 2] = (200, embedded(first))
    repeated = crawl(FakeDiaTransport(pages(responses)))
    assert repeated.status == "partial"
    assert "1 distinct of 2" in repeated.errors[0].error
    assert not repeated.complete


@pytest.mark.parametrize("outcome", ["fixed", "repeated", "refused"])
def test_a_verified_html_page_returned_twice_gets_one_chance_to_advance(outcome):
    first = embedded(listing([product("1", "Water", "1.00")], size=1))
    second = embedded(listing([product("2", "Water", "1.50")], size=1, page=2))
    transport = FakeDiaTransport(
        pages({("L2_agua", 1): (200, first), ("L2_agua", 2): (200, first)})
    )
    original = transport.fetch_json
    replies = {"fixed": (200, second), "repeated": (200, first), "refused": (403, b"denied")}

    def respond(url):
        again = url.endswith("navigation=L2_agua&page=2") and url in transport.calls
        usual = original(url)
        return replies[outcome] if again else usual

    transport.fetch_json = respond
    result = crawl(transport)
    calls = [u for u in transport.calls if "navigation=L2_agua" in u]
    assert len(calls) == 3
    assert calls[1] == calls[2]
    assert result.complete is (outcome == "fixed")
    if outcome == "fixed":
        assert sorted(p.sku for p in result.products) == ["1", "2", "3", "4"]
        assert result.errors == ()
    elif outcome == "repeated":
        assert "requested page 2, received 1" in result.errors[0].error
        assert sorted(p.sku for p in result.products) == ["1", "3", "4"]
    else:
        assert transport.calls[-1] == calls[-1]
        assert [error.error for error in result.errors] == ["HTTP 403"]


@pytest.mark.parametrize("outcome", ["fixed", "wrong_zone", "refused"])
def test_html_listing_uses_its_own_next_page_and_checks_context(outcome):
    link = "/bebidas/agua/pag-2/c/L2_agua"
    first = embedded(listing([product("1", "Water", "1.00")], size=1))
    first += f'<a href="{link}">2</a>'.encode()
    second = embedded(listing([product("2", "Water", "1.50")], size=1, page=2))
    if outcome == "wrong_zone":
        second = second.replace(b"24001", b"28001")
    response = (403, b"denied") if outcome == "refused" else (200, second)
    transport = FakeDiaTransport(pages({("L2_agua", 1): (200, first), (link, "", 1): response}))
    result = crawl(transport)
    assert transport.calls.count(link) == 1
    assert result.complete is (outcome == "fixed")
    assert ("2" in {p.sku for p in result.products}) is (outcome == "fixed")
    if outcome == "refused":
        assert transport.calls[-1] == link


def test_unrelated_or_ambiguous_html_links_are_ignored():
    from smart_basket.ingestion.dia import _next_listing_link

    links = (
        b'<a href="//other/pag-2/c/L2195"><a href="/abc/pag-2/c/L2229">'
        b'<a href="/abc/pag-3/c/L2195"><a href="/../pag-2/c/L2195">'
    )
    assert _next_listing_link(links, "L2195", 2) is None
    links += b'<a href="/abc/pag-2/c/L2195"><a href="/def/pag-2/c/L2195">'
    assert _next_listing_link(links, "L2195", 2) is None


def test_a_different_price_on_an_old_page_is_not_read_again():
    first = embedded(listing([product("1", "Water", "1.00")], size=1))
    changed = embedded(listing([product("1", "Water", "1.40")], size=1))
    transport = FakeDiaTransport(
        pages({("L2_agua", 1): (200, first), ("L2_agua", 2): (200, changed)})
    )
    result = crawl(transport)
    assert not result.complete
    assert sum("navigation=L2_agua" in url for url in transport.calls) == 2


def test_a_department_reporting_zero_products_does_not_authorize_withdrawals():
    transport = FakeDiaTransport(pages({("L2_agua", 1): (200, listing([], total=0))}))
    result = crawl(transport)
    assert result.status == "partial"
    assert result.errors[0].error == "listing reports zero products"
    assert not result.complete


@pytest.mark.parametrize("as_html", [False, True])
@pytest.mark.parametrize("total", [6, 44])
def test_six_rows_are_complete_only_when_the_listing_accounts_for_them(as_html, total):
    rows = [product(str(i), "Water 1 l", "1.50") for i in range(10, 16)]
    data = listing(rows, total=total, size=20)
    body = embedded(data) if as_html else data
    transport = FakeDiaTransport(pages({("L2_agua", 1): (200, body)}))

    result = crawl(transport)

    assert result.complete is (total == 6)
    assert sum("navigation=L2_agua" in url for url in transport.calls) == 1
    if total == 44:
        assert result.status == "partial"
        assert "6 distinct of 44" in result.errors[0].error


@pytest.mark.parametrize("failure", ["wrong_zone", "wrong_category", "short", "duplicate", "price"])
def test_unverified_html_cannot_trigger_withdrawals(failure):
    items = [product("1", "Water", "1.00"), product("2", "Water", "1.50")]
    if failure == "short":
        items.pop()
    elif failure == "duplicate":
        items[1] = items[0]
    elif failure == "price":
        items[1] = {"item_id": "2", "item_name": "Water"}
    category = "L2_hogar" if failure == "wrong_category" else "L2_agua"
    body = embedded(
        listing(items, category=category), "24008" if failure == "wrong_zone" else "24001"
    )
    transport = FakeDiaTransport(pages({("L2_agua", 1): (200, body)}))

    result = crawl(transport)

    assert result.status == "partial"
    assert not result.complete
    assert sum("navigation=L2_agua" in url for url in transport.calls) == 1
    if failure in ("wrong_zone", "wrong_category"):
        assert {p.sku for p in result.products} == {"3", "4"}


def test_unknown_html_is_not_retried_or_treated_as_a_complete_listing():
    transport = FakeDiaTransport(pages({("L2_agua", 1): (200, b"<html>Access denied</html>")}))
    result = crawl(transport)
    assert result.status == "partial"
    assert sum("navigation=L2_agua" in url for url in transport.calls) == 1


@pytest.mark.parametrize("status", [401, 403, 429])
@pytest.mark.parametrize("page", [1, 2])
def test_listing_denial_stops_other_categories_and_prevents_withdrawals(status, page):
    transport = FakeDiaTransport(pages({("L2_agua", page): (status, b"denied")}))
    result = crawl(transport)
    assert result.status == ("failed" if page == 1 else "partial")
    assert not result.complete
    assert len(transport.calls) == 1 + page
    assert transport.calls[-1].endswith(f"navigation=L2_agua&page={page}")
    assert result.raw[-1] == RawResponse(transport.calls[-1], status, b"denied")
    assert [error.error for error in result.errors] == [f"HTTP {status}"]
    assert {entry.sku for entry in result.products} == (set() if page == 1 else {"1", "2"})


@pytest.mark.parametrize("status", [401, 403, 429, 503])
@pytest.mark.parametrize("readable", [True, False])
def test_failed_navigation_prevents_postcode_and_catalog_requests(monkeypatch, status, readable):
    playwright = Mock()
    browser = playwright.chromium.launch.return_value
    page = browser.new_context.return_value.new_page.return_value
    response = page.goto.return_value
    response.status = status
    response.body.return_value = b"unavailable"
    if not readable:
        response.body.side_effect = RuntimeError("body unavailable")
    module = SimpleNamespace(sync_playwright=lambda: SimpleNamespace(start=lambda: playwright))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)

    result = collect(DiaAdapter(transport=PlaywrightDiaTransport()), "24001")

    assert result.status == "failed"
    assert not result.complete
    error = CrawlError("https://www.dia.es/", f"Initial navigation HTTP {status}")
    assert result.errors == (error,)
    raw = RawResponse("https://www.dia.es/", status, b"unavailable")
    assert result.raw == ((raw,) if readable else ())
    page.goto.assert_called_once()
    page.evaluate.assert_not_called()
    browser.close.assert_called_once()
    playwright.stop.assert_called_once()


def test_close_closes_the_injected_transport():
    transport = FakeDiaTransport(pages())
    adapter = DiaAdapter(transport=transport, delay_seconds=0.0)

    adapter.close()

    assert transport.closed is True


def test_dia_is_registered_in_the_cli_with_its_postal_code_zones():
    entry = cli.ADAPTERS["dia"]
    settings = Settings(_env_file=None, dia_zones="24001, 03001")

    assert entry.adapter is DiaAdapter
    assert entry.zones(settings) == ["24001", "03001"]
    assert DiaAdapter.zone_kind == "postal_code"


def test_importing_the_adapter_does_not_need_playwright():
    assert "playwright.sync_api" not in sys.modules
    adapter = DiaAdapter(delay=0.0)
    try:
        assert isinstance(adapter._transport, PlaywrightDiaTransport)
    finally:
        adapter.close()


def test_raw_response_archives_carry_the_body_bytes():
    transport = FakeDiaTransport(pages())

    result = crawl(transport)

    menu = result.raw[0]
    assert isinstance(menu, RawResponse)
    assert menu.status_code == 200
    assert b"menu_analytics" in menu.body
