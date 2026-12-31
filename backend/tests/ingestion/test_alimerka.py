"""Unit tests for the Alimerka Commerce Cloud HTML adapter (synthetic payloads only, NFR-07)."""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

from smart_basket.ingestion.alimerka import (
    AlimerkaAdapter,
    alimerka_size,
    parse_alimerka_categories,
    parse_alimerka_grid,
)
from smart_basket.ingestion.base import collect
from smart_basket.ingestion.sizes import LOOSE_PACKAGING
from smart_basket.ingestion.store import _quality_checked
from smart_basket.ingestion.verified_sizes import observed_measures

SAMPLE_HOME = """
<nav>
  <a href="https://www.alimerkaonline.es/101">Alimentaci&oacute;n</a>
  <a href="https://www.alimerkaonline.es/10101">Aceite, Vinagre y Condimentos</a>
  <a href="https://www.alimerkaonline.es/10102">Arroz y Pasta</a>
</nav>
"""

SAMPLE_GRID = """
<div data-pid="10032140">
  <img class="tile-image" src="https://www.alimerkaonline.es/media/10032140.png" />
  <div class="card__body-title"><a class="link" href="#">&Ntilde;AMING</a></div>
  <div class="pdp-link">
    <a class="link" href="https://www.alimerkaonline.es/10032140.html">SANDWICH PAVO 200 G.</a>
  </div>
  <span class="value" content="2.99">2,99 &euro;</span>
  <span class="unit-price-per-unit">(14,95 &#8364;/kg)</span>
</div>
"""


@pytest.mark.parametrize(
    ("name", "sales"),
    [
        ("UVA BOLSA 800 G. APROX.", "4,99 &euro;/kg"),
        ("ESCALOPÍN 400 G. APROX., EL KILO", "4,99 &#8364; / KG"),
        ("COLA DE RAPE, DE 300 A 500 G. EL KILO", "4,99 €/kg"),
        ("LOMO BAJO AÑOJO 2 UDS", "4,99&nbsp;&euro;/kg"),
        ("POLLO ENTERO LA BANDEJA", "4,99 €/kg"),
    ],
)
def test_sale_per_kilo_is_not_a_piece_or_approximate_pack_price(name, sales):
    grid = f"""
    <div data-pid="123">
      <div class="pdp-link"><a href="/123">{name}</a></div>
      <span class="strike-through list"><span class="value" content="5.45">5,45 €/kg</span></span>
      <span class="sales"><span class="value" content="4.99">
        {sales}
      </span></span>
    </div>
    """
    (product,) = parse_alimerka_grid(grid, category_code="x")
    for p in (product, _quality_checked(product, chain_code="alimerka")):
        assert p.packaging == LOOSE_PACKAGING
        assert (p.base_quantity, p.base_unit, p.pack_count) == (1, "kg", 1)
        assert p.price == p.price_per_unit == Decimal("4.99")
        assert p.regular_price == Decimal("5.45")
        assert observed_measures("alimerka", p) == {"kg": Decimal(1)}


@pytest.mark.parametrize(
    ("sales", "comparison"),
    [
        ("5,00 €", "(20,00 €/kg)"),
        ("5,00 €", ""),
        ("5,50 €/kg", ""),
        ("5,00 €/kg", "(20,00 €/kg)"),
        ("5,00 €/kg aprox.", ""),
    ],
)
def test_only_a_matching_unambiguous_sale_per_kilo_overrides_a_fixed_pack(sales, comparison):
    grid = f"""
    <div data-pid="124">
      <div class="pdp-link"><a href="/124">JAMÓN LONCHAS 250 G.</a></div>
      <span class="strike-through list"><span class="value" content="6.00">6,00 €/kg</span></span>
      <span class="sales"><span class="value" content="5.00">{sales}</span></span>
      <span class="unit-price-per-unit">{comparison}</span>
    </div>
    """
    (p,) = parse_alimerka_grid(grid, category_code="x")
    assert p.packaging is None
    assert (p.base_quantity, p.base_unit, p.pack_count) == (Decimal("0.25"), "kg", 1)
    assert (p.price, p.price_per_unit) == (Decimal("5.00"), Decimal("20.00"))


def test_capsules_per_box_use_the_complete_pack_for_the_unit_price():
    grid = (
        SAMPLE_GRID.replace("SANDWICH PAVO 200 G.", "CAFÉ INTENSO 16 CÁPSULAS PACK 3")
        .replace("2.99", "10.99")
        .replace("2,99", "10,99")
        .replace("14,95 &#8364;/kg", "3,66 &#8364;/ud")
    )
    (product,) = parse_alimerka_grid(grid, category_code="10101")
    assert product.price == Decimal("10.99")
    assert (product.base_quantity, product.base_unit, product.pack_count) == (16, "ud", 3)
    assert product.price_per_unit == Decimal("0.2290")


def test_parse_alimerka_categories_extracts_l1_and_l2():
    cats = parse_alimerka_categories(SAMPLE_HOME)
    assert [(c.code, c.name, c.parent_code) for c in cats] == [
        ("101", "Alimentación", None),
        ("10101", "Aceite, Vinagre y Condimentos", "101"),
        ("10102", "Arroz y Pasta", "101"),
    ]


def test_parse_alimerka_grid_extracts_price_brand_and_size():
    products = parse_alimerka_grid(SAMPLE_GRID, category_code="10101")
    assert len(products) == 1
    p = products[0]
    assert p.sku == "10032140"
    assert "Sandwich pavo 200 g" in p.name
    assert "Ñaming" in p.name
    assert p.price == Decimal("2.99")
    assert p.price_per_unit == Decimal("14.9500")
    assert p.base_quantity == Decimal("0.2000")
    assert p.base_unit == "kg"
    assert p.url == "https://www.alimerkaonline.es/10032140.html"


SALE_AND_MULTIBUY_GRID = """
<div data-pid="10018604">
  <div class="badges-container"><p class="badge-sale"></p></div>
  <div class="pdp-link"><a class="link" href="/10018604.html">ALCOHOL 96&deg; 250 ML.</a></div>
  <div class="price"><span class="d-flex flex-column">
    <span class="strike-through list font-size-reduced">
      <span class="value" content="0.85"><span class="sr-only">Price reduced from</span>
      0,85 &euro;<span class="sr-only">to</span></span>
    </span>
    <span class="sales">
      <span class="value" content="0.75">0,75 &euro;
    </span>
  </span></div>
</div>
<div data-pid="10005694">
  <div class="badges-container"><div class="tile-promotions mb-3">
    <p class="tile-promo-callout">
      <span class="font-size-reduced">2&ordf; UD</span><span class="font-size-max">50%</span>
    </p>
  </div></div>
  <div class="pdp-link"><a class="link" href="/10005694.html">GEL DE DUCHA 600 ML.</a></div>
  <div class="price"><span class="d-flex flex-column">
    <span class="strike-through list font-size-reduced"><br></span>
    <span class="sales"><span class="value" content="2.75">2,75 &euro;</span>
  </span></div>
</div>
"""


def test_parse_alimerka_grid_sells_at_the_sale_price_and_reads_the_multi_buy():
    sale, gel = parse_alimerka_grid(SALE_AND_MULTIBUY_GRID, category_code="x")

    assert (sale.price, sale.regular_price, sale.offers) == (Decimal("0.75"), Decimal("0.85"), ())
    assert (gel.price, gel.regular_price) == (Decimal("2.75"), None)
    assert [(o.kind, o.percent, o.label) for o in gel.offers] == [
        ("second_unit", Decimal("50"), "2ª UD 50%")
    ]


def test_alimerka_adapter_crawls_and_deduplicates():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "Stores-FindByZipcode" in url:
            return httpx.Response(200, json={"action": "Stores-FindByZipcode"})
        if url == "https://www.alimerkaonline.es/":
            return httpx.Response(200, text=SAMPLE_HOME)
        if "Search-UpdateGrid" in url:
            return httpx.Response(200, text=SAMPLE_GRID)
        return httpx.Response(404)

    adapter = AlimerkaAdapter(client=httpx.Client(transport=httpx.MockTransport(handler)), delay=0)
    result = collect(adapter, "24001")
    assert result.status == "succeeded"
    assert [p.sku for p in result.products] == ["10032140"]


def test_an_ad_banner_in_a_full_page_does_not_end_the_category():
    banner = (
        '<div data-pid="756046"><div class="banner-container"><a href="#">Puleva</a></div></div>'
    )
    page_1 = _tile("1", "LECHE 1 L.", "0.99", None) + banner
    page_2 = _tile("2", "CAFE 250 G.", "2.49", None)
    pages = {"0": page_1, "2": page_2}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "Stores-FindByZipcode" in url:
            return httpx.Response(200, json={"action": "Stores-FindByZipcode"})
        if url == "https://www.alimerkaonline.es/":
            return httpx.Response(200, text=SAMPLE_HOME.replace("10102", "x"))
        if "Search-UpdateGrid" in url:
            return httpx.Response(200, text=pages.get(request.url.params["start"], ""))
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = AlimerkaAdapter(client=client, delay=0, page_size=2)
    result = collect(adapter, "24001")

    # The first page holds two tiles but one product: the second page is still read.
    assert [p.sku for p in result.products] == ["1", "2"]


def _tile(sku: str, name: str, price: str, unit_price: str | None) -> str:
    printed = f'<span class="unit-price-per-unit">({unit_price})</span>' if unit_price else ""
    return (
        f'<div data-pid="{sku}">'
        '<div class="card__body-title"><a class="link" href="#">ALIMERKA</a></div>'
        f'<div class="pdp-link"><a class="link" href="https://www.alimerkaonline.es/{sku}.html">'
        f"{name}</a></div>"
        f'<span class="value" content="{price}">{price} &euro;</span>{printed}</div>'
    )


def test_a_size_before_the_pack_is_per_unit_when_the_printed_unit_price_says_so():
    grid = _tile("1", "YOGUR NATURAL 125 G. PACK 4", "1.09", "2,18 &#8364;/kg")
    (product,) = parse_alimerka_grid(grid, category_code="10101")
    assert (product.base_quantity, product.base_unit, product.pack_count) == (
        Decimal("0.1250"),
        "kg",
        4,
    )
    assert product.price_per_unit == Decimal("2.1800")


def test_contradictory_nail_file_count_can_only_be_bought_as_a_whole_pack():
    grid = _tile("8000609", "LIMA PARA MANICURA 120UDS.", "1.10", "0,11 &#8364;/ud.")
    (product,) = parse_alimerka_grid(grid, category_code="10101")
    assert product.name == "Limas para manicura Alimerka, envase completo"
    assert product.packaging == "Envase de limas"
    assert product.price == product.price_per_unit == Decimal("1.10")
    assert (product.base_quantity, product.base_unit, product.pack_count) == (1, "ud", 1)
    assert _quality_checked(product, chain_code="alimerka") == product


@pytest.mark.parametrize(
    ("sku", "title", "price", "rate", "quantity"),
    [
        ("8000609", "LIMA PARA MANICURA 120UDS.", "1.11", "0,11 €/ud.", 120),
        ("8000609", "LIMA PARA MANICURA 120UDS.", "1.10", "0,09 €/ud.", 120),
        ("8000609", "LIMA PARA MANICURA 120UDS.", "1.10", "0,11 €/kg", 120),
        ("8000609", "LIMA PARA MANICURA 120UDS.", "1.10", None, 120),
        ("8000609", "LIMA PARA MANICURA 12UDS.", "1.10", "0,11 €/ud.", 12),
        ("8000610", "LIMA PARA MANICURA 120UDS.", "1.10", "0,11 €/ud.", 120),
    ],
)
def test_whole_pack_exception_needs_the_same_tile(sku, title, price, rate, quantity):
    grid = _tile(sku, title, price, rate)
    (product,) = parse_alimerka_grid(grid, category_code="10101")
    assert product.packaging is None
    assert product.base_quantity == quantity
    assert product.price == Decimal(price)


def test_dotted_rate_does_not_infer_fractions_or_round_known_piece_prices():
    grid = _tile("1", "PLACAS DE LASAÑA", "1.65", "0,09 €/ud.") + _tile(
        "2", "CANELA EN RAMA 3 UDS", "0.95", "0,32 €/ud."
    )
    unknown, known = parse_alimerka_grid(grid, category_code="10101")
    assert unknown.base_quantity is None
    assert unknown.price_per_unit is None
    assert known.base_quantity == 3
    assert known.price_per_unit == Decimal("0.3167")


def test_a_size_before_the_pack_stays_the_total_when_the_printed_unit_price_says_so():
    grid = _tile("2", "BOCATA CRISTAL 380 G. PACK 4", "2.00", "5,26 &#8364;/kg")
    (product,) = parse_alimerka_grid(grid, category_code="10101")
    assert (product.base_quantity, product.base_unit, product.pack_count) == (
        Decimal("0.3800"),
        "kg",
        1,
    )
    assert product.price_per_unit == Decimal("5.2600")


def test_a_unit_price_per_unit_is_not_the_price_of_a_litre():
    grid = _tile("3", "REFRESCO DE COLA ZERO 33 CL. PACK 12", "8.95", "0,54 &#8364;/ud")
    (product,) = parse_alimerka_grid(grid, category_code="10101")
    assert (product.base_quantity, product.base_unit, product.pack_count) == (
        Decimal("0.3300"),
        "l",
        12,
    )
    assert product.price_per_unit == Decimal("2.2601")


def test_a_pack_without_a_printed_unit_price_is_read_per_unit():
    grid = _tile("4", "YOGUR NATURAL 125 G. PACK 8", "1.29", None)
    (product,) = parse_alimerka_grid(grid, category_code="10101")
    assert (product.base_quantity, product.pack_count) == (Decimal("0.1250"), 8)
    assert product.price_per_unit == Decimal("1.2900")


def test_alimerka_size_keeps_the_single_weight_only_when_the_unit_price_fits_it():
    # A volume before the pack is always of one unit, even printed at the price of one bottle.
    assert alimerka_size(
        "Cerveza shandy limón 25 cl. pack 6 Cruzcampo", Decimal("3.59"), Decimal("14.36"), "l"
    ) == (Decimal("0.2500"), "l", 6)
    # A unit price that fits neither reading says nothing: 32 g implied for four of 57 g.
    assert alimerka_size(
        "Mousse con pollo para gatos 57 g. pack 4 Purina", Decimal("3.59"), Decimal("112.61"), "kg"
    ) == (Decimal("0.0570"), "kg", 4)
    # Printed at an offer: 0.34 kg implied for two burgers of 120 g.
    assert alimerka_size(
        "Hamburguesa 120 g. pack 2 Elpozo", Decimal("3.90"), Decimal("11.47"), "kg"
    ) == (Decimal("0.1200"), "kg", 2)
    # 0.443 kg implied: the 390 g are the three cans together.
    assert alimerka_size(
        "Tomate frito 390 g. pack 3 Garbayo", Decimal("1.35"), Decimal("3.05"), "kg"
    ) == (Decimal("0.3900"), "kg", 1)
    # A name without a pack is read as always, whatever the unit price.
    assert alimerka_size(
        "Sandwich pavo 200 g. Ñaming", Decimal("2.99"), Decimal("14.95"), "kg"
    ) == (
        Decimal("0.2000"),
        "kg",
        1,
    )
