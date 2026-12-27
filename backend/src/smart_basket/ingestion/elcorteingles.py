"""El Corte Inglés adapter: Supermercado HTML catalog via same-origin browser fetch (decision 0006).

The supermarket sits behind Akamai bot protection, so `PlaywrightElCorteInglesTransport` opens
one Chromium session on a real listing (so the Akamai cookies initialize) and replays
same-origin `fetch()` calls for each L1 section page (`/supermercado/<l1>/`, `/2/`, ...).
Parsers are pure and tested on synthetic HTML (NFR-07); prices and quantities stay `Decimal`
(decision 0016).
"""

from __future__ import annotations

import contextlib
import html as hmod
import os
import re
import sys
import time
from collections.abc import Iterator
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Protocol

from smart_basket.ingestion.base import (
    CategoryObservation,
    CrawlError,
    Observation,
    OfferObservation,
    ProductObservation,
    RawResponse,
)
from smart_basket.ingestion.sizes import LOOSE_PACKAGING, checked_by_unit_price, read_size

BASE_URL = "https://www.elcorteingles.es"
STORE_PREFIX = "/supermercado"
INITIAL_URL = f"{BASE_URL}{STORE_PREFIX}/alimentacion-general/"
PRICE_STEP = Decimal("0.01")
PER_UNIT_STEP = Decimal("0.0001")

#: Level 1 supermarket sections; slugs as they appear in `/supermercado/<slug>/`.
DEFAULT_SECTIONS: tuple[tuple[str, str], ...] = (
    ("frescos", "Frescos"),
    ("alimentacion-general", "Alimentación General"),
    ("desayunos-dulces-y-pan", "Desayunos, dulces y pan"),
    ("lacteos", "Lácteos"),
    ("congelados", "Congelados"),
    ("nutricion-y-bienestar", "Nutrición y bienestar"),
    ("bebidas", "Bebidas"),
    ("bebes", "Bebés"),
    ("cuidado-personal-y-belleza", "Cuidado personal y belleza"),
    ("drogueria-y-limpieza", "Droguería y limpieza"),
    ("mascotas", "Mascotas"),
)

_FETCH_TEXT_JS = """
async (u) => {
  const r = await fetch(u, { signal: AbortSignal.timeout(30000) });
  return [r.status, await r.text()];
}
"""

_TOTAL_PAGES_RE = re.compile(r'data-lr-plp-total-pages="(\d+)"')
_DELIVERY_RE = re.compile(
    # Shipping markup in a comment or client template is not a displayed selection.
    r"<!--.*?(?:-->|\Z)|<(?P<block>script|style|template)\b.*?(?:</(?P=block)\s*>|\Z)"
    r"|<span\b[^>]*>\s*Envío\s+a\s*</span>\s*<span\b[^>]*>\s*(?P<zip>[0-9]{5})\s*</span>",
    re.IGNORECASE | re.DOTALL,
)
_ITEM_SPLIT_RE = re.compile(
    r'(?=<div[^>]*class="[^"]*\bfood-product-preview-responsive__image_block\b)', re.IGNORECASE
)
_LINK_RE = re.compile(
    r'<a[^>]*class="[^"]*food-product-preview-responsive__description[^"]*"[^>]*'
    r'href="([^"]+)"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_TO_PDP_RE = re.compile(r'data-lr-plp-to-pdp="([^"]+)"')
_URL_SKU_RE = re.compile(r"/supermercado/([A-Za-z0-9]+)-")
_BV_ID_RE = re.compile(r'data-bv-product-id="([^"_]+)')
_PRODUCT_ID_RE = re.compile(r'data-product-id="([^"]+)"')
_EURO = r"(?:€|&euro;)"
_PRICE_RE = re.compile(
    r'<div[^>]*class="[^"]*food-prices__(?:offer|price(?!\s*--original)(?:--sale)?)\b[^"]*"[^>]*>'
    rf"\s*([0-9]+(?:[.,][0-9]{{1,2}})?)\s*{_EURO}"
)
# `"2,29 € / Kg"` as the price itself, with no brackets: the product is weighed at the counter.
_LOOSE_PRICE_RE = re.compile(_PRICE_RE.pattern + r"\s*/\s*Kg\b", re.IGNORECASE)
# `"( 59,88 € / Kg )"`: what the shop says the kilogram or the litre of the package costs.
_UNIT_PRICE_RE = re.compile(
    r'<div[^>]*class="[^"]*food-prices__measurement-unit"[^>]*>\s*(?:<span[^>]*>[^<]*</span>)?'
    rf"\s*([0-9]+(?:[.,][0-9]{{1,2}})?)\s*{_EURO}\s*/\s*(Kg|Litro|L)\b",
    re.IGNORECASE,
)
_PRICE_FALLBACK_RE = re.compile(
    rf'<div[^>]*class="[^"]*food-prices\b[^"]*"[^>]*>.*?([0-9]+(?:[.,][0-9]{{1,2}})?)\s*{_EURO}',
    re.IGNORECASE | re.DOTALL,
)
# The sale type wraps its separator in a nested `<span class="lighter-gray">|</span>`,
# so the capture must cross one nested span before the outer closing tag.
_SALE_TYPE_RE = re.compile(
    r'<span[^>]*class="[^"]*food-product-preview-responsive__sale_type[^"]*"[^>]*>'
    r"((?:<span[^>]*>[^<]*</span>|(?!</span>).)*?)</span>",
    re.IGNORECASE | re.DOTALL,
)
_IMG_RE = re.compile(
    r'<div[^>]*class="[^"]*food-product-preview-responsive__image[^"]*"[^>]*>\s*'
    r'<img[^>]*src="([^"]+)"',
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")
_ORIGINAL_PRICE_RE = re.compile(
    r'<div[^>]*class="[^"]*food-prices__price--original\b[^"]*"[^>]*>'
    rf"\s*([0-9]+(?:[.,][0-9]{{1,2}})?)\s*{_EURO}",
    re.IGNORECASE,
)
_PROMO_TITLE_RE = re.compile(
    r'<p[^>]*class="[^"]*food-promotional-actions__content__title[^"]*"[^>]*>(.*?)</p>',
    re.IGNORECASE | re.DOTALL,
)
_AMOUNT = r"(\d+(?:[.,]\d{1,2})?)"
_NTH_UNIT_RE = re.compile(rf"^Comprando (\d+), la (\d+)\s*ª unidad sale a {_AMOUNT}", re.I)
_EACH_UNIT_RE = re.compile(rf"^Comprando (\d+), la unidad sale a {_AMOUNT}", re.I)
_GROUP_PRICE_RE = re.compile(rf"^Lleva (\d+) unidades por {_AMOUNT}", re.I)
_PERCENT_OFF_RE = re.compile(r"^(\d{1,2})\s*% de descuento$", re.I)


class ElCorteInglesTransport(Protocol):
    """Injectable transport for El Corte Inglés; unit tests use a fake."""

    def open_listing(self) -> RawResponse: ...

    def fetch_html(self, path_and_query: str) -> tuple[int, bytes]: ...

    def close(self) -> None: ...


class PlaywrightElCorteInglesTransport:
    """Replays same-origin HTML fetches inside one Chromium session."""

    def __init__(self, *, delay_seconds: float = 0.4, headless: bool | None = None) -> None:
        self._delay_seconds = delay_seconds
        self._headless = headless
        self._playwright: Any = None
        self._browser: Any = None
        self._page: Any = None
        self._initial: RawResponse | None = None
        self._requests = 0

    def _headless_flag(self) -> bool:
        if self._headless is not None:
            return self._headless
        return not (os.environ.get("DISPLAY") or sys.platform == "win32")

    def open_listing(self) -> RawResponse:
        if self._initial is not None:
            return self._initial
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(headless=self._headless_flag())
            context = self._browser.new_context(locale="es-ES")
            self._page = context.new_page()
            response = self._page.goto(
                INITIAL_URL,
                wait_until="domcontentloaded",
                timeout=60_000,
            )
            if response is None:
                raise RuntimeError("Initial supermarket navigation returned no HTTP response")
            self._initial = RawResponse(INITIAL_URL, response.status, response.body())
            if response.status == 200:
                self._page.wait_for_timeout(2500)
            return self._initial
        except Exception:
            self.close()
            raise

    def _pause(self) -> None:
        if self._requests and self._delay_seconds:
            time.sleep(self._delay_seconds)
        self._requests += 1

    def fetch_html(self, path_and_query: str) -> tuple[int, bytes]:
        if self._initial is None or self._initial.status_code != 200:
            raise RuntimeError("Section requested without a successful initial navigation")
        self._pause()
        url = (
            path_and_query
            if path_and_query.startswith(("http://", "https://"))
            else f"{BASE_URL}{path_and_query}"
        )
        status, text = self._page.evaluate(_FETCH_TEXT_JS, url)
        return int(status), str(text).encode("utf-8")

    def close(self) -> None:
        page, browser, playwright = self._page, self._browser, self._playwright
        self._page = self._browser = self._playwright = None
        self._initial = None
        if page is not None:
            with contextlib.suppress(Exception):
                page.context.close()
        if browser is not None:
            with contextlib.suppress(Exception):
                browser.close()
        if playwright is not None:
            with contextlib.suppress(Exception):
                playwright.stop()


def parse_eci_categories(
    page_html: str, *, l1_code: str, l1_name: str
) -> list[CategoryObservation]:
    """Emit the L1 root, its linked L2 sections and a `<l1>/general` fallback.

    The fallback keeps products parsed straight from the L1 listing (no matched L2 link)
    inside a valid level-2 `category_code`. Numeric pagination links (`/<l1>/2/`) are skipped.
    """
    categories: dict[str, CategoryObservation] = {
        l1_code: CategoryObservation(code=l1_code, name=l1_name, parent_code=None)
    }
    link_re = re.compile(
        rf'<a[^>]*href="/supermercado/{re.escape(l1_code)}/([a-z0-9-]+)/?"[^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    for sub_slug, raw_label in link_re.findall(page_html):
        if sub_slug.isdigit():
            continue
        name = _clean_text(raw_label)
        if not name:
            continue
        code = f"{l1_code}/{sub_slug}"
        categories.setdefault(code, CategoryObservation(code=code, name=name, parent_code=l1_code))
    categories.setdefault(
        f"{l1_code}/general",
        CategoryObservation(
            code=f"{l1_code}/general", name=f"{l1_name} general", parent_code=l1_code
        ),
    )
    return list(categories.values())


def parse_eci_total_pages(page_html: str) -> int:
    """Read the listing's page-count badge; a page without it counts as a single page."""
    match = _TOTAL_PAGES_RE.search(page_html)
    return int(match.group(1)) if match else 1


def parse_eci_products(page_html: str, *, category_code: str) -> list[ProductObservation]:
    """Parse `.artwork.product` cards from one listing page."""
    chunks = _ITEM_SPLIT_RE.split(page_html)
    if len(chunks) < 2:
        return []
    products: list[ProductObservation] = []
    seen: set[str] = set()
    for chunk in chunks[1:]:
        product = _parse_product_card(chunk, category_code)
        if product is None or product.sku in seen:
            continue
        seen.add(product.sku)
        products.append(product)
    return products


def _parse_product_card(chunk: str, category_code: str) -> ProductObservation | None:
    link = _LINK_RE.search(chunk)
    if link is None:
        pdp_m = _TO_PDP_RE.search(chunk)
        if pdp_m is None:
            return None
        url, raw_name = pdp_m.group(1), ""
    else:
        url, raw_name = link.group(1), link.group(2)
    sku = _extract_sku(chunk, url)
    name = _capitalize(_clean_text(raw_name))
    if not sku or not name:
        return None
    price = _card_price(chunk)
    if price is None:
        return None

    packaging = _card_packaging(chunk)
    if _LOOSE_PRICE_RE.search(chunk) and not _closed_package(name, packaging, price):
        packaging = LOOSE_PACKAGING
    base_quantity, base_unit, pack_count = read_size("elcorteingles", name, packaging)
    stated = _UNIT_PRICE_RE.search(chunk)
    if stated is not None and packaging != LOOSE_PACKAGING:
        base_quantity, base_unit, pack_count = checked_by_unit_price(
            (base_quantity, base_unit, pack_count),
            price,
            _decimal(stated.group(1), PRICE_STEP),
            "kg" if stated.group(2).lower() == "kg" else "l",
            f"{name} {packaging or ''}",
        )
    if base_quantity is None or base_unit is None or base_quantity <= 0:
        base_quantity = base_unit = None
    ppu: Decimal | None = None
    if base_quantity is not None and base_unit is not None:
        total = base_quantity * pack_count
        if total > 0:
            ppu = (price / total).quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP)

    original_m = _ORIGINAL_PRICE_RE.search(chunk)
    original = _decimal(original_m.group(1), PRICE_STEP) if original_m is not None else None
    regular = original if original is not None and original > price else None
    titles = [_clean_text(m.group(1)) for m in _PROMO_TITLE_RE.finditer(chunk)]
    offers = tuple(
        offer
        for title in titles
        if (offer := eci_offer(title, price, discounted=regular is not None)) is not None
    )

    return ProductObservation(
        sku=sku,
        name=name,
        packaging=packaging,
        url=_absolute_url(url),
        category_code=category_code,
        base_quantity=base_quantity,
        base_unit=base_unit,
        pack_count=pack_count,
        price=price,
        price_per_unit=ppu,
        image_url=_card_image(chunk),
        regular_price=regular,
        offers=offers,
    )


def eci_offer(text: str, price: Decimal, *, discounted: bool) -> OfferObservation | None:
    """The offer one El Corte Inglés promotional line states on a product sold at `price`.

    «Comprando 2, la 2ª unidad sale a X €» is the second unit at the discount that makes it
    cost X. «Comprando N, la unidad sale a X €» and «Lleva N unidades por X €» sell N units for
    a whole number of units (N x M); with two units any pair price is a second-unit discount.
    «N% de descuento» is taken off at the checkout unless the price is already struck down
    (`discounted`). Gifts, draws and basket codes are not product prices and are left out, as
    is a group price that is not a whole number of units (its leftover units would cost the
    full price, which no mechanic here can say).
    """
    label = text[:120]

    def offer(**values: object) -> OfferObservation:
        return OfferObservation(source="web", label=label, **values)  # type: ignore[arg-type]

    if price <= 0:
        return None
    if match := _NTH_UNIT_RE.match(text):
        units, nth = int(match.group(1)), int(match.group(2))
        amount = _decimal(match.group(3), PRICE_STEP)
        if amount is None or units != nth:
            return None
        if amount == 0:
            return offer(kind="nxm", buy_n=units, pay_m=units - 1)
        if units == 2 and amount < price:
            percent = ((price - amount) / price * 100).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            return offer(kind="second_unit", percent=percent)
        return None
    group: tuple[int, Decimal | None, Decimal] | None = None
    if match := _EACH_UNIT_RE.match(text):
        units = int(match.group(1))
        amount = _decimal(match.group(2), PRICE_STEP)
        # A unit price is rounded to the cent, so a whole number of units can be off by that.
        group = (units, amount * units if amount is not None else None, Decimal("0.006") * units)
    elif match := _GROUP_PRICE_RE.match(text):
        # A group price is the exact total: «3 por 1,99 €» at 0,99 € is not a 3x2.
        group = (int(match.group(1)), _decimal(match.group(2), PRICE_STEP), Decimal(0))
    if group is not None:
        units, total, tolerance = group
        if total is None or units < 2 or total >= price * units:
            return None
        pay = round(total / price)
        if 1 <= pay < units and abs(total - price * pay) <= tolerance:
            return offer(kind="nxm", buy_n=units, pay_m=pay)
        if units == 2:
            percent = ((2 * price - total) / price * 100).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            # A pair dearer than one unit is the only thing a second-unit discount can say.
            if 0 < percent < 100:
                return offer(kind="second_unit", percent=percent)
        return None
    if not discounted and (match := _PERCENT_OFF_RE.match(text)):
        percent = Decimal(match.group(1))
        if 0 < percent < 100:
            return offer(kind="percent_off", percent=percent)
    return None


def _extract_sku(chunk: str, url: str) -> str | None:
    match = _URL_SKU_RE.search(url)
    if match is None:
        match = _BV_ID_RE.search(chunk) or _PRODUCT_ID_RE.search(chunk)
    return match.group(1).strip() if match else None


def _card_price(chunk: str) -> Decimal | None:
    match = _PRICE_RE.search(chunk) or _PRICE_FALLBACK_RE.search(chunk)
    return None if match is None else _decimal(match.group(1), PRICE_STEP)


def _closed_package(name: str, packaging: str | None, price: Decimal) -> bool:
    """Whether a card priced «/ Kg» is a closed package after all, by the size it states.

    A 35 g tin of mints is not weighed at the counter and no ham costs 850 € a kilo: that is the
    price of its case. What is really weighed says «peso aproximado» or is a whole piece.
    """
    weight, unit, packs = read_size("elcorteingles", "", packaging)
    if weight is None or unit != "kg" or "aproximado" in name.lower():
        return False
    return weight * packs < Decimal("0.2") or price >= 300


def _card_packaging(chunk: str) -> str | None:
    match = _SALE_TYPE_RE.search(chunk)
    if match is None:
        return None
    packaging = _clean_text(match.group(1))
    return packaging or None


def _card_image(chunk: str) -> str | None:
    match = _IMG_RE.search(chunk)
    if match is None:
        return None
    return _absolute_url(match.group(1).strip())


def _absolute_url(value: str) -> str | None:
    if value.startswith(("http://", "https://")):
        return value
    if value.startswith("//"):
        return f"https:{value}"
    if value.startswith("/"):
        return f"{BASE_URL}{value}"
    return None


def _delivery_error(page: str, url: str, zone_code: str) -> CrawlError | None:
    """Verify every product listing against the displayed delivery postcode."""
    confirmed = False
    for match in _DELIVERY_RE.finditer(page):
        postcode = match["zip"]
        if postcode is None:
            continue
        if postcode != zone_code:
            return CrawlError(url, f"Delivery postcode {postcode} differs from zone {zone_code}")
        confirmed = True
    # The initial navigation contains no products we persist. Some landing pages have
    # no shipping header yet, but every subsequent listing must identify its zone.
    if not confirmed and url != INITIAL_URL:
        return CrawlError(url, f"Unverified delivery postcode for zone {zone_code}")
    return None


class ElCorteInglesAdapter:
    """Reject the entire catalog if a listing cannot confirm the requested delivery zone."""

    chain_code = "elcorteingles"
    zone_kind = "postal_code"

    def __init__(
        self,
        *,
        transport: ElCorteInglesTransport | None = None,
        delay: float = 0.4,
        max_pages: int = 160,
        sections: tuple[tuple[str, str], ...] | None = None,
    ) -> None:
        self._transport = transport or PlaywrightElCorteInglesTransport(delay_seconds=delay)
        self._max_pages = max_pages
        self._sections = DEFAULT_SECTIONS if sections is None else sections

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._transport.close()

    def crawl(self, zone_code: str, *, max_categories: int | None = None) -> Iterator[Observation]:
        sections = list(self._sections)
        if max_categories is not None:
            sections = sections[:max_categories]
        # A bounded run stays bounded: one listing page per section, no pagination.
        max_pages = 1 if max_categories is not None else self._max_pages

        if not sections:
            return
        initial = self._transport.open_listing()
        yield initial
        if initial.status_code != 200:
            yield CrawlError(initial.url, f"Initial navigation HTTP {initial.status_code}")
            return
        initial_html = initial.body.decode("utf-8", errors="replace")
        if error := _delivery_error(initial_html, initial.url, zone_code):
            yield error
            return

        # A late denial or zone mismatch must leave the entire previous snapshot untouched.
        pending: list[CategoryObservation | ProductObservation] = []
        seen_skus: set[str] = set()
        for l1_slug, l1_name in sections:
            path = f"{STORE_PREFIX}/{l1_slug}/"
            status, body = self._transport.fetch_html(path)
            yield RawResponse(path, status, body)
            if status != 200:
                yield CrawlError(url=path, error=f"HTTP {status}")
                if status in (401, 403, 429):
                    return
                continue
            html1 = body.decode("utf-8", errors="replace")
            if error := _delivery_error(html1, path, zone_code):
                yield error
                return
            pending.extend(parse_eci_categories(html1, l1_code=l1_slug, l1_name=l1_name))
            default_cat_code = f"{l1_slug}/general"
            pending.extend(_fresh_products(html1, default_cat_code, seen_skus))
            total_pages = min(parse_eci_total_pages(html1), max_pages)
            for page_num in range(2, total_pages + 1):
                page_path = f"{STORE_PREFIX}/{l1_slug}/{page_num}/"
                status, body = self._transport.fetch_html(page_path)
                yield RawResponse(page_path, status, body)
                if status != 200:
                    yield CrawlError(url=page_path, error=f"HTTP {status}")
                    if status in (401, 403, 429):
                        return
                    break
                page_html = body.decode("utf-8", errors="replace")
                if error := _delivery_error(page_html, page_path, zone_code):
                    yield error
                    return
                fresh = _fresh_products(page_html, default_cat_code, seen_skus)
                pending.extend(fresh)
                if not fresh:
                    break
        yield from pending


def _fresh_products(
    page_html: str, category_code: str, seen_skus: set[str]
) -> list[ProductObservation]:
    """Products of one page whose SKUs the crawl has not yielded yet."""
    fresh = [
        product
        for product in parse_eci_products(page_html, category_code=category_code)
        if product.sku not in seen_skus
    ]
    seen_skus.update(product.sku for product in fresh)
    return fresh


def _clean_text(value: str) -> str:
    return " ".join(hmod.unescape(_TAG_RE.sub(" ", value)).split())


def _capitalize(name: str) -> str:
    return name[:1].upper() + name[1:]


def _decimal(value: str, step: Decimal) -> Decimal | None:
    try:
        number = Decimal(value.strip().replace(",", "."))
    except InvalidOperation, ValueError:
        return None
    if not number.is_finite() or number < 0:
        return None
    return number.quantize(step, rounding=ROUND_HALF_UP)
