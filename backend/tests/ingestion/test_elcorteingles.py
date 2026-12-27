"""Unit tests for the El Corte Inglés Supermercado HTML adapter (synthetic HTML only, NFR-07)."""

from __future__ import annotations

import sys
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from smart_basket.ingestion.base import CrawlError, RawResponse, collect
from smart_basket.ingestion.elcorteingles import (
    BASE_URL,
    INITIAL_URL,
    ElCorteInglesAdapter,
    PlaywrightElCorteInglesTransport,
    eci_offer,
    parse_eci_categories,
    parse_eci_products,
    parse_eci_total_pages,
)

TURRON_URL = (
    "/supermercado/B001020617700313-el-almendro-palitos-de-turron-"
    "tradicional-16-unidades-calidad-suprema-lata-136-g/"
)
TURRON_IMG = (
    "https://cdn.grupoelcorteingles.es/SGFM/dctm/MEDIA03/202210/21/00120944800984____6__325x325.jpg"
)

REAL_CARD = f"""
<div id="artwork-6a9524d2df6e8045566f2105" class="artwork product food-product-preview-responsive"
     data-name="/PDT/AL+AG/RISI/0120618800948/Risi/TURRONES/270/PEN">
  <div class="food-product-preview-responsive__image_block" data-lr-plp-to-pdp="{TURRON_URL}">
    <a class="food-product-preview-responsive__link" href="{TURRON_URL}">
      <div class="food-product-preview-responsive__image">
        <img src="{TURRON_IMG}"
             alt="palitos de turr&oacute;n tradicional 16 unidades Calidad Suprema lata 136 g" />
      </div>
    </a>
  </div>
  <div class="food-prices"><div class="food-prices__price">8,45 &euro;</div></div>
  <a class="food-product-preview-responsive__description" href="{TURRON_URL}">
    palitos de turr&oacute;n tradicional 16 unidades Calidad Suprema  EL ALMENDRO
  </a>
  <span class="food-product-preview-responsive__sale_type">
    lata <span class="lighter-gray">|</span> 136 g
  </span>
  <div data-bv-show="inline_rating" data-bv-product-id="0110120617700313___"></div>
</div>
"""

SIZELESS_CARD = """
<div id="artwork-2" class="artwork product" data-name="/PDT/X">
  <div class="food-product-preview-responsive__image_block"
       data-lr-plp-to-pdp="/supermercado/B2-papel-de-cocina/">
    <a class="food-product-preview-responsive__link" href="/supermercado/B2-papel-de-cocina/">
      <div class="food-product-preview-responsive__image">
        <img src="//cdn.example.com/papel.jpg" alt="papel de cocina" />
      </div>
    </a>
  </div>
  <div class="food-prices"><div class="food-prices__price">1,20 &euro;</div></div>
  <a class="food-product-preview-responsive__description" href="/supermercado/B2-papel-de-cocina/">
    papel de cocina
  </a>
  <span class="food-product-preview-responsive__sale_type">paquete</span>
</div>
"""


def _nav(total_pages: str, *subcategories: tuple[str, str], count: int = 1) -> str:
    links = "".join(
        f'<a href="/supermercado/alimentacion-general/{slug}/">{name}</a>'
        for slug, name in subcategories
    )
    return f"""
<nav>
  <a href="/supermercado/alimentacion-general/">Alimentaci&oacute;n General</a>
  {links}
  <a href="/supermercado/alimentacion-general/2/">2</a>
</nav>
<div class="plp_order_by__products" data-lr-plp-total-pages="{total_pages}"><p>( {count} )</p></div>
"""


def _card(sku: str, slug: str, description: str, price: str, sale_type: str) -> str:
    url = f"/supermercado/{sku}-{slug}/"
    return f"""
<div id="artwork-{sku}" class="artwork product" data-name="/PDT/{sku}">
  <div class="food-product-preview-responsive__image_block" data-lr-plp-to-pdp="{url}">
    <a class="food-product-preview-responsive__link" href="{url}">
      <div class="food-product-preview-responsive__image">
        <img src="https://cdn.example.com/{sku}.jpg" alt="{description}" />
      </div>
    </a>
  </div>
  <div class="food-prices"><div class="food-prices__price">{price}</div></div>
  <a class="food-product-preview-responsive__description" href="{url}">{description}</a>
  <span class="food-product-preview-responsive__sale_type">{sale_type}</span>
  <div data-bv-show="inline_rating" data-bv-product-id="011{sku}___"></div>
</div>
"""


def _shipping(postcode: str) -> str:
    return f'<!--[--><span class="pr-1">Envío a</span><span>{postcode}</span><!--]-->'


class FakeElCorteInglesTransport:
    def __init__(
        self,
        pages: dict[str, tuple[int, str]],
        initial: tuple[int, str] = (200, _shipping("24001")),
        *,
        selectable: bool = False,
    ) -> None:
        self._pages = pages
        self.requested: list[str] = []
        self.initial = RawResponse(INITIAL_URL, initial[0], initial[1].encode())
        self.navigations = 0
        self.selectable = selectable
        self.selections: list[str] = []

    def open_listing(self) -> RawResponse:
        self.navigations += 1
        return self.initial

    def select_delivery(self, zone_code: str) -> bool:
        self.selections.append(zone_code)
        return self.selectable

    def fetch_html(self, path_and_query: str) -> tuple[int, bytes]:
        self.requested.append(path_and_query)
        status, html = self._pages.get(path_and_query, (404, ""))
        return status, html.encode("utf-8")

    def close(self) -> None:
        pass


def test_initial_denial_is_archived_without_requesting_sections():
    transport = FakeElCorteInglesTransport({}, (403, "Access Denied"))
    result = collect(ElCorteInglesAdapter(transport=transport), "24001")
    assert result.status == "failed"
    assert result.raw == (transport.initial,)
    assert result.errors == (CrawlError(INITIAL_URL, "Initial navigation HTTP 403"),)
    assert transport.navigations == 1
    assert not transport.requested
    assert not transport.selections


@pytest.mark.parametrize(
    "label",
    ["", _shipping("28224") + _shipping("24001"), f"<noscript>{_shipping('24001')}</noscript>"],
)
def test_missing_or_conflicting_initial_labels_stop_before_any_interaction(label):
    transport = FakeElCorteInglesTransport({}, (200, label), selectable=True)
    result = collect(ElCorteInglesAdapter(transport=transport), "24001")
    assert result.status == "failed"
    assert result.raw == (transport.initial,)
    assert result.errors == (
        CrawlError(INITIAL_URL, "Unverified delivery postcode for zone 24001"),
    )
    assert not transport.selections
    assert not transport.requested


@pytest.mark.parametrize("postcode", ["24001", "28224", None])
def test_switch_default_delivery_once_and_verify_each_server_listing(postcode):
    path = "/supermercado/frescos/"
    second_path = f"{path}2/"
    label = _shipping(postcode) if postcode else ""
    transport = FakeElCorteInglesTransport(
        {
            path: (200, _shipping("24001") + _nav("2", count=2) + REAL_CARD),
            second_path: (200, label + _nav("2", count=2) + _card("B2", "pan", "Pan", "1 €", "ud")),
        },
        (200, _shipping("28224") + _card("B999", "old", "Old price", "1 €", "ud")),
        selectable=True,
    )
    adapter = ElCorteInglesAdapter(transport=transport, sections=(("frescos", "Frescos"),))
    result = collect(adapter, "24001")
    assert transport.navigations == 1
    assert transport.selections == ["24001"]
    assert transport.requested == [path, second_path]
    assert result.raw[0] == transport.initial
    assert result.complete == (postcode == "24001")
    if result.complete:
        assert [p.sku for p in result.products] == ["B001020617700313", "B2"]
    else:
        assert result.status == "failed"
        assert not result.categories
        assert not result.products


@pytest.mark.parametrize("status", [401, 403, 429])
def test_first_party_denial_during_page_setup_does_not_invent_a_section_response(status):
    browser = PlaywrightElCorteInglesTransport()
    browser._initial = RawResponse(INITIAL_URL, 200, _shipping("24001").encode())
    browser._observe_status(
        SimpleNamespace(
            status=status,
            url=f"{BASE_URL}/supermercado/",
            request=SimpleNamespace(resource_type="fetch"),
        )
    )
    result = collect(ElCorteInglesAdapter(transport=browser), "24001")
    assert result.status == "failed"
    assert result.raw == (browser._initial,)
    assert result.errors == (CrawlError("24001", f"HTTP {status}"),)


@pytest.mark.parametrize("safe", [True, False])
def test_postcode_form_is_checked_before_entering_a_value(monkeypatch, safe):
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(Error=TimeoutError))
    browser = PlaywrightElCorteInglesTransport()
    page = browser._page = Mock(url=INITIAL_URL)
    heading, toggle, form, field, submit = (Mock() for _ in range(5))
    page.locator.side_effect = [heading, toggle, form]
    heading.inner_text.return_value = "Envío a 28224"
    for locator in (heading, toggle, field, submit, form.locator.return_value):
        locator.count.return_value = 1
    form.get_by_label.return_value.or_.return_value.or_.return_value = field
    form.get_by_role.return_value = submit
    form.evaluate.return_value = safe

    assert browser.select_delivery("24001") is safe
    toggle.click.assert_called_once()
    if safe:
        field.fill.assert_called_once()
        assert field.fill.call_args.args == ("24001",)
        submit.click.assert_called_once()
        heading.filter.return_value.wait_for.assert_called_once()
    else:
        field.fill.assert_not_called()
        submit.click.assert_not_called()


@pytest.mark.parametrize("denied", ["/supermercado/frescos/2/", "/supermercado/lacteos/"])
@pytest.mark.parametrize("status", [401, 403, 429])
def test_late_denial_stops_the_crawl_without_refreshing_earlier_products(denied, status):
    first = "/supermercado/frescos/"
    pages = "2" if denied.endswith("/2/") else "1"
    transport = FakeElCorteInglesTransport(
        {
            first: (200, _shipping("24001") + _nav(pages) + REAL_CARD),
            denied: (status, "Access Denied"),
        }
    )
    sections = (("frescos", "Frescos"), ("lacteos", "Lácteos"), ("bebes", "Bebés"))
    result = collect(ElCorteInglesAdapter(transport=transport, sections=sections), "24001")
    assert transport.requested == [first, denied]
    assert result.status == "failed"
    assert not result.complete
    assert not result.products
    assert not result.categories
    assert result.raw[-1] == RawResponse(denied, status, b"Access Denied")
    assert result.errors == (CrawlError(denied, f"HTTP {status}"),)


@pytest.mark.parametrize("wrapper", ["<!--{}-->", "<script>{}</script>", "<template>{}</template>"])
def test_inactive_shipping_markup_cannot_confirm_delivery(wrapper):
    path = "/supermercado/frescos/"
    page = wrapper.format("<span>Envío a</span><span>24001</span>") + REAL_CARD
    transport = FakeElCorteInglesTransport({path: (200, page)})
    result = collect(ElCorteInglesAdapter(transport=transport), "24001")
    assert result.status == "failed"
    assert not result.products
    assert result.errors == (CrawlError(path, "Unverified delivery postcode for zone 24001"),)


@pytest.mark.parametrize("mismatch", [0, 1, 2])
def test_delivery_mismatch_aborts_and_withholds_even_previously_seen_products(mismatch):
    bread = _card("B7001", "pan-de-barra", "pan de barra 250 g", "1,05 €", "ud")
    labels = [_shipping("28224" if i == mismatch else "24001") for i in range(3)]
    paths = ["/supermercado/frescos/", "/supermercado/frescos/2/"]
    transport = FakeElCorteInglesTransport(
        {paths[0]: (200, labels[1] + _nav("3") + bread), paths[1]: (200, labels[2])},
        (200, labels[0]),
    )
    result = collect(ElCorteInglesAdapter(transport=transport), "24001")
    assert result.status == "failed"
    assert not result.complete
    assert not result.products
    assert not result.categories
    assert transport.requested == paths[:mismatch]
    assert transport.selections == (["24001"] if mismatch == 0 else [])
    assert [r.url for r in result.raw] == [INITIAL_URL, *paths[:mismatch]]
    assert _shipping("28224").encode() in result.raw[-1].body
    assert result.errors == (
        CrawlError(result.raw[-1].url, "Delivery postcode 28224 differs from zone 24001"),
    )


def test_delivery_label_matches_the_zone_despite_other_postcodes_in_json():
    bread = _card("B7001", "pan-de-barra", "pan de barra 250 g", "1,05 €", "ud")
    label = _shipping("24001") + '<script type="application/json">{"zip":"28224"}</script>'
    transport = FakeElCorteInglesTransport(
        {"/supermercado/frescos/": (200, label + _nav("1") + bread)}, (200, label)
    )
    adapter = ElCorteInglesAdapter(transport=transport, sections=(("frescos", "Frescos"),))
    result = collect(adapter, "24001")
    assert result.status == "succeeded"
    assert [p.sku for p in result.products] == ["B7001"]
    assert result.raw[0] == transport.initial
    assert transport.navigations == 1
    assert not transport.selections
    assert transport.requested == ["/supermercado/frescos/"]


def test_missing_delivery_label_cannot_refresh_prices_even_when_the_zone_is_in_json():
    path = "/supermercado/frescos/"
    body = '<script type="application/json">{"postalCode":"24001"}</script>' + REAL_CARD
    transport = FakeElCorteInglesTransport({path: (200, body)}, (200, _shipping("24001")))
    adapter = ElCorteInglesAdapter(transport=transport, sections=(("frescos", "Frescos"),))
    result = collect(adapter, "24001")
    assert result.status == "failed"
    assert not result.products
    assert result.errors == (CrawlError(path, "Unverified delivery postcode for zone 24001"),)


def test_parse_eci_categories_extracts_subcategories_and_ignores_page_numbers():
    html = _nav("149", ("aceites", "Aceites"), ("arroz-y-pasta", "Arroz y pasta"))
    cats = parse_eci_categories(
        html, l1_code="alimentacion-general", l1_name="Alimentación General"
    )
    assert [(c.code, c.name, c.parent_code) for c in cats] == [
        ("alimentacion-general", "Alimentación General", None),
        ("alimentacion-general/aceites", "Aceites", "alimentacion-general"),
        ("alimentacion-general/arroz-y-pasta", "Arroz y pasta", "alimentacion-general"),
        ("alimentacion-general/general", "Alimentación General general", "alimentacion-general"),
    ]


def test_parse_eci_total_pages_reads_data_attribute():
    assert parse_eci_total_pages(_nav("149")) == 149
    assert parse_eci_total_pages("<div>no badge here</div>") == 1


@pytest.mark.parametrize(
    ("second", "reason"),
    [
        (_nav("2", count=3) + REAL_CARD, "Empty or repeated"),
        (_nav("2", count=3), "Empty or repeated"),
        ("", "Empty or repeated"),
        (_nav("2", count=3) + _card("B2", "pan", "Pan", "1 €", "ud"), "Only 2 of 3"),
        (_nav("3", count=3) + _card("B2", "pan", "Pan", "1 €", "ud"), "Missing or inconsistent"),
        (_card("B2", "pan", "Pan", "1 €", "ud"), "Missing or inconsistent"),
    ],
)
def test_incomplete_listing_never_retires_unseen_products(second, reason):
    path = "/supermercado/frescos/"
    transport = FakeElCorteInglesTransport(
        {
            path: (200, _shipping("24001") + _nav("2", count=3) + REAL_CARD),
            f"{path}2/": (200, _shipping("24001") + second),
        }
    )
    adapter = ElCorteInglesAdapter(transport=transport, sections=(("frescos", "Frescos"),))
    result = collect(adapter, "24001")
    assert result.status == "partial"
    assert not result.complete
    assert len(result.raw) == 3
    assert result.errors[0].error.startswith(reason)


def test_truncated_section_is_not_a_complete_catalog():
    path = "/supermercado/frescos/"
    transport = FakeElCorteInglesTransport(
        {path: (200, _shipping("24001") + _nav("2") + REAL_CARD)}
    )
    adapter = ElCorteInglesAdapter(
        transport=transport, max_pages=1, sections=(("frescos", "Fresh"),)
    )
    result = collect(adapter, "24001")
    assert result.status == "partial"
    assert not result.complete
    assert result.errors == (CrawlError(path, "Page limit reached after 1 of 2"),)


def test_parse_eci_products_extracts_sku_name_packaging_price_size_and_image():
    products = parse_eci_products(
        REAL_CARD + SIZELESS_CARD, category_code="alimentacion-general/aceites"
    )
    assert len(products) == 2

    p = products[0]
    assert p.sku == "B001020617700313"
    assert p.name == "Palitos de turrón tradicional 16 unidades Calidad Suprema EL ALMENDRO"
    assert p.packaging == "lata | 136 g"
    assert p.price == Decimal("8.45")
    # The count of the name gives way to the weight of the packaging text.
    assert p.base_quantity == Decimal("0.1360")
    assert p.base_unit == "kg"
    assert p.pack_count == 1
    assert p.price_per_unit == Decimal("62.1324")
    assert p.url == f"{BASE_URL}{TURRON_URL}"
    assert p.image_url == TURRON_IMG

    # A card without any recognizable size keeps the `chain_product_check` invariant:
    # quantity and unit are both empty and no unit price is guessed.
    plain = products[1]
    assert plain.sku == "B2"
    assert plain.name == "Papel de cocina"
    assert plain.packaging == "paquete"
    assert plain.price == Decimal("1.20")
    assert plain.base_quantity is None
    assert plain.base_unit is None
    assert plain.price_per_unit is None
    assert plain.image_url == "https://cdn.example.com/papel.jpg"


def test_elcorteingles_adapter_crawls_sections_and_paginates():
    milk = _card(
        "B9001", "leche-entera-pack-6-x-1-l", "leche entera pack 6 x 1 l", "6,30 €", "pack 6 x 1 l"
    )
    yogurt = _card(
        "B9002", "yogur-natural-pack-4-x-125-g", "yogur natural 125 g", "1,10 €", "pack 4 x 125 g"
    )
    transport = FakeElCorteInglesTransport(
        {
            "/supermercado/alimentacion-general/": (
                200,
                _shipping("24009") + _nav("2", ("aceites", "Aceites"), count=2) + milk,
            ),
            # Page 2 repeats the milk card; only the yogurt is new.
            "/supermercado/alimentacion-general/2/": (
                200,
                _shipping("24009") + _nav("2", count=2) + milk + yogurt,
            ),
        },
        (200, _shipping("24009")),
    )
    adapter = ElCorteInglesAdapter(
        transport=transport,
        delay=0.0,
        sections=(("alimentacion-general", "Alimentación General"),),
    )
    result = collect(adapter, "24009")
    assert result.status == "succeeded"
    assert result.complete is True
    assert transport.requested == [
        "/supermercado/alimentacion-general/",
        "/supermercado/alimentacion-general/2/",
    ]
    assert [c.code for c in result.categories] == [
        "alimentacion-general",
        "alimentacion-general/aceites",
        "alimentacion-general/general",
    ]
    assert [p.sku for p in result.products] == ["B9001", "B9002"]
    milk_p, yogurt_p = result.products
    assert (milk_p.base_quantity, milk_p.base_unit, milk_p.pack_count) == (
        Decimal("1.0000"),
        "l",
        6,
    )
    assert milk_p.price_per_unit == Decimal("1.0500")
    assert (yogurt_p.base_quantity, yogurt_p.base_unit, yogurt_p.pack_count) == (
        Decimal("0.1250"),
        "kg",
        4,
    )


def test_elcorteingles_adapter_respects_max_categories_and_handles_http_errors():
    baby = _card("B8001", "potito-de-fruta", "potito de fruta 130 g", "0,95 €", "tarro | 130 g")
    bread = _card("B7001", "pan-de-barra", "pan de barra 250 g", "1,05 €", "ud")
    pages = {
        "/supermercado/frescos/": (200, _shipping("24009") + _nav("3") + bread),
        "/supermercado/bebes/": (200, _shipping("24009") + _nav("1") + baby),
    }
    sections = (("frescos", "Frescos"), ("bebes", "Bebés"))

    # A bounded run crawls one section, one page: no pagination of a 3-page listing.
    bounded_transport = FakeElCorteInglesTransport(pages, (200, _shipping("24009")))
    bounded = ElCorteInglesAdapter(transport=bounded_transport, delay=0.0, sections=sections)
    bounded_result = collect(bounded, "24009", max_categories=1)
    assert bounded_transport.requested == ["/supermercado/frescos/"]
    assert [p.sku for p in bounded_result.products] == ["B7001"]
    assert bounded_result.complete is False

    # A failing section is reported and the crawl keeps going with the next one.
    failing_transport = FakeElCorteInglesTransport(
        {
            "/supermercado/frescos/": (500, ""),
            "/supermercado/bebes/": pages["/supermercado/bebes/"],
        },
        (200, _shipping("24009")),
    )
    failing = ElCorteInglesAdapter(transport=failing_transport, delay=0.0, sections=sections)
    result = collect(failing, "24009")
    assert result.status == "partial"
    assert [p.sku for p in result.products] == ["B8001"]
    crawl_error = next(e for e in result.errors if isinstance(e, CrawlError))
    assert crawl_error.url == "/supermercado/frescos/"


@pytest.mark.parametrize(
    ("text", "price", "read"),
    [
        (
            "Comprando 2, la 2ª unidad sale a 6,14 €",
            "12.29",
            ("second_unit", Decimal("50.04"), None),
        ),
        ("Comprando 3, la unidad sale a 3,47 €", "5.20", ("nxm", None, (3, 2))),
        ("Comprando 4, la unidad sale a 2,38 €", "3.17", ("nxm", None, (4, 3))),
        ("Comprando 6, la unidad sale a 0,84 €", "1.01", ("nxm", None, (6, 5))),
        ("Comprando 2, la unidad sale a 8,45 €", "16.90", ("nxm", None, (2, 1))),
        ("Comprando 2, la unidad sale a 2,50 €", "3.00", ("second_unit", Decimal("33.33"), None)),
        ("Lleva 3 unidades por 24,95", "24.95", ("nxm", None, (3, 1))),
        ("10% de descuento", "3.55", ("percent_off", Decimal("10"), None)),
    ],
)
def test_eci_offer_reads_the_promotional_line(text, price, read):
    offer = eci_offer(text, Decimal(price), discounted=False)

    assert offer is not None
    kind, percent, buy_pay = read
    assert (offer.kind, offer.percent) == (kind, percent)
    if buy_pay is not None:
        assert (offer.buy_n, offer.pay_m) == buy_pay


@pytest.mark.parametrize(
    ("text", "discounted"),
    [
        ("Comprando 3, la unidad sale a 4,38 €", False),  # 1.5 units: leftovers unpriced
        ("Lleva 3 unidades por 1,99€", False),
        ("10% de descuento", True),  # already in the struck-down price
        ("Por compras superiores a 20€ participa en el sorteo de un lote", False),
        ("Con regalo de 1 tiramisú Gildo", False),
        ("5€ de descuento por compras superiores a 15€. Introduce código DULCESDTO", False),
    ],
)
def test_eci_offer_leaves_out_what_no_mechanic_states(text, discounted):
    assert eci_offer(text, Decimal("8.75"), discounted=discounted) is None


@pytest.mark.parametrize(
    ("text", "price"),
    [
        # A group price is exact: three for 1.99 at 0.99 is a cent off a 3x2, so no 3x2.
        ("Lleva 3 unidades por 1,99€", "0.99"),
        # Two for less than one is no second-unit discount: the shelf price is not the pair's.
        ("Comprando 2, la unidad sale a 8,90 €", "17.90"),
    ],
)
def test_eci_offer_leaves_out_a_group_no_mechanic_prices_exactly(text, price):
    assert eci_offer(text, Decimal(price), discounted=False) is None


def test_parse_eci_products_reads_the_original_price_and_the_offer():
    card = (
        '<div class="food-product-preview-responsive__image_block"></div>'
        '<div class="food-prices"><div class="food-prices__offer">3,17 €</div>'
        '<div class="food-prices__price--original">3,23 €</div></div>'
        '<a class="food-product-preview-responsive__description" '
        'href="/supermercado/B001020666600068-te-verde/">Té verde HORNIMANS</a>'
        '<p class="food-promotional-actions__content__title">'
        "Comprando 4, la unidad sale a 2,38 €</p>"
    )

    (product,) = parse_eci_products(card, category_code="x")

    assert (product.price, product.regular_price) == (Decimal("3.17"), Decimal("3.23"))
    assert [(o.kind, o.buy_n, o.pay_m) for o in product.offers] == [("nxm", 4, 3)]


def test_parse_eci_products_reads_a_price_per_kilogram_as_one_kilogram() -> None:
    page = _card(
        "B1", "calabacin", "Calabacín (peso aproximado de la unidad 250 g)", "2,29 € / Kg", ""
    )

    (product,) = parse_eci_products(page, category_code="frescos/general")

    assert (product.price, product.packaging) == (Decimal("2.29"), "al peso")
    assert (product.base_quantity, product.base_unit, product.pack_count) == (1, "kg", 1)
    assert product.price_per_unit == Decimal("2.29")


def test_parse_eci_products_corrects_a_size_with_the_printed_unit_price() -> None:
    page = _card("B2", "miel", "Miel de flores", "10,75 €", "bote | 740 kg").replace(
        '<div class="food-prices">',
        '<div class="food-prices__measurement-unit"><span>(</span> 14,53 € / Kg '
        "<span>)</span></div>"
        '<div class="food-prices">',
    )

    (product,) = parse_eci_products(page, category_code="alimentacion/general")

    assert (product.base_quantity, product.base_unit) == (Decimal("0.74"), "kg")


@pytest.mark.parametrize(
    ("name", "price", "packaging", "loose"),
    [
        ("Caramelos sabor menta SMINT", "2,49 € / Kg", "lata | 35 g", False),
        ("Estuche con jamón de bellota", "850,00 € / Kg", "pieza | 8 kg", False),
        ("Queso gran reserva de oveja", "23,90 € / Kg", "pieza | 3,2 kg", True),
        ("Longaniza peso aproximado", "17,90 € / Kg", "pieza | 150 g", True),
    ],
)
def test_a_closed_package_priced_by_the_kilo_by_mistake_is_not_weighed(
    name: str, price: str, packaging: str, loose: bool
) -> None:
    page = _card("B3", "producto", name, price, packaging)

    (product,) = parse_eci_products(page, category_code="alimentacion/general")

    assert (product.packaging == "al peso") is loose
