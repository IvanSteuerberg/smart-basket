"""Read a published ECI supermarket edition from its public iPaper viewer."""

import json
import re
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx

from smart_basket.flyers.radarsuper import parse_range

_PATH = r"(20[0-9]{2})/eci/gc/ofertivos/supermercado/([0-9]{2})([0-9]{2})/"
_WRAPPER = re.compile(r"https://eci\.contebio\.com/catalogos/" + _PATH)
_VIEWER = re.compile(
    r"https://viewer\.ipaper\.io/el-corte-ingles/" + _PATH + r"ecisupermercado([0-9]{4})q[12]/"
)
_TERMS = re.compile(
    r"\bprecios válidos (del \d{1,2}(?: de [a-z]+(?: de \d{4})?)? al \d{1,2} de [a-z]+ de \d{4})"
    r" en península y baleares(?:\.|$)",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Edition:
    url: str
    valid_from: date
    valid_until: date
    pages: tuple[str, ...]


def _start(url: str) -> date:
    match = _VIEWER.fullmatch(url) or _WRAPPER.fullmatch(url)
    if not match:
        raise ValueError("Not a public ECI supermarket edition")
    year, month, day, *issue = match.groups()
    if issue and issue[0] != month + year[-2:]:
        raise ValueError("Inconsistent edition identifier")
    try:
        return date(int(year), int(month), int(day))
    except ValueError as exc:
        raise ValueError("Invalid edition date") from exc


def valid_viewer_url(url: str) -> bool:
    try:
        _start(url)
    except ValueError:
        return False
    return _VIEWER.fullmatch(url) is not None


class _Document(HTMLParser):
    """Only take the catalog frame and static JSON. Never execute viewer scripts."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.frames: list[str] = []
        self.settings: list[dict] = []
        self._script = False
        self.feed(html)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._script = tag == "script"
        if tag == "iframe" and dict(attrs).get("id") == "catalogoiframe":
            self.frames.extend(value or "" for key, value in attrs if key == "src")

    def handle_endtag(self, tag: str) -> None:
        self._script = False

    def handle_data(self, data: str) -> None:
        if self._script and (match := re.match(r"\s*window\.staticSettings\s*=\s*", data)):
            settings, _ = json.JSONDecoder().raw_decode(data, match.end())
            if not isinstance(settings, dict):
                raise ValueError("Invalid iPaper settings")
            self.settings.append(settings)


def parse_edition(html: str, *, url: str, today: date) -> Edition:
    """Check the printed terms, including both covers, before using any page text."""
    if not valid_viewer_url(url):
        raise ValueError("Invalid iPaper viewer URL")
    records = _Document(html).settings
    if len(records) != 1:
        raise ValueError("Expected one iPaper edition")
    settings = records[0]
    if settings.get("paperCompleteUrl") != url or settings.get("url") != urlsplit(url).path:
        raise ValueError("Viewer does not identify the requested edition")
    pages = settings.get("pageTexts")
    if (
        not isinstance(pages, list)
        or len(pages) < 2
        or settings.get("pages") != list(range(1, len(pages) + 1))
        or not all(isinstance(page, str) and page.strip() for page in pages)
    ):
        raise ValueError("Missing or incomplete iPaper pages")
    covers = "\n".join(" ".join(page.split()) for page in (pages[0], pages[-1]))
    terms = _TERMS.findall(covers)
    if (
        len(set(terms)) != 1
        or len(terms) != len(re.findall(r"\bprecios válidos\b", covers, re.I))
        or re.search(
            r"\b(?:excepto|salvo|excluid[ao]s?|no válid[ao]s? en|solo en|únicamente en)\b",
            covers,
            re.I,
        )
    ):
        raise ValueError("Missing or conflicting territorial terms")
    dates = parse_range(terms[0], today)
    if not dates or dates[0] != _start(url) or not dates[0] <= today <= dates[1]:
        raise ValueError("Missing or inactive edition dates")
    return Edition(url, dates[0], dates[1], tuple(pages))


def _read(url: str) -> str:
    response = httpx.get(url, timeout=30, follow_redirects=False)
    if response.status_code != 200:
        raise ValueError(f"Edition unavailable (HTTP {response.status_code})")
    return response.text


def fetch_edition(url: str, *, today: date) -> Edition:
    """Read only the supplied edition and, for Contebio, its matching viewer."""
    start = _start(url)
    if _WRAPPER.fullmatch(url):
        frames = _Document(_read(url)).frames
        if len(frames) != 1 or not valid_viewer_url(frames[0]) or _start(frames[0]) != start:
            raise ValueError("Invalid catalog frame")
        url = frames[0]
    return parse_edition(_read(url), url=url, today=today)
