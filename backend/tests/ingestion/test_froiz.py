"""Unit tests for the Froiz listing-page adapter (synthetic payloads only, NFR-07)."""

from __future__ import annotations

import json
from decimal import Decimal

import httpx

from smart_basket.ingestion.backfill import _froiz_observations
from smart_basket.ingestion.base import collect
from smart_basket.ingestion.froiz import (
    FroizAdapter,
    froiz_category_urls,
    parse_froiz_listing,
    parse_froiz_product,
)
from smart_basket.ingestion.sizes import LOOSE_PACKAGING


def _mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _product(sku: int, **fields: object) -> dict:
    base = {
        "id": sku,
        "enabled": True,
        "name": "Leche entera 1 l",
        "order_price": 1.2,
        "base_price": 1.2,
        "category_id": 5,
        "category_name": "Alimentación",
        "section_id": 8,
        "section_name": "Aceites y vinagres",
        "slug": f"leche-{sku}",
        "image": "",
    }
    return {**base, **fields}


SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://supermercado.froiz.com/alimentacion</loc></url>
  <url><loc>https://supermercado.froiz.com/alimentacion/aceites-y-vinagres</loc></url>
  <url><loc>https://supermercado.froiz.com/bebidas</loc></url>
</urlset>"""


def _page(rows: list[dict], total_pages: int) -> str:
    """A listing page as Nuxt writes it: one flat list whose values are indices."""
    data: list = []

    def put(value: object) -> int:
        index = len(data)
        data.append(None)
        if isinstance(value, dict):
            data[index] = {key: put(child) for key, child in value.items()}
        elif isinstance(value, list):
            data[index] = [put(child) for child in value]
        else:
            data[index] = value
        return index

    listing = {"products": rows, "families": [], "stats": {"totalPages": total_pages}}
    data.append(["ShallowReactive", 1])
    put({"listing": listing, "error": None})
    payload = json.dumps(data)
    return (
        "<html><body><p>Froiz</p>"
        f'<script type="application/json" data-ssr="true" id="__NUXT_DATA__">{payload}</script>'
        "</body></html>"
    )


def test_the_top_categories_come_from_the_sitemap():
    assert froiz_category_urls(SITEMAP) == [
        "https://supermercado.froiz.com/alimentacion",
        "https://supermercado.froiz.com/bebidas",
    ]


def test_a_listing_page_gives_its_rows_with_their_nested_values():
    offer = {"price": 1.0, "quantity": None, "date_to": "2027-01-06"}
    listing = parse_froiz_listing(_page([_product(1, offer=offer)], 3).encode())
    assert listing is not None
    rows, pages = listing
    assert pages == 3
    assert rows[0]["id"] == 1
    assert rows[0]["offer"] == offer
    assert parse_froiz_listing(b"<html>Mantenimiento</html>") is None


def test_the_photo_comes_from_its_id_when_the_row_has_no_address():
    product = parse_froiz_product(_product(1, image=None, image_id="abc-1"))
    assert product is not None
    assert product.image_url == (
        "https://froiz.com/cdn-cgi/imagedelivery/laxGYDNZyT04iZVpzPzryw/abc-1/public"
    )


def test_archived_desktop_photo_requires_an_image_identifier():
    missing = parse_froiz_product(_product(1, image="/account//desktop?exp=1", image_id=None))
    assert missing is not None
    assert missing.image_url is None

    path = "/account/abc-1/desktop?exp=1"
    present = parse_froiz_product(_product(2, image=path, image_id="abc-1"))
    assert present is not None
    assert present.image_url == f"https://imagedelivery.net{path}"


def test_parse_froiz_product_with_brand_size_and_offer():
    raw = {
        "id": 1001,
        "enabled": True,
        "name": "Aceite de oliva virgen extra 1 l",
        "brand_name": "Borges",
        "offer": {"price": 8.45, "quantity": 1},
        "order_price": 9.95,
        "base_price": 9.95,
        "section_id": 8,
        "category_id": 5,
        "slug": "aceite-oliva-virgen-extra-borges-1-l",
        "image": "/img/aceite.jpg",
    }

    product = parse_froiz_product(raw)

    assert product is not None
    assert product.sku == "1001"
    assert product.name == "Aceite de oliva virgen extra 1 l Borges"
    assert product.price == Decimal("8.45")
    assert product.base_quantity == Decimal("1.0000")
    assert product.base_unit == "l"
    assert product.pack_count == 1
    assert product.price_per_unit == Decimal("8.4500")
    assert product.category_code == "sec:8"
    assert product.url == (
        "https://supermercado.froiz.com/producto/aceite-oliva-virgen-extra-borges-1-l"
    )
    assert product.image_url == "https://imagedelivery.net/img/aceite.jpg"

    # An offer that only applies to a bundle (quantity 3) does not set the unit price.
    bundle = dict(raw, offer={"price": 12.0, "quantity": 3}, base_price=None)
    product = parse_froiz_product(bundle)
    assert product is not None
    assert product.price == Decimal("9.95")


def test_parse_froiz_product_reads_the_offer_window_and_the_offers_apart():
    base = {"id": 7, "name": "Kit Kat 3x41,5 g", "base_price": "2.99", "section_id": 1}
    dates = {"date_from": "2026-11-18", "date_to": "2026-12-01"}

    # A one-unit offer is the price, until its last day, and the base price comes back after.
    one = parse_froiz_product(
        dict(
            base,
            order_price=2.3,
            offer={"price": 2.3, "quantity": None, "description": "Oferta", **dates},
        )
    )
    assert one is not None
    assert (one.price, one.regular_price, one.valid_from, one.valid_until, one.offers) == (
        Decimal("2.30"),
        Decimal("2.99"),
        "2026-11-18",
        "2026-12-01",
        (),
    )

    # A multi-buy and a checkout discount stay apart from the price.
    multi = parse_froiz_product(
        dict(
            base,
            order_price=2.99,
            offer={"quantity": 2, "description": "2ª unidad -50%", "price": None, **dates},
        )
    )
    checkout = parse_froiz_product(
        dict(
            base,
            order_price=2.99,
            offer={
                "quantity": 1,
                "price": None,
                "discount_percentage": 10,
                "description": "10% descuento al pasar por caja",
                **dates,
            },
        )
    )
    assert multi is not None
    assert checkout is not None
    assert (multi.price, multi.regular_price, multi.valid_until) == (Decimal("2.99"), None, None)
    assert [(o.kind, o.percent, o.valid_until) for o in multi.offers] == [
        ("second_unit", Decimal("50"), "2026-12-01")
    ]
    assert [(o.kind, o.percent, o.label) for o in checkout.offers] == [
        ("percent_off", Decimal("10.00"), "10% descuento al pasar por caja")
    ]


def test_parse_froiz_product_weighed_goods_are_priced_by_the_kilo():
    fractional = {
        "id": 2001,
        "name": "Chuletas de conejo bandeja peso aproximado 250 g",
        "order_price": 13.99,
        "unit_price": 13.99,
        "fractional": True,
        "measurement_unit": "kilogramo",
        "per_unit_weight": 0.25,
        "measurement_unit_ratio": 1,
    }

    product = parse_froiz_product(fractional)

    assert product is not None
    assert product.base_quantity == 1
    assert product.base_unit == "kg"
    assert product.pack_count == 1
    assert product.packaging == LOOSE_PACKAGING
    assert product.price_per_unit == Decimal("13.9900")

    # The same words on a tray with a price of its own are its size.
    closed = parse_froiz_product(fractional | {"fractional": False})
    assert closed is not None
    assert closed.base_quantity == Decimal("0.2500")
    assert closed.packaging is None

    by_ratio = {
        "id": 2002,
        "name": "Leche entera sin size en el nombre",
        "order_price": 3.0,
        "measurement_unit": "litro",
        "measurement_unit_ratio": 1.5,
    }

    product = parse_froiz_product(by_ratio)

    assert product is not None
    assert product.base_quantity == Decimal("1.5000")
    assert product.base_unit == "l"
    assert product.price_per_unit == Decimal("2.0000")

    bare = {"id": 2003, "name": "Pan de molde", "order_price": 1.1}

    product = parse_froiz_product(bare)

    assert product is not None
    assert product.base_quantity is None
    assert product.base_unit is None
    assert product.price_per_unit is None
    assert product.category_code == "cat:0"


def test_parse_froiz_product_drops_disabled_or_unusable_entries():
    disabled = {"id": 1, "name": "Leche entera 1 l", "order_price": 1.0, "enabled": False}
    priceless = {"id": 2, "name": "Leche entera 1 l", "order_price": 0, "base_price": 0}
    nameless = {"id": 3, "order_price": 1.0}

    assert parse_froiz_product(disabled) is None
    assert parse_froiz_product(priceless) is None
    assert parse_froiz_product(nameless) is None


def _shop(pages: dict[tuple[str, int], tuple[list[dict], int]], seen: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path.decode())
        if request.url.path == "/sitemap-catalog.xml":
            return httpx.Response(200, text=SITEMAP)
        key = (request.url.path, int(request.url.params.get("page", "1")))
        if key not in pages:
            return httpx.Response(404)
        return httpx.Response(200, text=_page(*pages[key]))

    return handler


def test_froiz_adapter_pages_each_category():
    seen: list[str] = []
    drinks = {
        "section_id": 9,
        "section_name": "Zumos",
        "category_id": 6,
        "category_name": "Bebidas",
    }
    pages = {
        ("/alimentacion", 1): ([_product(1001)], 2),
        ("/alimentacion", 2): ([_product(1002)], 2),
        # A product listed in two categories counts once.
        ("/bebidas", 1): ([_product(1003, **drinks), _product(1001)], 1),
    }
    adapter = FroizAdapter(client=_mock_client(_shop(pages, seen)), delay=0.0)
    result = collect(adapter, "24001")

    assert seen == [
        "/sitemap-catalog.xml",
        "/alimentacion?page=1",
        "/alimentacion?page=2",
        "/bebidas?page=1",
    ]
    assert not any(path.startswith("/api/") for path in seen)
    assert (result.status, result.complete, result.errors) == ("succeeded", True, ())
    assert [p.sku for p in result.products] == ["1001", "1002", "1003"]
    codes = {c.code: c for c in result.categories}
    assert codes["cat:5"].name == "Alimentación"
    assert codes["sec:8"].parent_code == "cat:5"
    assert codes["sec:9"].parent_code == "cat:6"
    # The archive keeps the rows, not the page, and the backfill reads them back.
    archived = result.raw[1]
    assert b"<html" not in archived.body
    assert [p.sku for p in _froiz_observations(archived.url, archived.body)] == ["1001"]


def test_a_failed_page_makes_the_run_partial_and_the_rest_goes_on():
    pages = {
        ("/alimentacion", 1): ([_product(1001)], 3),
        ("/alimentacion", 3): ([_product(1002)], 3),
        ("/bebidas", 1): ([_product(1003)], 1),
    }
    adapter = FroizAdapter(client=_mock_client(_shop(pages, [])), delay=0.0)
    result = collect(adapter, "24001")

    assert (result.status, result.complete) == ("partial", False)
    assert [p.sku for p in result.products] == ["1001", "1002", "1003"]
    assert [e.error for e in result.errors] == ["HTTP 404"]


def test_froiz_adapter_respects_max_categories():
    pages = {
        ("/alimentacion", 1): ([_product(1001)], 1),
        ("/bebidas", 1): ([_product(1002)], 1),
    }
    adapter = FroizAdapter(client=_mock_client(_shop(pages, [])), delay=0.0)
    result = collect(adapter, "24001", max_categories=1)

    assert (result.status, result.complete) == ("succeeded", False)
    assert [p.sku for p in result.products] == ["1001"]
