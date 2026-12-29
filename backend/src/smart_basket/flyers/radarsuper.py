"""The official flyers of a chain as RadarSuper serves them: the list for a province, and each
page's picture and dates.

RadarSuper (`radarsuper.com`, `robots.txt`: `Allow: /`; `/api/`, `/cuenta/`, `/buscar?` and
`/alternativas/` disallowed and never touched) republishes the chains' official flyers page by
page (decision 0006). Only `/folletos/...` pages and their `/img/s/chain-leaflets/...` pictures
are read, one request at a time with the crawl's pause.
"""

from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass
from datetime import date
from time import monotonic, sleep

from smart_basket.ingestion.http import Fetcher

BASE_URL = "https://radarsuper.com"
# A throttled refresh delivered 103 HTML documents in 39 minutes on December 28.
# Pace subsequent documents across both chains, accounting for time spent on pictures.
THROTTLED_DOCUMENT_SECONDS = 25.0

_MONTHS = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}

_CARD = re.compile(
    r'<a[^>]+href="/folletos/(?P<chain>[a-z0-9-]+)/(?P<slug>[^"?/]+)"[^>]*>(?P<body>.*?)</a>', re.S
)
_PAGES = re.compile(r"(\d+)\s*(?:\|\s*)?pág")
_SHORT_RANGE = re.compile(r"(\d{1,2})/(\d{1,2})\s*→\s*(\d{1,2})/(\d{1,2})")
_COUNTER = re.compile(r"(\d+)<!-- --> / <!-- -->(\d+)")
_IMAGE = re.compile(r'src="(/img/s/chain-leaflets/[^"]+)"')
_VALIDITY = re.compile(r'class="visor_fechas[^"]*"[^>]*>(.*?)</p>', re.S)
_LONG_RANGE = re.compile(
    r"del\s+(\d{1,2})(?:\s+de\s+([a-záéíóú]+))?(?:\s+de\s+(\d{4}))?\s+al\s+(\d{1,2})\s+de\s+"
    r"([a-záéíóú]+)(?:\s+de\s+(\d{4}))?",
    re.I,
)


@dataclass(frozen=True, slots=True)
class FlyerRef:
    """An official flyer listed for a province, with the dates of its card."""

    chain: str
    slug: str
    title: str
    pages: int
    valid_from: date
    valid_until: date


@dataclass(frozen=True, slots=True)
class FlyerPage:
    """One page of a flyer: its picture, the page count and the flyer's printed dates."""

    number: int
    pages: int
    image_url: str | None
    valid_from: date | None
    valid_until: date | None


def _text(fragment: str) -> str:
    plain = html_lib.unescape(re.sub(r"<[^>]+>", " | ", fragment))
    return re.sub(r"(\s*\|\s*)+", " | ", plain).strip(" |")


def _closest_range(sd: int, sm: int, ed: int, em: int, today: date) -> tuple[date, date]:
    """The years of a «dd/mm → dd/mm» range: the one nearest to `today`."""
    best: tuple[int, date, date] | None = None
    for year in (today.year - 1, today.year, today.year + 1):
        start = date(year, sm, sd)
        end = date(year if (em, ed) >= (sm, sd) else year + 1, em, ed)
        gap = (
            0 if start <= today <= end else min(abs((start - today).days), abs((end - today).days))
        )
        if best is None or gap < best[0]:
            best = (gap, start, end)
    assert best is not None
    return best[1], best[2]


def parse_index(page: str, chain: str, today: date) -> list[FlyerRef]:
    """The chain's official flyers on a RadarSuper flyer list, without RadarSuper's own.

    RadarSuper also lists its weekly «Editorial» of price drops; only the chain's own flyers
    («Folleto oficial») are kept.
    """
    found: dict[str, FlyerRef] = {}
    for match in _CARD.finditer(page):
        if match["chain"] != chain or match["slug"] in found:
            continue
        body = _text(match["body"])
        if "Folleto oficial" not in body:
            continue
        pages = _PAGES.search(body)
        dates = _SHORT_RANGE.search(body)
        if pages is None or dates is None:
            continue
        parts = [part.strip() for part in body.split("|")]
        official = next(i for i, part in enumerate(parts) if part.startswith("Folleto oficial"))
        title = parts[official + 1] if official + 1 < len(parts) else match["slug"]
        sd, sm, ed, em = (int(value) for value in dates.groups())
        try:
            start, end = _closest_range(sd, sm, ed, em, today)
        except ValueError:
            continue
        found[match["slug"]] = FlyerRef(
            chain=chain,
            slug=match["slug"],
            title=title,
            pages=int(pages.group(1)),
            valid_from=start,
            valid_until=end,
        )
    return list(found.values())


def parse_range(text: str, today: date) -> tuple[date, date] | None:
    """«del 1 al 14 de diciembre de 2026», «del 24 de noviembre al 10 de diciembre de 2026»."""
    match = _LONG_RANGE.search(text)
    if match is None:
        return None
    sd, s_month, s_year, ed, e_month, e_year = match.groups()
    end_month = _MONTHS.get(e_month.lower())
    start_month = _MONTHS.get(s_month.lower()) if s_month else end_month
    if end_month is None or start_month is None:
        return None
    try:
        if e_year is None and s_year is None:
            return _closest_range(int(sd), start_month, int(ed), end_month, today)
        end_year = int(e_year) if e_year else int(s_year)  # type: ignore[arg-type]
        start_year = int(s_year) if s_year else end_year - (start_month > end_month)
        return date(start_year, start_month, int(sd)), date(end_year, end_month, int(ed))
    except ValueError:
        return None


def parse_page(page: str, number: int, today: date) -> FlyerPage:
    """The picture, page count and printed dates of one flyer page."""
    counter = _COUNTER.search(page)
    image = _IMAGE.search(page)
    validity = _VALIDITY.search(page)
    dates = parse_range(_text(validity.group(1)), today) if validity else None
    return FlyerPage(
        number=number,
        pages=int(counter.group(2)) if counter else number,
        image_url=BASE_URL + html_lib.unescape(image.group(1)) if image else None,
        valid_from=dates[0] if dates else None,
        valid_until=dates[1] if dates else None,
    )


class RadarSuperFlyers:
    """Reads flyer lists, pages and pictures through the crawl's polite fetcher."""

    def __init__(self, fetcher: Fetcher) -> None:
        self._fetcher = fetcher
        self._next_document = 0.0

    def _document(self, url: str) -> str:
        remaining = self._next_document - monotonic()
        if remaining > 0:
            sleep(remaining)
        try:
            return self._fetcher.get(url).text
        finally:
            if self._fetcher.rate_limited:
                self._next_document = monotonic() + THROTTLED_DOCUMENT_SECONDS

    def index(self, chain: str, province: str, today: date) -> list[FlyerRef]:
        url = f"{BASE_URL}/folletos/{chain}/provincia/{province}"
        return parse_index(self._document(url), chain, today)

    def page(self, chain: str, slug: str, number: int, today: date) -> FlyerPage:
        url = f"{BASE_URL}/folletos/{chain}/{slug}" + (f"?pagina={number}" if number > 1 else "")
        return parse_page(self._document(url), number, today)

    def picture(self, url: str) -> bytes:
        if not url.startswith(f"{BASE_URL}/img/s/chain-leaflets/"):
            raise ValueError(f"not a flyer picture: {url}")
        return self._fetcher.get(url).content

    def close(self) -> None:
        self._fetcher.close()
