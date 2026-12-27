"""Unit tests for the Lupa Magento 2 HTML adapter (synthetic payloads only, NFR-07)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from smart_basket.ingestion.base import collect
from smart_basket.ingestion.lupa import (
    LupaAdapter,
    lupa_offers,
    parse_lupa_categories,
    parse_lupa_products,
)

SAMPLE_HOME = """
<nav>
  <a href="https://www.lupaonline.com/santander/alimentacion"><span>Alimentaci&oacute;n</span></a>
  <a href="https://www.lupaonline.com/santander/alimentacion/aceites">Aceites</a>
  <a href="https://www.lupaonline.com/santander/ofertas">Ofertas</a>
</nav>
"""

SAMPLE_PLP = """
<ul>
  <li class="item product product-item">
    <img class="product-image-photo" src="https://www.lupaonline.com/media/101220.jpg" />
    <a class="product-item-link" href="https://www.lupaonline.com/santander/aceite-101220">
      Aceite Abril De Oliva Virgen 1 l
    </a>
    <span data-price-amount="3.95">3,95 €</span>
    <form data-product-sku="101220"></form>
  </li>
</ul>
"""


class FakeLupaTransport:
    def __init__(self, pages: dict[str, tuple[int, str]]) -> None:
        self._pages = pages
        self.closed = False

    def fetch_html(self, path_and_query: str) -> tuple[int, bytes]:
        status, html = self._pages.get(path_and_query, (200, "<ul></ul>"))
        return status, html.encode("utf-8")

    def close(self) -> None:
        self.closed = True


def test_parse_lupa_categories_filters_non_catalog_links():
    cats = parse_lupa_categories(SAMPLE_HOME)
    assert [(c.code, c.name, c.parent_code) for c in cats] == [
        ("alimentacion", "Alimentación", None),
        ("alimentacion/aceites", "Aceites", "alimentacion"),
    ]


def test_parse_lupa_products_extracts_sku_price_and_size():
    prods = parse_lupa_products(SAMPLE_PLP, category_code="alimentacion/aceites")
    assert len(prods) == 1
    p = prods[0]
    assert p.sku == "101220"
    assert p.name == "Aceite Abril De Oliva Virgen 1 l"
    assert p.price == Decimal("3.95")
    assert p.base_quantity == Decimal("1.0000")
    assert p.base_unit == "l"
    assert p.image_url == "https://www.lupaonline.com/media/101220.jpg"


def test_price_per_egg_when_the_dozen_is_cut_short():
    page = SAMPLE_PLP.replace(
        "Aceite Abril De Oliva Virgen 1 l", "Huevo Marca Gallinas Criadas En Suelo Cl.l/Xl Docen"
    ).replace("3.95", "4.30")
    (eggs,) = parse_lupa_products(page, category_code="huevos")
    assert (eggs.base_quantity, eggs.base_unit, eggs.pack_count) == (12, "ud", 1)
    assert (eggs.price, eggs.price_per_unit) == (Decimal("4.30"), Decimal("0.3583"))


SALE_PLP = """
<ul>
  <li class="item product product-item">
    <a class="product-item-link" href="/santander/cafe-131096">Cafe Nescafe 200 Grs</a>
    <div class="promo_text">  </div>
    <span data-price-amount="7.99"
        data-price-type="finalPrice"><span class="price">7,99</span></span>
    <span data-price-amount="8.73"
        data-price-type="oldPrice"><span class="price">8,73</span></span>
    <form data-product-sku="131096"></form>
  </li>
  <li class="item product product-item">
    <a class="product-item-link" href="/santander/champu-1">Champu Johnson's Baby 500 Ml.</a>
    <div class="promo_text"> 2&ordf; und a mitad de precio c/tar </div>
    <span data-price-amount="3.99" data-price-type="finalPrice">3,99</span>
    <form data-product-sku="1"></form>
  </li>
</ul>
"""


def test_parse_lupa_products_reads_the_old_price_and_the_card_offers():
    coffee, shampoo = parse_lupa_products(SALE_PLP, category_code="x")

    assert (coffee.price, coffee.regular_price, coffee.offers) == (
        Decimal("7.99"),
        Decimal("8.73"),
        (),
    )
    assert [(o.kind, o.percent, o.requires_loyalty) for o in shampoo.offers] == [
        ("second_unit", Decimal("50"), True)
    ]


@pytest.mark.parametrize(
    ("text", "read"),
    [
        ("2ª und al 70.00 % c/tarjeta", ("second_unit", Decimal("70.00"), None, True)),
        ("2 X 1", ("nxm", None, 2, False)),
        ("10.00 % dto c/tarjeta", ("percent_off", Decimal("10.00"), None, True)),
        ("2ª und a mitad de precio", ("second_unit", Decimal("50"), None, False)),
    ],
)
def test_lupa_offer_texts(text, read):
    (offer,) = lupa_offers(text, Decimal("3.75"))

    assert (offer.kind, offer.percent, offer.buy_n, offer.requires_loyalty) == read


@pytest.mark.parametrize("text", ["0.50 eur dto", "Oferta del día", "GAMBON GIGANTE+MAYONES"])
def test_lupa_texts_without_a_known_offer_are_left_out(text):
    assert lupa_offers(text, Decimal("3.75")) == ()


def test_lupa_adapter_stops_when_page_repeats():
    transport = FakeLupaTransport(
        {
            "/santander/": (200, SAMPLE_HOME),
            "/santander/alimentacion/aceites?p=1": (200, SAMPLE_PLP),
            "/santander/alimentacion/aceites?p=2": (200, SAMPLE_PLP),
        }
    )
    result = collect(LupaAdapter(transport=transport, delay=0.0), "24001")
    assert result.status == "succeeded"
    assert [p.sku for p in result.products] == ["101220"]
