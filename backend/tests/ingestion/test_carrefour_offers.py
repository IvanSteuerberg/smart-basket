"""Carrefour offers from carrefour.es promotion listings, matched to RadarSuper products."""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import MagicMock, patch

import httpx
import pytest

from smart_basket.ingestion.base import OfferError, ProductObservation, RawResponse, collect
from smart_basket.ingestion.carrefour import CarrefourAdapter
from smart_basket.ingestion.carrefour_offers import (
    API_PREFIX,
    BASE_URL,
    DEFAULT_SECTIONS,
    OFFERS_HUB,
    CarrefourChallenged,
    CarrefourOffers,
    PlaywrightCarrefourTransport,
    build_offer_index,
    carrefour_offer,
    carrefour_price,
    normalized_name,
    parse_offer_sections,
)

D = Decimal
VALID = "Válido del 24/11/2026 al 10/12/2026."


@pytest.mark.parametrize(
    ("badge", "text", "price", "expected"),
    [
        (
            "3x2",
            f"Compra 3 unidades de este producto y paga sólo 2. {VALID}",
            "4.59",
            {"kind": "nxm", "buy_n": 3, "pay_m": 2, "requires_loyalty": False},
        ),
        (
            "4x3",
            f"Compra 4 unidades de este producto y paga sólo 3. {VALID}",
            "8.55",
            {"kind": "nxm", "buy_n": 4, "pay_m": 3},
        ),
        (
            "2ª unidad -50%",
            f"Compra 2 unidades de este producto y te descontamos el 50% en la 2ª ud. {VALID}",
            "10.15",
            {"kind": "second_unit", "percent": D("50")},
        ),
        (
            "2ª unidad -70%",
            "Descuento aplicado al articulo de menor importe. Promoción válida hasta el 10/12/2026",
            "9.99",
            {"kind": "second_unit", "percent": D("70")},
        ),
        (
            "-30%",
            f"30% dto. en estos productos. {VALID}",
            "5.45",
            {"kind": "percent_off", "percent": D("30"), "requires_loyalty": False},
        ),
        (
            "Comprando 2  -25%",
            f"Comprando 2, -25% en estos productos. {VALID}\n",
            "5.05",
            {"kind": "second_unit", "percent": D("50")},
        ),
        (
            "Comprando 2",
            "Comprando 2 Bombones MON CHERI, pack 30 unidades, el pack sale a 7,34€. Añade las 2 "
            f"unidades al carrito para que se aplique el descuento. {VALID}",
            "9.79",
            {"kind": "second_unit", "percent": D("50.05")},
        ),
        (
            "Comprando 2",
            "Comprando 2 Galletas rellenas de chocolate Mega Carrefour Classic, 500 gr., la unidad "
            f"sale a 1,06€. Añade las 2 unidades al carrito. {VALID}",
            "1.25",
            {"kind": "second_unit", "percent": D("30.40")},
        ),
    ],
)
def test_each_badge_with_a_product_mechanic_becomes_its_offer(badge, text, price, expected):
    offer = carrefour_offer(
        badge, text, D(price), valid_from="24/11/2026", valid_until="10/12/2026"
    )

    assert offer is not None
    for name, value in expected.items():
        assert getattr(offer, name) == value
    assert offer.source == "web"
    assert (offer.valid_from, offer.valid_until) == ("2026-11-24", "2026-12-10")
    assert offer.label


@pytest.mark.parametrize(
    ("badge", "text", "price"),
    [
        ("Super Precio", "", "7.20"),
        ("Precio Imbatible", "", "3.00"),
        ("Envío Gratis", "Gastos de envío gratis por la compra mínima de 20€.", "4.35"),
        ("5€ dto.", "Te descontamos 5€ por la compra de 25€ en estos productos.", "1.75"),
        ("20% en Cupón", "Recibirás tu cupón para la próxima compra por correo.", "9.95"),
        ("2x1 Acumula", "Compra 2, ahorra la segunda.", "0.99"),
        ("2x1", f"Descuento acumulable en tu ChequeAhorro. {VALID}", "0.99"),
        ("-20% Acumulación", f"20% Acumulación ChequeAhorro. {VALID}", "6.85"),
        ("2ª unidad -50%", "Acumula el ahorro de la segunda unidad en tu tarjeta", "5.20"),
        ("2ª unidad -50%", "Descuento acumulado en tarjeta", "5.20"),
        ("3x2", "Acumularás el importe de la más barata", "1.25"),
        ("2x1", "Cupón para la próxima compra", "2.45"),
        ("Lote", "Comprando 2 unidades de chocolate, regalo de 1 bolsa de churros.", "2.69"),
        ("Comprando 2", "Comprando 2 packs de yogur, el pack sale a 1,50€.", "1.42"),
        ("1x2", "", "1.00"),
        ("-30%", "Precio especial", "5.45"),
    ],
)
def test_badges_without_a_product_mechanic_are_left_out(badge, text, price):
    assert carrefour_offer(badge, text, D(price)) is None


def test_prices_and_names_are_read_as_carrefour_writes_them():
    assert carrefour_price("9,99 €") == D("9.99")
    assert carrefour_price("25 €") == D("25.00")
    assert carrefour_price("1.234,50 €") == D("1234.50")
    assert carrefour_price("") is None
    assert carrefour_price("NaN") is None
    assert normalized_name("Té verde  limón, Nestea 33 cl.") == normalized_name(
        "te verde limon nestea 33cl"
    )


def _item(name: str, price: str, *promos: tuple[str, str]) -> dict:
    return {
        "name": name,
        "price": price,
        "badge_map": {
            "promotions": [
                {
                    "name": badge,
                    "pdp_text": text,
                    "start_date": "24/11/2026",
                    "end_date": "10/12/2026",
                }
                for badge, text in promos
            ]
        },
    }


def test_a_pair_price_stays_on_the_cheapest_items_of_its_text():
    text = (
        "Comprando 2 packs de Yogur griego natural o natural ligero Carrefour Extra 125 gr pack 6 "
        "unidades, el pack sale a 1,23€. Añade las 2 unidades al carrito."
    )
    index = build_offer_index(
        [
            _item(
                "Yogur griego natural Carrefour Extra pack de 6 unidades de 125 g.",
                "1,42 €",
                ("Comprando 2", text),
            ),
            _item(
                "Yogur griego natural ligero Carrefour Extra pack de 6 unidades de 125 g.",
                "1,42 €",
                ("Comprando 2", text),
            ),
            _item(
                "Yogur griego de fresa Carrefour Extra pack de 6 unidades de 125 g.",
                "1,45 €",
                ("Comprando 2", text),
                ("3x2", ""),
            ),
        ]
    )

    natural = index.entries[
        normalized_name("Yogur griego natural Carrefour Extra pack de 6 unidades de 125 g.")
    ]
    fresa = index.entries[
        normalized_name("Yogur griego de fresa Carrefour Extra pack de 6 unidades de 125 g.")
    ]
    assert [offer.kind for _, offers in natural for offer in offers] == ["second_unit"]
    assert [offer.kind for _, offers in fresa for offer in offers] == ["nxm"]


def _product(name: str, price: str) -> ProductObservation:
    return ProductObservation(
        sku=normalized_name(name),
        name=name,
        packaging=None,
        url=None,
        category_code="c",
        base_quantity=None,
        base_unit=None,
        pack_count=1,
        price=D(price),
        price_per_unit=None,
    )


def test_offers_go_to_the_product_of_the_same_name_and_price_only():
    index = build_offer_index(
        [
            _item("Tomate triturado Cidacos 400 g.", "1,30 €", ("3x2", "")),
            _item("Otro 1 l.", "2,00 €"),
        ]
    )

    same = index.attach(_product("Tomate  triturado Cidacos 400 g", "1.30"))
    dearer = index.attach(_product("Tomate triturado Cidacos 400 g.", "1.45"))
    other = index.attach(_product("Tomate frito Cidacos 400 g.", "1.30"))

    assert [o.kind for o in same.offers] == ["nxm"]
    assert dearer.offers == ()
    assert other.offers == ()
    assert (index.matched, index.price_mismatch) == (1, 1)


def test_the_hub_lists_each_promotion_section_once():
    hub = (
        '<a href="/supermercado/la-despensa-promocion/F-13ji8Z13rjo/c">Despensa</a>'
        '<a href="https://www.carrefour.es/supermercado/bebidas-promocion/F-1086Z13rjo/c">B</a>'
        '<a href="/supermercado/la-despensa-promocion/F-13ji8Z13rjo/c">again</a>'
        '<a href="/supermercado/ofertasacumuladic26-ofertas/F-24oomZ12fqp/g">filtered</a>'
    )

    assert parse_offer_sections(hub) == [
        "/supermercado/la-despensa-promocion/F-13ji8Z13rjo/c",
        "/supermercado/bebidas-promocion/F-1086Z13rjo/c",
    ]


SECTION = "/supermercado/la-despensa-promocion/F-13ji8Z13rjo/c"
HUB = f'<a href="{SECTION}">Ofertas en La Despensa</a>'


def _listing(items: list[dict], total: int) -> str:
    return json.dumps({"results": {"items": items, "pagination": {"total_results": total}}})


class FakeTransport:
    def __init__(self, routes: dict[str, tuple[int, str]], *, challenged: bool = False) -> None:
        self.routes = routes
        self.challenged = challenged
        self.paths: list[str] = []
        self.closed = False

    def fetch_text(self, path_and_query: str) -> tuple[int, str]:
        if self.challenged:
            raise CarrefourChallenged("offers hub answered HTTP 403 or a challenge")
        self.paths.append(path_and_query)
        return self.routes.get(path_and_query, (404, ""))

    def close(self) -> None:
        self.closed = True


def _api(offset: int) -> str:
    return f"{API_PREFIX}{SECTION}?offset={offset}&platform=Desktop&preview=false"


RADARSUPER_INDEX = '<a href="/carrefour/c/aceite-vinagre-sal-112">Aceite</a>'
RADARSUPER_PAGE = (
    "<html><h1>Aceite</h1>"
    r'<script>self.__next_f.push([1,"{\"item\":{'
    r"\"key\":\"/carrefour/p/aceite-de-aguacate-la-masia-250-ml-carrefour\","
    r"\"name\":\"Aceite de Aguacate La Masía 250 ml.\",\"price\":6.89,\"unit\":\"ml\",\"size\":250,"
    r'\"url\":\"/carrefour/p/aceite-de-aguacate-la-masia-250-ml-carrefour\"}}"])</script>'
    r'<script>self.__next_f.push([1,"{\"item\":{'
    r"\"key\":\"/carrefour/p/aceite-girasol-5-l-carrefour\","
    r"\"name\":\"Aceite de girasol Capicua 5 l.\",\"price\":14.25,\"unit\":\"L\",\"size\":5,"
    r'\"url\":\"/carrefour/p/aceite-girasol-5-l-carrefour\"}}"])</script></html>'
)


def _radarsuper_client() -> httpx.Client:
    routes = {
        "https://radarsuper.com/carrefour": RADARSUPER_INDEX,
        "https://radarsuper.com/carrefour/c/aceite-vinagre-sal-112": RADARSUPER_PAGE,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = routes.get(str(request.url))
        return httpx.Response(404) if body is None else httpx.Response(200, text=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_the_adapter_reads_the_listings_and_attaches_their_offers():
    page_1 = [
        _item("Aceite de aguacate La Masia 250 ml", "6,89 €", ("3x2", ""), ("Envío Gratis", ""))
    ]
    page_2 = [_item("Aceite de girasol Capicua 5 l.", "13,99 €", ("2ª unidad -50%", ""))]
    transport = FakeTransport(
        {
            OFFERS_HUB: (200, HUB),
            _api(0): (200, _listing(page_1, 2)),
            _api(1): (200, _listing(page_2, 2)),
        }
    )
    adapter = CarrefourAdapter(
        delay=0.0, client=_radarsuper_client(), offers=CarrefourOffers(transport)
    )

    observations = list(adapter.crawl("0000GV"))

    products = {o.sku: o for o in observations if isinstance(o, ProductObservation)}
    avocado = products["aceite-de-aguacate-la-masia-250-ml-carrefour"]
    assert [(o.kind, o.buy_n, o.pay_m) for o in avocado.offers] == [("nxm", 3, 2)]
    # RadarSuper still sells the sunflower oil at 14.25, so its 13.99 offer is not attached.
    assert products["aceite-girasol-5-l-carrefour"].offers == ()
    assert transport.paths == [OFFERS_HUB, _api(0), _api(1)]
    assert sum(isinstance(o, RawResponse) and "plp-food-papi" in o.url for o in observations) == 2
    assert transport.closed
    assert adapter.offer_index is not None
    assert (adapter.offer_index.matched, adapter.offer_index.price_mismatch) == (1, 1)


def test_a_challenge_leaves_the_catalog_without_offers():
    transport = FakeTransport({}, challenged=True)
    adapter = CarrefourAdapter(
        delay=0.0, client=_radarsuper_client(), offers=CarrefourOffers(transport)
    )

    observations = list(adapter.crawl("0000GV"))

    errors = [o for o in observations if isinstance(o, OfferError)]
    products = [o for o in observations if isinstance(o, ProductObservation)]
    assert len(errors) == 1
    assert "offers skipped" in errors[0].error
    assert len(products) == 2
    assert all(p.offers == () for p in products)


@pytest.mark.parametrize("status", [401, 403, 429, 503])
def test_failed_hub_does_not_fall_back_to_known_sections(status):
    transport = FakeTransport({OFFERS_HUB: (status, "")})
    adapter = CarrefourAdapter(
        delay=0, client=_radarsuper_client(), offers=CarrefourOffers(transport)
    )

    result = collect(adapter, "0000GV")

    assert transport.paths == [OFFERS_HUB]
    assert transport.closed
    assert result.complete
    assert len(result.products) == 2
    assert len(result.errors) == 1
    assert isinstance(result.errors[0], OfferError)
    assert result.errors[0].error == f"HTTP {status}; offers stop"


@pytest.mark.parametrize("status", [200, 403, 503])
def test_navigation_is_the_only_hub_request_and_preserves_its_status(status):
    api = MagicMock()
    with patch.dict("sys.modules", {"playwright.sync_api": api}):
        browser = api.sync_playwright.return_value.start.return_value.chromium.launch.return_value
        page = browser.new_context.return_value.new_page.return_value
        page.goto.return_value.status = status
        page.content.return_value = HUB
        transport = PlaywrightCarrefourTransport(delay_seconds=0)
        assert transport.fetch_text(OFFERS_HUB) == (status, HUB if status == 200 else "")
        transport.close()
        page.goto.assert_called_once()
        page.evaluate.assert_not_called()


@pytest.mark.parametrize("at_hub", [True, False])
def test_a_challenge_with_http_200_stops_offers_and_reports_the_refusal(at_hub):
    challenge = "<title>Just a moment...</title>"
    transport = FakeTransport(
        {OFFERS_HUB: (200, challenge if at_hub else HUB), _api(0): (200, challenge)}
    )
    adapter = CarrefourAdapter(
        delay=0, client=_radarsuper_client(), offers=CarrefourOffers(transport)
    )

    result = collect(adapter, "0000GV")

    assert transport.paths == ([OFFERS_HUB] if at_hub else [OFFERS_HUB, _api(0)])
    assert result.complete
    assert len(result.products) == 2
    assert len(result.errors) == 1
    assert isinstance(result.errors[0], OfferError)
    assert "challenge" in result.errors[0].error


def test_offers_that_fail_leave_the_catalog_run_complete():
    transport = FakeTransport({OFFERS_HUB: (200, HUB), _api(0): (403, "Attention Required!")})
    adapter = CarrefourAdapter(
        delay=0.0, client=_radarsuper_client(), offers=CarrefourOffers(transport)
    )

    result = collect(adapter, "0000GV")

    # The error is kept for the run's record, but the catalog itself was read whole.
    assert [type(e) for e in result.errors] == [OfferError]
    assert (result.status, result.complete) == ("succeeded", True)


def test_a_refused_listing_page_stops_the_offers_but_keeps_those_read():
    page_1 = [_item("Aceite de aguacate La Masia 250 ml", "6,89 €", ("3x2", ""))]
    transport = FakeTransport(
        {
            OFFERS_HUB: (200, HUB),
            _api(0): (200, _listing(page_1, 48)),
            _api(1): (403, "<title>Just a moment...</title>"),
        }
    )
    adapter = CarrefourAdapter(
        delay=0.0, client=_radarsuper_client(), offers=CarrefourOffers(transport)
    )

    observations = list(adapter.crawl("0000GV"))

    errors = [o for o in observations if isinstance(o, OfferError)]
    products = {o.sku: o for o in observations if isinstance(o, ProductObservation)}
    assert len(errors) == 1
    assert "offers stop" in errors[0].error
    assert products["aceite-de-aguacate-la-masia-250-ml-carrefour"].offers


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("bad JSON", "not a JSON listing"),
        ('{"results": [1]}', "invalid listing items"),
        ('{"results": {"items": {}}}', "invalid listing items"),
        ('{"results": {"items": [null]}}', "invalid listing item"),
        ('{"results": {"items": []}}', "invalid listing pagination"),
        ('{"results": {"items": [], "pagination": [1]}}', "invalid listing pagination"),
        (
            '{"results": {"items": [], "pagination": {"total_results": "?"}}}',
            "invalid listing pagination",
        ),
        (_listing([], 2), "listing ended early"),
        (_listing([], 1), None),
    ],
)
def test_broken_listing_keeps_the_catalog_and_verified_offers(body, reason):
    page = [_item("Aceite de aguacate La Masia 250 ml", "6,89 €", ("3x2", ""))]
    transport = FakeTransport(
        {OFFERS_HUB: (200, HUB), _api(0): (200, _listing(page, 2)), _api(1): (200, body)}
    )
    adapter = CarrefourAdapter(
        delay=0, client=_radarsuper_client(), offers=CarrefourOffers(transport)
    )

    result = collect(adapter, "0000GV")

    assert transport.paths == [OFFERS_HUB, _api(0), _api(1)]
    assert result.complete
    assert len(result.products) == 2
    assert [offer.kind for item in result.products for offer in item.offers] == ["nxm"]
    assert result.errors == (() if reason is None else (OfferError(BASE_URL + _api(1), reason),))


def test_without_sections_on_the_hub_the_known_ones_are_read_and_a_bounded_run_reads_one_page():
    transport = FakeTransport({OFFERS_HUB: (200, "<html></html>")})
    adapter = CarrefourAdapter(
        delay=0.0, client=_radarsuper_client(), offers=CarrefourOffers(transport)
    )

    list(adapter.crawl("0000GV", max_categories=1))

    assert transport.paths == [
        OFFERS_HUB,
        f"{API_PREFIX}{DEFAULT_SECTIONS[0]}?offset=0&platform=Desktop&preview=false",
    ]
