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
from smart_basket.ingestion.verified_sizes import observed_measures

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


@pytest.mark.parametrize(
    ("sku", "name", "brand", "label", "price", "rate", "kg"),
    [
        (
            "443403",
            "Caprichos crujientes con pipas y pasas",
            "BISCOTTO",
            "200",
            2.99,
            14.95,
            "0.200",
        ),
        ("601451800", "Mini tostas", "EL HORNO", "350", 1.99, 5.69, "0.350"),
        ("828302", "Strudel de cereza", "FLETE", "500", 2.99, 5.98, "0.500"),
        (
            "896805",
            "Hamburguesa vegana ecológica con champiñones",
            "GUTBIO",
            "140",
            2.69,
            19.21,
            "0.140",
        ),
    ],
)
def test_checked_pack_requires_the_same_sku_label_and_rate(
    sku, name, brand, label, price, rate, kg
):
    raw = {
        "objectID": sku,
        "name": name,
        "brandName": brand + "®",
        "salesUnit": label,
        "currentPrice": {"priceValue": price, "basePrice": [{"basePriceValue": rate}]},
    }
    product = parse_aldi_product(raw)
    assert product is not None
    assert (product.base_unit, product.base_quantity, product.pack_count) == ("kg", Decimal(kg), 1)
    for extra in (
        {"objectID": sku + "0"},
        {"name": name + " con otra receta"},
        {"brandName": "Otra"},
        {"salesUnit": str(int(label) + 1)},
        {"currentPrice": {"priceValue": price, "basePrice": [{"basePriceValue": rate + 1}]}},
        {
            "currentPrice": {
                "priceValue": price,
                "basePrice": [{"basePriceValue": rate, "basePriceScale": "m"}],
            }
        },
        {"currentPrice": {"priceValue": price, "basePrice": [{"basePriceValue": rate}] * 2}},
        {"currentPrice": {"priceValue": price}},
    ):
        other = parse_aldi_product({**raw, **extra})
        assert other is not None
        assert other.base_quantity is None


@pytest.mark.parametrize("suffix", ["con limón", "con cúrcuma", "con naranja", "100%"])
def test_westminster_bare_count_uses_bags_and_exact_unit_price(suffix):
    number = ["con limón", "con cúrcuma", "con naranja", "100%"].index(suffix) + 1
    raw = {
        "objectID": f"60131470{number}",
        "name": f"Infusión de jengibre {suffix}",
        "brandName": "WESTMINSTER®",
        "salesUnit": "25",
        "currentPrice": {"priceValue": 1.49, "basePrice": [{"basePriceValue": 0.06}]},
    }
    tea = parse_aldi_product(raw)
    assert tea is not None
    assert (tea.base_quantity, tea.base_unit, tea.pack_count) == (1, "ud", 25)
    assert tea.price_per_unit == Decimal("0.0596")
    changed = parse_aldi_product({**raw, "salesUnit": "50 g"})
    assert changed is not None
    assert (changed.base_quantity, changed.base_unit, changed.pack_count) == (
        Decimal("0.05"),
        "kg",
        1,
    )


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


@pytest.mark.parametrize(
    ("name", "length", "description", "count", "price", "rate"),
    [
        ("Papel higiénico  XXL", "962,4", "24 rollos.\nCompacto con 2 capas.", 24, 7.49, "0.3121"),
        ("Papel de cocina compacto", "72", "3 rollos.", 3, 2.12, "0.7067"),
        ("Papel higiénico reciclado", "240", "12 rollos\n3 capas", 12, 4.19, "0.3492"),
        ("Papel higiénico compacto", "481,2", "12 rollos\nCelulosa", 12, 4.39, "0.3658"),
    ],
)
def test_metered_paper_uses_the_stated_roll_count(name, length, description, count, price, rate):
    product = parse_aldi_product(
        {
            "objectID": "1",
            "name": name,
            "salesUnit": f"pack de {length} metros",
            "shortDescription": description,
            "currentPrice": {
                "priceValue": price,
                "basePrice": [{"basePriceValue": 0.01, "basePriceScale": "m-(metro)"}],
            },
        }
    )
    assert product is not None
    assert (product.base_quantity, product.base_unit, product.pack_count) == (count, "ud", 1)
    assert product.price_per_unit == Decimal(rate)


@pytest.mark.parametrize(
    "description", [None, "240 hojas", "12 o 24 rollos", "12 rollos.\n24 rollos.", "72 rollos"]
)
def test_metered_paper_needs_one_unambiguous_roll_count(description):
    raw = {
        "objectID": "1",
        "name": "Papel higiénico",
        "salesUnit": "pack de 240 metros",
        "shortDescription": description,
        "currentPrice": {"priceValue": 4.19},
    }
    product = parse_aldi_product(raw)
    assert product is not None
    assert product.base_quantity is None
    assert product.price_per_unit is None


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


def test_mixed_box_counts_do_not_inherit_the_first_unit_price():
    raw = {
        "objectID": "test-mix",
        "name": "Complementos",
        "currentPrice": {
            "priceValue": 7.99,
            "basePrice": [{"basePriceValue": 0.09, "basePriceScale": "capsula"}],
        },
        "salesUnit": "pack de 90 / 180 cápsulas",
        "shortDescription": "Tipos:\n· A: 90 cápsulas\n· B: 90 comprimidos\n· C: 180 cápsulas",
    }
    product = parse_aldi_product(raw)
    assert product is not None
    assert product.price == product.price_per_unit == Decimal("7.99")
    assert (product.base_quantity, product.base_unit, product.pack_count) == (1, "ud", 1)
    # A promotion of one format and a different description use the regular parser.
    plain = parse_aldi_product({**raw, "salesUnit": "pack de 90 cápsulas"})
    partial = parse_aldi_product({**raw, "shortDescription": "A: 90 cápsulas"})
    assert plain is not None
    assert plain.base_quantity * plain.pack_count == 90
    assert partial is not None
    assert partial.base_quantity * partial.pack_count == 90


def test_brush_or_refills_have_one_price_per_purchase():
    raw = {
        "objectID": "602034000",
        "name": "Cepillo para fregadero/ recambio de esponjas",
        "brandName": "HOME CREATION®",
        "shortDescription": "Cepillo con depósito para jabón integrado según modelo.",
        "salesUnit": "pack de 1/3 unidades",
        "currentPrice": {
            "priceValue": 1.99,
            "basePrice": [{"basePriceValue": 0.66, "basePriceScale": "unidad"}],
        },
    }
    product = parse_aldi_product(raw)
    assert product is not None
    assert (product.base_quantity, product.base_unit, product.pack_count) == (1, "ud", 1)
    assert product.price_per_unit == product.price == Decimal("1.99")
    for changed in (
        {"objectID": "other"},
        {"name": "Recambio de esponjas"},
        {"shortDescription": "Solo recambios"},
        {"salesUnit": "pack de 3 unidades"},
    ):
        other = parse_aldi_product({**raw, **changed})
        assert other is not None
        assert other.price_per_unit == Decimal("0.66")


@pytest.mark.parametrize(
    ("sku", "name", "sales_unit", "options"),
    [
        (
            "601295100",
            "Cajas de almacenaje HOME CREATION",
            "pack de 2 / 3 / 4 unidades",
            ["Pack de 2:", "Pack de 3:", "Pack de 4:"],
        ),
        (
            "601610100",
            "Puzle infantil RAVENSBURGER",
            "pack de 2/3/4 unidades",
            ["Pack de 2.", "Pack de 3.", "Pack de 4."],
        ),
        (
            "600738700",
            "Bandejas de clasificación / Herramientas minimundo TOYLINO",
            "1/6/7 unidades unidad / set",
            ["Bandeja redonda.", "incluye 6 piezas.", "incluye 7 piezas."],
        ),
        (
            "601623400",
            "Juguete arcoíris TOYLINO",
            "8/12/20/30/73  unidad / pack",
            [f"contiene {n} piezas" for n in (8, 12, 20, 30, 73)],
        ),
    ],
)
def test_assortment_does_not_take_the_first_or_last_model_count(sku, name, sales_unit, options):
    raw = {
        "objectID": sku,
        "name": name,
        "shortDescription": "\n".join(options),
        "salesUnit": sales_unit,
        "currentPrice": {"priceValue": 9.99},
    }
    product = parse_aldi_product(raw)
    assert product is not None
    assert (product.base_quantity, product.base_unit, product.pack_count) == (1, "ud", 1)
    assert product.price_per_unit == product.price == Decimal("9.99")
    partial = parse_aldi_product({**raw, "shortDescription": "\n".join(options[:-1])})
    assert partial is not None
    assert partial.price_per_unit != product.price_per_unit


def test_menta_poleo_keeps_the_count_and_rounds_the_full_mass_once():
    raw = {
        "objectID": "420500",
        "name": "Infusión menta poleo",
        "brandName": "WESTMINSTER®",
        "salesUnit": "pack de 25x2.25 g",
        "currentPrice": {
            "priceValue": 0.85,
            "basePrice": [{"basePriceValue": 0.03, "basePriceScale": "bolsita"}],
        },
    }
    product = parse_aldi_product(raw)
    assert product is not None
    assert product.price_per_unit == Decimal("0.0340")
    assert observed_measures("aldi", product) == {"ud": 25, "kg": Decimal("0.0563")}
    changed = parse_aldi_product({**raw, "salesUnit": "pack de 25x2 g"})
    assert changed is not None
    assert observed_measures("aldi", changed) == {"ud": 25, "kg": Decimal("0.0500")}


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
            assert body["maxValuesPerFacet"] == 1000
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


def test_small_leaf_beyond_default_facets_is_read_once_and_paginated():
    leaves = {f"Despensa > Sección {i}": 10 for i in range(100)}
    leaves["Despensa > Legumbres"] = 2
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["hitsPerPage"] == 0:
            names = list(leaves.items())[: body.get("maxValuesPerFacet", 100)]
            facets = {"hierarchicalCategories.lvl1": dict(names)}
            return httpx.Response(200, json={"facets": facets, "nbHits": 1002})
        key = body["facetFilters"][0][0]
        requested.append((key, body["page"]))
        if key == "hierarchicalCategories.lvl1:Despensa > Legumbres":
            hit = {**FISH, "objectID": str(body["page"]), "name": "Lentejas"}
            return httpx.Response(200, json={"hits": [hit], "nbPages": 2})
        return httpx.Response(200, json={"hits": [FISH], "nbPages": 1})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect(AldiAdapter(client=client, delay=0, include_offers=False), "all")

    assert len(set(requested)) == len(requested) == 102
    assert [p.sku for p in result.products] == ["A1", "0", "1"]
    assert result.complete


@pytest.mark.parametrize("at_limit", [True, False])
def test_incomplete_facets_retain_products_but_prevent_removals(at_limit):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["hitsPerPage"] == 0:
            facets = dict(CRAWL_PAYLOAD["facets"])
            if at_limit:
                # Top-level entries alone do not trigger extra listing requests.
                facets["hierarchicalCategories.lvl0"] = {f"Top {i}": 1 for i in range(1000)}
            return httpx.Response(200, json={"facets": facets, "exhaustiveFacetsCount": True})
        hit = dict(FISH)
        if not at_limit:
            hit["categoryIDs"] = ["8123", "missing"]
            hit["hierarchicalCategories"] = {"lvl1": ["Despensa > Legumbres"]}
        return httpx.Response(200, json={"hits": [hit], "nbPages": 1})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect(AldiAdapter(client=client, delay=0, include_offers=False), "all")

    assert result.status == "partial"
    assert not result.complete
    assert [p.sku for p in result.products] == ["A1"]
    assert len(result.errors) == (1 if at_limit else 2)
    assert all("possible facet truncation" in e.error for e in result.errors)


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
