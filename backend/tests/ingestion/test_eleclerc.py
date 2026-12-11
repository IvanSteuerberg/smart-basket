"""Unit tests for the E.Leclerc León folletos adapter (synthetic payloads only, NFR-07)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D

import httpx
import pytest

from smart_basket.ingestion.base import collect
from smart_basket.ingestion.eleclerc import (
    FOLLETOS_LEON_URL,
    ELeclercAdapter,
    flyer_span,
    parse_eleclerc_flyer_urls,
    parse_eleclerc_ipaper_html,
    parse_eleclerc_page_text,
)
from smart_basket.ingestion.http import Fetcher

LEON_HTML = """
<div class="folletos">
  <a href="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/del-9-a-21-de-nov/">H.O. 20</a>
  <a href="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/del-9-a-21-de-nov/">H.O. 20</a>
  <a href="https://folletos.e-leclerc.es/eleclerc-spain/leon-perfumeria/">Perfumería</a>
  <a href="https://www.e-leclerc.es/leon/ofertas">No es un folleto</a>
</div>
"""

# OCR lines shaped after the real E.Leclerc León `pageTexts` (`ho20`): a split euro price with
# the kilo reference in parentheses, a two-alternative line whose price belongs to the last
# one, a scrambled ANTES/AHORA pair, and a price-only banner with no product name.
PAGE_TEXTS = [
    "2 € PAN DE MOLDE NATURAL 100% SIN CORTEZA “BIMBO”. Original o integral. 450 g. "
    "(El kg a 6,64 € ). ,99 LA UNIDAD",
    "CHAPATA RÚSTICA Original, 180 g (1) O PAN DE HOGAZA “RECONDO”. "
    "100% integral pipas o cereales, 240 g (2) . (1)(El kg a 13,28 € ). 2 € (2)(El kg a 9,96 € ). "
    ",39 LA UNIDAD",
    "14 11 € ANTES: EL PACK AHORA: € ,95 ,95 EL PACK PACK DE 12 VASOS MOD TOKIO PASABAHCE",
    "5 € ANTES: ,95 LA UNIDAD 5 € AHORA: ,80 LA UNIDAD",
]


def ipaper_html(name: str, page_texts: list[str]) -> str:
    settings = json.dumps({"name": name, "pageTexts": page_texts}, ensure_ascii=False)
    return f"<script>window.staticSettings = {settings};</script>"


def test_parse_eleclerc_flyer_urls_deduplicates_preserving_order():
    urls = parse_eleclerc_flyer_urls(LEON_HTML)
    assert urls == [
        "https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/del-9-a-21-de-nov/",
        "https://folletos.e-leclerc.es/eleclerc-spain/leon-perfumeria/",
    ]
    assert parse_eleclerc_flyer_urls("<p>sin folletos</p>") == []


def test_parse_eleclerc_page_text_rebuilds_the_split_unit_price():
    products = parse_eleclerc_page_text(
        PAGE_TEXTS[0],
        category_code="folletos/h-o-20",
        flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/",
    )
    assert len(products) == 1
    product = products[0]
    assert product.name == (
        "PAN DE MOLDE NATURAL 100% SIN CORTEZA “BIMBO”. Original o integral. 450 g"
    )
    assert product.price == D("2.99")
    assert product.regular_price is None
    assert product.base_quantity == D("0.4500")
    assert product.base_unit == "kg"
    assert product.pack_count == 1
    assert product.price_per_unit == D("6.6400")
    assert product.sku == (
        "eleclerc-pan-de-molde-natural-100-sin-corteza-bimbo-original-o-integral-450-g"
    )
    assert product.url == "https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/"
    assert product.category_code == "folletos/h-o-20"


def test_parse_eleclerc_page_text_keeps_the_alternative_the_price_belongs_to():
    products = parse_eleclerc_page_text(
        PAGE_TEXTS[1],
        category_code="folletos/h-o-20",
        flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/",
    )
    assert len(products) == 1
    product = products[0]
    assert product.name == "PAN DE HOGAZA “RECONDO”. 100% integral pipas o cereales, 240 g"
    assert product.price == D("2.39")
    assert product.base_quantity == D("0.2400")
    assert product.base_unit == "kg"
    assert product.price_per_unit == D("9.9600")


def test_parse_eleclerc_page_text_reads_the_scrambled_antes_ahora_pair():
    products = parse_eleclerc_page_text(
        PAGE_TEXTS[2],
        category_code="folletos/h-o-20",
        flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/",
    )
    assert len(products) == 1
    product = products[0]
    assert product.name == "PACK DE 12 VASOS MOD TOKIO PASABAHCE"
    assert product.regular_price == D("14.95")
    assert product.price == D("11.95")
    assert product.sku == "eleclerc-pack-de-12-vasos-mod-tokio-pasabahce"


def test_parse_eleclerc_page_text_skips_a_price_only_banner():
    products = parse_eleclerc_page_text(
        PAGE_TEXTS[3],
        category_code="folletos/h-o-20",
        flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/",
    )
    assert products == []


def page(text: str) -> list:
    return parse_eleclerc_page_text(
        text,
        category_code="folletos/h-o-20",
        flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/",
    )


def test_parse_eleclerc_page_text_keeps_the_product_after_a_card_refund():
    # The refund of the product before runs into this one, with its own euro integer.
    products = page(
        "Comprando 2 unidades 2 € ACUMULA ,10 En tu tarjeta E.Leclerc 70 % La 2 nda "
        "REEMBOLSADA* Alimentación 1 € NAPOLITANAS “CUÉTARA”. 150 g. (El kg a 10,67 € ). "
        ",60 LA UNIDAD"
    )
    assert [(product.name, product.price) for product in products] == [
        ("NAPOLITANAS “CUÉTARA”. 150 g", D("1.60"))
    ]
    assert products[0].price_per_unit == D("10.6700")


def test_parse_eleclerc_page_text_reads_a_litre_price():
    (product,) = page("4 € VINO TINTO CRIANZA “BIANAI”. 75 cl. (El litro a 6,65 € ). ,99 LA UNIDAD")
    assert product.name == "VINO TINTO CRIANZA “BIANAI”. 75 cl"
    assert (product.base_quantity, product.base_unit) == (D("0.7500"), "l")
    assert product.price_per_unit == D("6.6500")


def test_parse_eleclerc_page_text_drops_a_price_its_unit_price_does_not_confirm():
    # 3.99 € for 400 g is 9.98 €/kg: a printed 5.00 €/kg belongs to another product.
    assert page("3 € GALLETAS “CUÉTARA”. 400 g. (El kg a 5,00 € ). ,99 LA UNIDAD") == []
    # Without a printed unit price nothing ties the price to the name.
    assert page("3 € GALLETAS “CUÉTARA”. 400 g. ,99 LA UNIDAD") == []


def test_parse_eleclerc_page_text_confirms_a_kilo_pack_by_its_second_unit_refund():
    # A 1 kg pack prints no unit price: the refund, 20 % of 1,09 €, ties the price to it.
    (product,) = page(
        "1 € ARROZ LARGO “ELIGES”. 1 kg. ,09 LA UNIDAD Comprando 2 unidades 0 € ACUMULA "
        ",22 En tu tarjeta E.Leclerc 20 % La 2 nda REEMBOLSADA*"
    )
    assert (product.name, product.price) == ("ARROZ LARGO “ELIGES”. 1 kg", D("1.09"))
    assert (product.base_quantity, product.base_unit) == (D("1.0000"), "kg")
    assert product.price_per_unit == D("1.09")


def test_parse_eleclerc_page_text_confirms_a_litre_pack_by_its_label():
    (product,) = page("3 € ACEITE DE OLIVA “CARBONELL”. Original o sabor. 1 litro. ,69 EL LITRO")
    assert (product.price, product.base_unit, product.price_per_unit) == (
        D("3.69"),
        "l",
        D("3.69"),
    )


def test_parse_eleclerc_page_text_leaves_out_an_unconfirmed_kilo_pack():
    # No refund, and a refund that is not 20 % of the price.
    assert page("1 € ARROZ LARGO “ELIGES”. 1 kg. ,09 LA UNIDAD") == []
    assert (
        page(
            "1 € ARROZ LARGO “ELIGES”. 1 kg. ,09 LA UNIDAD Comprando 2 unidades 0 € ACUMULA "
            ",50 En tu tarjeta E.Leclerc 20 % La 2 nda REEMBOLSADA*"
        )
        == []
    )
    # Another product's name before the price: the layout is not the leaflet's own.
    assert page("PEPSI 1 € ARROZ LARGO “ELIGES”. 1 kg. ,09 EL KILO") == []


def test_parse_eleclerc_page_text_leaves_out_toys_priced_beside_their_neighbours():
    assert (
        page(
            "+4 años 14 € LECTRON LÁPIZ BLUEY. ,98 LA UNIDAD +3 años BLUEY JUEGO DEL "
            "ESCONDITE. 29 , € 95 LA UNIDAD +3 años 39 € ORDENADOR DE ACTIVIDADES. "
            "LA UNIDAD ,98 6 € ACUMULA ,00 En tu tarjeta E.Leclerc 15 % REEMBOLSADA*"
        )
        == []
    )


def test_parse_eleclerc_page_text_leaves_out_a_block_holding_two_products():
    # The price of «HUESITOS» came before its name, so its name falls in the next block.
    assert (
        page(
            "1 € ,99 LA UNIDAD “HUESITOS”. 200 g. (El kg a 9,95 € ). 0 € GALLETAS MINI "
            "RELLENAS “ELIGES”. Pack 5 x 44 g. (El kg a 4,27 € ). ,94 EL PACK"
        )
        == []
    )


def test_parse_eleclerc_page_text_leaves_out_variants_of_different_size():
    assert (
        page(
            "“DONUTS”. Bombón, 220 g (1) o glacé, 208 g (2) . (1)(El kg a 13,14 € ). 2 € "
            "(2)(El kg a 13,89 € ). ,89 LA UNIDAD"
        )
        == []
    )


def test_parse_eleclerc_page_text_leaves_out_a_page_of_several_before_and_now_pairs():
    assert (
        page(
            "79 ANTES: € ,95 EL SET 59 € AHORA: ,95 EL SET SET DE 2 OLLAS RÁPIDAS "
            "469 ANTES: € ,00 LA UNIDAD 389 AHORA: € ,00 LA UNIDAD LAVADORA BALAY"
        )
        == []
    )


def test_parse_eleclerc_ipaper_html_reads_static_settings_and_page_texts():
    html = ipaper_html("H.O. 20 Del 9 al 21 de nov. de 2026", PAGE_TEXTS)
    categories, products = parse_eleclerc_ipaper_html(
        html, flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/"
    )

    assert [(category.code, category.name, category.parent_code) for category in categories] == [
        ("folletos", "Folletos E.Leclerc", None),
        (
            "folletos/h-o-20-del-9-al-21-de-nov-de-2026",
            "H.O. 20 Del 9 al 21 de nov. de 2026",
            "folletos",
        ),
    ]
    assert [product.sku for product in products] == [
        "eleclerc-pan-de-molde-natural-100-sin-corteza-bimbo-original-o-integral-450-g",
        "eleclerc-pan-de-hogaza-recondo-100-integral-pipas-o-cereales-240-g",
        "eleclerc-pack-de-12-vasos-mod-tokio-pasabahce",
    ]


def test_parse_eleclerc_ipaper_html_survives_a_page_without_settings():
    categories, products = parse_eleclerc_ipaper_html(
        "<html><body>folleto roto</body></html>",
        flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/",
    )
    assert categories == []
    assert products == []


def test_eleclerc_adapter_crawls_the_leon_flyers_of_the_chain_wide_zone():
    flyer_url = "https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/del-9-a-21-de-nov/"
    index_html = f'<a href="{flyer_url}">H.O. 20</a>'

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == FOLLETOS_LEON_URL:
            return httpx.Response(200, text=index_html)
        if url == flyer_url:
            return httpx.Response(
                200, text=ipaper_html("H.O. 20 Del 9 al 21 de nov. de 2026", PAGE_TEXTS)
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = ELeclercAdapter(
        fetcher=Fetcher(client, delay=0.0, backoff=0.0), today=date(2026, 11, 15)
    )
    result = collect(adapter, "es")

    assert result.status == "succeeded"
    assert result.complete is True
    assert result.errors == ()
    requested = {raw.url for raw in result.raw}
    assert requested == {FOLLETOS_LEON_URL, flyer_url}
    assert {category.code for category in result.categories} == {
        "folletos",
        "folletos/h-o-20-del-9-al-21-de-nov-de-2026",
    }
    assert [product.sku for product in result.products] == [
        "eleclerc-pan-de-molde-natural-100-sin-corteza-bimbo-original-o-integral-450-g",
        "eleclerc-pan-de-hogaza-recondo-100-integral-pipas-o-cereales-240-g",
        "eleclerc-pack-de-12-vasos-mod-tokio-pasabahce",
    ]


def test_eleclerc_adapter_reports_a_failing_flyer_without_stopping_the_run():
    flyer_url = "https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/del-9-a-21-de-nov/"
    other_url = "https://folletos.e-leclerc.es/eleclerc-spain/leon-perfumeria/"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == FOLLETOS_LEON_URL:
            return httpx.Response(200, text=LEON_HTML)
        if url == flyer_url:
            return httpx.Response(500)
        if url == other_url:
            return httpx.Response(200, text=ipaper_html("Perfumería", []))
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = ELeclercAdapter(fetcher=Fetcher(client, delay=0.0, backoff=0.0, retries=0))
    result = collect(adapter, "es")

    assert result.status == "partial"
    assert result.complete is False
    assert [error.url for error in result.errors] == [flyer_url]
    assert result.products == ()


def test_parse_eleclerc_page_text_reads_the_second_unit_refund_as_a_card_offer():
    (product,) = page(
        "1 € ARROZ LARGO “ELIGES”. 1 kg. ,09 LA UNIDAD Comprando 2 unidades 0 € ACUMULA "
        ",22 En tu tarjeta E.Leclerc 20 % La 2 nda REEMBOLSADA*"
    )

    assert [(o.kind, o.percent, o.requires_loyalty, o.source) for o in product.offers] == [
        ("second_unit", D("20"), True, "flyer")
    ]


@pytest.mark.parametrize(
    ("texts", "url", "span"),
    [
        (["ESPECIAL CERDO DEL 25 DE NOV AL 8 DE DIC DE 2026"], "", ("2026-11-25", "2026-12-08")),
        (["H.O. 20 Del 9 al 21 de nov. de 2026"], "", ("2026-11-09", "2026-11-21")),
        (
            [
                "Especial_Juguetes",
                "válido desde el 12 de noviembre hasta el 24 de diciembre de 2026",
            ],
            "",
            ("2026-11-12", "2026-12-24"),
        ),
        (
            ["Del 28 de dic al 6 de ene"],
            "https://x/eleclerc-spain/2027/a/",
            ("2026-12-28", "2027-01-06"),
        ),
        (
            ["PUBLICIDAD DEL 1 DE DICIEMBRE DE 2026 AL 6 DE ENERO 2027 PARA CONECTAR"],
            "",
            ("2026-12-01", "2027-01-06"),
        ),
        (["PUBLICIDAD DEL 09 AL 31 DE DICIEMBRE DE 2026"], "", ("2026-12-09", "2026-12-31")),
        (["Adelantate a la Navidad"], "https://x/eleclerc-spain/2026/a/", None),
    ],
)
def test_flyer_span_reads_the_printed_dates(texts, url, span):
    read = flyer_span(texts, flyer_url=url)

    assert (None if read is None else (read[0].isoformat(), read[1].isoformat())) == span


def test_parse_eleclerc_ipaper_html_dates_the_flyer_and_drops_an_ended_one():
    html = ipaper_html("H.O. 20 Del 9 al 21 de nov. de 2026", PAGE_TEXTS)
    url = "https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/"

    _, current = parse_eleclerc_ipaper_html(html, flyer_url=url, today=date(2026, 11, 21))
    _, ended = parse_eleclerc_ipaper_html(html, flyer_url=url, today=date(2026, 11, 22))

    assert {(p.valid_from, p.valid_until) for p in current} == {("2026-11-09", "2026-11-21")}
    assert ended == []
