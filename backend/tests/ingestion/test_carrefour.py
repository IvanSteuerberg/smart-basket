"""Contract tests for the Carrefour RadarSuper plain-HTTP adapter."""

from __future__ import annotations

from decimal import Decimal

import httpx

from smart_basket.ingestion.base import CategoryObservation, ProductObservation, RawResponse
from smart_basket.ingestion.carrefour import (
    CarrefourAdapter,
    has_next_page,
    parse_carrefour_category_links,
    parse_carrefour_product,
    parse_carrefour_rsc_items,
    parse_category_title,
    parse_radarsuper_items,
)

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
    }
    pack = parse_carrefour_product(items[0], category_code="fruta-27")
    assert pack is not None
    assert (pack.base_quantity, pack.base_unit, pack.pack_count) == (Decimal("0.2"), "l", 6)
    assert pack.image_url == "https://radarsuper.com/img/p/batido-pack-6-carrefour?v=5"
    # A card without a size keeps its name and price; the name says the rest.
    assert items[1]["name"] == "Aguacate al peso & maduro"
    assert "size" not in items[1]
    assert has_next_page(CARD_PAGE_HTML, "/carrefour/c/fruta-27", 1) is True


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
    assert len(raws) == 3
    assert [p.sku for p in prods] == [
        "aceite-de-aguacate-la-masia-250-ml-carrefour",
        "aceite-girasol-5-l-carrefour",
    ]
    assert prods[1].price_per_unit == Decimal("2.8500")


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
