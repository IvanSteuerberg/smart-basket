"""Replay a scrolling supermarket and denial cases in Chromium without network access.

Run inside the worker with networking disabled. No store credentials, stored profile
or ECI pages are used. Synthetic sections have four products divided over three
scrolls, including a refresh at the current storefront address.
"""

from __future__ import annotations

import json
from decimal import Decimal
from urllib.parse import urlsplit

from playwright.sync_api import Browser, Route, sync_playwright

from smart_basket.ingestion import eci_grid
from smart_basket.ingestion.base import RawResponse, collect
from smart_basket.ingestion.eci_grid import EciGridAdapter, GridTransport
from smart_basket.ingestion.elcorteingles import BASE_URL, DEFAULT_SECTIONS, INITIAL_URL

SECTIONS = dict(DEFAULT_SECTIONS)
MENU = (
    '<ul class="food-supersections__sections">'
    + "".join(
        f'<li><a href="/supermercado/{slug}/">{title}</a></li>' for slug, title in DEFAULT_SECTIONS
    )
    + "</ul>"
)

PAGE = """<!doctype html><meta charset="UTF-8">
<style>li.card {height: 1200px;}</style>
<div class="food-delivery__header__wrapper__title"><span>Envío a</span><span>28224</span></div>
_MENU_
<div><h1>_TITLE_</h1></div><div hidden><h1>_TITLE_</h1></div>
<div data-lr-plp-total-pages="3"><p>(4)</p></div>
<ul class="food-plp-main-content-grid"></ul>
<aside>
 <a class="food-product-preview-responsive__description" href="/supermercado/B99-te/">Té</a>
</aside>
<script>
const grid = document.querySelector('.food-plp-main-content-grid');
const slug = location.pathname.split('/')[2];
const offset = _OFFSET_;
const issue = "_ISSUE_";
const heading = document.querySelector('.food-delivery__header__wrapper__title');
if (issue === 'missing') heading.remove();
if (issue === 'ambiguous') heading.after(heading.cloneNode(true));
if (issue === 'responsive' && slug === 'frescos') {
    const duplicate = heading.cloneNode(true);
    duplicate.hidden = true;
    heading.after(duplicate);
    document.querySelector('[hidden] h1').textContent = 'Previous section';
}
if (issue === 'pending' && slug === 'alimentacion-general') {
    heading.remove();
    setTimeout(() => document.body.prepend(heading), 380);
}
function add(i) {
    const cell = document.createElement('li');
    cell.className = "card";
    cell.innerHTML = '<div class="food-prices">1,85 €</div>' +
        '<div class="food-prices__measurement-unit">( 0,19 € / 100ml )</div>' +
        '<span class="food-product-preview-responsive__sale_type">Botella | 1 l</span>' +
        '<a class="food-product-preview-responsive__description" href="/supermercado/B' +
        (offset+i) + '-lejia/?extra=test">Lejía</a>' +
        (i === 4 ? '<span class="food-product-preview-responsive__status_flow">' +
            'Agotado temporalmente</span>' : '<button>Añadir</button>');
    if (issue === 'responsive') {
        cell.insertAdjacentHTML('afterbegin',
            '<div class="food-prices" hidden>9,99 €</div>' +
            '<span class="food-product-preview-responsive__sale_type" hidden>50 l</span>' +
            '<div class="food-prices__measurement-unit" hidden>0,20 € / Litro</div>');
        if (i === 4) {
            cell.innerHTML += '<button hidden>Añadir</button>';
        } else {
            const button = cell.querySelector('button');
            button.innerHTML = '<span aria-hidden="true">Añadir</span>';
            button.style.opacity = '0';
            button.onmouseenter = () => button.style.opacity = '1';
            cell.insertAdjacentHTML('beforeend',
                '<span class="food-product-preview-responsive__status_flow" ' +
                'style="visibility:hidden">Agotado temporalmente</span>');
        }
    }
    if (issue === 'ambiguous-price' && i === 1) {
        cell.insertAdjacentHTML('afterbegin', '<div class="food-prices">9,99 €</div>');
    }
    if (issue === 'concealed' && i === 4) {
        cell.querySelector('span.food-product-preview-responsive__status_flow').remove();
        cell.innerHTML += '<button style="display:none">Añadir</button>' +
            '<div aria-hidden="true"><button>Añadir</button></div>';
    }
    grid.append(cell);
}
let n = location.pathname.endsWith('/2/') ? 3 : 2;
if (n === 2) {add(1);add(2);} else {add(issue==='gap' ? 77 : 3);}
let busy = false;
addEventListener('scroll', () => {
    if (busy || n === 4 || grid.lastElementChild.getBoundingClientRect().top > innerHeight)
        return;
    busy = true;
    if (issue === 'denied') {
        fetch('/supermercado/' + slug + '/2/?omitted=yes');
        return;
    }
    if (issue === 'denied-xhr') {
        const request = new XMLHttpRequest();
        request.open('GET', '/supermercado/' + slug + '/2/?omitted=yes');
        request.send();
        return;
    }
    setTimeout(() => {
        n++;
        const publish = () => history.replaceState(
            null, '', '/supermercado/' + slug + '/' + (n-1) + '/'
        );
        if (issue === 'late') setTimeout(publish, 70);
        else publish();
        if (issue === 'late' && n === 3) {
            add(77);
            const link = grid.lastElementChild.querySelector('a');
            setTimeout(() => {
                link.href = link.href.replace('B'+(offset+77)+'-', 'B'+(offset+3)+'-');
            }, 95);
        } else add(n);
        if (issue === 'cookies' && slug === 'alimentacion-general' && n === 4) {
            const banner = document.createElement('div');
            banner.style = 'position:fixed;inset:0;z-index:99;background:white';
            banner.innerHTML = '<button>Aceptar todas</button><button>Configurar cookies</button>' +
                '<button>Rechazar todas</button>';
            banner.lastElementChild.onclick = () => banner.remove();
            document.body.appendChild(banner);
        }
        if (issue === 'overflow' && n === 4) add(77);
        if (issue === 'busy' && n === 3) setTimeout(() => busy = false, 350);
        else busy = false;
    }, 60);
});
</script>"""


class PendingMenu(GridTransport):
    """Reproduce a refusal while Playwright waits for a menu link to be clickable."""

    def decline_optional_cookies(self, *, listing_url: str = INITIAL_URL) -> bool:
        ready = super().decline_optional_cookies(listing_url=listing_url)
        if listing_url.endswith("/alimentacion-general/3/"):
            self._page.evaluate("""() => {
                const layer = document.createElement('div');
                layer.style = 'position:fixed;inset:0;z-index:90;background:white';
                document.body.appendChild(layer);
                setTimeout(() => fetch(location.pathname + '?omitted=yes'), 250);
                setTimeout(() => layer.remove(), 850);
            }""")
        return ready


def check(browser: Browser, issue: str) -> None:
    context = browser.new_context(offline=True, locale="es-ES", service_workers="block")
    eci_grid._WINDOW = 100 if issue == "busy" else 3
    requests = []
    errors = []

    def respond(route: Route) -> None:
        url = urlsplit(route.request.url)
        path = url.path
        parts = path.split("/")
        if (
            url.netloc != "www.elcorteingles.es"
            or len(parts) < 4
            or parts[1] != "supermercado"
            or parts[2] not in SECTIONS
        ):
            errors.append("Unexpected request")
            route.abort()
            return
        slug = parts[2]
        requests.append(path)
        if issue == "denied-xhr" and route.request.resource_type == "xhr":
            route.fulfill(
                status=403,
                content_type="text/html; charset=utf-8",
                headers={"Retry-After": "123456"},
                body="Access Denied. You don't have permission. Reference #test",
            )
        elif issue in {"denied", "pending-menu"} and route.request.resource_type == "fetch":
            route.fulfill(status=403, body="Access Denied")
        elif issue == "menu" and slug == "frescos":
            route.fulfill(
                status=403,
                content_type="text/html",
                body="Access Denied. You don't have permission. Reference #test",
            )
        else:
            body = (
                PAGE.replace("_TITLE_", SECTIONS[slug])
                .replace("_MENU_", MENU)
                .replace("_OFFSET_", str(10 * list(SECTIONS).index(slug)))
                .replace("_ISSUE_", issue)
            )
            route.fulfill(content_type="text/html; charset=utf-8", body=body)

    context.route("**/*", respond)
    factory = PendingMenu if issue == "pending-menu" else GridTransport
    grid = factory(delay_seconds=0.1)
    adapter = EciGridAdapter(transport=grid)
    try:
        grid._context = context
        page = grid._page = context.new_page()
        page.on("pageerror", lambda _: errors.append("page error"))
        page.on("response", grid._observe_status)
        response = page.goto(INITIAL_URL, wait_until="domcontentloaded")

        grid._initial = RawResponse(INITIAL_URL, response.status, response.body())
        result = collect(adapter, "24001")
        assert not errors, errors
        if issue in {"", "late", "busy", "cookies", "pending", "responsive"}:
            assert result.complete, result.errors
            assert {p.sku for p in result.products} == {
                f"B{10 * j + i}" for j in range(len(SECTIONS)) for i in range(1, 5)
            }
            assert sum(p.price_is_current for p in result.products) == 33
            assert all(p.price == Decimal("1.85") for p in result.products)
            assert all(
                row[2:5] == ["Botella | 1 l", "1,85 €", "0,19 € / 100ml"]
                for raw in result.raw[1:]
                for row in json.loads(raw.body)["rows"]
            )
            assert len(requests) == len(set(requests)) == (11 if issue == "busy" else 22)
            assert all(p.url.startswith(BASE_URL) and "?" not in p.url for p in result.products)
            assert all(json.loads(r.body)["zone"] == "28224" for r in result.raw[1:])
        else:
            assert result.status == "failed", (issue, requests)
            assert not result.products
            assert not result.categories
            [error] = result.errors
            if issue == "overflow":
                assert "exceeds" in error.error, error
            elif issue == "gap":
                assert "overlapping" in error.error, error
            elif issue in {"concealed", "ambiguous-price"}:
                assert "explicit stock" in error.error
            elif issue in {"missing", "ambiguous"}:
                assert error.error == "Unverified delivery postcode in ECI grid"
            else:
                assert error.error == "HTTP 403"
                assert "omitted" not in repr(error)
                if issue == "menu":
                    assert "support reference" in error.request_context
                    assert "#test" not in repr(error)
                if issue == "pending-menu":
                    assert not any("/frescos/" in path for path in requests), requests
                if issue == "denied-xhr":
                    assert "(xhr) response=html retry-after present" in error.request_context
                    assert "123456" not in repr(error)
                    assert "#test" not in repr(error)
                    assert error.url == INITIAL_URL + "2/"
                    assert len(result.raw) == 2
                stage = "grid scroll" if issue in {"denied", "denied-xhr"} else "section menu"
                assert stage in error.request_context
            expected = {
                "menu": 3,
                "missing": 1,
                "ambiguous": 1,
                "ambiguous-price": 1,
                "pending-menu": 3,
            }
            assert len(requests) == expected.get(issue, 2), requests
        print("OK", issue or "complete", len(requests), len(result.products), flush=True)
    finally:
        adapter.close()


if __name__ == "__main__":
    eci_grid._SETTLE_MS = 150
    eci_grid._REPOSITION_MS = 450
    eci_grid._WAIT = 3500
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        cases = ("", "denied", "menu", "gap", "overflow", "late", "busy")
        cases += ("cookies", "pending", "missing", "ambiguous", "responsive", "concealed")
        cases += ("ambiguous-price", "pending-menu", "denied-xhr")
        for case in cases:
            check(browser, case)
        browser.close()
