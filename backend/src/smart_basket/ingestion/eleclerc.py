"""E.Leclerc adapter: the León store folletos on the ipaper viewer, plain HTTP (ADR 0006).

`https://www.e-leclerc.es/leon/folletos` links the ipaper documents under
`https://folletos.e-leclerc.es/eleclerc-spain/...`; each document carries a
`window.staticSettings = {...}` blob whose `pageTexts` are the OCR text of every page. Those
lines use two shapes: a split euro price (`2 € ... ,99 LA UNIDAD` = 2.99 € per unit, with the
reference kilo price in `(El kg a 6,64 €)`) and an `ANTES:`/`AHORA:` pair where the regular and
offer prices come as integers before each label and cents after it. Prices and quantities stay
`Decimal` (decision 0016).

The OCR follows no reading order: a price often sits beside the neighbouring product, and
card refunds, second-unit offers and legal notes run into the names. So a block becomes a
product only when it reads as one product and its price is confirmed: a unit-price block needs
one euro price, one size in its name and a printed kilo or litre price that agrees with both
(a 1 kg or 1 l pack, whose unit price the leaflet leaves out, needs its own layout and a
matching `EL LITRO`/`EL KILO` label or second-unit refund instead); an `ANTES:`/`AHORA:`
page needs a single pair and a single product name. Anything else (most toys, appliances,
lots and refund banners) is left out rather than given a price that may belong to something
else.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import replace
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from smart_basket.ingestion.base import (
    CategoryObservation,
    CrawlError,
    Observation,
    ProductObservation,
    RawResponse,
)
from smart_basket.ingestion.dia import parse_dia_size
from smart_basket.ingestion.http import Fetcher, FetchError

FOLLETOS_LEON_URL = "https://www.e-leclerc.es/leon/folletos"

PRICE_STEP = Decimal("0.01")
PER_UNIT_STEP = Decimal("0.0001")

_FLYER_URL_RE = re.compile(r"https://folletos\.e-leclerc\.es/eleclerc-spain/[^\"'\s>]+")
_STATIC_SETTINGS_RE = re.compile(r"window\.staticSettings\s*=\s*")
_INDEX_LINK = re.compile(r"""<a\b[^>]*?\shref\s*=\s*["']([^"']+)["'][^>]*>""", re.IGNORECASE)
_INDEX_URL = re.compile(
    r"https://folletos\.e-leclerc\.es/eleclerc-spain/[\w-]+(?:/[\w-]+)*/?(?:\?page=1)?",
    re.ASCII,
)
_INDEX_CARD = re.compile(
    r"Cat[aá]logo (?:Nacional|Le[oó]n) (.+?) V[aá]lido hasta:\s*"
    r"([0-9]{2})-([0-9]{2})-([0-9]{2}) ([0-9]{2}):([0-9]{2})",
    re.IGNORECASE,
)

# A price whose integer part floats apart from its cents: `2 € ... ,99 LA UNIDAD`.
_STANDALONE_INT_EUR_RE = re.compile(r"(?<![\d,])(\d+)\s*€")
# The closing cents of a price line, always exactly two digits before a space or the end.
_CENTS_RE = re.compile(r",\s*(\d{2})(?=\s|$)")
# `(El kg a 6,64 € )`, `(El litro a 2,73 € )` and their numbered variants
# `(1)(El kg a 13,28 € )`.
_UNIT_PRICE_RE = re.compile(r"El\s+(kg|kilo|litro)\s+a\s+(\d+(?:[.,]\d{1,2})?)\s*€", re.IGNORECASE)
_KG_PARENS_RE = re.compile(
    r"\(\s*\d*\s*\)?\s*\(?\s*El\s+(?:kg|kilo|litro)\s+a\s+[\d.,]+\s*€?\s*\)", re.IGNORECASE
)
_UNIT_OF_REFERENCE = {"kg": "kg", "kilo": "kg", "litro": "l"}
# How far the printed unit price may drift from price / size: the leaflet rounds it to cents.
_UNIT_PRICE_TOLERANCE = Decimal("0.02")
# Leaflet text that is no product: card refunds, second-unit and lot offers, direct discounts,
# 3x2 offers, availability notes, the cover and the legal footnotes. A block keeps only what
# follows the last of them.
_PROMO_RE = re.compile(
    r"ACUMULA|REEMBOLS\w*\*?|TE\s+(?:REGALAMOS|DEVOLVEMOS)|DESCUENTO\s+DIRECTO|"
    r"COMPRANDO\s+\d+(?:\s+UNIDADES)?|LL[ÉE]VATE|POR\s+\d+\s+UNIDADES|UNIDADES\s+POR|"
    r"PRECIO\s+2|EN\s+LA\s+2|LA\s+2\s*nda|AHORRAS|\b\d+\s*x\s*\d+\b(?!\s*(?:g|kg|ml|cl|l)\b)|"
    r"TAMBI[ÉE]N\s+DISPONIBLE|EN\s+TU\s+TARJETA(?:\s+E\.\s*Leclerc)?|PUBLICIDAD|"
    r"PRECIOS\s+V[ÁA]LIDOS|V[ÁA]LIDO\s+PARA|OFERTAS?\s+(?:NO\s+ACUMULABLES|APLICABLE)|"
    r"[ÚU]LTIMAS\s+UNIDADES|MISMO\s+TICKET\s+DE\s+COMPRA\.?|\*El\s+importe\s+indicado|"
    r"ART[ÍI]CULOS\s+CON\s+EL\s+MISMO\s+PVP\.?|EL\s+DE\s+MENOR\s+IMPORTE\.?|"
    r"M[ÁA]S\s+CALIDAD,?\s+M[ÁA]S\s+BARATO|"
    r"\bDESDE\s+\d+(?:,\d+)?\s*€?\s+HASTA\s+\d+(?:,\d+)?(?:\s*€)?|"
    # A unit price the OCR broke (`EL LITRO A` with no figure) and a badge (`CA %`).
    r"\bEL\s+(?:LITRO|KG|KILO)\s+A\b(?!\s*\d)|\b[A-ZÁÉÍÓÚÑ]+\s+%(?=\s)",
    re.IGNORECASE,
)
# A toy's age band: the leaflet starts each toy with it, so two of them mean two products.
_AGE_RE = re.compile(r"\+\s*\d+\s*,?\s*(?:años|meses)", re.IGNORECASE)
# A stated size; a name with two of them (`Desde 165 g hasta 200 g`) holds two products.
_SIZE_MENTION_RE = re.compile(
    r"(?<![\w,.])\d+(?:[.,]\d+)?\s*(?:kg|g|gr|grs|ml|cl|l|lt|litros?)\b", re.IGNORECASE
)
# A price inside a name (`29 , 95`): the block runs into another product's price.
_INNER_PRICE_RE = re.compile(r"\b\d+\s+,\s*\d{2}\b")
# Numbered alternatives (`(1) ... (2)`) not split by an upper-case `O` into two names.
_SECOND_ALTERNATIVE_RE = re.compile(r"\(\s*2\s*\)")
_MAX_NAME_LENGTH = 160
_MARKER_RE = re.compile(r"\(\s*\d\s*\)")
_UNIT_LABELS_RE = re.compile(r"\b(?:LA UNIDAD|LA PIEZA|EL PACK|EL KILO|EL LITRO)\b")
_PRICE_TERMINAL_RE = re.compile(
    r",\s*(\d{2})\s*(LA UNIDAD|LA PIEZA|EL PACK|EL KILO|EL LITRO|(?i:el kg)\b(?!\s+a\b))"
)
# A second filling may be printed as just «O SABOR NATA». It shares the product name,
# but not the weight or the numbered price per kg of the first alternative.
_FILLING_SPLIT = re.compile(r"\(\s*1\s*\)\s+O\s+(?=SABOR\s)")
_FILLING_BASE = re.compile(r"(.+\bRELLEN[OA]S?)\s+DE\s+[^\d]+?\s+\d")
_NUMBERED_PRICE = re.compile(
    rf"\(\s*([12])\s*\)\s*\(\s*({_UNIT_PRICE_RE.pattern})\s*\)", re.IGNORECASE
)
# A label that states the price per kilo or per litre: on a 1 kg or 1 l pack it is the price.
_LABEL_UNIT = {"EL KILO": "kg", "EL LITRO": "l"}
# The second-unit refund printed right after a price: `Comprando 2 unidades 0 € ACUMULA ,22
# En tu tarjeta E.Leclerc 20 % La 2 nda REEMBOLSADA*` (20 % of 1,09 €).
_REFUND_RE = re.compile(
    r"\s*Comprando\s+2\s+\w+\s+(\d+)\s*€\s*ACUMULA\s*,\s*(\d{2})\s+En\s+tu\s+tarjeta\s+"
    r"E\.\s*Leclerc\s+(\d+)\s*%\s*(?:La\s+2\s*nda|El\s+2\s*ndo)",
    re.IGNORECASE,
)
_REFUND_WINDOW = 160
TIMEZONE = "Europe/Madrid"
_MONTHS = {
    "ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6,
    "jul": 7, "ago": 8, "sep": 9, "oct": 10, "nov": 11, "dic": 12,
}  # fmt: skip
# The span a flyer is valid: «del 25 de nov al 8 de dic de 2026», «desde el 12 de noviembre
# hasta el 24 de diciembre de 2026», «del 1 de diciembre de 2026 al 6 de enero 2027».
_FLYER_RANGE_RE = re.compile(
    r"\b(?:del|desde\s+el)\s+(\d{1,2})(?:\s+de\s+([a-zé]+)\.?(?:\s+(?:del?\s+)?(\d{4}))?)?"
    r"\s+(?:al|hasta\s+el)\s+(\d{1,2})\s+de\s+([a-zé]+)\.?(?:\s+(?:del?\s+)?(\d{4}))?",
    re.IGNORECASE,
)
_URL_YEAR_RE = re.compile(r"/(20\d{2})/")
# The block of a 1 kg or 1 l pack, as the leaflet lays it out: its euro integer first, then
# its name, with nothing but section titles in mixed case before.
_LEADING_PRICE_RE = re.compile(r"(?P<lead>[^€\d]*?)(?<![\d,])\d+\s*€\s")
# `14 11 € ANTES:` keeps both integer parts together; `5 € ANTES:` carries only its own.
_B_PAIR_INTS_RE = re.compile(r"(?<![\d,])(\d+)\s+(\d+)\s*€\s*ANTES", re.IGNORECASE)
_B_BEFORE_RE = re.compile(r"(?<![\d,])(\d+)\s*€?\s*ANTES", re.IGNORECASE)
_B_NOW_RE = re.compile(r"(?<![\d,])(\d+)\s*€?\s*AHORA", re.IGNORECASE)
_B_LABELS_RE = re.compile(r"ANTES\s*:|AHORA\s*:", re.IGNORECASE)


def _index_dates(index_html: str) -> dict[tuple[str, str], set[date]]:
    """Local deadlines per (public URL, normalized title) on the León index.

    The cover and button of each card link to the same URL. Keep both anchors
    until the card between them is read: two different cards may share a URL.
    """
    dates: dict[tuple[str, str], set[date]] = {}
    for cover, button in pairwise(_INDEX_LINK.finditer(index_html)):
        url = cover[1]
        if url != button[1] or not _INDEX_URL.fullmatch(url):
            continue
        block = re.sub(r"<[^>]*>", " ", index_html[cover.end() : button.start()])
        card = _INDEX_CARD.fullmatch(" ".join(html.unescape(block).split()))
        if not card or not (title := _title_key(card[1])):
            continue
        day, month, year, hour, minute = map(int, card.groups()[1:])
        try:
            # The index prints DD-MM-YY HH:MM in local time, not a UTC instant.
            end = datetime(2000 + year, month, day, hour, minute, tzinfo=ZoneInfo(TIMEZONE))
        except ValueError:
            continue
        dates.setdefault((url, title), set()).add(end.date())
    return dates


def index_expiries(index_html: str) -> dict[tuple[str, str], date]:
    """Only unambiguous deadlines may become historical evidence."""
    return {key: min(days) for key, days in _index_dates(index_html).items() if len(days) == 1}


def _issue_dates(index: Mapping[tuple[str, str], set[date]], url: str, title: str) -> set[date]:
    """A local viewer may append León to the national title on the León index.

    Only accept that spelling when the full title also names the URL's last
    component. Conflicting dates for the two spellings are still ambiguous.
    """
    days = index.get((url, title), set())
    slug = url.partition("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if title.endswith("-leon") and _title_key(slug) == title:
        days = days | index.get((url, title.removesuffix("-leon")), set())
    return days


def _readable_pages(settings: Mapping[str, Any] | None) -> bool:
    pages = settings.get("pageTexts") if settings else None
    return (
        isinstance(pages, list)
        and all(isinstance(page, str) for page in pages)
        and any(page.strip() for page in pages)
    )


def flyer_identity(document_html: str) -> tuple[str, str] | None:
    """Identify a viewer revision by its title, paper ID and ordered OCR pages."""
    settings = _static_settings(document_html)
    if not settings:
        return None
    title = settings.get("name")
    paper = str(settings.get("paperId"))
    pages = settings.get("pageTexts")
    if (
        not isinstance(title, str)
        or not (key := _title_key(html.unescape(title)))
        or not re.fullmatch(r"[1-9][0-9]*", paper)
        or not _readable_pages(settings)
    ):
        return None
    revision = json.dumps([paper, pages], separators=(",", ":")).encode()
    return key, hashlib.sha256(revision).hexdigest()


def parse_eleclerc_flyer_urls(html_text: str) -> list[str]:
    """Extract the ipaper flyer URLs from the León folletos page, order preserved."""
    urls: list[str] = []
    for url in _FLYER_URL_RE.findall(html_text):
        if url not in urls:
            urls.append(url)
    return urls


def _viewer_pages(pages: object, texts: list[str]) -> dict[int, int]:
    """Map one-based OCR positions to proven viewer pages.

    An issue can omit one page from the OCR. Repeated printed footers then
    identify a suffix after the gap. A price or a count can end a line too,
    so require three agreeing footers and leave the ambiguous prefix unlinked.
    """
    if not isinstance(pages, list) or not all(isinstance(t, str) for t in texts):
        return {}
    if any(type(n) is not int or n != i for i, n in enumerate(pages, 1)):
        return {}
    missing = len(pages) - len(texts)
    if missing not in (0, 1):
        return {}
    shifted = []
    for i, text in enumerate(texts, 1):
        footer = re.search(r"[.]\s+([1-9][0-9]{0,2})\s*$", text)
        if footer:
            number = int(footer[1])
            if number == i + 1:
                shifted.append(i)
            elif number != i or shifted:
                return {}
    if missing == 0:
        return {} if shifted else {i: i for i in pages}
    if len(shifted) < 3:
        return {}
    return {i: i + 1 for i in range(shifted[0], len(texts) + 1)}


def parse_eleclerc_ipaper_html(
    html_text: str, *, flyer_url: str, today: date | None = None
) -> tuple[list[CategoryObservation], list[ProductObservation]]:
    """Parse one ipaper document: the folletos root, one L2 per flyer and its page items.

    The ipaper viewer embeds its settings as a JSON object right after
    `window.staticSettings = `. Use the viewer's page list to align its OCR text with
    public page links. Products are deduplicated by sku across pages. The span the
    title or the pages print bounds every price and offer of the flyer; a flyer that ended
    before `today` yields no product.
    """
    settings = _static_settings(html_text)
    if settings is None:
        return [], []
    flyer_name = html.unescape(str(settings.get("name") or "Folleto E.Leclerc León")).strip()
    if not flyer_name:
        flyer_name = "Folleto E.Leclerc León"
    category_code = f"folletos/{_slug(flyer_name)}"
    categories = [
        CategoryObservation(code="folletos", name="Folletos E.Leclerc", parent_code=None),
        CategoryObservation(code=category_code, name=flyer_name, parent_code="folletos"),
    ]

    products: list[ProductObservation] = []
    seen_skus: set[str] = set()
    page_texts = settings.get("pageTexts")
    if isinstance(page_texts, list):
        pages = _viewer_pages(settings.get("pages"), page_texts)
        for page_idx, raw in enumerate(page_texts, start=1):
            if not isinstance(raw, str):
                continue
            # A signed page image is never a product photo.
            source = flyer_url
            if page_idx in pages and _INDEX_URL.fullmatch(flyer_url):
                source = f"{flyer_url.partition('?')[0]}?page={pages[page_idx]}"
            for observation in parse_eleclerc_page_text(
                raw,
                category_code=category_code,
                flyer_url=source,
            ):
                if observation.sku not in seen_skus:
                    seen_skus.add(observation.sku)
                    products.append(observation)
    texts = [flyer_name, *(raw for raw in page_texts or [] if isinstance(raw, str))]
    span = flyer_span(texts, flyer_url=flyer_url)
    if span is None:
        return categories, products
    start, end = span
    if today is not None and end < today:
        return categories, []
    return categories, [_dated(product, start, end) for product in products]


def flyer_span(texts: list[str], *, flyer_url: str = "") -> tuple[date, date] | None:
    """The first and last day a flyer prints in its title or pages, or None.

    A date without its own month or year takes the next one given; the year can also come
    from the flyer's address (`/2026/`).
    """
    url_year = _URL_YEAR_RE.search(flyer_url)
    for text in texts:
        for match in _FLYER_RANGE_RE.finditer(text):
            from_day, from_name, from_year, to_day, to_name, to_year = match.groups()
            to_month = _MONTHS.get(to_name[:3].casefold())
            from_month = _MONTHS.get((from_name or to_name)[:3].casefold())
            year_text = to_year or (url_year.group(1) if url_year else None)
            if to_month is None or from_month is None or year_text is None:
                continue
            year = int(year_text)
            if from_year:
                start_year = int(from_year)
            else:
                start_year = year if from_month <= to_month else year - 1
            try:
                end = date(year, to_month, int(to_day))
                start = date(start_year, from_month, int(from_day))
            except ValueError:
                continue
            if start <= end:
                return start, end
    return None


def _dated(product: ProductObservation, start: date | None, end: date) -> ProductObservation:
    first, last = start.isoformat() if start else None, end.isoformat()
    return replace(product, valid_from=first, valid_until=last)


def parse_eleclerc_page_text(
    text: str,
    *,
    category_code: str,
    flyer_url: str,
    image_url: str | None = None,
) -> list[ProductObservation]:
    """Parse one OCR page line into observations supported by its price references.

    A line with `ANTES:` is a regular-vs-offer pair; without it, the line is a plain offer
    with an optional `(El kg a ... €)` reference used for `price_per_unit`. Lines without a
    recognizable price or without a product name (price-only banners) yield nothing.
    """
    if _B_LABELS_RE.search(text):
        return _parse_antes_ahora(
            text, category_code=category_code, flyer_url=flyer_url, image_url=image_url
        )
    products = _parse_unit_price(
        text, category_code=category_code, flyer_url=flyer_url, image_url=image_url
    )
    # Keep the original OCR-derived SKUs on replay. The visual corrections apply
    # only to the two verified panels of Felices Precios León, not later issues.
    issue = "/2026/nacional/multiofertas/felices_precios_leon/?page="
    if flyer_url.endswith(issue + "9") and "CANELONES O LASAÑA “LA COCINERA”" in text:
        return [
            replace(p, name="CANELONES O " + p.name)
            if p.name == "LASAÑA “LA COCINERA”. Distintas variedades.** 280 g"
            else p
            for p in products
        ]
    if flyer_url.endswith(issue + "24") and "CAVA “RAIMAT”" in text:
        # The organic badge is above Raimat in the right column, not the wine on the left.
        return [
            replace(p, name=p.name.removeprefix("PRODUCTO ECOLÓGICO "))
            if p.name.startswith("PRODUCTO ECOLÓGICO VINO BLANCO “PATA NEGRA”. ")
            else p
            for p in products
        ]
    return products


class ELeclercAdapter:
    """Crawls the E.Leclerc León folletos for the chain-wide zone over plain HTTP."""

    chain_code = "eleclerc"
    zone_kind = "chain"
    retention_policy = "controlled_staples"

    def __init__(
        self, *, fetcher: Fetcher | None = None, delay: float = 1.5, today: date | None = None
    ) -> None:
        self._fetcher = fetcher or Fetcher(
            httpx.Client(timeout=30.0, follow_redirects=True), delay=delay
        )
        self._owns_fetcher = fetcher is None
        self._today = today or datetime.now(ZoneInfo(TIMEZONE)).date()
        self._previous: dict[tuple[str, str, str], date] = {}

    def read_archive(self, runs: Iterable[Mapping[str, str]]) -> None:
        """Read oldest first: a later explicit extension or correction replaces the old date."""
        self._previous.clear()
        for documents in runs:
            index = _index_dates(documents.get(FOLLETOS_LEON_URL, ""))
            for url in dict.fromkeys(url for url, _ in index):
                identity = flyer_identity(documents.get(url, ""))
                if identity:
                    days = _issue_dates(index, url, identity[0])
                    if len(days) == 1:
                        self._previous[url, *identity] = min(days)

    def close(self) -> None:
        if self._owns_fetcher:
            self._fetcher.close()

    def crawl(self, zone_code: str, *, max_categories: int | None = None) -> Iterator[Observation]:
        try:
            response = self._fetcher.get(FOLLETOS_LEON_URL)
        except FetchError as exc:
            yield CrawlError(url=FOLLETOS_LEON_URL, error=exc.error)
            return
        yield RawResponse(FOLLETOS_LEON_URL, response.status_code, response.content)
        if response.status_code != 200:
            yield CrawlError(url=FOLLETOS_LEON_URL, error=f"HTTP {response.status_code}")
            return

        urls = parse_eleclerc_flyer_urls(response.text)
        ends = _index_dates(response.text)
        if not urls:
            yield CrawlError(url=FOLLETOS_LEON_URL, error="no flyer links found")
            return
        if max_categories is not None:
            urls = urls[:max_categories]

        seen_skus: set[str] = set()
        for flyer_url in urls:
            try:
                flyer_response = self._fetcher.get(flyer_url)
            except FetchError as exc:
                yield CrawlError(url=flyer_url, error=exc.error)
                continue
            yield RawResponse(flyer_url, flyer_response.status_code, flyer_response.content)
            if flyer_response.status_code != 200:
                yield CrawlError(url=flyer_url, error=f"HTTP {flyer_response.status_code}")
                continue
            # A 200 response may be an empty viewer. Its absence cannot justify
            # retiring unseen products and offers from the preceding rotation.
            if not _readable_pages(_static_settings(flyer_response.text)):
                yield CrawlError(url=flyer_url, error="missing or unreadable flyer pages")
                continue
            categories, products = parse_eleclerc_ipaper_html(
                flyer_response.text, flyer_url=flyer_url, today=self._today
            )
            yield from categories
            # An unrelated advert can reuse the public link to an unchanged, expired
            # document. Printed dates win. Never infer the start from the index.
            if products and products[0].valid_until is None:
                identity = flyer_identity(flyer_response.text)
                if identity:
                    days = _issue_dates(ends, flyer_url, identity[0])
                    if len(days) > 1:
                        yield CrawlError(url=flyer_url, error="conflicting flyer deadlines")
                        continue
                    end = min(days) if days else self._previous.get((flyer_url, *identity))
                    if end is not None:
                        if end < self._today:
                            continue
                        products = [_dated(product, None, end) for product in products]
            for product in products:
                if product.sku not in seen_skus:
                    seen_skus.add(product.sku)
                    yield product


def _static_settings(html_text: str) -> Mapping[str, Any] | None:
    """Decode the `window.staticSettings` JSON object embedded in an ipaper document."""
    match = _STATIC_SETTINGS_RE.search(html_text)
    if match is None:
        return None
    try:
        settings, _ = json.JSONDecoder().raw_decode(html_text[match.end() :])
    except ValueError:
        return None
    return settings if isinstance(settings, Mapping) else None


def _parse_unit_price(
    text: str,
    *,
    category_code: str,
    flyer_url: str,
    image_url: str | None = None,
) -> list[ProductObservation]:
    """Parse the `2 € NAME ... (El kg a 6,64 € ) ... ,99 LA UNIDAD` blocks of a page.

    A block runs from the previous price label to its own and keeps what follows the last
    promotion in it. It yields a product only with one euro integer (the price), a name that
    reads as one product with one size, and a printed kilo or litre price within 2 % of
    price / size: the three come from different places of the OCR, so their agreement is what
    ties the price to the name.
    """
    terminals = list(_PRICE_TERMINAL_RE.finditer(text))
    if not terminals:
        return []
    out: list[ProductObservation] = []
    prev_end = 0
    for terminal in terminals:
        body = _after_promotions(text[prev_end : terminal.start()])
        prev_end = terminal.end()
        integers = list(_STANDALONE_INT_EUR_RE.finditer(_KG_PARENS_RE.sub(" ", body)))
        if len(integers) != 1:
            continue
        cents = Decimal(terminal.group(1)) / Decimal(100)
        price = (Decimal(integers[0].group(1)) + cents).quantize(PRICE_STEP)
        for name, evidence in _unit_price_items(body):
            size = parse_dia_size(name)
            unit_price = _confirmed_unit_price(evidence, price, *size)
            if unit_price is None and _confirmed_one_unit_pack(
                evidence,
                price,
                label=terminal.group(2),
                after=text[terminal.end() : terminal.end() + _REFUND_WINDOW],
                size=size,
            ):
                unit_price = price
            if unit_price is None:
                continue
            # A refund confirms the printed price above, but is credited to the card
            # for another purchase. It never reduces this transaction (ADR 0033).
            out.append(
                _eleclerc_observation(
                    name,
                    price=price,
                    regular_price=None,
                    price_per_unit=unit_price,
                    base_quantity=size[0],
                    base_unit=size[1],
                    pack_count=size[2],
                    category_code=category_code,
                    flyer_url=flyer_url,
                    image_url=image_url,
                )
            )
    return out


def _unit_price_items(body: str) -> list[tuple[str, str]]:
    """Keep each product paired with the printed evidence for its own price."""
    # Two independent frozen products on the same panel. Each has a full name
    # and its own numbered reference. Never use the other's price to confirm it.
    frozen_pair = "CROQUETAS CASERAS “MAHESO”" in body and "TENDERS “FRIPOZO”" in body
    if frozen_pair:
        parts = re.split(r"\(1\)\s+O\s+(?=TENDERS “FRIPOZO”)", body)
        if len(parts) != 2:
            return []
    else:
        parts = _FILLING_SPLIT.split(body)
    if len(parts) == 1:
        name = _single_product_name(body, needs_size=True)
        if not name or name.startswith("SABOR "):
            return []
        return [(name, body)]
    if len(parts) != 2:
        return []
    first = _single_product_name(parts[0], needs_size=True)
    second_parts = _SECOND_ALTERNATIVE_RE.split(parts[1], maxsplit=1)
    if not first or len(second_parts) != 2:
        return []
    filling, prices = second_parts
    refs = list(_NUMBERED_PRICE.finditer(prices))
    if [m[1] for m in refs] != ["1", "2"] or len(_UNIT_PRICE_RE.findall(body)) != 2:
        return []
    if not frozen_pair:
        base = _FILLING_BASE.match(first)
        if not base:
            return []
        filling = re.sub(r"\.\*+(?=\s)", "", filling)
        filling = f"{base[1]} {filling}"
    second = _single_product_name(filling, needs_size=True)
    if not second:
        return []
    return [(first, refs[0][2]), (second, refs[1][2])]


def _parse_antes_ahora(
    text: str,
    *,
    category_code: str,
    flyer_url: str,
    image_url: str | None = None,
) -> list[ProductObservation]:
    """Parse `ANTES:`/`AHORA:` lines: integer parts before each label, cents after them.

    The OCR of two-column layouts sometimes scrambles the order into `14 11 € ANTES:`; the
    two integers then arrive together (regular first) and the cents list `,,95 ,95` supplies
    the decimals in the same order. A line whose scaffold removal leaves no name (a pure
    price banner) yields nothing, because there is no sku to key the product by. Nor does a
    page with more than one pair or whose name is not one product: which price goes with
    which name cannot be told.
    """
    if len(re.findall(r"ANTES\s*:", text, re.IGNORECASE)) != 1:
        return []
    if len(re.findall(r"AHORA\s*:", text, re.IGNORECASE)) != 1:
        return []
    pair = _B_PAIR_INTS_RE.search(text)
    if pair is not None:
        antes_int, ahora_int = int(pair.group(1)), int(pair.group(2))
        scaffold = _B_PAIR_INTS_RE.sub(" ", text, count=1)
    else:
        antes = _B_BEFORE_RE.search(text)
        ahora = _B_NOW_RE.search(text)
        if antes is None or ahora is None:
            return []
        antes_int, ahora_int = int(antes.group(1)), int(ahora.group(1))
        scaffold = _B_NOW_RE.sub(" ", _B_BEFORE_RE.sub(" ", text, count=1), count=1)
    cents = [match.group(1) for match in _CENTS_RE.finditer(scaffold)]
    if len(cents) < 2:
        return []
    regular = (Decimal(antes_int) + Decimal(cents[0]) / Decimal(100)).quantize(PRICE_STEP)
    price = (Decimal(ahora_int) + Decimal(cents[1]) / Decimal(100)).quantize(PRICE_STEP)
    name = _single_product_name(scaffold, needs_size=False)
    if name is None:
        return []
    base_quantity, base_unit, pack_count = parse_dia_size(name)
    return [
        _eleclerc_observation(
            name,
            price=price,
            regular_price=regular,
            price_per_unit=None,
            base_quantity=base_quantity,
            base_unit=base_unit,
            pack_count=pack_count,
            category_code=category_code,
            flyer_url=flyer_url,
            image_url=image_url,
        )
    ]


def _after_promotions(text: str) -> str:
    """What follows the last promotion or legal note of a block: the product's own text."""
    end = 0
    for match in _PROMO_RE.finditer(text):
        end = match.end()
    return text[end:]


def _single_product_name(text: str, *, needs_size: bool) -> str | None:
    """The product name of a block, or None when the block is not exactly one product.

    Leading section titles and taglines in mixed case («Alimentación», «Dale juego a tu
    aura») go: a product name starts with an upper-case word or a quoted brand. A name with
    two brands, a toy age band, a price inside it, more than one size (or none, when a size
    is needed) or a leftover promotion holds more than one product, or none.
    """
    compact = re.sub(r"\s+", " ", text)
    if _SECOND_ALTERNATIVE_RE.search(compact) and " O " not in compact:
        # `100 g (1) , arándanos o trufa, 90 g (2)`: variants of different size, one price.
        return None
    name = _clean_product_text(text)
    words = name.split(" ")
    start = next((index for index, word in enumerate(words) if _is_heading_word(word)), None)
    if start is None:
        return None
    name = " ".join(words[start:]).strip(" .:;·-")
    sizes = len(_SIZE_MENTION_RE.findall(name))
    if (
        not name
        or len(name) > _MAX_NAME_LENGTH
        or name.count("“") > 1
        or name.count('"') > 2
        or _AGE_RE.search(name)
        or _INNER_PRICE_RE.search(name)
        or _PROMO_RE.search(name)
        or sizes > 1
        or (needs_size and sizes == 0)
    ):
        return None
    return name


def _is_heading_word(word: str) -> bool:
    """An upper-case word of two letters or more, quotes and punctuation aside."""
    letters = [char for char in word if char.isalpha()]
    return len(letters) >= 2 and all(char.isupper() for char in letters)


def _confirmed_one_unit_pack(
    text: str,
    price: Decimal,
    *,
    label: str,
    after: str,
    size: tuple[Decimal | None, str | None, int],
) -> bool:
    """Whether the price of a 1 kg or 1 l pack is confirmed without a printed unit price.

    The leaflet leaves out the unit price when it equals the price, so a 1 kg or 1 l pack
    needs another tie: its block laid out as the leaflet does (euro integer, then the one
    name, no other price) and either a label stating the same unit (`EL LITRO` beside
    «1 litro») or the second-unit refund right after it agreeing with the price
    (`0 € ACUMULA ,22 … 20 %` for 1,09 €).
    """
    base_quantity, base_unit, pack_count = size
    if base_quantity is None or base_unit not in ("kg", "l"):
        return False
    if base_quantity * max(pack_count, 1) != 1 or _UNIT_PRICE_RE.search(text):
        return False
    stripped = text.strip()
    leading = _LEADING_PRICE_RE.match(stripped)
    if leading is None or "€" in stripped[leading.end() :]:
        return False
    if any(_is_heading_word(word) for word in leading.group("lead").split()):
        return False
    if _LABEL_UNIT.get(label) == base_unit:
        return True
    refund = _REFUND_RE.match(after)
    if refund is None or not 0 < int(refund.group(3)) <= 100:
        return False
    amount = Decimal(refund.group(1)) + Decimal(refund.group(2)) / Decimal(100)
    expected = price * Decimal(refund.group(3)) / Decimal(100)
    return 0 < amount <= price and abs(expected - amount) <= PRICE_STEP


def _confirmed_unit_price(
    text: str,
    price: Decimal,
    base_quantity: Decimal | None,
    base_unit: str | None,
    pack_count: int,
) -> Decimal | None:
    """The printed kilo or litre price that agrees with price / size, if there is one."""
    if base_quantity is None or base_unit not in ("kg", "l") or base_quantity <= 0:
        return None
    expected = price / (base_quantity * max(pack_count, 1))
    for match in _UNIT_PRICE_RE.finditer(text):
        if _UNIT_OF_REFERENCE[match.group(1).lower()] != base_unit:
            continue
        printed = _decimal(match.group(2), PER_UNIT_STEP)
        if printed is None or printed <= 0:
            continue
        if abs(expected - printed) <= printed * _UNIT_PRICE_TOLERANCE + PRICE_STEP:
            return printed
    return None


def _clean_product_text(text: str) -> str:
    """Strip the price scaffold from an OCR line, keeping the product name.

    Unit prices in parentheses, `(1)`/`(2)` item markers, split euro integers, cents and
    unit labels disappear; in two-alternative lines (`... O ...`) the price at the end
    belongs to the last alternative, so only that one is kept.
    """
    cleaned = _KG_PARENS_RE.sub(" ", text)
    cleaned = _STANDALONE_INT_EUR_RE.sub(" ", cleaned)
    cleaned = _MARKER_RE.sub(" ", cleaned)
    cleaned = _CENTS_RE.sub(" ", cleaned)
    cleaned = cleaned.replace("€", " ")
    cleaned = _UNIT_LABELS_RE.sub(" ", cleaned)
    cleaned = _B_LABELS_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .:;·-")
    if " O " in cleaned:
        cleaned = cleaned.rsplit(" O ", 1)[-1].strip(" .:;·-")
    return cleaned


def _eleclerc_observation(
    name: str,
    *,
    price: Decimal,
    regular_price: Decimal | None,
    price_per_unit: Decimal | None,
    base_quantity: Decimal | None,
    base_unit: str | None,
    pack_count: int,
    category_code: str,
    flyer_url: str,
    image_url: str | None = None,
) -> ProductObservation:
    return ProductObservation(
        sku=f"eleclerc-{_slug(name)}",
        name=name,
        packaging=None,
        url=flyer_url,
        category_code=category_code,
        base_quantity=base_quantity,
        base_unit=base_unit,
        pack_count=pack_count,
        price=price,
        price_per_unit=price_per_unit,
        image_url=image_url,
        regular_price=regular_price,
        is_temporary=False,
        valid_from=None,
        valid_until=None,
    )


def _slug(text: str) -> str:
    """Deterministic ascii slug of a Spanish product name (accents folded, dashes joined)."""
    return _title_key(text) or "item"


def _title_key(text: str) -> str:
    normalized = unicodedata.normalize("NFD", text.casefold())
    ascii_text = "".join(char for char in normalized if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")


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
