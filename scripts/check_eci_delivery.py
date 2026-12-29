"""Replay the ECI guest delivery dialog in the worker's Chromium, entirely offline.

Run inside a worker image with networking disabled. Every page and XHR response is
synthetic. The real adapter must distinguish ad failures from a failed delivery.
"""

import logging

from playwright.sync_api import Browser, Route, sync_playwright

from smart_basket.ingestion.base import CrawlError, RawResponse, collect
from smart_basket.ingestion.elcorteingles import (
    BASE_URL,
    INITIAL_URL,
    ElCorteInglesAdapter,
    PlaywrightElCorteInglesTransport,
)

PAGE = """
<!doctype html><meta charset="utf-8">
<div class="food-delivery">
  <div class="food-delivery__header">
    <div class="food-delivery__header__wrapper__title">
      <span>Envío a</span><span id="current">28224</span>
    </div>
    <button data-fs-identifier="header.delivery.change"
            onclick="guest.hidden=false">Cambiar entrega</button>
    <button onclick="wrong()">Ver horarios</button>
  </div>
</div>
<div class="food-identify-user-modal__content" id="guest" hidden>
  <button onclick="wrong()">Accede o regístrate</button>
  <button class="food-identify-user-modal__content-link"
          onclick="guest.hidden=true;method.hidden=false">Continuar sin identificarme</button>
</div>
<div class="modal-dialog__content" id="method" hidden>
  <h2>Elige forma de entrega</h2>
  <section><span>RECOGIDA</span>
    <button class="select-delivery-type-modal__select-button" onclick="wrong()">ELEGIR</button>
  </section>
  <section><span>ENVÍO</span>
    <button class="select-delivery-type-modal__select-button"
            onclick="method.hidden=true;postcode.hidden=false">ELEGIR</button>
  </section>
</div>
<div class="modal-dialog__content" id="postcode" hidden>
  <h2>Entrega planificada</h2>
  <div class="set-postal-code-modal__content">
    <label class="set-postal-code-modal__content__input__label">Indícanos tu código postal</label>
    <input class="set-postal-code-modal__content__input__input" type="text" id="code">
    <button class="set-postal-code-modal__content__input__button"
            onclick="submitCode()">ENVIAR</button>
  </div>
</div>
<script>
  function wrong() { throw Error('Unexpected control'); }
  function xhr(method, path, callback) {
    const request = new XMLHttpRequest();
    request.open(method, path);
    request.onload = () => { if (request.status === 200) callback(request.responseText); };
    request.send();
  }
  function submitCode() {
    xhr('GET', '/api/food-firefly/set-delivery-cp/?test=' + code.value,
        value => { current.textContent = value; });
  }
  fetch('/gtgmetrics/gs/ccm/collect', {method:'POST'});
  xhr('POST', '/api/food-firefly/retail-media/ads');
</script>
"""

LISTING = """
<span>Envío a</span><span>{zone}</span>
<div data-lr-plp-total-pages="1"><p>( 1 )</p></div>
<div class="food-product-preview-responsive__image_block"></div>
<div class="food-prices"><div class="food-prices__price">1,39 €</div></div>
<a class="food-product-preview-responsive__description"
   href="/supermercado/B77777-leche/">Leche 1 l</a>
<span class="food-product-preview-responsive__sale_type">1 l</span>
"""
ADS = {"/gtgmetrics/gs/ccm/collect", "/api/food-firefly/retail-media/ads"}
DELIVERY = "/api/food-firefly/set-delivery-cp/?test=24001"
SECTION = "/supermercado/frescos/"


def check(
    browser: Browser,
    status: int,
    zone: str,
    *,
    optimistic: bool = False,
    home: bool = False,
    wrong_query: bool = False,
) -> None:
    delivery = DELIVERY.replace("24001", "28224") if wrong_query else DELIVERY
    landing = "/supermercado/"
    calls: list[str] = []
    errors: list[str] = []

    def respond(route: Route) -> None:
        request = route.request
        path = request.url.removeprefix(BASE_URL)
        calls.append(path)
        if request.url == INITIAL_URL:
            body = PAGE
            if home:
                body = body.replace(
                    "current.textContent = value;", "location.href = '/supermercado/';"
                )
            if wrong_query:
                body = body.replace("+ code.value,", "+ '28224',")
            if optimistic:
                body = body.replace(
                    "function submitCode() {",
                    "function submitCode() {current.textContent = code.value; "
                    "setTimeout(sendCode, 250);} function sendCode() {",
                )
            route.fulfill(content_type="text/html; charset=utf-8", body=body)
        elif path in ADS and request.method == "POST":
            route.fulfill(status=403)
        elif path == landing and home:
            route.fulfill(
                content_type="text/html; charset=utf-8",
                body=PAGE.split("<script>")[0].replace("28224", "24001"),
            )
        elif path == delivery and request.method == "GET":
            route.fulfill(status=status, body="24001" if status == 200 else "Access Denied")
        elif path == SECTION:
            route.fulfill(body=LISTING.format(zone=zone), content_type="text/html; charset=utf-8")
        else:
            errors.append("Unexpected request")
            route.abort()

    context = browser.new_context(locale="es-ES", service_workers="block")
    context.route("**/*", respond)
    transport = PlaywrightElCorteInglesTransport(delay_seconds=0)
    adapter = ElCorteInglesAdapter(exact_delivery=True, transport=transport, sections=(("frescos", "Frescos"),))
    try:
        transport._context = context
        page = transport._page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("response", transport._observe_status)
        response = page.goto(INITIAL_URL)
        assert response is not None
        transport._initial = RawResponse(INITIAL_URL, response.status, response.body())
        result = collect(adapter, "24001")
        assert not errors, errors
        assert transport._delivery_result == (status, not wrong_query)
        assert set(calls[1:3]) == ADS, calls
        assert calls.count(delivery) == 1, calls
        accepted = status == 200 and not wrong_query
        assert calls[3:] == [delivery] + ([landing] if home else []) + (
            [SECTION] if accepted else []
        ), calls
        verified = accepted and zone == "24001"
        assert result.complete == verified, result.errors
        assert len(result.products) == int(verified), result.errors
        if status != 200:
            path = BASE_URL + DELIVERY.partition("?")[0]
            reason = f"HTTP {status}" if status == 403 else f"Delivery service HTTP {status}"
            assert result.errors == (CrawlError(path, reason),), result.errors
        print(
            f"OK: delivery HTTP {status}, listings {calls.count(SECTION)}, "
            f"prices {len(result.products)}"
        )
    finally:
        adapter.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch(headless=True)
        try:
            check(chromium, 403, "28224")
            check(chromium, 403, "28224", optimistic=True)
            check(chromium, 503, "28224", optimistic=True)
            check(chromium, 200, "24001", optimistic=True)
            check(chromium, 200, "28224")
            check(chromium, 200, "24001")
            check(chromium, 200, "24001", home=True)
            check(chromium, 200, "24001", wrong_query=True)
        finally:
            chromium.close()
