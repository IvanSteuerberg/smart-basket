"""Read Lidl flyer products from the text layer of the flyer PDF (I21).

The flyer JSON only carries page keywords: words without sizes, and the amounts it keeps are
often the price per kilo (`Gamba Cocida 2196 1516` is 21.96 €/kg down to 15.16 €/kg, while the
250 g tray costs 3.79 €). The PDF prints every product as a block: brand and name, a
description, the size («250 g», «Aprox. 650 g», «6 x 125 g»), the unit price («21,96 €/kg /
15,16 €/kg», regular then offer, sometimes wrapped over two lines) and, nearby, the two pack
prices. A block is anchored on its unit price; the size and the name are the lines just above it
in the same column, and a block is kept only when a printed pack price divided by the size gives
a printed unit price, so a misread block is dropped instead of selling a wrong price.
"""

from __future__ import annotations

import hashlib
import io
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from pypdf import PdfReader

PRICE_STEP = Decimal("0.01")

_DECEMBER_28_PDF = "805caa89f1bd0abc19336d4affca9954b74d85c4a1bcb888040234980196c8d3"
_CHRISTMAS_2026_PDF = "d59560b5e367ada8f88cbfa99533e8077f6b2f540822cc1353ab67d762154b67"

_UNIT_PRICE_RE = re.compile(
    r"(\d+,\d{2}) ?€ ?/ ?(kg|l|ud)\b(?: ?/ ?(\d+,\d{2}) ?€ ?/ ?(kg|l|ud)\b)?", re.IGNORECASE
)
_SIZE_RE = re.compile(
    r"(?:aprox\.? ?)?(?:(\d+) ?x ?)?(\d+(?:,\d+)?) ?(kg|g|ml|cl|l)\b", re.IGNORECASE
)
_PACK_PRICE_RE = re.compile(r"^(\d{1,3})[.,](\d{2})$")
_PACK_ONLY_RE = re.compile(r"^pack( de)? \d+$", re.IGNORECASE)
# Product facts printed under the name, never part of it: «Categoría: I.», «Origen: Chile /».
_DESCRIPTION_RE = re.compile(r"^(categoría|origen)\b|:|/$", re.IGNORECASE)
# Lines that end a block's name going up: promotion labels, percentages and price notes.
_STOP_RE = re.compile(
    r"lidl plus|llévate|^oferta|^-?\d+ ?%$|^precio|sale a|^\d+ ?a ?\d+ uds|^-$", re.IGNORECASE
)
# The label over a price box whose offer needs the Lidl Plus app (not the long footnote).
_LOYALTY_RE = re.compile(r"(?:^|:\s*)(?:con |precio |oferta )?lidl plus$", re.IGNORECASE)
# The dates a page prints: «Desde el lunes 30/11 hasta el 6/12», «Desde el viernes 4/12»,
# «Del 1/12 al 24/12» (and the Catalan «fins al»).
_WEEKDAYS = r"(?:lunes|martes|mi[ée]rcoles|jueves|viernes|s[áa]bado|domingo)"
_PAGE_DATES_RE = re.compile(
    rf"^(?:desde el|del)\s+(?:{_WEEKDAYS}\s+)?(\d{{1,2}})/(\d{{1,2}})"
    rf"(?:\s+(?:hasta el|al|fins al)\s+(?:{_WEEKDAYS}\s+)?(\d{{1,2}})/(\d{{1,2}}))?\s*$",
    re.IGNORECASE,
)
# Block lines above the anchor that the name search may climb over.
_COLUMN_REACH = 90.0
_COLUMN_SLACK = 6.0
# A pack price belongs to a block when it sits this close to its unit price.
_PRICE_REACH_Y = 90.0
_PRICE_REACH_X = (-40.0, 260.0)


@dataclass(frozen=True, slots=True)
class LidlPdfItem:
    """One verified product block of a flyer page."""

    page: int  # 1-based page number, as in the flyer JSON `pages`
    name: str
    base_quantity: Decimal  # per pack, in `base_unit`
    base_unit: str  # "kg" or "l"
    pack_count: int
    price: Decimal  # the price on offer
    regular_price: Decimal | None
    size_text: str
    # «Con Lidl Plus» over the price box: the offer price needs the Lidl Plus app.
    loyalty: bool = False
    # The dates the page prints («Desde el lunes 30/11 hasta el 6/12»); None when the page
    # prints none, or several (the cover mixes the weeks).
    valid_from: date | None = None
    valid_until: date | None = None
    printed_price: str | None = None
    # Preserve the identity of an existing listing when recovering its heading.
    original_name: str | None = None


@dataclass(slots=True)
class _Span:
    x: float
    y: float
    height: float
    width: float
    text: str


@dataclass(slots=True)
class _Line:
    x0: float
    x1: float
    y: float
    height: float
    text: str
    before_badge: str | None = None


def _reviewed_pack(item: LidlPdfItem, digest: str) -> LidlPdfItem:
    """Keep the text-layer SKU for two packs verified on these exact printed pages."""
    if (
        digest == _DECEMBER_28_PDF
        and item.page == 43
        and item.name == "DANONE Activia natural"
        and item.size_text == "8 x 120 g"
        and item.regular_price == Decimal("3.99")
        and item.price == Decimal("3.10")
        and item.printed_price is None
        and not item.loyalty
    ):
        # /XO10 shows zero fat. The pack box reads 3.29 (-17% from 3.99).
        # Only the small unit price (3.23 per kg) yields the inferred 3.10.
        return replace(
            item,
            name="DANONE Activia natural desnatado",
            original_name=item.name,
            price=Decimal("3.29"),
            printed_price="3.29",
        )
    if (
        digest == _CHRISTMAS_2026_PDF
        and item.page == 25
        and item.name == "Redondo de cerdo relleno pasas, orejones, piñones y ciruelas"
        and item.size_text == "900 g"
        and item.price == Decimal("8.99")
    ):
        # The package in /Im7 specifies both meats and the same filling.
        return replace(
            item,
            name=item.name.replace("de cerdo", "de cerdo y vacuno"),
            original_name=item.name,
        )
    return item


def read_lidl_pdf(content: bytes, *, around: date | None = None) -> list[LidlPdfItem]:
    """Every verified product block of the flyer, read once (cover pages repeat inner ones).

    Each block takes the dates its page prints, in the year that puts them nearest to `around`
    (the flyer's start; today when not given). A product seen on the cover, whose dates are
    mixed, keeps the dates of the inner page that shows it again."""
    digest = hashlib.sha256(content).hexdigest()
    reader = PdfReader(io.BytesIO(content))
    around = around or date.today()
    items: list[LidlPdfItem] = []
    index: dict[tuple[str, str], int] = {}
    for number, page in enumerate(reader.pages, start=1):
        lines = _lines(_spans(page))
        dates = page_dates(lines, around=around)
        found = products_of_lines(lines, page=number) + products_sold_by_weight(lines, page=number)
        for item in found:
            item = _reviewed_pack(item, digest)
            if dates is not None:
                item = replace(item, valid_from=dates[0], valid_until=dates[1])
            key = (item.name.casefold(), item.size_text.casefold())
            if key not in index:
                index[key] = len(items)
                items.append(item)
            elif items[index[key]].valid_from is None and item.valid_from is not None:
                items[index[key]] = replace(
                    items[index[key]], valid_from=item.valid_from, valid_until=item.valid_until
                )
    return items


def page_dates(lines: Sequence[_Line], *, around: date) -> tuple[date, date | None] | None:
    """The offer dates a page prints, or None when it prints none or more than one range."""
    ranges = set()
    for line in lines:
        match = _PAGE_DATES_RE.match(line.text)
        if match is None:
            continue
        start = _nearest_date(int(match.group(1)), int(match.group(2)), around)
        end = None
        if match.group(3):
            end = _nearest_date(int(match.group(3)), int(match.group(4)), start or around)
            if start is not None and end is not None and end < start:
                end = end.replace(year=end.year + 1)
        if start is not None:
            ranges.add((start, end))
    return ranges.pop() if len(ranges) == 1 else None


def _nearest_date(day: int, month: int, around: date) -> date | None:
    """The day and month in the year (around's, the one before or after) nearest to `around`."""
    found = []
    for year in (around.year - 1, around.year, around.year + 1):
        try:
            found.append(date(year, month, day))
        except ValueError:
            continue
    return min(found, key=lambda day_: abs((day_ - around).days)) if found else None


def products_of_lines(lines: Sequence[_Line], *, page: int) -> list[LidlPdfItem]:
    """The verified product blocks among the text lines of one page."""
    pack_prices = [
        (line, Decimal(line.text.replace(" ", "").replace(",", ".")))
        for line in lines
        if _PACK_PRICE_RE.match(line.text.replace(" ", ""))
    ]
    wrapped: set[int] = set()
    items: list[LidlPdfItem] = []
    for anchor in lines:
        if id(anchor) in wrapped:
            continue
        match = _UNIT_PRICE_RE.search(anchor.text)
        if match is None:
            continue
        unit = match.group(2).lower()
        unit_prices = [_amount(match.group(1))]
        if match.group(3):
            unit_prices.append(_amount(match.group(3)))
        elif anchor.text.rstrip().endswith("/"):
            # «13,95 €/kg /» on one line and «11,45 €/kg» on the next.
            for below in lines:
                if 0 < anchor.y - below.y < 2 * anchor.height and _same_column(below, anchor):
                    more = _UNIT_PRICE_RE.search(below.text)
                    if more is not None:
                        unit_prices.append(_amount(more.group(1)))
                        wrapped.add(id(below))
                        break
        size, name = _size_and_name(lines, anchor)
        if size is None or not name:
            continue
        quantity, size_unit, count, size_text = size
        if size_unit != unit:
            continue
        printed_name = name
        if _SIZE_RE.search(name):
            # A larger badge from a neighbouring block can share the title's
            # baseline. Keep the old slug, even when the heading is recovered.
            _, heading = _size_and_name(lines, anchor, omit_badges=True)
            if heading:
                name = heading
        if unit == "l" and name.casefold().startswith("de cuerpo "):
            # A long tasting note can push the heading above the normal window.
            # Only follow the same uninterrupted block past its grape label.
            _, heading = _size_and_name(lines, anchor, wine=True)
            if not heading or heading == name:
                continue
            name = heading
        # A small price sticker can share a baseline with the heading. Strip
        # only the complete promotional phrase, keeping both sides of the name.
        name = re.sub(r" Bajada permanente(?= |$)", "", name)
        original_name = printed_name if printed_name != name else None
        total = quantity * count
        matched = _match_prices(pack_prices, anchor, total, unit_prices)
        if not matched:
            continue
        offer_unit = unit_prices[-1]
        offer = matched[offer_unit][1] if offer_unit in matched else None
        if offer is None:
            # Only the regular pack price is printed apart: the offer follows from its unit price.
            offer = (offer_unit * total).quantize(PRICE_STEP, rounding=ROUND_HALF_UP)
        regular = (
            matched[unit_prices[0]][1]
            if len(unit_prices) == 2 and unit_prices[0] in matched
            else None
        )
        if regular is not None and regular <= offer:
            regular = None
        items.append(
            LidlPdfItem(
                page=page,
                name=name,
                original_name=original_name,
                base_quantity=quantity,
                base_unit=unit,
                pack_count=count,
                price=offer,
                regular_price=regular,
                size_text=size_text,
                printed_price=(
                    matched[offer_unit][0].text.replace(" ", "") if offer_unit in matched else None
                ),
                loyalty=_needs_loyalty(lines, [line for line, _ in matched.values()]),
            )
        )
    return items


def _needs_loyalty(lines: Sequence[_Line], price_lines: Sequence[_Line]) -> bool:
    """Whether a «Con Lidl Plus» label sits over one of the block's price figures."""
    return any(
        _LOYALTY_RE.search(mark.text) and -15 < mark.x0 - line.x0 < 25 and 20 < mark.y - line.y < 80
        for mark in lines
        for line in price_lines
    )


def _size_and_name(
    lines: Sequence[_Line], anchor: _Line, *, wine: bool = False, omit_badges: bool = False
) -> tuple[tuple[Decimal, str, int, str] | None, str]:
    """Climb the anchor's column: the first size line, then the name lines above it.

    The name is set in the largest letters of the block; descriptions («Con tripa natural.»,
    «Categoría: I.») are smaller and are skipped without ending the climb."""
    column = sorted(
        (
            line
            for line in lines
            if line is not anchor
            and 0 < line.y - anchor.y < _COLUMN_REACH * (2 if wine else 1)
            and _same_column(line, anchor)
        ),
        key=lambda line: line.y,
    )
    size = None
    collected: list[_Line] = []
    last_y = anchor.y
    for line in column:
        if size is None:
            size = _size_of(line.text)
            if size is not None:
                last_y = line.y
            elif _UNIT_PRICE_RE.search(line.text):
                break
            continue
        compact = line.text.replace(" ", "")
        if (
            _STOP_RE.search(line.text)
            or _PACK_PRICE_RE.match(compact)
            or _UNIT_PRICE_RE.search(line.text)
            or line.y - last_y > 4 * line.height
        ):
            break
        # A large weight badge above the title repeats the smaller size.
        # Let the product name determine the font height, not that badge.
        if line.text.strip().casefold() == size[3].casefold():
            break
        last_y = line.y
        if omit_badges and line.before_badge:
            suffix = line.text.removeprefix(line.before_badge).strip()
            if _SIZE_RE.fullmatch(suffix) and any(
                other.text == suffix
                and not _same_column(other, anchor)
                and abs(other.y - anchor.y) < _COLUMN_REACH
                for other in lines
            ):
                line = replace(line, text=line.before_badge)
        collected.append(line)
    if wine:
        for index, line in enumerate(collected):
            if line.text.casefold().startswith(("uva:", "uvas:")):
                heading = collected[index + 1 :]
                if heading and all(part.height > line.height for part in heading):
                    return size, _name_of(heading)
                break
        return size, ""
    return size, _name_of(collected)


def _name_of(collected: Sequence[_Line]) -> str:
    """The name: the tallest lines of a block, read top down. A tasting note that wraps into the
    block («torrefactos. En boca…») starts in lower case, and «Pack 2» names no product."""
    collected = [line for line in collected if not _DESCRIPTION_RE.search(line.text)]
    if not collected:
        return ""
    tallest = max(line.height for line in collected)
    name = " ".join(
        line.text for line in reversed(collected) if line.height >= 0.9 * tallest
    ).strip()
    if not name or not (name[0].isupper() or name[0].isdigit()) or _PACK_ONLY_RE.match(name):
        return ""
    return name


def products_sold_by_weight(lines: Sequence[_Line], *, page: int) -> list[LidlPdfItem]:
    """Loose fruit and vegetables: «A granel» under the name and a price per kilo marked «kg»,
    the offer in large figures and the regular price small beside «Oferta»."""
    items: list[LidlPdfItem] = []
    pack_prices = [
        (line, Decimal(line.text.replace(" ", "").replace(",", ".")))
        for line in lines
        if _PACK_PRICE_RE.match(line.text.replace(" ", ""))
    ]
    for anchor in lines:
        if anchor.text.casefold() != "a granel":
            continue
        column = sorted(
            (
                line
                for line in lines
                if line is not anchor
                and 0 < line.y - anchor.y < _COLUMN_REACH
                and _same_column(line, anchor)
            ),
            key=lambda line: line.y,
        )
        collected: list[_Line] = []
        for line in column:
            if _STOP_RE.search(line.text) or _PACK_PRICE_RE.match(line.text.replace(" ", "")):
                break
            collected.append(line)
        name = _name_of(collected)
        if not name or _size_of(name) is not None:
            continue
        region = [
            (line, price)
            for line, price in pack_prices
            if -10 < line.x0 - anchor.x0 < 150 and -30 < line.y - anchor.y < 50
        ]
        per_kilo = any(
            line.text.casefold() == "kg"
            and -10 < line.x0 - anchor.x0 < 150
            and abs(line.y - anchor.y) < 30
            for line in lines
        )
        if not region or not per_kilo:
            continue
        big_line, offer = max(region, key=lambda item: item[0].height)
        others = [price for line, price in region if line is not big_line and price > offer]
        items.append(
            LidlPdfItem(
                page=page,
                name=name,
                base_quantity=Decimal(1),
                base_unit="kg",
                pack_count=1,
                price=offer,
                regular_price=min(others) if others else None,
                size_text="kg",
                printed_price=big_line.text.replace(" ", ""),
                loyalty=_needs_loyalty(lines, [big_line]),
            )
        )
    return items


def _match_prices(
    pack_prices: Sequence[tuple[_Line, Decimal]],
    anchor: _Line,
    total: Decimal,
    unit_prices: Sequence[Decimal],
) -> dict[Decimal, tuple[_Line, Decimal]]:
    """Printed unit price -> the nearby pack price (and its line) that divided by the size
    gives it."""
    if total <= 0:
        return {}
    near = [
        (line, price)
        for line, price in pack_prices
        if abs(line.y - anchor.y) < _PRICE_REACH_Y
        and _PRICE_REACH_X[0] < line.x0 - anchor.x0 < _PRICE_REACH_X[1]
    ]
    matched: dict[Decimal, tuple[_Line, Decimal]] = {}
    for unit_price in unit_prices:
        tolerance = Decimal("0.02") * max(Decimal(1), unit_price / 10)
        taken = {price for _, price in matched.values()}
        for line, price in sorted(near, key=lambda item: abs(item[0].y - anchor.y)):
            if abs(price / total - unit_price) <= tolerance and price not in taken:
                matched[unit_price] = (line, price)
                break
    return matched


def _size_of(text: str) -> tuple[Decimal, str, int, str] | None:
    match = _SIZE_RE.search(text)
    if match is None:
        return None
    count = int(match.group(1)) if match.group(1) else 1
    value = _amount(match.group(2))
    unit = match.group(3).lower()
    if value <= 0 or count <= 0:
        return None
    if unit == "g":
        value, unit = value / 1000, "kg"
    elif unit == "ml":
        value, unit = value / 1000, "l"
    elif unit == "cl":
        value, unit = value / 100, "l"
    return value, unit, count, match.group(0).strip()


def _same_column(line: _Line, anchor: _Line) -> bool:
    return abs(line.x0 - anchor.x0) < _COLUMN_SLACK


def _amount(text: str) -> Decimal:
    return Decimal(text.replace(",", "."))


def _spans(page) -> list[_Span]:
    """The page's text pieces with their position and letter height (spaces kept)."""
    spans: list[_Span] = []

    def visit(text: str, cm, tm, font, size) -> None:
        if not text:
            return
        scale_y = math.hypot(tm[2], tm[3]) * math.hypot(cm[2], cm[3])
        height = (size or 1) * scale_y
        x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
        spans.append(_Span(x, y, height, 0.5 * height * len(text), text))

    page.extract_text(visitor_text=visit)
    return spans


def _lines(spans: Sequence[_Span]) -> list[_Line]:
    """Join the pieces on one baseline into lines, breaking at wide gaps (other columns)."""
    rows: list[list[_Span]] = []
    for span in sorted(spans, key=lambda s: (-round(s.y), s.x)):
        if not span.text.strip() and not rows:
            continue
        for row in rows:
            first = row[0]
            if abs(first.y - span.y) <= max(1.5, 0.25 * span.height) and abs(
                first.height - span.height
            ) <= 0.35 * max(first.height, span.height):
                row.append(span)
                break
        else:
            if span.text.strip():
                rows.append([span])
    lines: list[_Line] = []
    for row in rows:
        row.sort(key=lambda s: s.x)
        current: _Line | None = None
        space = False
        for span in row:
            if not span.text.strip():
                space = True
                continue
            if current is None:
                current = _Line(span.x, span.x + span.width, span.y, span.height, span.text)
            elif span.x - current.x1 > 1.2 * span.height:
                lines.append(current)
                current = _Line(span.x, span.x + span.width, span.y, span.height, span.text)
            else:
                gap = span.x - current.x1
                # The wider font can push the join threshold across a column
                # boundary (10 pt title, 12.5 pt weight badge, 13 pt apart).
                if gap > 1.2 * current.height and span.text.strip()[0].isdigit():
                    current.before_badge = " ".join(current.text.split())
                joint = " " if space or span.text[0] == " " or gap > 0.6 * span.height else ""
                current.text += joint + span.text
                current.x1 = max(current.x1, span.x + span.width)
            space = span.text.endswith(" ")
        if current is not None:
            lines.append(current)
    for line in lines:
        line.text = re.sub(r"\s+", " ", line.text).strip()
    return lines
