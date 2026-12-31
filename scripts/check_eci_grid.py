"""Replay a scrolling supermarket and denial cases in Chromium without network access.

Run inside the worker with networking disabled. No store credentials, stored profile
or ECI pages are used. Synthetic sections have four products divided over three
scrolls, including a refresh at the current storefront address.
"""

from __future__ import annotations

import json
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
            setTimeout(() => link.href = link.href.replace('B'+(offset+77)+'-', 'B'+(offset+3)+'-'), 95);
        } else add(n);
        if (issue === 'overflow' && n === 4) add(77);
        if (issue === 'busy' && n === 3) setTimeout(() => busy = false, 350);
        else busy = false;
    }, 60);
});
</script>"""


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
        if issue == "denied" and route.request.resource_type == "fetch":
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
    grid = GridTransport(delay_seconds=0.1)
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
        if issue in {"", "late", "busy"}:
            assert result.complete, result.errors
            assert {p.sku for p in result.products} == {
                f"B{10 * j + i}" for j in range(len(SECTIONS)) for i in range(1, 5)
            }
            assert sum(p.price_is_current for p in result.products) == 33
            assert len(requests) == len(set(requests)) == (11 if issue == "busy" else 22)
            assert all(p.url.startswith(BASE_URL) and "?" not in p.url for p in result.products)
            assert all(json.loads(r.body)["zone"] == "28224" for r in result.raw[1:])
        else:
            assert result.status == "failed" and not result.products and not result.categories, (
                issue,
                requests,
            )
            [error] = result.errors
            if issue == "overflow":
                assert "exceeds" in error.error, error
            elif issue == "gap":
                assert "overlapping" in error.error, error
            else:
                assert error.error == "HTTP 403" and "omitted" not in repr(error)
                if issue == "menu":
                    assert "support reference" in error.request_context
                    assert "#test" not in repr(error)
                assert (
                    "section menu" if issue == "menu" else "grid scroll"
                ) in error.request_context
            assert len(requests) == (3 if issue == "menu" else 2), requests
        print("OK", issue or "complete", len(requests), len(result.products), flush=True)
    finally:
        adapter.close()


if __name__ == "__main__":
    eci_grid._SETTLE_MS = 150
    eci_grid._REPOSITION_MS = 450
    eci_grid._WAIT = 3500
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for case in ("", "denied", "menu", "gap", "overflow", "late", "busy"):
            check(browser, case)
        browser.close()
