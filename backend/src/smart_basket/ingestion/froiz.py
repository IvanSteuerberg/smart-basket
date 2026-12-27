"""Froiz adapter: the listing pages of its web shop, no login needed (decision 0006).

In December 2026 Froiz rebuilt its shop and closed the REST API this adapter read. Its
`robots.txt` keeps `/api/` out of bounds and invites crawlers to page the listings with
`?page=`, so the catalog is read from there: `sitemap-catalog.xml` names the top categories, and
each `/{category}?page={n}` carries in its Nuxt payload the same product rows the API gave, with
the page count. The rows are archived without the page around them. All prices and quantities
stay `Decimal` (decision 0016).
"""

from __future__ import annotations

import contextlib
import json
import re
import time
from collections.abc import Iterator, Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

import httpx

from smart_basket.ingestion.base import (
    CategoryObservation,
    CrawlError,
    Observation,
    OfferObservation,
    ProductObservation,
    RawResponse,
)
from smart_basket.ingestion.dia import parse_dia_size
from smart_basket.ingestion.offers import multibuy_offer
from smart_basket.ingestion.sizes import LOOSE_PACKAGING

BASE_WEB_URL = "https://supermercado.froiz.com"
SITEMAP_URL = f"{BASE_WEB_URL}/sitemap-catalog.xml"
IMAGE_CDN_BASE = "https://imagedelivery.net"
#: Where the shop serves a product photo from its `image_id`.
IMAGE_URL = "https://froiz.com/cdn-cgi/imagedelivery/laxGYDNZyT04iZVpzPzryw/{image_id}/public"
#: The closed API: only the archived runs still carry its addresses.
PRODUCTS_API_URL = "https://servicios.froiz.com/api/products"

#: Tries of one page before it counts as an error, and the wait between them.
PAGE_TRIES = 3
RETRY_SECONDS = 5.0
#: A category never has this many pages (the largest had 55); a runaway count stops here.
MAX_PAGES = 400

PRICE_STEP = Decimal("0.01")
PER_UNIT_STEP = Decimal("0.0001")
PERCENT_STEP = Decimal("0.01")

_SITEMAP_LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>")
_NUXT_DATA = re.compile(rb'<script[^>]*\bid="__NUXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)

#: Froiz `measurement_unit` spellings, normalized to the base units of the seed.
UNIT_NAMES: dict[str, str] = {
    "kilogramo": "kg",
    "kg": "kg",
    "litro": "l",
    "l": "l",
    "unidad": "ud",
    "ud": "ud",
}


def froiz_category_urls(sitemap: str) -> list[str]:
    """The top categories of the shop's sitemap: the addresses with a single path segment."""
    prefix = f"{BASE_WEB_URL}/"
    urls = [
        url
        for url in _SITEMAP_LOC.findall(sitemap)
        if url.startswith(prefix) and url[len(prefix) :] and "/" not in url[len(prefix) :]
    ]
    return list(dict.fromkeys(urls))


def parse_froiz_listing(html: bytes) -> tuple[list[Mapping[str, Any]], int] | None:
    """The product rows of a listing page and its page count, or None without a listing.

    Nuxt writes the page's state as one flat list where every value is the index of another
    element (negative for undefined), so only the products are put together again.
    """
    match = _NUXT_DATA.search(html)
    if match is None:
        return None
    try:
        data = json.loads(match.group(1))
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    for node in data:
        if not isinstance(node, Mapping) or not {"products", "stats"} <= node.keys():
            continue
        rows = _revive(data, node["products"])
        stats = _revive(data, node["stats"])
        if isinstance(rows, list) and isinstance(stats, Mapping):
            pages = _int(stats.get("totalPages"))
            if pages is not None:
                return [row for row in rows if isinstance(row, Mapping)], pages
    return None


def _revive(data: Sequence[Any], index: object) -> Any:
    """The value at `index` of a Nuxt payload with its references followed."""
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(data):
        return None
    value = data[index]
    if isinstance(value, Mapping):
        return {key: _revive(data, child) for key, child in value.items()}
    if isinstance(value, list):
        if len(value) == 2 and isinstance(value[0], str):  # ["Reactive", 12]: a wrapped value
            return _revive(data, value[1])
        return [_revive(data, child) for child in value]
    return value


def parse_froiz_product(raw: Mapping[str, Any]) -> ProductObservation | None:
    """Parse one Froiz product row, or None when it is disabled or unusable."""
    if raw.get("enabled") is False:
        return None
    sku_raw = raw.get("id")
    name_raw = str(raw.get("name") or raw.get("name_suggestion") or "").strip()
    if sku_raw is None or not name_raw:
        return None
    sku = str(sku_raw).strip()

    brand_raw = str(raw.get("brand_name") or "").strip()
    if brand_raw and brand_raw.casefold() not in name_raw.casefold():
        name = f"{name_raw} {brand_raw}"
    else:
        name = name_raw

    offer = raw.get("offer")
    offer_price = None
    if isinstance(offer, Mapping) and offer.get("quantity") in (None, 1, "1"):
        offer_price = _decimal(offer.get("price"), PRICE_STEP)
    order_price = _decimal(raw.get("order_price"), PRICE_STEP)
    base_price = _decimal(raw.get("base_price"), PRICE_STEP)
    price = (
        offer_price
        if offer_price is not None and offer_price > 0
        else order_price
        if order_price is not None and order_price > 0
        else base_price
    )
    if price is None or price <= 0:
        return None
    regular_price, valid_from, valid_until, offers = froiz_offer(offer, price, base_price)

    sec_id = raw.get("section_id")
    cat_id = raw.get("category_id")
    if sec_id is not None:
        category_code = f"sec:{sec_id}"
    elif cat_id is not None:
        category_code = f"cat:{cat_id}"
    else:
        category_code = "cat:0"

    mapped_unit = UNIT_NAMES.get(str(raw.get("measurement_unit") or "").strip().lower())
    ratio = _decimal(raw.get("measurement_unit_ratio"), PER_UNIT_STEP)
    packaging = None
    if raw.get("fractional") is True and mapped_unit == "kg" and ratio == 1:
        # Weighed at the counter or in the tray, and always priced by the kilo: the weight in
        # its name is the tray's or the size of the fish («Salmón 4-5 kg», 12,99 € a kilo), and
        # `per_unit_weight` is only what one of them weighs.
        base_quantity, base_unit, pack_count = Decimal("1.0000"), "kg", 1
        packaging = LOOSE_PACKAGING
    else:
        base_quantity, base_unit, pack_count = parse_dia_size(name_raw)
    if (
        base_quantity is None
        and mapped_unit in ("kg", "l", "ud")
        and ratio is not None
        and ratio > 0
    ):
        base_quantity, base_unit, pack_count = ratio, mapped_unit, 1
    if base_quantity is None or base_unit is None or base_quantity <= 0:
        base_quantity, base_unit = None, None

    ppu = None
    if base_quantity is not None and base_unit is not None:
        total = base_quantity * pack_count
        if total > 0:
            ppu = (price / total).quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP)

    slug = str(raw.get("slug") or "").strip()
    url = f"{BASE_WEB_URL}/producto/{slug}" if slug else None
    image = str(raw.get("image") or "").strip()
    image_id = str(raw.get("image_id") or "").strip()
    # Archived listings sometimes supplied /<account>//desktop with no photo ID.
    if re.match(r"^/[^/?#]+//desktop(?:[?#]|$)", image):
        image = ""
    if not image and image_id:
        image_url: str | None = IMAGE_URL.format(image_id=image_id)
    elif image.startswith("http"):
        image_url = image
    elif image.startswith("/"):
        image_url = f"{IMAGE_CDN_BASE}{image}"
    else:
        image_url = None

    return ProductObservation(
        sku=sku,
        name=name,
        packaging=packaging,
        url=url,
        category_code=category_code,
        base_quantity=base_quantity,
        base_unit=base_unit,
        pack_count=pack_count,
        price=price,
        price_per_unit=ppu,
        image_url=image_url,
        regular_price=regular_price,
        valid_from=valid_from,
        valid_until=valid_until,
        offers=offers,
    )


def froiz_offer(
    offer: object, price: Decimal, base_price: Decimal | None
) -> tuple[Decimal | None, str | None, str | None, tuple[OfferObservation, ...]]:
    """Read a Froiz product's offer: (regular price, offer start, offer end, other offers).

    A one-unit offer («Oferta», slug `discount`) is already the price: its dates bound it and
    `base_price` is the price it goes back to. A multi-buy («2ª unidad -50%», «2x1») and a
    checkout discount («10% descuento al pasar por caja») are offers apart from the price.
    None needs a card.
    """
    if not isinstance(offer, Mapping):
        return None, None, None, ()
    start = _iso_day(offer.get("date_from"))
    end = _iso_day(offer.get("date_to"))
    description = str(offer.get("description") or "").strip()
    quantity = _int(offer.get("quantity"))
    if quantity is not None and quantity >= 2:
        read = multibuy_offer(description, price, source="web", valid_from=start, valid_until=end)
        return None, None, None, (read,) if read is not None else ()
    percent = _decimal(offer.get("discount_percentage"), PERCENT_STEP)
    if offer.get("price") is None and percent is not None and 0 < percent < 100:
        checkout = OfferObservation(
            kind="percent_off",
            source="web",
            percent=percent,
            valid_from=start,
            valid_until=end,
            label=description[:120] or None,
        )
        return None, None, None, (checkout,)
    if base_price is not None and base_price > price:
        return base_price, start, end, ()
    return None, None, None, ()


def _iso_day(value: object) -> str | None:
    """The `YYYY-MM-DD` day a Froiz date starts with, or None."""
    text = str(value or "").strip()[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


class FroizAdapter:
    """Crawls the Froiz catalog for one Spanish postal code over plain HTTP.

    The listings show the prices of the shop's default store, as the API did: Froiz gives no
    page of its own to a postal code, so the zone only says where its products are offered.
    """

    chain_code = "froiz"
    zone_kind = "postal_code"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        delay: float = 0.25,
    ) -> None:
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=30.0,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; SmartBasket/0.1)",
                "Accept": "text/html, application/xml",
            },
        )
        self._delay = delay
        self._requests = 0

    def close(self) -> None:
        if self._owns_client:
            with contextlib.suppress(Exception):
                self._client.close()

    def _pause(self) -> None:
        if self._requests and self._delay:
            time.sleep(self._delay)
        self._requests += 1

    def crawl(self, zone_code: str, *, max_categories: int | None = None) -> Iterator[Observation]:
        sitemap = self._get(SITEMAP_URL)
        if isinstance(sitemap, CrawlError):
            yield sitemap
            return
        yield RawResponse(SITEMAP_URL, sitemap.status_code, sitemap.content)
        category_urls = froiz_category_urls(sitemap.text)
        if not category_urls:
            yield CrawlError(url=SITEMAP_URL, error="no categories in the sitemap")
            return

        known_category_codes: set[str] = set()
        seen_skus: set[str] = set()
        for category_url in category_urls[:max_categories]:
            page, pages = 1, 1
            while page <= min(pages, MAX_PAGES):
                url = f"{category_url}?page={page}"
                page += 1
                response = self._get(url)
                if isinstance(response, CrawlError):
                    yield response
                    if pages == 1:
                        break  # without its first page the category has no page count
                    continue
                listing = parse_froiz_listing(response.content)
                if listing is None:
                    yield RawResponse(url, response.status_code, response.content)
                    yield CrawlError(url=url, error="no product listing in the page")
                    break
                rows, pages = listing
                yield RawResponse(url, response.status_code, _archived(rows))
                for row in rows:
                    yield from _product_categories(row, known_category_codes)
                    product = parse_froiz_product(row)
                    if product is not None and product.sku not in seen_skus:
                        seen_skus.add(product.sku)
                        yield product

    def _get(self, url: str) -> httpx.Response | CrawlError:
        """One page, asked again when the shop fails to answer it."""
        error = ""
        for attempt in range(PAGE_TRIES):
            if attempt and self._delay:
                time.sleep(RETRY_SECONDS)
            self._pause()
            try:
                response = self._client.get(url)
            except httpx.HTTPError as exc:
                error = str(exc) or type(exc).__name__
                continue
            if response.status_code == 200:
                return response
            error = f"HTTP {response.status_code}"
            if response.status_code < 500:
                break
        return CrawlError(url=url, error=error)


def _archived(rows: Sequence[Mapping[str, Any]]) -> bytes:
    """The rows of a page in the envelope of the old API, which the backfills read."""
    return json.dumps({"hydra:member": list(rows)}, ensure_ascii=False).encode("utf-8")


def _product_categories(
    raw: Mapping[str, Any], known_category_codes: set[str]
) -> Iterator[CategoryObservation]:
    """The category or section a product names but the category tree did not list."""
    cat_id = raw.get("category_id")
    cat_name = str(raw.get("category_name") or "").strip()
    if cat_id is not None and cat_name and f"cat:{cat_id}" not in known_category_codes:
        known_category_codes.add(f"cat:{cat_id}")
        yield CategoryObservation(code=f"cat:{cat_id}", name=cat_name, parent_code=None)
    sec_id = raw.get("section_id")
    sec_name = str(raw.get("section_name") or "").strip()
    if sec_id is None or not sec_name or f"sec:{sec_id}" in known_category_codes:
        return
    parent_code = f"cat:{cat_id}" if cat_id is not None else None
    known_category_codes.add(f"sec:{sec_id}")
    yield CategoryObservation(code=f"sec:{sec_id}", name=sec_name, parent_code=parent_code)


def _int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _decimal(value: object, step: Decimal) -> Decimal | None:
    if value is None:
        return None
    try:
        number = Decimal(str(value).strip().replace(",", "."))
    except InvalidOperation, ValueError:
        return None
    if not number.is_finite() or number < 0:
        return None
    return number.quantize(step, rounding=ROUND_HALF_UP)
