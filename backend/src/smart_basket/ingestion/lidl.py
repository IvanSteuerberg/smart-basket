"""Lidl adapter: the weekly `lidl.es` flyers, plain HTTP, no browser needed (ADR 0006).

Lidl publishes its weekly folletos under `https://www.lidl.es/l/folletos/<slug>`; the folletos
index page links them and each one is served as one JSON document from the leaflets endpoint,
which points at the flyer PDF. The products come from the structured `products` of the JSON when
Lidl fills them, and from the text layer of the PDF (`lidl_pdf`), where every product prints its
size and its unit price: a block is kept only when its pack price and its size give that unit
price. The JSON's page keywords are no longer read: they carry no sizes, and their amounts are
often the price per kilo. Only private-label staples keep the controlled-staples retention
(Option B): everything else is a live-sync flyer item. Prices and quantities stay `Decimal`
(decision 0016). The PDF (tens of megabytes) is not archived with the run; its address is in the
archived JSON.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Generator, Iterator, Mapping, Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from pypdf.errors import PyPdfError

from smart_basket.ingestion.base import (
    CategoryObservation,
    CrawlError,
    Observation,
    OfferObservation,
    ProductObservation,
    RawResponse,
)
from smart_basket.ingestion.dia import parse_dia_size
from smart_basket.ingestion.http import Fetcher, FetchError
from smart_basket.ingestion.lidl_pdf import LidlPdfItem, read_lidl_pdf
from smart_basket.loyalty import LOYALTY_PROGRAMS

FOLLETOS_INDEX_URL = (
    "https://www.lidl.es/c/descubre-nuevas-ofertas-cada-semana-folletos-lidl/s10087402"
)
FLYER_API_URL = "https://endpoints.leaflets.schwarz/v4/flyer"
BASE_WEB_URL = "https://www.lidl.es"
LOYALTY_PROGRAM = LOYALTY_PROGRAMS["lidl"]
TIMEZONE = "Europe/Madrid"

PRICE_STEP = Decimal("0.01")
PER_UNIT_STEP = Decimal("0.0001")

_FLYER_SLUG_RE = re.compile(r"https://www\.lidl\.es/l/folletos/([^/\"'\s?#]+)")
_FOOD_SLUG_MARKERS = ("alimentacion", "navidad", "super")


def parse_lidl_flyer_slugs(index_html: str) -> list[str]:
    """Extract flyer slugs from the folletos index, food flyers first, order preserved.

    Slugs with `alimentacion`, `navidad` or `super` in them carry groceries; when none
    matches (a slow week, a new slug scheme) every slug found is returned instead.
    """
    slugs: list[str] = []
    for slug in _FLYER_SLUG_RE.findall(index_html):
        if slug and slug not in slugs:
            slugs.append(slug)
    food = [
        slug for slug in slugs if any(marker in slug.casefold() for marker in _FOOD_SLUG_MARKERS)
    ]
    return food or slugs


def flyer_pdf_url(payload: Mapping[str, Any]) -> str | None:
    """The address of the flyer PDF named in the flyer JSON, if any."""
    flyer = payload.get("flyer")
    if not isinstance(flyer, Mapping):
        flyer = payload
    for key in ("pdfUrl", "hiResPdfUrl"):
        value = flyer.get(key)
        if isinstance(value, str) and value.startswith("http"):
            return value
    return None


def flyer_dates(payload: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """The first and last day of the flyer's offers, as ISO dates.

    `offerStartDate` is the first day (`startDate` is when the flyer is published, a week
    earlier) and `endDate` the last: the 30/11 food flyer has `endDate` 6/12, the date its pages
    print, while `offerEndDate` says 13/12, a week later."""
    flyer = payload.get("flyer")
    if not isinstance(flyer, Mapping):
        flyer = payload
    return (
        _date_text(flyer.get("offerStartDate") or flyer.get("startDate")),
        _date_text(flyer.get("endDate") or flyer.get("offerEndDate")),
    )


def parse_lidl_flyer(
    payload: Mapping[str, Any],
    *,
    flyer_url: str | None = None,
    pdf_items: Sequence[LidlPdfItem] = (),
    today: date | None = None,
) -> tuple[list[CategoryObservation], list[ProductObservation]]:
    """Parse one flyer into its category pair and its products.

    The categories are the folletos root plus one L2 per flyer; the products come from the
    structured `products` mapping first and from the verified PDF blocks (`pdf_items`) second,
    deduplicated by sku with the structured sightings winning. A PDF block takes the dates its
    page prints, else the flyer's; given `today`, a block whose offer has ended is left out,
    and one whose offer has not started yet sells at its regular price with the offer from its
    first day (left out when no regular price is printed).
    """
    flyer = payload.get("flyer")
    if not isinstance(flyer, Mapping):
        flyer = payload
    valid_from, valid_until = flyer_dates(payload)
    flyer_title = str(flyer.get("name") or flyer.get("title") or "Folleto Lidl").strip()
    if not flyer_title:
        flyer_title = "Folleto Lidl"
    category_code = f"folletos/{_slug(flyer_title)}"
    categories = [
        CategoryObservation(code="folletos", name="Folletos Lidl", parent_code=None),
        CategoryObservation(code=category_code, name=flyer_title, parent_code="folletos"),
    ]

    products: list[ProductObservation] = []
    seen_skus: set[str] = set()
    for raw in _structured_product_rows(flyer.get("products")):
        observation = _parse_lidl_structured_product(
            raw, category_code=category_code, valid_from=valid_from, valid_until=valid_until
        )
        if observation is not None and observation.sku not in seen_skus:
            seen_skus.add(observation.sku)
            products.append(observation)
    pages = flyer.get("pages")
    for item in pdf_items:
        # Keep the issue link if the viewer and the PDF disagree on numbering.
        source = flyer_url
        if (
            flyer_url
            and re.fullmatch(r"https://www\.lidl\.es/l/folletos/[a-zA-Z0-9_-]+", flyer_url)
            and isinstance(pages, list)
            and 1 <= item.page <= len(pages)
            and isinstance(page := pages[item.page - 1], Mapping)
            and type(page.get("number")) is int
            and page["number"] == item.page
        ):
            source = f"{flyer_url}/view/flyer/page/{item.page}"
        observation = _pdf_observation(
            item,
            category_code=category_code,
            flyer_url=source,
            valid_from=item.valid_from.isoformat() if item.valid_from else valid_from,
            valid_until=item.valid_until.isoformat() if item.valid_until else valid_until,
            today=today,
        )
        if observation is not None and observation.sku not in seen_skus:
            seen_skus.add(observation.sku)
            products.append(observation)
    return categories, products


class LidlAdapter:
    """Crawls the weekly Lidl Spain folletos for the chain-wide zone over plain HTTP."""

    chain_code = "lidl"
    zone_kind = "chain"
    retention_policy = "controlled_staples"

    def __init__(
        self, *, fetcher: Fetcher | None = None, delay: float = 1.5, today: date | None = None
    ) -> None:
        self._fetcher = fetcher or Fetcher(delay=delay)
        self._owns_fetcher = fetcher is None
        # The day the offers are judged against; the local date at crawl time when not given.
        self._today = today

    def close(self) -> None:
        if self._owns_fetcher:
            self._fetcher.close()

    def crawl(self, zone_code: str, *, max_categories: int | None = None) -> Iterator[Observation]:
        try:
            response = self._fetcher.get(FOLLETOS_INDEX_URL)
        except FetchError as exc:
            yield CrawlError(url=FOLLETOS_INDEX_URL, error=exc.error)
            return
        yield RawResponse(FOLLETOS_INDEX_URL, response.status_code, response.content)
        if response.status_code != 200:
            yield CrawlError(url=FOLLETOS_INDEX_URL, error=f"HTTP {response.status_code}")
            return

        slugs = parse_lidl_flyer_slugs(response.text)
        if not slugs:
            yield CrawlError(url=FOLLETOS_INDEX_URL, error="no flyer links found")
            return
        if max_categories is not None:
            slugs = slugs[:max_categories]

        seen_skus: set[str] = set()
        for slug in slugs:
            flyer_url = f"{BASE_WEB_URL}/l/folletos/{slug}"
            api_url = f"{FLYER_API_URL}?flyer_identifier={slug}&region_id=0&region_code=0"
            try:
                flyer_response = self._fetcher.get(api_url)
            except FetchError as exc:
                yield CrawlError(url=api_url, error=exc.error)
                continue
            yield RawResponse(api_url, flyer_response.status_code, flyer_response.content)
            if flyer_response.status_code != 200:
                yield CrawlError(url=api_url, error=f"HTTP {flyer_response.status_code}")
                continue
            try:
                payload = flyer_response.json()
            except ValueError:
                yield CrawlError(url=api_url, error="invalid JSON")
                continue
            if not isinstance(payload, Mapping):
                yield CrawlError(url=api_url, error="expected a JSON object")
                continue
            pdf_items: list[LidlPdfItem] = []
            pdf_url = flyer_pdf_url(payload)
            today = self._today or datetime.now(ZoneInfo(TIMEZONE)).date()
            if pdf_url is None:
                yield CrawlError(url=api_url, error="no flyer PDF")
            else:
                first_day = flyer_dates(payload)[0]
                around = date.fromisoformat(first_day) if first_day else today
                pdf_items = yield from self._read_pdf(pdf_url, around=around)
            categories, products = parse_lidl_flyer(
                payload, flyer_url=flyer_url, pdf_items=pdf_items, today=today
            )
            yield from categories
            for product in products:
                if product.sku not in seen_skus:
                    seen_skus.add(product.sku)
                    yield product

    def _read_pdf(
        self, pdf_url: str, *, around: date
    ) -> Generator[RawResponse | CrawlError, None, list[LidlPdfItem]]:
        # Keep the actual price source with the run. The JSON alone cannot
        # reproduce a printed amount after the retailer rotates its flyer.
        public_url = pdf_url.partition("?")[0].partition("#")[0]
        try:
            response = self._fetcher.get(pdf_url)
        except FetchError as exc:
            yield CrawlError(url=public_url, error=exc.error)
            return []
        if response.status_code != 200:
            yield CrawlError(url=public_url, error=f"HTTP {response.status_code}")
            return []
        yield RawResponse(public_url, response.status_code, response.content)
        try:
            return read_lidl_pdf(response.content, around=around)
        except (PyPdfError, ValueError) as exc:
            yield CrawlError(url=public_url, error=f"unreadable PDF: {exc}")
            return []


def _structured_product_rows(value: object) -> list[Mapping[str, Any]]:
    """The flyer's `products` arrive as a mapping keyed by product id or as a list."""
    if isinstance(value, Mapping):
        return [row for row in value.values() if isinstance(row, Mapping)]
    if isinstance(value, list):
        return [row for row in value if isinstance(row, Mapping)]
    return []


def _parse_lidl_structured_product(
    raw: Mapping[str, Any],
    *,
    category_code: str,
    valid_from: str | None,
    valid_until: str | None,
) -> ProductObservation | None:
    product_id = str(raw.get("productId") or raw.get("id") or "").strip()
    name = str(raw.get("title") or "").strip()
    price = _decimal(raw.get("price"), PRICE_STEP)
    if not product_id or not name or price is None:
        return None
    regular = _decimal(raw.get("strokePrice") or raw.get("oldPrice"), PRICE_STEP)
    url_value = raw.get("url")
    url: str | None
    if isinstance(url_value, str) and url_value.startswith("http"):
        url = url_value
    elif isinstance(url_value, str) and url_value.startswith("/"):
        url = f"{BASE_WEB_URL}{url_value}"
    else:
        url = None
    base_quantity, base_unit, pack_count = parse_dia_size(name)
    price_per_unit: Decimal | None = None
    if base_quantity is not None and base_unit is not None and base_quantity * pack_count > 0:
        price_per_unit = (price / (base_quantity * pack_count)).quantize(
            PER_UNIT_STEP, rounding=ROUND_HALF_UP
        )
    return ProductObservation(
        sku=f"lidl-{product_id}",
        name=name,
        packaging=None,
        url=url,
        category_code=category_code,
        base_quantity=base_quantity,
        base_unit=base_unit,
        pack_count=pack_count,
        price=price,
        price_per_unit=price_per_unit,
        image_url=_http_image(raw.get("image")),
        regular_price=regular,
        is_temporary=_temporary_name(name),
        valid_from=valid_from,
        valid_until=valid_until,
    )


def _pdf_observation(
    item: LidlPdfItem,
    *,
    category_code: str,
    flyer_url: str | None,
    valid_from: str | None,
    valid_until: str | None,
    today: date | None = None,
) -> ProductObservation | None:
    """A verified PDF block as an observation: the size joins the name as other chains print it,
    and a loose product is named «… kg» so it is weighed to the amount a list asks for. It has
    no photo: the only picture is that of the whole page.

    The price everyone pays is the shelf price. An offer that needs the Lidl Plus app, or one
    that starts after `today`, is not: the block sells at its regular price and carries the
    offer apart, for the plan to apply to shoppers with the app or from its first day. Without
    a printed regular price such a block cannot be sold yet, and an offer already over is
    left out."""
    name = f"{item.name} {item.size_text}"
    sku_label = f"{item.original_name or item.name} {item.size_text}"
    total = item.base_quantity * item.pack_count
    first, last = _iso_date(valid_from), _iso_date(valid_until)
    if today is not None and last is not None and last < today:
        return None
    upcoming = today is not None and first is not None and first > today
    price, regular = item.price, item.regular_price
    offers: tuple[OfferObservation, ...] = ()
    if item.loyalty or upcoming:
        if regular is None:
            return None
        offers = (
            OfferObservation(
                kind="loyalty_price" if item.loyalty else "promo_price",
                source="flyer",
                promo_price=item.price,
                requires_loyalty=item.loyalty,
                valid_from=valid_from,
                valid_until=valid_until,
                label=LOYALTY_PROGRAM if item.loyalty else None,
            ),
        )
        price, regular = regular, None
    return ProductObservation(
        sku=f"lidl-{_slug(sku_label)}",
        name=name,
        packaging=None,
        url=flyer_url,
        category_code=category_code,
        base_quantity=item.base_quantity,
        base_unit="l" if item.base_unit == "l" else "kg",
        pack_count=item.pack_count,
        price=price,
        price_per_unit=(price / total).quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP),
        regular_price=regular,
        is_temporary=_temporary_name(name),
        valid_from=valid_from,
        valid_until=valid_until,
        offers=offers,
        flyer_price_text=None if offers else item.printed_price,
    )


def _iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _temporary_name(name: str) -> bool:
    low = name.casefold()
    return "limitado" in low or "deluxe" in low


def _date_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:10] or None


def _http_image(value: object) -> str | None:
    if isinstance(value, str) and value.startswith("http"):
        return value
    return None


def _slug(text: str) -> str:
    """Deterministic ascii slug of a Spanish product name (accents folded, dashes joined)."""
    normalized = unicodedata.normalize("NFD", text.casefold())
    ascii_text = "".join(char for char in normalized if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-") or "item"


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
