"""Unit tests for the Gadisline v3 REST adapter (synthetic payloads only, NFR-07)."""

from __future__ import annotations

import json
from decimal import Decimal

import httpx

from smart_basket.ingestion.base import collect
from smart_basket.ingestion.gadis import (
    CATEGORIES_API_URL,
    SEARCH_API_URL,
    STORE_API_URL,
    GadisAdapter,
    parse_gadis_categories,
    parse_gadis_products,
)


def _mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_parse_gadis_categories_flattens_two_levels():
    payload = {
        "categories": [
            {
                "id": "cat-l1",
                "name": "Alimentación",
                "nested_categories": {
                    "categories": [
                        {"id": "cat-l2-a", "name": "Aceites y vinagres"},
                        {"id": "cat-l2-b", "name": "Arroz y pasta"},
                    ]
                },
            }
        ]
    }
    cats = parse_gadis_categories(payload)
    assert [(c.code, c.name, c.parent_code) for c in cats] == [
        ("cat-l1", "Alimentación", None),
        ("cat-l2-a", "Aceites y vinagres", "cat-l1"),
        ("cat-l2-b", "Arroz y pasta", "cat-l1"),
    ]


def test_parse_gadis_products_extracts_spanish_text_decimal_and_image():
    payload = {
        "elements": [
            {
                "product_code": 7204271,
                "commercial_description": [
                    {"language": "GL", "value": "Aceite oliva galego"},
                    {"language": "ES", "value": "Aceite oliva 0,4º ABRIL botella 1 l"},
                ],
                "price": 3.65,
                "price_kilo_litre": 3.65,
                "price_kilo_litre_suffix": [{"language": "ES", "value": "el litro"}],
                "slug": "/aceite-oliva-0-4-abril-botella-1-l",
                "image": {
                    "image": "https://storage.gadisline.com/catalog/full",
                    "image_thumbnails": "https://storage.gadisline.com/catalog/thumb",
                },
            }
        ]
    }
    products = parse_gadis_products(payload, category_code="cat-l2-a")
    assert len(products) == 1
    p = products[0]
    assert p.sku == "7204271"
    assert p.name == "Aceite oliva 0,4º ABRIL botella 1 l"
    assert p.price == Decimal("3.65")
    assert p.price_per_unit == Decimal("3.6500")
    assert p.base_quantity == Decimal("1.0000")
    assert p.base_unit == "l"
    assert p.url == "https://www.gadisline.com/aceite-oliva-0-4-abril-botella-1-l"
    assert p.image_url == "https://storage.gadisline.com/catalog/thumb"


def test_zero_unit_price_is_recomputed_only_from_a_known_sale_quantity():
    def item(name, price, ppu):
        raw = {
            "product_code": 123,
            "commercial_description": [{"language": "ES", "value": name}],
            "price": price,
            "price_kilo_litre": ppu,
        }
        (product,) = parse_gadis_products({"elements": [raw]}, category_code="test")
        return product

    tablets = item("Edulcorante dispensador 850 comprimidos", 1.15, 0)
    assert (tablets.base_quantity, tablets.base_unit) == (Decimal(850), "ud")
    assert tablets.price_per_unit == Decimal("0.0014")
    assert item("Yogur 6x100 g", 1.50, "0,00").price_per_unit == Decimal("2.5000")
    assert item("Edulcorante", 1.15, 0).price_per_unit is None
    assert item("Fruta (peso pieza 250 g) kilo", 4.49, 0).price_per_unit is None
    assert item("Yogur 6x100 g", 1.50, 2.49).price_per_unit == Decimal("2.4900")
    assert item("Yogur 6x100 g", 0, 0).price_per_unit == Decimal(0)


def test_only_the_known_stale_thumbnail_uses_the_matching_bag():
    thumb = "https://storage.gadisline.com/catalog/526ae9af-edd4-4931-b501-d18d0a8d1d52"
    full = "https://storage.gadisline.com/catalog/9a6debb3-b257-46e0-baa3-7f60eccfcc57"
    bag = {
        "product_code": 5398951,
        "commercial_description": [
            {"language": "ES", "value": "Aperitivos IFA ELIGES bolazos 100 g"}
        ],
        "image": {"image_thumbnails": thumb, "image": full},
        "price": 0.99,
    }
    for changes, expected in (
        ({}, full),
        ({"product_code": 5398952}, thumb),
        ({"commercial_description": [{"language": "ES", "value": "Bolazos 80 g"}]}, thumb),
        ({"image": {"image_thumbnails": thumb, "image": full + "-new"}}, thumb),
        ({"image": {"image_thumbnails": thumb + "-new", "image": full}}, thumb + "-new"),
    ):
        (item,) = parse_gadis_products({"elements": [bag | changes]}, category_code="snacks")
        assert item.image_url == expected


def test_parse_gadis_products_reads_the_multi_buys_with_their_last_day():
    def offer(icon: str, end: str = "2026-12-02") -> dict:
        return {"icon": {"name": icon}, "type": "DIPTYCH", "end_date": end, "is_gift": False}

    payload = {
        "elements": [
            {
                "product_code": 1,
                "commercial_description": [{"language": "ES", "value": "Kefir UNICLA 500 g"}],
                "price": 2.29,
                "offers": [offer("2da unidad al 70%"), offer("TBO ROJO (tienes buen ojo)")],
            },
            {
                "product_code": 2,
                "commercial_description": [{"language": "ES", "value": "Vino PORTIA 75 cl"}],
                "price": 10.29,
                "offers": [offer("2da unidad mitad precio", "2026-12-13")],
            },
            {
                "product_code": 3,
                "commercial_description": [{"language": "ES", "value": "ACTIMEL 6x100 g"}],
                "price": 3.99,
                "offers": [offer("2x1")],
            },
            {
                "product_code": 4,
                "commercial_description": [{"language": "ES", "value": "Espuma GIORGI 250 ml"}],
                "price": 3.45,
                "offers": [offer("0,25", "2026-12-16")],
            },
        ]
    }
    products = parse_gadis_products(payload, category_code="lacteos")
    read = [
        [(o.kind, o.percent, o.buy_n, o.pay_m, o.valid_until, o.requires_loyalty) for o in p.offers]
        for p in products
    ]
    assert read == [
        [("second_unit", Decimal("70"), None, None, "2026-12-02", False)],
        [("second_unit", Decimal("50"), None, None, "2026-12-13", False)],
        [("nxm", None, 2, 1, "2026-12-02", False)],
        [("percent_off", Decimal("25"), None, None, "2026-12-16", False)],
    ]
    assert products[3].offers[0].label == "25% de descuento"


def _element(sku: int, price: float, *icons: tuple[str, str | None]) -> dict:
    return {
        "product_code": sku,
        "commercial_description": [{"language": "ES", "value": f"Producto {sku} 1 l"}],
        "price": price,
        "offers": [
            {"icon": {"name": icon}, "type": "DIPTYCH", "end_date": end, "is_gift": False}
            for icon, end in icons
        ],
    }


def test_a_price_reduction_icon_marks_the_shelf_price_as_an_offer_until_its_end():
    offer = ("TBO ROJO (tienes buen ojo)", "2026-12-16")
    payload = {"elements": [_element(1, 1.99, offer)]}

    (product,) = parse_gadis_products(payload, category_code="lacteos")

    assert (product.price, product.regular_price, product.offers) == (Decimal("1.99"), None, ())
    assert (product.is_temporary, product.valid_until) == (True, "2026-12-16")


def test_two_price_reductions_last_until_the_latest_end():
    tebo = ("TBO ROJO (tienes buen ojo)", "2026-12-16")
    oportunigadis = ("Oportunigadis", "2026-12-20")
    maxi = ("MAXI AHORRO", "2026-12-14")
    payload = {"elements": [_element(1, 1.99, tebo, oportunigadis, maxi)]}

    (product,) = parse_gadis_products(payload, category_code="lacteos")

    assert (product.is_temporary, product.valid_until) == (True, "2026-12-20")


def test_an_unknown_icon_and_a_reduction_without_an_end_leave_the_price_alone():
    payload = {
        "elements": [
            _element(1, 1.99, ("NOVEDAD", "2026-12-16")),
            _element(2, 2.49, ("Oportunigadis", None)),
        ],
    }

    products = parse_gadis_products(payload, category_code="lacteos")

    assert [(p.is_temporary, p.valid_until, p.offers) for p in products] == [
        (False, None, ()),
        (False, None, ()),
    ]


def test_a_multi_buy_and_a_fraction_do_not_mark_the_shelf_price_as_an_offer():
    payload = {
        "elements": [
            _element(1, 2.29, ("2da unidad al 70%", "2026-12-02")),
            _element(2, 3.45, ("0,25", "2026-12-16")),
            _element(3, 3.99, ("3x2", "2026-12-02")),
        ],
    }

    products = parse_gadis_products(payload, category_code="lacteos")

    assert [(p.is_temporary, p.valid_until) for p in products] == [
        (False, None),
        (False, None),
        (False, None),
    ]
    assert [offer.kind for product in products for offer in product.offers] == [
        "second_unit",
        "percent_off",
        "nxm",
    ]


def test_gadis_adapter_crawls_postal_code_and_deduplicates_skus():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == STORE_API_URL:
            return httpx.Response(
                200,
                json={"elements": [{"postal_code": "24001", "store_id": "store-leon"}]},
            )
        if url == CATEGORIES_API_URL:
            assert request.headers.get("store-id") == "store-leon"
            return httpx.Response(
                200,
                json={
                    "categories": [
                        {
                            "id": "l1",
                            "name": "Despensa",
                            "nested_categories": {"categories": [{"id": "l2", "name": "Aceites"}]},
                        }
                    ]
                },
            )
        if url.startswith(SEARCH_API_URL):
            body = json.loads(request.content.decode())
            assert body["category_ids"] == ["l2"]
            return httpx.Response(
                200,
                json={
                    "page": {"number": 0, "total_pages": 1, "total_elements": 1},
                    "elements": [
                        {
                            "product_code": 1001,
                            "commercial_description": [{"language": "ES", "value": "Aceite 1 l"}],
                            "price": 4.2,
                            "price_kilo_litre": 4.2,
                            "slug": "/aceite-1-l",
                        }
                    ],
                },
            )
        return httpx.Response(404)

    adapter = GadisAdapter(client=_mock_client(handler), delay=0.0)
    result = collect(adapter, "24001")
    assert result.status == "succeeded"
    assert len(result.categories) == 2
    assert [p.sku for p in result.products] == ["1001"]


def test_a_fruit_sold_by_the_kilo_is_a_kilogram_whatever_its_piece_weighs():
    payload = {
        "elements": [
            {
                "product_code": 1,
                "commercial_description": [
                    {"language": "ES", "value": "Chirimoya (peso pieza 250-350 g) kilo"}
                ],
                "price": 4.49,
                "price_kilo_litre": 4.49,
                "price_kilo_litre_suffix": [{"language": "ES", "value": "el kilo"}],
            }
        ]
    }

    (fruit,) = parse_gadis_products(payload, category_code="frutas")

    assert (fruit.base_quantity, fruit.base_unit, fruit.price_per_unit) == (
        Decimal(1),
        "kg",
        Decimal("4.4900"),
    )
