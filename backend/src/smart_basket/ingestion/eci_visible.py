"""Import one Madrid day's visible ECI listing fragments without making HTTP requests."""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from smart_basket.ingestion.base import CrawlError, Observation, ProductObservation
from smart_basket.ingestion.elcorteingles import (
    BASE_URL,
    DEFAULT_SECTIONS,
    PRICE_STEP,
    STORE_PREFIX,
    ElCorteInglesAdapter,
    add_eci_product,
    build_eci_product,
    online_listing_zone,
    parse_eci_categories,
)

_ZONE = "24001"
_ROOT = f"{BASE_URL}{STORE_PREFIX}/"
_SECTIONS = dict(DEFAULT_SECTIONS)
_LISTING = re.compile(re.escape(_ROOT) + r"([a-z-]+)/(?:[1-9][0-9]*/)?")
_PRODUCT = re.compile(re.escape(_ROOT) + r"(B[0-9]+)-[a-zA-Z0-9_-]+/")
_PHOTO = re.compile(
    r"https://cdn\.grupoelcorteingles\.es/SGFM/(?:[\w-]+/)*[\w-]+\.(?:jpg|jpeg|png|webp)",
    re.ASCII | re.I,
)
_AMOUNT = r"([0-9]{1,6}(?:,[0-9]{1,2})?)\s*€"
_PRICE = re.compile(_AMOUNT + r"(?:\s*/\s*(Kg|Unidad|Litro))?", re.I)
_MEASURE = re.compile(_AMOUNT + r"\s*/\s*([a-záéíóú]+(?: [a-záéíóú]+)*|100 (?:gr|ml)\.)", re.I)
_FIELDS = {"zone", "section", "total", "count", "rows", "url", "at"}


@dataclass(frozen=True, slots=True)
class SectionReport:
    slug: str
    fragments: int
    distinct: int
    total: int | None

    @property
    def complete(self) -> bool:
        return self.total is not None and self.distinct >= self.total


def _text(value: object) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("Invalid card or listing text")
    return value


def _money(amount: str) -> Decimal:
    return Decimal(amount.replace(",", ".")).quantize(PRICE_STEP)


def _prices(text: str) -> tuple[Decimal, bool, Decimal | None]:
    # A discounted card displays the selling price first and the struck price below.
    lines = text.strip().splitlines()
    if not 1 <= len(lines) <= 2 or not (current := _PRICE.fullmatch(lines[0].strip())):
        raise ValueError("Invalid selling price")
    price = _money(current[1])
    if price <= 0:
        raise ValueError("Non-positive selling price")
    original = None
    if len(lines) == 2:
        previous = _PRICE.fullmatch(lines[1].strip())
        if not previous or (previous[2] and not current[2]) or _money(previous[1]) <= price:
            raise ValueError("Invalid original price")
        original = _money(previous[1])
    # The 9 x 33 cl pack labelled "8,65 € / Litro" totals 8.65 in the
    # guest cart. Only a kg label can indicate a variable-weight purchase.
    return price, (current[2] or "").lower() == "kg", original


def _product(row: object, slug: str) -> ProductObservation:
    if not isinstance(row, list) or len(row) not in (7, 8):
        raise ValueError("Expected seven fields and an optional availability flag per card")
    url, name, packaging, prices, measure, titles, photo = row[:7]
    # Historical captures predate the stock flag.
    available = row[7] if len(row) == 8 else True
    if type(available) is not bool:
        raise ValueError("Expected a boolean availability flag")
    link = _PRODUCT.fullmatch(_text(url))
    if not link or (_text(photo) and not _PHOTO.fullmatch(photo)):
        raise ValueError("Invalid product or image URL")
    name = " ".join(_text(name).split())
    if not name or not isinstance(titles, list):
        raise ValueError("Missing product name or invalid promotional titles")
    price, loose, original = _prices(_text(prices))
    stated_price = stated_unit = None
    if _text(measure):
        match = _MEASURE.fullmatch(" ".join(measure.split()))
        if not match:
            raise ValueError("Invalid unit price")
        # ECI also displays prices per dose, dozen, etc. Only kg and l check sizes.
        stated_unit = {"kg": "kg", "litro": "l", "l": "l"}.get(match[2].lower())
        if stated_unit:
            stated_price = _money(match[1]) or None
    return build_eci_product(
        sku=link[1],
        name=name[:1].upper() + name[1:],
        packaging=" ".join(_text(packaging).split()) or None,
        url=url,
        category_code=f"{slug}/general",
        price=price,
        loose=loose,
        stated_price=stated_price,
        stated_unit=stated_unit,
        original=original,
        titles=[" ".join(_text(title).split()) for title in titles],
        image_url=photo or None,
        available=available,
    )


def _fragment(path: Path) -> tuple[str, datetime, int, list, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or data.keys() != _FIELDS
        or not isinstance(data["zone"], str)
        or online_listing_zone(_ZONE, data["zone"]) != data["zone"]
    ):
        raise ValueError("Expected an online ECI listing for 24001 or 28224")
    url = _LISTING.fullmatch(_text(data["url"]))
    if not url or url[1] not in _SECTIONS:
        raise ValueError("Unknown ECI listing URL")
    slug = url[1]
    # The visible heading "Desayunos Dulces y pan" lacks the menu's comma.
    heading = " ".join(_text(data["section"]).split()).replace(",", "").casefold()
    if heading != _SECTIONS[slug].replace(",", "").casefold():
        raise ValueError(f"Section heading does not match {slug}")
    rows = data["rows"]
    if (
        not isinstance(rows, list)
        or type(data["count"]) is not int
        or not 0 < len(rows) == data["count"] < 10000
        or type(data["total"]) is not int
        or not 0 < data["total"] < 10000
    ):
        raise ValueError(f"Invalid card count or section total in {slug}")
    try:
        at = datetime.fromisoformat(_text(data["at"]))
        if at.tzinfo is None:
            raise ValueError
        at = at.astimezone(UTC)
    except ValueError, OverflowError:
        raise ValueError(f"Invalid capture time in {slug}") from None
    if at > datetime.now(UTC):
        raise ValueError(f"Future capture time in {slug}")
    return slug, at, data["total"], rows, data["zone"]


class EciVisibleAdapter:
    """Validate once so a reviewed set of files cannot change during publication."""

    chain_code = ElCorteInglesAdapter.chain_code
    zone_kind = ElCorteInglesAdapter.zone_kind

    def __init__(self, directory: Path, *, require_stock: bool = False) -> None:
        if not directory.is_dir():
            raise ValueError("Expected a directory of visible ECI listings")
        madrid = ZoneInfo("Europe/Madrid")
        products: dict[str, dict[str, ProductObservation]] = {slug: {} for slug in _SECTIONS}
        totals: dict[str, int] = {}
        fragments = dict.fromkeys(_SECTIONS, 0)
        self.captured_at: datetime | None = None
        self.source_zone: str | None = None
        for path in sorted(directory.glob("*.json")):
            slug, at, total, rows, label = _fragment(path)
            if self.source_zone is not None and label != self.source_zone:
                raise ValueError("Mixed 24001 and 28224 in the same ECI capture")
            self.source_zone = label
            if (
                self.captured_at is not None
                and self.captured_at.astimezone(madrid).date() != at.astimezone(madrid).date()
            ):
                raise ValueError("Listings span multiple Madrid dates")
            # One run has one timestamp. Never advance an early card to the end of the run.
            self.captured_at = min(self.captured_at or at, at)
            if totals.setdefault(slug, total) != total:
                raise ValueError(f"Inconsistent section totals in {slug}")
            fragments[slug] += 1
            for index, row in enumerate(rows, 1):
                try:
                    if require_stock and (not isinstance(row, list) or len(row) != 8):
                        raise ValueError("A live capture must state availability")
                    product = _product(row, slug)
                except ValueError as exc:
                    location = f"{slug} fragment {fragments[slug]}, row {index}"
                    raise ValueError(f"{location}: {exc}") from exc
                add_eci_product(products[slug], product)
        self.sections = tuple(
            SectionReport(slug, fragments[slug], len(products[slug]), totals.get(slug))
            for slug in _SECTIONS
        )
        self.complete = all(section.complete for section in self.sections)
        # Count a shared SKU in each listing, then use the HTML adapter's category order.
        self._products: dict[str, ProductObservation] = {}
        for section in products.values():
            for product in section.values():
                add_eci_product(self._products, product)

    def crawl(self, zone_code: str, *, max_categories: int | None = None) -> Iterator[Observation]:
        if zone_code != _ZONE or max_categories is not None:
            yield CrawlError(_ROOT, "Visible ECI import requires a full run for 24001")
            return
        if not self.complete:
            for section in self.sections:
                if not section.complete:
                    yield CrawlError(
                        f"{_ROOT}{section.slug}/",
                        f"Only {section.distinct} of {section.total or 'unknown'} products found",
                    )
            return
        for slug, name in DEFAULT_SECTIONS:
            yield from parse_eci_categories("", l1_code=slug, l1_name=name)
        yield from self._products.values()
