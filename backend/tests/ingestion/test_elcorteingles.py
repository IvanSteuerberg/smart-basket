"""Unit tests for the El Corte Inglés Supermercado HTML adapter (synthetic HTML only, NFR-07)."""

from __future__ import annotations

import re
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
    _postcode_controls,
    _public_route,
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

    def check_opening(self) -> None:
        pass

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
    adapter = ElCorteInglesAdapter(
        exact_delivery=True, transport=transport, sections=(("frescos", "Frescos"),)
    )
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
@pytest.mark.parametrize("body", [_shipping("24001"), "", _shipping("28224") + _shipping("24001")])
def test_first_party_denial_during_page_setup_keeps_the_opening_page(status, body, caplog):
    browser = PlaywrightElCorteInglesTransport()
    browser._initial = RawResponse(INITIAL_URL, 200, body.encode())
    browser._observe_status(
        SimpleNamespace(
            status=status,
            url=f"{BASE_URL}/supermercado/?private=example",
            request=SimpleNamespace(resource_type="fetch", method="GET", redirected_from=None),
        )
    )
    result = collect(ElCorteInglesAdapter(transport=browser, exact_delivery=True), "24001")
    assert result.status == "failed"
    assert result.raw == (browser._initial,)
    assert result.errors == (CrawlError(f"{BASE_URL}/supermercado/", f"HTTP {status}"),)
    assert caplog.messages == [
        f"ECI supermarket home GET returned HTTP {status} during opening page (fetch)"
    ]


@pytest.mark.parametrize(
    ("path", "method", "redirect", "label"),
    [
        ("/api/food-firefly/retail-media/ads", "POST", True, "redirected retail media POST"),
        ("/api/food-firefly/retail-media/ads/private", "POST", False, "other retail media POST"),
        ("/api/food-firefly/private", "GET", False, "other food API GET"),
        ("/api/private", "PRIVATE", False, "other API other"),
        ("/supermercado/private", "GET", False, "other supermarket GET"),
    ],
)
def test_setup_diagnostic_never_logs_unknown_paths_or_changes_refusal(
    path, method, redirect, label, caplog
):
    browser = PlaywrightElCorteInglesTransport()
    browser._stage = "page setup"
    browser._initial = RawResponse(INITIAL_URL, 200, _shipping("28224").encode())
    browser._observe_status(
        SimpleNamespace(
            status=403,
            url=f"{BASE_URL}{path}?private=24001",
            request=SimpleNamespace(
                resource_type="xhr", method=method, redirected_from=Mock() if redirect else None
            ),
        )
    )
    result = collect(ElCorteInglesAdapter(transport=browser, exact_delivery=True), "24001")
    location = BASE_URL + path if path == "/api/food-firefly/retail-media/ads" else BASE_URL
    assert result.errors == (CrawlError(location, "HTTP 403"),)
    assert result.errors[0].request_context == f"{label} during page setup (xhr)"
    assert "private" not in repr(result.errors[0].as_record())
    assert not result.products
    assert caplog.messages == [f"ECI {label} returned HTTP 403 during page setup (xhr)"]


@pytest.mark.parametrize(
    "route",
    [
        "/api/food-firefly/get-delivery/",
        "/api/food-firefly/cart/summary",
        "/supermercado/frescos/3/",
    ],
)
def test_first_safe_route_survives_without_query_or_fragment(route, caplog):
    browser = PlaywrightElCorteInglesTransport()
    browser._initial = RawResponse(INITIAL_URL, 200, _shipping("28224").encode())
    browser._stage = "page setup"
    for path in (route + "?secret=example", "/api/food-firefly/set-delivery-cp/"):
        browser._observe_status(
            SimpleNamespace(
                status=403,
                url=f"{BASE_URL}{path}#secret",
                request=SimpleNamespace(resource_type="xhr", method="GET", redirected_from=None),
            )
        )
    result = collect(ElCorteInglesAdapter(transport=browser, exact_delivery=True), "24001")
    assert result.errors == (CrawlError(BASE_URL + route, "HTTP 403"),)
    assert f"{route} GET returned HTTP 403 during page setup" in caplog.text
    assert "secret" not in caplog.text
    assert not result.products


@pytest.mark.parametrize(
    "route",
    [
        "/api/food-firefly/user/123456",
        "/api/food-firefly/user/private/",
        "/api/food-firefly/cart/%2f",
        "/api/food-firefly/cart//",
        "/supermercado/frescos/24001/",
        "/supermercado/frescos/product/",
    ],
)
def test_dynamic_route_never_enters_history(route):
    assert _public_route(BASE_URL + route) is None


def test_setup_preserves_a_masked_operation_and_never_uses_its_identifiers(caplog):
    browser = PlaywrightElCorteInglesTransport()
    browser._initial = RawResponse(INITIAL_URL, 200, _shipping("28224").encode())
    browser._stage = "page setup"
    browser._observe_status(
        SimpleNamespace(
            status=403,
            url=f"{BASE_URL}/api/food-firefly/get-secret-cart/123456?session=confidential",
            request=SimpleNamespace(resource_type="xhr", method="GET", redirected_from=None),
        )
    )
    result = collect(ElCorteInglesAdapter(transport=browser, exact_delivery=True), "24001")
    masked = "/api/food-firefly/get-*-cart/*"
    assert result.errors == (CrawlError(BASE_URL + masked, "HTTP 403"),)
    assert masked in caplog.text
    for private in ("secret", "123456", "confidential"):
        assert private not in caplog.text
    assert not result.products


def test_access_denied_document_is_identified_without_logging_its_contents(caplog):
    body = "Access Denied. You don't have permission. Reference #private-value"
    transport = FakeElCorteInglesTransport({}, (403, body))
    result = collect(ElCorteInglesAdapter(transport=transport), "24001")
    assert result.errors == (CrawlError(INITIAL_URL, "Initial navigation HTTP 403"),)
    assert f"GET {INITIAL_URL} HTTP 403" in caplog.text
    assert "access_denied_page=True, support_reference=True" in caplog.text
    assert "private-value" not in caplog.text
    assert result.errors[0].as_record()["request_context"] == (
        "GET during opening page (document) access denied with support reference"
    )
    assert not transport.requested


@pytest.mark.parametrize("body_error", [True, False])
def test_first_refusal_survives_an_unreadable_body_or_a_200_default_zone(
    monkeypatch, caplog, body_error
):
    browser = PlaywrightElCorteInglesTransport()
    playwright = Mock()
    page = playwright.start().chromium.launch().new_context().new_page()
    response = page.goto.return_value
    response.status = 200
    response.body.return_value = _shipping("28224").encode()
    monkeypatch.setitem(
        sys.modules,
        "playwright.sync_api",
        SimpleNamespace(sync_playwright=lambda: playwright, Error=TimeoutError),
    )

    def refused(*args):
        for status in (403, 429):
            browser._observe_status(
                SimpleNamespace(
                    status=status,
                    url=f"{BASE_URL}/private-path?private=value",
                    request=SimpleNamespace(
                        resource_type="xhr", method="POST", redirected_from=None
                    ),
                )
            )
        if body_error:
            raise TimeoutError

    if body_error:
        response.body.side_effect = refused
    else:
        page.wait_for_timeout.side_effect = refused
    result = collect(ElCorteInglesAdapter(transport=browser, exact_delivery=True), "24001")
    assert result.status == "failed"
    assert len(result.raw) == int(not body_error)
    assert result.errors == (CrawlError(BASE_URL, "HTTP 403"),)
    phase = "opening page" if body_error else "page setup"
    assert result.errors[0].request_context == f"other first-party POST during {phase} (xhr)"
    assert caplog.messages == [f"ECI other first-party POST returned HTTP 403 during {phase} (xhr)"]
    page.goto.assert_called_once()
    page.locator.assert_not_called()
    page.evaluate.assert_not_called()
    browser.close()


@pytest.mark.parametrize(
    ("status", "method", "kind", "path", "redirected"),
    [
        (401, "POST", "fetch", "/gtgmetrics/gs/ccm/collect", False),
        (429, "POST", "fetch", "/gtgmetrics/gs/ccm/collect", False),
        (403, "POST", "document", "/gtgmetrics/gs/ccm/collect", False),
        (403, "POST", "xhr", "/gtgmetrics/gs/ccm/collect", False),
        (403, "GET", "fetch", "/gtgmetrics/gs/ccm/collect", False),
        (403, "POST", "fetch", "/gtgmetrics/gs/ccm/collect", True),
        (403, "POST", "fetch", "/gtgmetrics/gs/ccm/collect-more", False),
        (403, "POST", "xhr", "/api/food-firefly/retail-media/ads/products", False),
        (403, "GET", "xhr", "/api/food-firefly/retail-media/ads", False),
        (403, "POST", "xhr", "/api/food-firefly/delivery", False),
        (403, "GET", "xhr", "/api/food-firefly/set-delivery-cp/?private=example", False),
        (403, "POST", "fetch", "/supermercado/entrega", False),
    ],
)
def test_measurement_failure_never_hides_a_refusal(status, method, kind, path, redirected, caplog):
    browser = PlaywrightElCorteInglesTransport()
    browser._initial = RawResponse(INITIAL_URL, 200, _shipping("24001").encode())
    metric = SimpleNamespace(
        status=403,
        url=f"{BASE_URL}/gtgmetrics/gs/ccm/collect?private=example",
        request=SimpleNamespace(resource_type="fetch", method="POST", redirected_from=None),
    )
    browser._observe_status(metric)
    browser._observe_status(metric)
    browser._observe_status(
        SimpleNamespace(
            status=403,
            url=f"{BASE_URL}/api/food-firefly/retail-media/ads",
            request=SimpleNamespace(resource_type="xhr", method="POST", redirected_from=None),
        )
    )
    assert browser._denied is None
    assert caplog.messages == [
        "ECI measurement POST returned HTTP 403 during opening page",
        "ECI retail media POST returned HTTP 403 during opening page",
    ]
    browser._stage = "postcode confirmation"
    browser._observe_status(
        SimpleNamespace(
            status=status,
            url=f"{BASE_URL}{path}",
            request=SimpleNamespace(
                resource_type=kind, method=method, redirected_from=metric if redirected else None
            ),
        )
    )
    result = collect(ElCorteInglesAdapter(transport=browser, exact_delivery=True), "24001")
    known = path not in {"/supermercado/entrega", "/gtgmetrics/gs/ccm/collect-more"}
    location = f"{BASE_URL}{path.split('?')[0]}" if known else BASE_URL
    assert result.errors == (CrawlError(location, f"HTTP {status}"),)
    assert not result.products
    assert "private" not in caplog.text
    if "set-delivery-cp" in path:
        assert caplog.messages[-1] == (
            "ECI delivery postcode GET returned HTTP 403 during postcode confirmation (xhr)"
        )


@pytest.mark.parametrize("fault", [None, "form", "label", "field", "button"])
def test_standalone_postcode_widget_requires_unambiguous_controls(fault):
    widget, label, field, button, submit = (Mock() for _ in range(5))
    widget.evaluate.side_effect = [False, fault != "form"]
    widget.locator.side_effect = [label, field, button]
    label.count.return_value = 1
    label.inner_text.return_value = (
        "Contraseña" if fault == "label" else "Indícanos tu código postal"
    )
    field.count.return_value = 2 if fault == "field" else 1
    button.filter.return_value = submit
    submit.count.return_value = 0 if fault == "button" else 1
    expected = None if fault else (field, submit, True)
    assert _postcode_controls(widget) == expected


@pytest.mark.parametrize("panel", ["compact", "direct", "desktop"])
@pytest.mark.parametrize("fault", [None, "unsafe", "changed", "invalid", "refused"])
def test_postcode_form_is_checked_before_entering_a_value(monkeypatch, fault, panel, caplog):
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(Error=TimeoutError))
    browser = PlaywrightElCorteInglesTransport()
    page = browser._page = Mock(url=INITIAL_URL)
    heading, toggle, form, field, submit = (Mock() for _ in range(5))
    control = Mock()
    change = control.filter.return_value
    change.count.return_value = 1
    guest_control = Mock()
    guest = guest_control.filter.return_value
    guest.count.return_value = int(panel == "desktop")
    guest.evaluate.return_value = True
    dialog = Mock()
    options = dialog.filter.return_value
    if panel == "desktop":
        options.count.side_effect = [0, 1, 1]
    else:
        options.count.return_value = 0
    shipping = options.get_by_text.return_value
    shipping.count.return_value = 1
    shipping.locator.return_value.get_by_text.return_value.count.return_value = 0
    choose = shipping.locator.return_value.locator.return_value
    choose.count.return_value = 1
    choose.inner_text.return_value = "ELEGIR"
    controls = [] if panel == "direct" else [control]
    page.locator.side_effect = [heading, toggle, form, *controls, guest_control, dialog]
    toggle.get_attribute.side_effect = [
        "food-delivery-panel-v-0" if panel == "compact" else None,
        "false",
        "true",
    ]
    form.count.return_value = 0
    heading.inner_text.return_value = "Envío a 28224"
    for locator in (heading, toggle, field, submit, form.locator.return_value):
        locator.count.return_value = 1
    if panel == "desktop":
        toggle.count.return_value = 0
    reject = page.get_by_role.return_value
    reject.count.return_value = 1 if panel == "desktop" else 0
    reject.evaluate.return_value = True
    form.get_by_label.return_value.or_.return_value.or_.return_value = field
    form.get_by_role.return_value = submit
    form.evaluate.side_effect = [True, fault != "unsafe"]
    field.input_value.return_value = "2400" if fault == "changed" else "24001"
    field.evaluate.return_value = fault != "invalid"
    heading.all_inner_texts.return_value = ["Envío a 24001"]

    def observe_delivery(**_):
        browser._observe_status(
            SimpleNamespace(
                status=403 if fault == "refused" else 200,
                url=f"{BASE_URL}/api/food-firefly/set-delivery-cp/?test=24001&private=example",
                request=SimpleNamespace(resource_type="xhr", method="GET"),
            )
        )

    submit.click.side_effect = observe_delivery
    caplog.set_level("INFO")
    if fault == "refused":
        with pytest.raises(RuntimeError, match="HTTP 403"):
            browser.select_delivery("24001")
        # An optimistic label does not override a server refusal.
        assert "HTTP 403, exact query value=True, header=matched" in caplog.text
        page.evaluate.assert_not_called()
    else:
        assert browser.select_delivery("24001") is (fault is None)
    assert "private" not in caplog.text
    assert "24001" not in caplog.text
    assert reject.click.call_count == int(panel == "desktop")
    assert guest.click.call_count == int(panel == "desktop")
    assert choose.click.call_count == int(panel == "desktop")
    assert toggle.click.call_count == int(panel != "desktop")
    assert change.click.call_count == int(panel != "direct")
    if fault != "unsafe":
        field.fill.assert_called_once()
        assert field.fill.call_args.args == ("24001",)
    else:
        field.fill.assert_not_called()
    if fault in (None, "refused"):
        submit.click.assert_called_once()
    else:
        submit.click.assert_not_called()
    assert heading.filter.return_value.wait_for.call_count == int(fault is None)
    if fault is None:
        expected = heading.filter.call_args.kwargs["has_text"]
        assert expected.fullmatch("\n   Envío a24001\n  ")
        assert not expected.fullmatch("Envío a240010")
        assert not expected.fullmatch("Envío a28224, antes 24001")


@pytest.mark.parametrize(
    ("query", "expected"),
    [("test=24001", True), ("test=124001", False), ("24001=test", False), ("", False)],
)
def test_delivery_diagnostic_checks_whole_parameter_values(query, expected):
    browser = PlaywrightElCorteInglesTransport()
    browser._delivery_target = "24001"
    browser._observe_status(
        SimpleNamespace(
            status=200,
            url=f"{BASE_URL}/api/food-firefly/set-delivery-cp/?{query}",
            request=SimpleNamespace(resource_type="xhr", method="GET"),
        )
    )
    assert browser._delivery_result == (200, expected)


@pytest.mark.parametrize(
    ("landing", "sent", "accepted"),
    [
        (INITIAL_URL, "24001", True),
        (BASE_URL + "/supermercado/", "24001", True),
        (BASE_URL + "/supermercado/", "28224", False),
        (BASE_URL + "/supermercado/pedidos/", "24001", False),
        ("https://example.org/supermercado/", "24001", False),
    ],
)
def test_confirmed_guest_return_requires_exact_delivery_and_landing(
    monkeypatch, landing, sent, accepted
):
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(Error=TimeoutError))
    browser = PlaywrightElCorteInglesTransport()
    page = browser._page = Mock(url=INITIAL_URL)
    heading, submit = Mock(), Mock()
    heading.all_inner_texts.return_value = ["Envío a 24001"]

    def confirm(**_):
        page.url = landing
        browser._observe_status(
            SimpleNamespace(
                status=200,
                url=f"{BASE_URL}/api/food-firefly/set-delivery-cp/?test={sent}",
                request=SimpleNamespace(resource_type="xhr", method="GET"),
            )
        )

    submit.click.side_effect = confirm
    assert (
        browser._confirm_postcode(
            submit, heading, re.compile("Envío a 24001"), "24001", guest_widget=True
        )
        is accepted
    )
    submit.click.assert_called_once()
    page.goto.assert_not_called()


@pytest.mark.parametrize("status", [200, 403, 500])
def test_optimistic_header_waits_for_the_delivery_request(monkeypatch, status):
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(Error=TimeoutError))
    browser = PlaywrightElCorteInglesTransport()
    page = browser._page = Mock(url=INITIAL_URL)
    heading, submit = Mock(), Mock()
    heading.all_inner_texts.return_value = ["Envío a 24001"]
    expected = re.compile("Envío a 24001")
    request = SimpleNamespace(
        method="GET",
        resource_type="xhr",
        redirected_from=None,
        url=f"{BASE_URL}/api/food-firefly/set-delivery-cp/?x=24001",
    )

    def submit_once(**_):
        page.on.call_args.args[1](request)

    def respond(event, predicate, timeout):
        assert event == "response"
        assert timeout > 0
        response = SimpleNamespace(request=request, status=status, url=request.url)
        assert not predicate(SimpleNamespace(request=Mock()))
        assert predicate(response)
        browser._observe_status(response)

    submit.click.side_effect = submit_once
    page.wait_for_event.side_effect = respond
    if status == 403:
        with pytest.raises(RuntimeError, match="HTTP 403"):
            browser._confirm_postcode(submit, heading, expected, "24001")
    else:
        assert browser._confirm_postcode(submit, heading, expected, "24001") is (status == 200)
    page.wait_for_event.assert_called_once()
    page.remove_listener.assert_called_once_with("request", page.on.call_args.args[1])
    submit.click.assert_called_once()
    page.evaluate.assert_not_called()


@pytest.mark.parametrize("status", [401, 403, 429])
def test_denial_while_reading_controls_is_not_a_postcode_mismatch(monkeypatch, status, caplog):
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(Error=TimeoutError))
    browser = PlaywrightElCorteInglesTransport()
    browser._initial = RawResponse(INITIAL_URL, 200, _shipping("28224").encode())
    page = browser._page = Mock(url=INITIAL_URL)

    def disappear():
        browser._observe_status(
            SimpleNamespace(
                status=status,
                url=INITIAL_URL,
                request=SimpleNamespace(resource_type="fetch", method="GET", redirected_from=None),
            )
        )
        return 0

    page.locator.return_value.count.side_effect = disappear
    result = collect(ElCorteInglesAdapter(transport=browser, exact_delivery=True), "24001")
    assert result.errors == (CrawlError(INITIAL_URL, f"HTTP {status}"),)
    assert caplog.messages == [
        f"ECI initial listing GET returned HTTP {status} during delivery header (fetch)"
    ]
    page.evaluate.assert_not_called()
    page.locator.return_value.click.assert_not_called()


def test_live_listings_only_navigate_to_the_requested_section():
    browser = PlaywrightElCorteInglesTransport(delay_seconds=0)
    browser._initial = RawResponse(INITIAL_URL, 200, _shipping("24001").encode())
    page = browser._page = Mock(url=INITIAL_URL)
    with pytest.raises(ValueError, match="listing path"):
        browser.fetch_html("https://elsewhere.example/supermercado/frescos/")
    page.goto.assert_not_called()
    page.goto.return_value = SimpleNamespace(status=200, url=INITIAL_URL)
    with pytest.raises(RuntimeError, match="navigation"):
        browser.fetch_html("/supermercado/frescos/2/")
    page.goto.assert_called_once_with(
        f"{BASE_URL}/supermercado/frescos/2/", wait_until="domcontentloaded", timeout=60_000
    )


@pytest.mark.parametrize("failed", [False, True])
def test_denial_during_the_final_listing_withholds_all_prices(failed):
    browser = PlaywrightElCorteInglesTransport(delay_seconds=0)
    browser._initial = RawResponse(INITIAL_URL, 200, _shipping("24001").encode())
    page = browser._page = Mock(url=INITIAL_URL)

    def listing(url, **kwargs):
        if url.endswith("/lacteos/"):
            browser._denied = 429
            if failed:
                raise TimeoutError
        body = (_shipping("24001") + _nav("1", count=1) + REAL_CARD).encode()
        return SimpleNamespace(status=200, url=url, body=lambda: body)

    page.goto.side_effect = listing
    sections = (("frescos", "Frescos"), ("lacteos", "Lácteos"))
    result = collect(ElCorteInglesAdapter(transport=browser, sections=sections), "24001")
    assert result.errors == (CrawlError(BASE_URL, "HTTP 429"),)
    assert page.goto.call_count == 2
    page.evaluate.assert_not_called()
    assert not result.categories
    assert not result.products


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
    assert result.errors[0].request_context == "GET during catalog listing (document)"


def test_listing_denial_keeps_public_route_and_never_stores_reference_in_error():
    path = "/supermercado/frescos/"
    transport = FakeElCorteInglesTransport(
        {path: (403, "Access Denied. You don't have permission. Reference #private-value")},
        (200, _shipping("28224")),
    )
    result = collect(ElCorteInglesAdapter(transport=transport), "24001")
    assert transport.requested == [path]
    assert result.errors[0].as_record() == {
        "url": path,
        "error": "HTTP 403",
        "request_context": (
            "GET during catalog listing (document) access denied with support reference"
        ),
    }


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
    labels = [_shipping("28001" if i == mismatch else "24001") for i in range(3)]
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
    assert _shipping("28001").encode() in result.raw[-1].body
    assert result.errors == (
        CrawlError(result.raw[-1].url, "Delivery postcode 28001 differs from zone 24001"),
    )


@pytest.mark.parametrize("gap", [" ", "&nbsp;", "&#160;", "&#xA0;"])
def test_delivery_label_matches_the_zone_despite_other_postcodes_in_json(gap):
    bread = _card("B7001", "pan-de-barra", "pan de barra 250 g", "1,05 €", "ud")
    label = _shipping("24001").replace("Envío a", f"Env&iacute;o{gap}a")
    label += '<script type="application/json">{"zip":"28224"}</script>'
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
    assert result.status == "failed"
    assert not result.products
    assert not result.categories
    assert not result.complete
    assert len(result.raw) == 3
    assert result.errors[0].error.startswith(reason)


@pytest.mark.parametrize("badge", ["", "(0)", "(.)", "(1.2)"])
def test_a_page_count_alone_cannot_mark_the_catalog_complete(badge):
    body = _shipping("24001") + f'<div data-lr-plp-total-pages="1"><p>{badge}</p></div>'
    transport = FakeElCorteInglesTransport({"/supermercado/frescos/": (200, body + REAL_CARD)})
    adapter = ElCorteInglesAdapter(transport=transport, sections=(("frescos", "Frescos"),))
    result = collect(adapter, "24001")
    assert result.status == "failed"
    assert not result.products
    assert not result.complete
    assert "Missing or inconsistent" in result.errors[0].error


def test_leon_section_can_exceed_the_old_160_page_limit():
    path = "/supermercado/alimentacion-general/"
    items = 4210
    pages = {
        (path if n == 1 else f"{path}{n}/"): (
            200,
            _shipping("24001")
            + _nav("176", count=items)
            + "".join(
                _card(f"B{i}", "pan", "Pan", "1 €", "ud")
                for i in range((n - 1) * 24, min(n * 24, items))
            ),
        )
        for n in range(1, 177)
    }
    transport = FakeElCorteInglesTransport(pages, (200, _shipping("24001")))
    adapter = ElCorteInglesAdapter(
        transport=transport, sections=(("alimentacion-general", "Alimentación General"),)
    )
    result = collect(adapter, "24001")
    assert result.complete
    assert not result.errors
    assert len(result.products) == items
    assert transport.requested == list(pages)


@pytest.mark.parametrize("same_page", [True, False])
def test_conflicting_prices_withhold_the_catalog_even_for_featured_cards(same_page):
    first, second = "/supermercado/frescos/", "/supermercado/bebes/"
    card = _card("B7", "papilla", "Papilla", "2,00 €", "100 g")
    other = card.replace("2,00 €", "2,30 €")
    header = _shipping("24001") + _nav("1")
    transport = FakeElCorteInglesTransport(
        {first: (200, header + card + (other if same_page else "")), second: (200, header + other)}
    )
    adapter = ElCorteInglesAdapter(
        transport=transport, delay=0, sections=(("frescos", "Fresh"), ("bebes", "Baby"))
    )
    result = collect(adapter, "24001")
    path = first if same_page else second
    assert result.errors == (CrawlError(path, "Conflicting prices for B7"),)
    assert not result.complete
    assert not result.products
    assert not result.categories


def test_repeated_card_in_another_section_contributes_its_photo_only():
    card = _card("B7", "papilla", "Papilla", "2,00 €", "100 g")
    header = _shipping("24001") + _nav("1")
    photo = "https://cdn.example.com/B7.jpg"
    transport = FakeElCorteInglesTransport(
        {
            "/supermercado/frescos/": (200, header + card.replace(photo, "")),
            "/supermercado/bebes/": (200, header + card),
        }
    )
    adapter = ElCorteInglesAdapter(
        transport=transport, delay=0, sections=(("frescos", "Fresh"), ("bebes", "Baby"))
    )
    result = collect(adapter, "24001")
    assert result.complete
    (item,) = result.products
    assert (item.category_code, item.image_url) == ("frescos/general", photo)


def test_truncated_section_is_not_a_complete_catalog():
    path = "/supermercado/frescos/"
    transport = FakeElCorteInglesTransport(
        {path: (200, _shipping("24001") + _nav("2") + REAL_CARD)}
    )
    adapter = ElCorteInglesAdapter(
        transport=transport, max_pages=1, sections=(("frescos", "Fresh"),)
    )
    result = collect(adapter, "24001")
    assert result.status == "failed"
    assert not result.products
    assert not result.categories
    assert not result.complete
    assert result.errors == (CrawlError(path, "Page limit reached after 1 of 2"),)


@pytest.mark.parametrize(
    "extra",
    [
        '<div class="food-promotional-actions__content__title">'
        "25% de descuento por compras superiores a 25€ en bombones</div>",
        '<div class="food-prices__measurement-unit">25 € / Kg</div>',
        '<div class="food-prices__price--original">25 €</div>',
    ],
)
def test_missing_selling_price_cannot_borrow_a_later_amount(extra):
    card = REAL_CARD.replace("8,45 &euro;", " € / Kg") + extra
    assert parse_eci_products(card, category_code="test") == []


def test_only_the_card_with_a_sold_out_status_is_unavailable():
    status = (
        '<div class="extra food-product-preview-responsive__status_flow muted">'
        "<span>Agotado&nbsp;temporalmente</span></div>"
    )
    sold_out = REAL_CARD.replace('<div class="food-prices">', status + '<div class="food-prices">')
    other = SIZELESS_CARD.replace("paquete", "paquete <span>Agotado temporalmente</span>")
    first, second = parse_eci_products(sold_out + other, category_code="frescos/general")
    assert first.price == Decimal("8.45")
    assert not first.price_is_current
    assert second.price_is_current
    before_image = REAL_CARD.replace("  <div", status + "  <div", 1)
    second, first = parse_eci_products(other + before_image, category_code="frescos/general")
    assert second.price_is_current
    assert not first.price_is_current
    for cards in (sold_out + REAL_CARD, REAL_CARD + sold_out):
        (merged,) = parse_eci_products(cards, category_code="frescos/general")
        assert not merged.price_is_current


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
    assert result.status == "failed"
    assert not result.products
    assert not result.categories
    assert failing_transport.requested == ["/supermercado/frescos/", "/supermercado/bebes/"]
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


@pytest.mark.parametrize("source", ["24001", "28224"])
@pytest.mark.parametrize("last", ["24001", "28224", "28001", None])
def test_one_consistent_online_catalog_without_postcode_submission(source, last):
    path = "/supermercado/frescos/"
    transport = FakeElCorteInglesTransport(
        {
            path: (200, _shipping(source) + _nav("2", count=2) + REAL_CARD),
            path + "2/": (
                200,
                (_shipping(last) if last else "")
                + _nav("2", count=2)
                + _card("B2", "pan", "Pan", "1 €", "ud"),
            ),
        },
        (200, _shipping(source)),
    )
    result = collect(
        ElCorteInglesAdapter(transport=transport, sections=(("frescos", "Frescos"),)), "24001"
    )
    assert not transport.selections
    assert result.complete == (source == last)
    assert len(result.products) == (2 if source == last else 0)
    assert _shipping(source).encode() in result.raw[1].body
