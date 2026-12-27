"""Unit tests for the Aldi Algolia and weekly-offers adapter (synthetic payloads only, NFR-07)."""

from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest

from smart_basket.ingestion.aldi import (
    OFFERS_CURRENT_URL,
    AldiAdapter,
    parse_aldi_categories,
    parse_aldi_product,
)
from smart_basket.ingestion.base import OfferError, collect

CATEGORY_PAYLOAD = {
    "facets": {
        "hierarchicalCategories.lvl0": {"Fruta y verdura": 171, "Panadería": 20},
        "hierarchicalCategories.lvl1": {
            "Fruta y verdura > Verduras y hortalizas": 91,
            "Fruta y verdura > Fruta fresca": 80,
            "Panadería > Bollos y magdalenas": 20,
        },
        "categoryIDs": {"23": 171},
    }
}

CRAWL_PAYLOAD = {
    "facets": {
        "hierarchicalCategories.lvl0": {"Congelados": 3},
        "hierarchicalCategories.lvl1": {
            "Congelados > Pescado y marisco congelado": 3,
            "Congelados > Helados": 0,
        },
        "categoryIDs": {"8123": 3},
    }
}

FISH = {
    "objectID": "A1",
    "name": "Gambas cocidas congeladas",
    "salesUnit": "600 g",
    "currentPrice": {"priceValue": 5.39},
}
HAKE = {
    "objectID": "B1",
    "name": "Merluza congelada",
    "currentPrice": {"priceValue": 3.10},
}
CATEGORY_ONLY = {
    "objectID": "C1",
    "name": "Sorpresa semanal",
    "currentPrice": {"priceValue": 1.00},
}
OFFER = {
    "name": "Oferta especial de la semana",
    "salesUnit": "1 l",
    "currentPrice": {"priceValue": 2.00},
}


def test_parse_aldi_categories_builds_l1_and_l2_tree():
    cats = parse_aldi_categories(CATEGORY_PAYLOAD)
    assert [(c.code, c.name, c.parent_code) for c in cats] == [
        ("lvl0:fruta-y-verdura", "Fruta y verdura", None),
        ("lvl0:panaderia", "Panadería", None),
        (
            "lvl1:fruta-y-verdura/verduras-y-hortalizas",
            "Verduras y hortalizas",
            "lvl0:fruta-y-verdura",
        ),
        ("lvl1:fruta-y-verdura/fruta-fresca", "Fruta fresca", "lvl0:fruta-y-verdura"),
        ("lvl1:panaderia/bollos-y-magdalenas", "Bollos y magdalenas", "lvl0:panaderia"),
        ("lvl0:otros", "Otros", None),
        ("lvl1:otros/general", "General", "lvl0:otros"),
    ]


def test_the_sheets_of_a_paper_roll_are_not_rolls():
    raw = {
        "objectID": "000000000000400124",
        "name": "Papel higiénico compacto",
        "brandName": "ESSELT®",
        "salesUnit": "3 x 80 ud",
        "currentPrice": {"priceValue": 2.35},
    }
    product = parse_aldi_product(raw)
    assert product is not None
    assert (product.base_quantity, product.base_unit, product.pack_count) == (None, None, 1)
    rolls = parse_aldi_product({**raw, "salesUnit": "12 ud"})
    assert rolls is not None
    assert rolls.base_quantity == 12


def test_parse_aldi_product_extracts_brand_price_size_and_image():
    raw = {
        "objectID": "000000000000400123",
        "name": "Gambas cocidas congeladas",
        "brandName": "GOLDEN SEAFOOD®",
        "salesUnit": "600 g unidad",
        "productSlug": "gambas-cocidas-congeladas-600g",
        "currentPrice": {
            "priceValue": 5.39,
            "basePrice": [{"basePriceValue": 8.98, "basePriceScale": "kg"}],
        },
        "hierarchicalCategories": {
            "lvl0": ["Congelados"],
            "lvl1": ["Marcas > Golden Seafood ", "Congelados > Pescado y marisco congelado"],
        },
        "assets": [
            {"type": "thumbnail", "url": "https://www.aldi.es/media/thumb.jpg"},
            {"type": "primary", "url": "https://www.aldi.es/media/full.jpg"},
        ],
    }
    product = parse_aldi_product(raw)
    assert product is not None
    assert product.sku == "000000000000400123"
    assert product.name == "Gambas cocidas congeladas GOLDEN SEAFOOD"
    assert product.price == Decimal("5.39")
    assert product.price_per_unit == Decimal("8.9800")
    assert product.base_quantity == Decimal("0.6000")
    assert product.base_unit == "kg"
    assert product.pack_count == 1
    assert product.category_code == "lvl1:congelados/pescado-y-marisco-congelado"
    assert product.url == "https://www.aldi.es/productos/gambas-cocidas-congeladas-600g.html"
    assert product.image_url == "https://www.aldi.es/media/full.jpg"


def test_parse_aldi_product_sells_a_second_unit_offer_at_the_first_unit_price():
    # Both `priceValue` and `basePrice` quote the second unit at -50 %.
    nachos = parse_aldi_product(
        {
            "objectID": "900",
            "name": "Nachos tex-mex",
            "currentPrice": {
                "priceValue": 1.49,
                "strikePrice": {"strikePriceValue": 2.99},
                "basePrice": [
                    {
                        "basePriceValue": 6.62,
                        "basePriceScale": "kg",
                        "basePriceAdditionalInformation": (
                            "1ª unidad a 2,99 € 2ª unidad a 1,49 € PVP/medio 2,24 €"
                        ),
                    }
                ],
                "priceTagLabels": {"promoText1": "2ª ud al -50%"},
            },
        }
    )
    assert nachos is not None
    assert nachos.price == Decimal("2.99")
    assert nachos.base_quantity == Decimal("0.2251")
    assert nachos.base_unit == "kg"
    assert nachos.price_per_unit == Decimal("13.2830")

    # A plain discount keeps the listed price.
    wine = parse_aldi_product(
        {
            "objectID": "901",
            "name": "Vino blanco",
            "salesUnit": "0,75 l",
            "currentPrice": {
                "priceValue": 4.49,
                "strikePrice": {"strikePriceValue": 5.99},
                "priceTagLabels": {"promoText1": "-25%"},
            },
        }
    )
    assert wine is not None
    assert wine.price == Decimal("4.49")


def test_parse_aldi_product_reads_the_offer_dates_regular_price_and_specials():
    # 30 Nov to 6 Dec 2026 in Madrid, carried on to the 13th by a next week at the same price.
    week = {"validFrom": 1795993200, "validUntil": 1796597999}
    next_week = {"validFrom": 1796598000, "validUntil": 1797202799}
    lasting = {"validFrom": 1784671200, "validUntil": 1924988399}

    def hit(sku: str, price: dict, periods: list[dict] | None = None) -> dict:
        return {
            "objectID": sku,
            "name": f"P{sku}",
            "currentPrice": price,
            "promotionPrices": periods,
        }

    nachos = parse_aldi_product(
        hit(
            "1",
            {
                "priceValue": 1.49,
                "strikePrice": {"strikePriceValue": 2.99},
                "priceTagLabels": {"promoText1": "2ª ud al -50%"},
                "basePrice": [{"basePriceAdditionalInformation": "1ª unidad a 2,99 €"}],
                **week,
            },
            [{"priceValue": 1.49, **week}, {"priceValue": 1.49, **next_week}],
        )
    )
    oil = parse_aldi_product(
        hit("2", {"priceValue": 4.69, "strikePrice": {"strikePriceValue": 6.29}, **week})
    )
    special = parse_aldi_product(
        hit("3", {"priceValue": 1.79, **week}, [{"priceValue": 1.79, **week}])
    )
    changes = parse_aldi_product(
        hit("4", {"priceValue": 7.89, **week}, [{"priceValue": 6.99, **next_week}])
    )
    regular = parse_aldi_product(hit("5", {"priceValue": 0.94, **lasting}))
    read = {
        p.sku: (p.price, p.regular_price, p.is_temporary, p.valid_from, p.valid_until)
        for p in (nachos, oil, special, changes, regular)
        if p is not None
    }

    assert read == {
        "1": (Decimal("2.99"), None, False, "2026-11-30", "2026-12-13"),
        "2": (Decimal("4.69"), Decimal("6.29"), False, "2026-11-30", "2026-12-06"),
        "3": (Decimal("1.79"), None, True, "2026-11-30", "2026-12-06"),
        "4": (Decimal("7.89"), None, False, "2026-11-30", "2026-12-06"),
        "5": (Decimal("0.94"), None, False, None, None),
    }
    assert nachos is not None
    assert [(o.kind, o.percent, o.valid_until) for o in nachos.offers] == [
        ("second_unit", Decimal("50"), "2026-12-13")
    ]


def test_parse_aldi_product_infers_quantity_from_base_price_and_handles_100g_scale():
    oranges = parse_aldi_product(
        {
            "objectID": "777",
            "name": "Naranjas de mesa",
            "currentPrice": {
                "priceValue": 1.20,
                "basePrice": [{"basePriceValue": 0.60, "basePriceScale": "100 g"}],
            },
        }
    )
    assert oranges is not None
    assert oranges.price_per_unit == Decimal("6.0000")
    assert oranges.base_quantity == Decimal("0.2000")
    assert oranges.base_unit == "kg"

    milk = parse_aldi_product(
        {
            "objectID": "778",
            "name": "Leche entera",
            "currentPrice": {
                "priceValue": 0.99,
                "basePrice": [{"basePriceValue": 0.10, "basePriceScale": "100 ml"}],
            },
        }
    )
    assert milk is not None
    assert milk.price_per_unit == Decimal("1.0000")
    assert milk.base_quantity == Decimal("0.9900")
    assert milk.base_unit == "l"
    assert milk.url is None
    assert milk.category_code == "lvl1:otros/general"


def test_parse_aldi_product_skips_unpriced_or_recalled_items():
    base = {"objectID": "1", "name": "Producto", "currentPrice": {"priceValue": 1.00}}
    assert parse_aldi_product({**base, "isRecall": True}) is None
    assert parse_aldi_product({**base, "isAvailable": False}) is None
    assert parse_aldi_product({**base, "currentPrice": None}) is None
    assert parse_aldi_product({**base, "currentPrice": {"priceValue": 0}}) is None
    assert parse_aldi_product({**base, "objectID": ""}) is None
    assert parse_aldi_product({**base, "name": "   "}) is None


def test_aldi_adapter_crawls_categories_paginates_and_merges_offers():
    calls: list[tuple[str, int]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert str(request.url) == OFFERS_CURRENT_URL
            return httpx.Response(200, json={"algoliaDataMap": {"OFFER-9": OFFER}})
        body = json.loads(request.content)
        if body.get("hitsPerPage") == 0:
            assert body["facets"] == [
                "hierarchicalCategories.lvl0",
                "hierarchicalCategories.lvl1",
                "categoryIDs",
            ]
            return httpx.Response(200, json=CRAWL_PAYLOAD)
        assert body["numericFilters"] == ["currentPrice.priceValue > 0"]
        assert body["hitsPerPage"] == 100
        facet = body["facetFilters"][0][0]
        if facet == "hierarchicalCategories.lvl1:Congelados > Pescado y marisco congelado":
            calls.append(("pescado", body["page"]))
            # The second page repeats the first SKU to check deduplication across pages.
            hits = [FISH] if body["page"] == 0 else [FISH, HAKE]
            return httpx.Response(200, json={"hits": hits, "nbPages": 2})
        if facet == "hierarchicalCategories.lvl1:Congelados > Helados":
            calls.append(("helados", body["page"]))
            return httpx.Response(200, json={"hits": [], "nbPages": 1})
        if facet == "categoryIDs:8123":
            calls.append(("category", body["page"]))
            return httpx.Response(200, json={"hits": [CATEGORY_ONLY, FISH], "nbPages": 1})
        return httpx.Response(200, json={"hits": [], "nbPages": 1})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = AldiAdapter(client=client, delay=0.0)
    result = collect(adapter, "all")

    assert calls == [("pescado", 0), ("pescado", 1), ("helados", 0), ("category", 0)]
    assert result.status == "succeeded"
    assert result.complete is True
    assert [p.sku for p in result.products] == ["A1", "B1", "C1", "OFFER-9"]
    assert len(result.categories) == 5
    assert {c.code for c in result.categories} >= {"lvl1:congelados/helados", "lvl0:otros"}
    # One facets response, four listing pages and the offers response are archived.
    assert len(result.raw) == 6
    offers = next(p for p in result.products if p.sku == "OFFER-9")
    assert offers.category_code == "lvl1:otros/general"
    assert offers.price == Decimal("2.00")
    assert offers.base_quantity == Decimal("1.0000")


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (None, "", "transport error"),
        (403, "denied", "HTTP 403"),
        (503, "unavailable", "HTTP 503"),
        (200, "<html>", "invalid JSON object"),
        (200, "{}", "missing or invalid algoliaDataMap"),
        (200, '{"algoliaDataMap": []}', "missing or invalid algoliaDataMap"),
        (200, '{"algoliaDataMap": {}}', None),
    ],
)
def test_weekly_offers_report_errors_once_and_keep_the_catalog(status, body, error):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            requests.append(str(request.url))
            if status is None:
                raise httpx.ReadTimeout(f"{OFFERS_CURRENT_URL}?private=example", request=request)
            return httpx.Response(status, text=body)
        if json.loads(request.content).get("hitsPerPage") == 0:
            return httpx.Response(200, json=CRAWL_PAYLOAD)
        return httpx.Response(200, json={"hits": [FISH], "nbPages": 1})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect(AldiAdapter(client=client, delay=0.0), "all")

    assert requests == [OFFERS_CURRENT_URL]
    assert result.status == "succeeded"
    assert result.complete is True
    assert [product.sku for product in result.products] == ["A1"]
    assert result.errors == (() if error is None else (OfferError(OFFERS_CURRENT_URL, error),))
    assert any(raw.url == OFFERS_CURRENT_URL for raw in result.raw) == (error is None)


def test_aldi_adapter_respects_max_categories_and_reports_errors():
    listings: list[str] = []

    def limited_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            raise AssertionError("offers must not be fetched in a limited run")
        body = json.loads(request.content)
        if body.get("hitsPerPage") == 0:
            return httpx.Response(200, json=CRAWL_PAYLOAD)
        listings.append(body["facetFilters"][0][0])
        return httpx.Response(200, json={"hits": [FISH], "nbPages": 1})

    limited = AldiAdapter(
        client=httpx.Client(transport=httpx.MockTransport(limited_handler)), delay=0.0
    )
    result = collect(limited, "all", max_categories=1)
    assert listings == ["hierarchicalCategories.lvl1:Congelados > Pescado y marisco congelado"]
    assert result.status == "succeeded"
    assert result.complete is False
    assert [p.sku for p in result.products] == ["A1"]

    def failing_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body.get("hitsPerPage") == 0:
            return httpx.Response(200, json=CRAWL_PAYLOAD)
        return httpx.Response(500, text="boom")

    failing = AldiAdapter(
        client=httpx.Client(transport=httpx.MockTransport(failing_handler)), delay=0.0
    )
    failed = collect(failing, "all", max_categories=1)
    assert failed.status == "failed"
    assert failed.products == ()
    assert len(failed.errors) == 1
    assert "page=0" in failed.errors[0].url
    assert len(failed.categories) == 5
