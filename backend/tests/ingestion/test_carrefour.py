"""Contract tests for the Carrefour RadarSuper plain-HTTP adapter."""

from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal

import httpx
import pytest

from smart_basket.ingestion.base import (
    CategoryObservation,
    CrawlError,
    OfferError,
    ProductObservation,
    RawResponse,
    SkippedProduct,
    collect,
)
from smart_basket.ingestion.carrefour import (
    CarrefourAdapter,
    has_next_page,
    parse_carrefour_category_links,
    parse_carrefour_product,
    parse_carrefour_rsc_items,
    parse_category_title,
    parse_radarsuper_items,
    parse_radarsuper_product,
)
from smart_basket.ingestion.carrefour_offers import CarrefourChallenged, CarrefourOffers

INDEX_HTML = """
<html><body>
  <a href="/carrefour/c/aceite-especias-salsas-12">Aceite, especias y salsas</a>
  <a href="/carrefour/c/fruta-27">Fruta</a>
  <a href="/carrefour/c/aceite-vinagre-sal-112">Aceite, vinagre y sal</a>
  <a href="/carrefour/c/aceite-vinagre-sal-112">Duplicate</a>
</body></html>
"""

CAT_PAGE_1_HTML = (
    "<html><body><h1>Aceite, vinagre y sal en Carrefour</h1>"
    r'<script>self.__next_f.push([1,"{\"item\":{'
    r"\"key\":\"/carrefour/p/aceite-de-aguacate-la-masia-250-ml-carrefour\","
    r"\"name\":\"Aceite de Aguacate La Masía 250 ml.\","
    r"\"brand\":\"La Masia\",\"price\":6.89,\"unit\":\"ml\",\"size\":250,"
    r"\"chain\":\"Carrefour\",\"image\":\"/img/p/aceite-aguacate.jpg\","
    r'\"url\":\"/carrefour/p/aceite-de-aguacate-la-masia-250-ml-carrefour\"}}"])</script>'
    '<a href="/carrefour/c/aceite-vinagre-sal-112/pagina/2">Siguiente</a></body></html>'
)

CAT_PAGE_2_HTML = (
    "<html><body><h1>Aceite, vinagre y sal en Carrefour</h1>"
    r'<script>self.__next_f.push([1,"{\"item\":{'
    r"\"key\":\"/carrefour/p/aceite-girasol-5-l-carrefour\","
    r"\"name\":\"Aceite de girasol Capicua 5 l.\","
    r"\"brand\":\"Capicua\",\"price\":14.25,\"unit\":\"L\",\"size\":5,"
    r"\"chain\":\"Carrefour\",\"image\":\"/img/p/aceite-girasol.jpg\","
    r'\"url\":\"/carrefour/p/aceite-girasol-5-l-carrefour\"}}"])</script>'
    "</body></html>"
)


def test_parse_carrefour_category_links_filters_l1_and_deduplicates():
    cats = parse_carrefour_category_links(INDEX_HTML)
    assert cats == [
        ("fruta-27", "/carrefour/c/fruta-27"),
        ("aceite-vinagre-sal-112", "/carrefour/c/aceite-vinagre-sal-112"),
    ]


def test_parse_category_title_strips_chain_suffix():
    assert (
        parse_category_title(CAT_PAGE_1_HTML, "aceite-vinagre-sal-112") == "Aceite, vinagre y sal"
    )


def test_parse_rsc_items_and_product_unit_prices():
    items = parse_carrefour_rsc_items(CAT_PAGE_1_HTML)
    assert len(items) == 1
    obs = parse_carrefour_product(items[0], category_code="aceite-vinagre-sal-112")
    assert obs is not None
    assert obs.sku == "aceite-de-aguacate-la-masia-250-ml-carrefour"
    assert obs.name == "Aceite de Aguacate La Masía 250 ml."
    assert obs.price == Decimal("6.89")
    assert obs.base_unit == "l"
    assert obs.base_quantity == Decimal("0.2500")
    assert obs.price_per_unit == Decimal("27.5600")
    assert obs.image_url == "https://radarsuper.com/img/p/aceite-aguacate.jpg"
    fallback = parse_carrefour_product(
        {
            "key": "/carrefour/p/manzana-1-kg-carrefour",
            "name": "Manzana roja 1 kg",
            "price": 2.49,
            "url": "/carrefour/p/manzana-1-kg-carrefour",
        },
        category_code="fruta-27",
    )
    assert fallback is not None
    assert fallback.base_unit == "kg"
    assert fallback.base_quantity == Decimal("1")
    no_size = parse_carrefour_product(
        {
            "key": "/carrefour/p/pan-fricopan-carrefour",
            "name": "Pan campeonato Fricopan Spanien",
            "price": 1.25,
            "url": "/carrefour/p/pan-fricopan-carrefour",
        },
        category_code="pan-1",
    )
    assert no_size is not None
    assert no_size.base_unit is None
    assert no_size.base_quantity is None
    assert has_next_page(CAT_PAGE_1_HTML, "/carrefour/c/aceite-vinagre-sal-112", 1) is True
    assert not has_next_page('<a href="/cat/pagina/20">20</a>', "/cat", 1)
    assert has_next_page(CAT_PAGE_2_HTML, "/carrefour/c/aceite-vinagre-sal-112", 2) is False


CARD_PAGE_HTML = (
    "<html><body><h1>Fruta en Carrefour</h1>"
    '<article class="rs-tp"><div class="rs-tp-foto"><img src="/img/p/batido-pack-6-carrefour'
    '?v=5&amp;w=480" alt=""/></div><p class="rs-tp-nombre"><a class="rs-tp-enl" '
    'href="/carrefour/p/batido-pack-6-carrefour">Batido de fresa pack de 6 briks de 200 ml.</a>'
    '</p><span class="rs-ud">200 ml</span><div class="rs-tp-pie">'
    '<div class="rs-precio-bloque tarjeta"><span class="rs-precio">2,75 €</span>'
    '<span class="rs-ud">2,29 €<!-- -->/<!-- -->L</span></div></div></article>'
    '<article class="rs-tp"><div class="rs-tp-foto"><img src="/img/p/aguacate-peso-carrefour'
    '?v=5&amp;w=480" alt=""/></div><p class="rs-tp-nombre"><a class="rs-tp-enl" '
    'href="/carrefour/p/aguacate-peso-carrefour">Aguacate al peso &amp; maduro</a></p>'
    '<div class="rs-tp-pie"><div class="rs-precio-bloque tarjeta"><span class="rs-precio">'
    "3,89 €</span></div></div></article>"
    '<a href="/carrefour/c/fruta-27/pagina/2">2</a></body></html>'
)


def test_a_page_of_product_cards_reads_as_the_rsc_items_did():
    items = parse_radarsuper_items(CARD_PAGE_HTML, "carrefour")

    assert items[0] == {
        "key": "/carrefour/p/batido-pack-6-carrefour",
        "url": "/carrefour/p/batido-pack-6-carrefour",
        "name": "Batido de fresa pack de 6 briks de 200 ml.",
        "price": "2.75",
        "size": "200",
        "unit": "ml",
        "image": "/img/p/batido-pack-6-carrefour?v=5",
        "unit_price": "2.29",
        "unit_price_unit": "l",
    }
    pack = parse_carrefour_product(items[0], category_code="fruta-27")
    assert pack is not None
    assert (pack.base_quantity, pack.base_unit, pack.pack_count) == (Decimal("0.2"), "l", 6)
    assert pack.image_url == "https://radarsuper.com/img/p/batido-pack-6-carrefour?v=5"
    # A card without a size keeps its name and price; the name says the rest.
    assert items[1]["name"] == "Aguacate al peso & maduro"
    assert "size" not in items[1]
    assert has_next_page(CARD_PAGE_HTML, "/carrefour/c/fruta-27", 1) is True


def _embedded_product(key: str, price: float) -> str:
    item = {"key": key, "name": "Earlier product 2 kg", "price": price, "size": 2, "unit": "kg"}
    return "<script>" + json.dumps({"item": item}, separators=(",", ":")) + "</script>"


@pytest.mark.parametrize("chain", ["carrefour", "alcampo"])
def test_a_mixed_page_keeps_the_visible_price_status_and_unpaired_products(chain):
    card = CARD_PAGE_HTML.replace("carrefour", chain).replace(
        "3,89 €</span></div></div></article>",
        '3,89 €</span></div></div><span class="rs-tp-fecha">Último precio conocido, a '
        "<!-- -->1 dic 2026</span></article>",
    )
    page = (
        _embedded_product(f"/{chain}/p/aguacate-peso-{chain}", 4.99)
        + _embedded_product(f"https://radarsuper.com/{chain}/p/batido-pack-6-{chain}/", 3.99)
        + _embedded_product(f"/{chain}/p/only-structured", 1.99)
        + card
    )
    items = parse_radarsuper_items(page, chain)
    assert len(items) == 3
    shake, avocado, extra = [
        parse_radarsuper_product(item, category_code="fruta-27", chain_slug=chain) for item in items
    ]
    assert items[0]["unit_price"] == "2.29"
    assert (shake.price, shake.base_quantity, shake.pack_count) == (
        Decimal("2.75"),
        Decimal("0.2"),
        6,
    )
    assert not avocado.price_is_current
    assert avocado.price == Decimal("3.89")
    # The visible «al peso» defaults to one kilogram. The hidden payload says two.
    assert (avocado.base_quantity, avocado.base_unit) == (Decimal("1"), "kg")
    assert extra.sku == "only-structured"
    assert extra.price == Decimal("1.99")


def test_a_dash_on_the_card_does_not_fall_back_to_an_embedded_price():
    page = _embedded_product("/carrefour/p/aguacate-peso-carrefour", 3.89)
    page += CARD_PAGE_HTML.replace("3,89 €", "—")
    items = parse_radarsuper_items(page, "carrefour")
    assert [item["key"] for item in items] == ["/carrefour/p/batido-pack-6-carrefour"]


@pytest.mark.parametrize("chain", ["alcampo", "carrefour"])
def test_nested_bars_use_the_confirmed_total_for_the_price_per_kilo(chain):
    product = parse_radarsuper_product(
        {
            "key": f"/{chain}/p/chocolate",
            "name": "Barras de chocolate blanco 5 x 2x23 g) 230 g.",
            "price": "5.00",
            "size": "230",
            "unit": "g",
        },
        chain_slug=chain,
        category_code="chocolate",
    )
    assert product is not None
    assert (product.base_quantity, product.base_unit, product.pack_count) == (
        Decimal("0.023"),
        "kg",
        10,
    )
    assert product.price_per_unit == Decimal("21.7391")


@pytest.mark.parametrize(
    ("name", "size", "unit", "quantity"),
    [
        ("Champiñón laminado en lata 1/2 kg", "2", "kg", "0.5"),
        ("Vinagre botella 3/4 l", "4", "l", "0.75"),
        ("Champiñón 1/2 kg 355 g", "355", "g", "0.355"),
        ("Champiñón 1/2 kg 355 g", "2", "kg", "2"),
        ("Pack 4 x 1/2 kg", "2", "kg", "2"),
        ("Agua 1/2 l x 4", "2", "l", "2"),
        ("Champiñón lata 1/2 kg", "250", "g", "0.25"),
    ],
)
def test_a_fraction_is_not_the_denominator_stored_in_the_size_field(name, size, unit, quantity):
    p = parse_carrefour_product(
        {"key": "/carrefour/p/test", "name": name, "price": "1.08", "size": size, "unit": unit},
        category_code="test",
    )
    assert p is not None
    assert p.base_quantity * p.pack_count == Decimal(quantity)


@pytest.mark.parametrize(
    ("name", "size", "extra", "expected"),
    [
        ("Alas de pollo 14-18 uds", 18, {}, (1, "ud")),
        ("Filetes de merluza 4 - 6 uds.", 4, {}, (1, "ud")),
        ("Vieiras 4/6 piezas", 6, {}, (1, "ud")),
        ("Filetes 6-8 uds 600 g", 8, {}, (Decimal("0.6"), "kg")),
        ("Alas 6-7 uds", 7, {"unit_price": 10, "unit_price_unit": "kg"}, (Decimal("0.5"), "kg")),
        ("Pilas 23A 2 unidades", 2, {}, (2, "ud")),
        ("Recambio Oral-B Pro 4 ud.", 1, {}, (4, "ud")),
        ("Compresas normal con alas 32 ud.", 1, {}, (32, "ud")),
        ("Compresas 24 ud.", 2, {}, (2, "ud")),
        ("Protector level 2 Tena Men 10 ud.", 1, {}, (10, "ud")),
        ("Filetes de merluza 4 - 6 uds.", 1, {}, (1, "ud")),
        ("Kits de limpieza 2 + 4 uds.", 1, {}, (1, "ud")),
    ],
)
def test_a_tray_does_not_promise_the_end_of_a_piece_range(name, size, extra, expected):
    p = parse_radarsuper_product(
        {"key": "/alcampo/p/test", "name": name, "size": size, "unit": "ud", "price": 5, **extra},
        category_code="test",
        chain_slug="alcampo",
    )
    assert p is not None
    assert (p.base_quantity, p.base_unit) == expected
    assert p.pack_count == 1
    assert p.price_per_unit == (p.price / expected[0]).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )


@pytest.mark.parametrize(
    ("name", "weight", "pieces"),
    [
        ("Pañales Dodot Sensitive T4+ (10-15 kg) 48 ud.", 15, 48),
        ("Pants Dodot Activity T4 (9-15 kg) 43 ud.", 15, 43),
        ("Pañales Dodot Activity T6 (14 -16 Kg) 44 ud.", 14, 44),
    ],
)
def test_diaper_weight_brackets_are_never_the_content_of_the_pack(name, weight, pieces):
    p = parse_carrefour_product(
        {"key": "/carrefour/p/test", "name": name, "price": "32.80", "size": weight, "unit": "kg"},
        category_code="test",
    )
    assert p is not None
    assert (p.base_quantity, p.base_unit, p.pack_count) == (pieces, "ud", 1)


def test_a_lot_with_a_weight_range_and_no_independent_kilo_price_counts_as_one_package():
    p = parse_radarsuper_product(
        {
            "key": "/alcampo/p/lote",
            "name": "Lote de paleta 4,5 - 5 kg aproximadamente, con jamonero y cuchillo",
            "price": "119.00",
            "size": "5",
            "unit": "kg",
            "unit_price": "119.00",
            "unit_price_unit": "kg",
        },
        chain_slug="alcampo",
        category_code="test",
    )
    assert p is not None
    assert (p.base_quantity, p.base_unit, p.price_per_unit) == (1, "ud", Decimal("119"))


@pytest.mark.parametrize(
    ("name", "size", "unit", "price", "rate", "rate_unit", "expected", "per_unit"),
    [
        ("Porciones vegetarianas 180 g", "720", "g", "3.85", "21.39", "kg", "0.18", "21.3889"),
        ("Costilla 1,7 kg aprox.", "700", "g", "8.99", "5.29", "kg", "1.7", "5.2882"),
        ("Champú 300 ml", "0.33", "L", "3.89", "12.97", "l", "0.3", "12.9667"),
        # A count may refer to a bar, the printed rate to that bar rather than the pair.
        ("Jabón 2 unidades 115 g", "230", "g", "2.49", "21.65", "kg", "0.23", "10.8261"),
        ("Atún 120 g (80 g)", "80", "g", "1.20", "10", "kg", "0.08", "15.0000"),
        ("Atún 120 g escurrido", "150", "g", "1.20", "10", "kg", "0.15", "8.0000"),
        ("Patatas 1 kg + regalo", "1.2", "kg", "2.40", "2.40", "kg", "1.2", "2.0000"),
        ("Pienso 2,8 g", "2.8", "kg", "18.45", "6589.29", "kg", "2.8", "6.5893"),
        ("Mandarina al peso", "750", "g", "1.99", "1.99", "kg", "0.75", "2.6533"),
        ("Helado 349 g", "420", "ml", "7.39", "21.17", "l", "0.42", "17.5952"),
        ("Galletas 520 g", "100", "g", "3.99", "7.67", "l", "0.1", "39.9000"),
        ("Galletas 520 g", "100", "g", "3.99", "7.68", "kg", "0.1", "39.9000"),
        ("Galletas 520 g", "100", "g", "3.99", "NaN", "kg", "0.1", "39.9000"),
        ("Agua 5 l", "4.99", "l", "1.00", "0.20", "l", "4.99", "0.2004"),
        ("Lote de paleta 4,5 - 5 kg", "5", "kg", "119", "23.80", "kg", "5", "23.80"),
        ("Lote de paleta 4,5 - 5 kg y queso 2 kg", "5", "kg", "119", "119", "kg", "5", "23.80"),
    ],
)
def test_only_an_unambiguous_name_and_matching_rate_override_the_card_size(
    name, size, unit, price, rate, rate_unit, expected, per_unit
):
    product = parse_carrefour_product(
        {
            "key": "/carrefour/p/test",
            "name": name,
            "price": price,
            "size": size,
            "unit": unit,
            "unit_price": rate,
            "unit_price_unit": rate_unit,
        },
        category_code="test",
    )
    assert product is not None
    assert product.price == Decimal(price)
    assert product.base_quantity == Decimal(expected)
    assert product.price_per_unit == Decimal(per_unit)


@pytest.mark.parametrize(
    ("name", "grams", "amount", "rate", "kg"),
    [
        ("Castañas crudas al peso.", "375", "4.50", "8.99", "0.5"),
        ("Mandarina al peso.", "750", "1.99", "1.99", "1"),
        ("Pastrami al corte.", "112.5", "4.13", "27.50", "0.15"),
        ("Jamón cocido - Loncha normal 2 a 3 mm", "112.5", "2.69", "17.90", "0.15"),
        ("Queso azul - Tapeo 3 a 5 mm", "225", "8.37", "27.90", "0.30"),
        ("Dorada mostrador - Filetes", "450", "5.97", "9.95", "0.60"),
    ],
)
def test_alcampo_counter_portion_keeps_the_printed_rate(name, grams, amount, rate, kg):
    row = {
        "key": "/alcampo/p/test",
        "name": name,
        "size": grams,
        "unit": "g",
        "price": amount,
        "unit_price": rate,
        "unit_price_unit": "kg",
    }
    product = parse_radarsuper_product(row, category_code="", chain_slug="alcampo")
    assert product is not None
    assert (product.base_unit, product.base_quantity, product.pack_count) == ("kg", Decimal(kg), 1)
    assert product.price == Decimal(amount)
    assert product.price_per_unit == Decimal(rate)


@pytest.mark.parametrize(
    ("chain", "name", "grams", "amount", "rate"),
    [
        ("carrefour", "Castañas al peso", "375", "4.50", "8.99"),
        ("alcampo", "Castañas", "375", "4.50", "8.99"),
        ("alcampo", "Castañas al peso", "375", "4.51", "8.99"),
        ("alcampo", "Castañas al peso", "374.9", "4.50", "8.99"),
        ("alcampo", "Castañas al peso", "375", "4.50", "8.98"),
        ("alcampo", "Castañas al peso", "375", "4.50", None),
        ("alcampo", "Castañas al peso 375 g", "375", "4.50", "8.99"),
        ("alcampo", "Castañas al peso de 300 a 500 g", "375", "4.50", "8.99"),
        ("alcampo", "Castañas al peso 2 unidades", "375", "4.50", "8.99"),
        ("alcampo", "Castañas al peso en bolsa", "375", "4.50", "8.99"),
        ("alcampo", "Pipas de girasol blanquilla 150 g.", "150", "2.85", "14.25"),
        ("alcampo", "Queso - Trozo", "225", "8.37", "27.90"),
    ],
)
def test_only_confirmed_alcampo_counter_endpoints_change(chain, name, grams, amount, rate):
    row = {
        "key": f"/{chain}/p/test",
        "name": name,
        "size": grams,
        "unit": "g",
        "price": amount,
        "unit_price": rate,
        "unit_price_unit": "kg",
    }
    product = parse_radarsuper_product(row, category_code="", chain_slug=chain)
    assert product is not None
    assert product.base_quantity * product.pack_count == Decimal(grams) / 1000


@pytest.mark.parametrize(
    "change",
    [{"stale": True}, {"unit_price_unit": "l"}, {"unit": "ud"}],
)
def test_counter_portion_requires_a_current_mass_and_kilo_rate(change):
    row = {
        "key": "/alcampo/p/test",
        "name": "Dorada mostrador - Filetes",
        "size": "375",
        "unit": "g",
        "price": "4.50",
        "unit_price": "8.99",
        "unit_price_unit": "kg",
        **change,
    }
    product = parse_radarsuper_product(row, category_code="", chain_slug="alcampo")
    assert product is not None
    expected = ("ud", Decimal(375)) if row["unit"] == "ud" else ("kg", Decimal("0.375"))
    assert (product.base_unit, product.base_quantity) == expected


def test_a_card_without_size_takes_its_weight_from_the_price_per_kilo():
    card = (
        '<article class="rs-tp"><span class="rs-sello barato">Oferta</span><p class="rs-tp-nombre">'
        '<a class="rs-tp-enl" href="/alcampo/p/chuleta-pavo-ajillo-peso-alcampo">AUCHAN Chuleta '
        'de pavo al ajillo al peso Producto Alcampo.</a></p><div class="rs-tp-pie">'
        '<div class="rs-precio-bloque tarjeta"><span class="rs-precio">4,48 €</span>'
        '<span class="rs-ud">8,95 €<!-- -->/<!-- -->kg</span></div></div></article>'
    )
    loose = (
        card.replace("chuleta-pavo-ajillo-peso", "naranja-peso")
        .replace(
            "AUCHAN Chuleta de pavo al ajillo al peso Producto Alcampo.", "Naranja de mesa al peso."
        )
        .replace("4,48 €</span>", "1,69 €</span>")
        .replace("8,95 €", "1,69 €")
    )
    sized = card.replace("al peso Producto", "500 g Producto").replace(
        "4,48 €</span>", "4,47 €</span>"
    )
    tray, oranges, named = (
        parse_radarsuper_product(
            parse_radarsuper_items(html, "alcampo")[0],
            category_code="aves-38",
            chain_slug="alcampo",
        )
        for html in (card, loose, sized)
    )

    # «Al peso» is a tray of about half a kilo, not a kilo at 4.48 €.
    assert (tray.base_quantity, tray.base_unit, tray.pack_count) == (Decimal("0.5006"), "kg", 1)
    assert tray.price_per_unit == Decimal("8.9493")
    assert (oranges.base_quantity, oranges.base_unit) == (Decimal("1.0000"), "kg")
    # A size in the name that agrees with the price per kilo stays as it is.
    assert (named.base_quantity, named.base_unit) == (Decimal("0.5"), "kg")


def test_a_card_with_only_the_last_known_price_is_not_current():
    stale = CARD_PAGE_HTML.replace(
        "3,89 €</span></div></div></article>",
        '3,89 €</span></div></div><span class="rs-tp-fecha">Último precio conocido, a '
        "<!-- -->1 dic 2026</span></article>",
    )
    items = parse_radarsuper_items(stale, "carrefour")

    assert "stale" not in items[0]
    assert items[1]["stale"] is True
    current = parse_carrefour_product(items[0], category_code="fruta-27")
    old = parse_carrefour_product(items[1], category_code="fruta-27")
    assert current is not None
    assert current.price_is_current
    assert old is not None
    assert not old.price_is_current
    assert old.price == Decimal("3.89")


def test_carrefour_adapter_crawls_paginated_categories():
    routes = {
        "https://radarsuper.com/carrefour": INDEX_HTML,
        "https://radarsuper.com/carrefour/c/fruta-27": "<html><h1>Fruta</h1></html>",
        "https://radarsuper.com/carrefour/c/aceite-vinagre-sal-112": CAT_PAGE_1_HTML,
        "https://radarsuper.com/carrefour/c/aceite-vinagre-sal-112/pagina/2": CAT_PAGE_2_HTML,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = routes.get(str(request.url))
        if body is None:
            return httpx.Response(404)
        return httpx.Response(200, text=body)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = CarrefourAdapter(delay=0.0, client=client)
    observations = list(adapter.crawl("0000GV"))

    cats = [o for o in observations if isinstance(o, CategoryObservation)]
    prods = [o for o in observations if isinstance(o, ProductObservation)]
    raws = [o for o in observations if isinstance(o, RawResponse)]

    assert len(cats) == 2
    assert {r.url: r.body for r in raws} == {url: body.encode() for url, body in routes.items()}
    assert [p.sku for p in prods] == [
        "aceite-de-aguacate-la-masia-250-ml-carrefour",
        "aceite-girasol-5-l-carrefour",
    ]
    assert prods[1].price_per_unit == Decimal("2.8500")


INDEX = "/carrefour"
FRUIT = "/carrefour/c/fruta-27"
OIL = "/carrefour/c/aceite-vinagre-sal-112"
NEXT = f"{OIL}/pagina/2"


@pytest.mark.parametrize("missing", [FRUIT, NEXT])
def test_homepage_cannot_publish_deals_or_claim_an_advertised_category(missing):
    homepage = (
        '<link rel="canonical" href="https://radarsuper.com"/>'
        '<h1 id="hero-title">Comparador de precios de supermercados</h1>'
        '<h2 id="t-ofertas">Ofertas en tu súper</h2>'
        '<article class="rs-tp"><a class="rs-tp-enl" href="/carrefour/p/deal">Deal</a>'
        '<span class="rs-precio">0,95 €</span></article>' + CAT_PAGE_2_HTML.replace("14.25", "0.95")
    )
    pages = {
        INDEX: INDEX_HTML,
        FRUIT: "<h1>Fruta</h1>",
        OIL: CAT_PAGE_1_HTML,
        NEXT: CAT_PAGE_2_HTML,
    }
    pages[missing] = homepage
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, text=pages[request.url.path])

    assert not parse_radarsuper_items(homepage, "carrefour")
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect(CarrefourAdapter(delay=0, client=client), "0000GV")
    assert calls == list(pages)
    assert result.status == "partial"
    assert not result.complete
    assert len(result.errors) == 1
    assert result.errors[0].url.endswith(missing)
    assert "homepage" in result.errors[0].error
    assert [r.body for r in result.raw if r.url.endswith(missing)] == [homepage.encode()]
    assert all("Comparador" not in cat.name for cat in result.categories)
    expected = ["6.89", "14.25"] if missing == FRUIT else ["6.89"]
    assert [p.price for p in result.products] == [Decimal(value) for value in expected]


def test_category_with_offers_heading_and_empty_first_category_are_not_homepages():
    pages = {
        INDEX: INDEX_HTML,
        FRUIT: '<h1>Fruta</h1><h2 id="t-ofertas">Ofertas</h2>',
        OIL: (
            f'<link rel="canonical" href="https://radarsuper.com{OIL}"/>'
            '<h2 id="t-ofertas">Ofertas</h2>' + CAT_PAGE_2_HTML
        ),
    }

    def handler(request):
        return httpx.Response(200, text=pages[request.url.path])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect(CarrefourAdapter(delay=0, client=client), "0000GV")
    assert result.complete
    assert len(result.products) == 1
    assert not result.errors


@pytest.mark.parametrize("slow", [INDEX, OIL, NEXT])
def test_one_slow_read_is_retried_in_place_after_a_pause(slow, monkeypatch):
    pages = {
        INDEX: INDEX_HTML,
        FRUIT: "<h1>Fruta</h1>",
        OIL: CAT_PAGE_1_HTML,
        NEXT: CAT_PAGE_2_HTML,
    }
    calls = []
    pauses = []
    monkeypatch.setattr(
        "smart_basket.ingestion.carrefour.time.sleep",
        lambda delay: pauses.append((len(calls), delay)),
    )

    def handler(request):
        path = request.url.path
        calls.append(path)
        if path == slow and calls.count(slow) == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, text=pages[path])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect(CarrefourAdapter(delay=1.5, client=client), "0000GV")

    expected = list(pages)
    expected.insert(expected.index(slow), slow)
    assert calls == expected
    assert (calls.index(slow) + 1, 1.5) in pauses
    assert result.complete
    assert not result.errors
    assert [(r.url, r.body) for r in result.raw] == [
        (f"https://radarsuper.com{path}", body.encode()) for path, body in pages.items()
    ]
    assert len(result.products) == 2


@pytest.mark.parametrize("status", [200, 404])
def test_an_advertised_page_missing_after_timeout_cannot_complete_the_catalog(status):
    calls = []

    def handler(request):
        path = request.url.path
        calls.append(path)
        if path == NEXT:
            if calls.count(path) == 1:
                raise httpx.ReadTimeout("slow", request=request)
            return httpx.Response(status, text="<html></html>")
        pages = {INDEX: INDEX_HTML, FRUIT: "<h1>Fruta</h1>", OIL: CAT_PAGE_1_HTML}
        return httpx.Response(200, text=pages[path])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect(CarrefourAdapter(delay=0, client=client), "0000GV")

    assert calls == [INDEX, FRUIT, OIL, NEXT, NEXT]
    assert len(result.products) == 1
    assert result.status == "partial"
    assert not result.complete
    assert len(result.errors) == 1
    assert result.errors[0].url.endswith(NEXT)
    assert [r.body for r in result.raw if r.url.endswith(NEXT)] == (
        [b"<html></html>"] if status == 200 else []
    )


@pytest.mark.parametrize(
    "body",
    [
        "<html></html>",
        "<h1>Error</h1>",
        '<h1>Fruta</h1><article class="rs-tp">?</article>',
        '<h1>Fruta</h1><a href="/carrefour/p/fruit">fruit</a>',
        CAT_PAGE_2_HTML.replace("14.25", "0"),
    ],
)
def test_unreadable_first_page_cannot_confirm_withdrawals(body):
    pages = {INDEX: INDEX_HTML, FRUIT: body, OIL: CAT_PAGE_2_HTML}

    def handler(request):
        return httpx.Response(200, text=pages[request.url.path])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect(CarrefourAdapter(delay=0, client=client), "0000GV")

    assert result.status == "partial"
    assert not result.complete
    assert len(result.products) == 1
    assert result.raw[1].body == body.encode()
    assert len(result.errors) == 1
    assert result.errors[0].url.endswith(FRUIT)


def test_an_unreadable_index_fails_with_the_original_page():
    def handler(request):
        return httpx.Response(200, text="<h1>Error</h1>")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect(CarrefourAdapter(delay=0, client=client), "0000GV")

    assert result.status == "failed"
    assert result.raw[0].body == b"<h1>Error</h1>"
    assert result.errors[0].url.endswith(INDEX)


@pytest.mark.parametrize("broken", [1, 2])
def test_linked_cards_without_prices_count_towards_the_skip_limit(broken):
    cards = CARD_PAGE_HTML.replace("/pagina/2", "/end")
    blank = (
        '<article class="rs-tp"><a class="rs-tp-enl" href="/carrefour/p/blank-{}">Pan</a>'
        '<span class="rs-precio">—</span></article>'
    )
    # The same item linked twice is still a single skip.
    extra = blank.format(0) + "".join(blank.format(i) for i in range(broken))
    cards = cards.replace("</body>", extra + "</body>")
    pages = {INDEX: INDEX_HTML, FRUIT: cards, OIL: CAT_PAGE_2_HTML}

    def handler(request):
        return httpx.Response(200, text=pages[request.url.path])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect(CarrefourAdapter(delay=0, client=client), "0000GV")

    assert len(result.products) == 3
    assert result.complete == (broken == 1)
    assert result.status == ("succeeded" if broken == 1 else "partial")
    assert result.errors == tuple(
        SkippedProduct(
            url=f"https://radarsuper.com{FRUIT}",
            error=f"product blank-{i} skipped: invalid name or price",
        )
        for i in range(broken)
    )


@pytest.mark.parametrize("limit", [1, 60])
def test_a_truncated_or_repeated_listing_stops_before_page_three(limit, monkeypatch):
    monkeypatch.setattr("smart_basket.ingestion.carrefour.MAX_PAGES_PER_CATEGORY", limit)
    pages = {
        INDEX: INDEX_HTML,
        FRUIT: "<h1>Fruta</h1>",
        OIL: CAT_PAGE_1_HTML,
        NEXT: CAT_PAGE_1_HTML.replace("/pagina/2", "/pagina/3"),
    }
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, text=pages[request.url.path])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect(CarrefourAdapter(delay=0, client=client), "0000GV")

    assert calls == ([INDEX, FRUIT, OIL] if limit == 1 else list(pages))
    assert result.status == "partial"
    assert not result.complete
    assert len(result.products) == 1
    assert len(result.errors) == 1
    assert result.errors[0].url.endswith(calls[-1])
    assert result.raw[-1].body == pages[calls[-1]].encode()


def test_a_persistent_timeout_keeps_the_other_category_and_spends_the_crawl_retry():
    calls = []

    def handler(request):
        path = request.url.path
        calls.append(path)
        if path in (FRUIT, NEXT):
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, text=INDEX_HTML if path == INDEX else CAT_PAGE_1_HTML)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = CarrefourAdapter(delay=0, client=client)
        for _ in range(2):
            calls.clear()
            result = collect(adapter, "0000GV")
            assert calls == [INDEX, FRUIT, FRUIT, OIL, NEXT]
            assert result.status == "partial"
            assert not result.complete
            assert len(result.products) == 1
            assert result.errors == tuple(
                CrawlError(f"https://radarsuper.com{path}", "Read timeout: slow")
                for path in (FRUIT, NEXT)
            )


def test_a_connection_timeout_is_not_retried_and_other_categories_still_run():
    calls = []

    def handler(request):
        path = request.url.path
        calls.append(path)
        if path == FRUIT:
            raise httpx.ConnectTimeout("connection failed", request=request)
        return httpx.Response(200, text=INDEX_HTML if path == INDEX else CAT_PAGE_2_HTML)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect(CarrefourAdapter(delay=0, client=client), "0000GV")

    assert calls == [INDEX, FRUIT, OIL]
    assert result.status == "partial"
    assert len(result.products) == 1
    assert result.errors == (CrawlError(f"https://radarsuper.com{FRUIT}", "connection failed"),)


@pytest.mark.parametrize("status", [401, 403, 429])
def test_a_denial_stops_the_catalog_without_reading_or_retrying_a_slow_body(status):
    calls = []

    def slow_body():
        yield b"Access denied"
        raise httpx.ReadTimeout("slow error page")

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == INDEX:
            return httpx.Response(200, text=INDEX_HTML)
        return httpx.Response(status, content=slow_body())

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect(CarrefourAdapter(delay=0, client=client), "0000GV")

    assert calls == [INDEX, FRUIT]
    assert result.status == "failed"
    assert result.errors == (CrawlError(f"https://radarsuper.com{FRUIT}", f"HTTP {status}"),)


def test_recovering_a_radar_page_does_not_repeat_the_refused_carrefour_offers():
    class RefusedOffers:
        calls = 0

        def fetch_text(self, path_and_query):
            self.calls += 1
            raise CarrefourChallenged("HTTP 403")

        def close(self):
            pass

    def interrupted_body():
        yield b"<html>"
        raise httpx.ReadTimeout("interrupted")

    calls = []

    def handler(request):
        path = request.url.path
        calls.append(path)
        if path == INDEX:
            return httpx.Response(200, text=INDEX_HTML)
        if path == FRUIT and calls.count(FRUIT) == 1:
            return httpx.Response(200, content=interrupted_body())
        return httpx.Response(200, text=CAT_PAGE_2_HTML)

    transport = RefusedOffers()
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = CarrefourAdapter(delay=0, client=client, offers=CarrefourOffers(transport))
        result = collect(adapter, "0000GV")

    assert transport.calls == 1
    assert calls == [INDEX, FRUIT, FRUIT, OIL]
    assert result.complete
    assert len(result.products) == 1
    assert len(result.errors) == 1
    assert isinstance(result.errors[0], OfferError)
    assert result.raw[1].body == CAT_PAGE_2_HTML.encode()


def test_a_count_with_a_weight_in_the_name_is_stored_by_weight() -> None:
    from smart_basket.ingestion.carrefour import _normalize_size

    assert _normalize_size("3", "ud", "Marca Barritas pack 3 unidades 129 g") == (
        "kg",
        Decimal("0.1290"),
        1,
    )
    assert _normalize_size("3", "ud", "Marca Atún pack 3 uds. x 52 g.") == (
        "kg",
        Decimal("0.0520"),
        3,
    )
    assert _normalize_size("2", "ud", "Supremas de salmón 2 unidades Marca") == (
        "ud",
        Decimal("2.0000"),
        1,
    )


@pytest.mark.parametrize(
    ("rate", "quantity"),
    [("37.67", "0.090"), ("67.80", "0.050"), ("37.66", "0.050"), (None, "0.050")],
)
def test_alcampo_bonus_sachets_require_the_printed_rate(rate, quantity):
    row = {
        "key": "/alcampo/p/natreen-granulado-sobres-50-gr-alcampo",
        "name": "NATREEN Granulado en sobres 50 gr,",
        "price": "3.39",
        "size": "50",
        "unit": "g",
        "unit_price": rate,
        "unit_price_unit": "kg",
    }
    product = parse_radarsuper_product(row, category_code="", chain_slug="alcampo")
    assert product is not None
    assert product.base_quantity == Decimal(quantity)
    assert product.price == Decimal("3.39")
    assert product.price_per_unit == (product.price / Decimal(quantity)).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )
    other = parse_radarsuper_product(
        dict(row, key="/alcampo/p/other"), category_code="", chain_slug="alcampo"
    )
    assert other is not None
    assert other.base_quantity == Decimal("0.050")
