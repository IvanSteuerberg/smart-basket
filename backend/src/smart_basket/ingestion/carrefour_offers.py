"""Carrefour offers read from carrefour.es promotion listings and matched to RadarSuper products.

RadarSuper mirrors Carrefour's online catalog and shelf prices (decision 0006) but not the
mechanics the shelf price leaves out, such as a 3x2 or a discounted second unit. Amounts
credited to the ChequeAhorro do not change this bill. carrefour.es lists promotions under
«Ofertas en <sección>» (`/supermercado/<sección>-promocion/F-…/c`, allowed by its robots.txt),
and the page loads the same listing as JSON from `/cloud-api/plp-food-papi/v1/<path>?offset=N`.
Plain HTTP clients get a Cloudflare 403, so `PlaywrightCarrefourTransport` opens one Chromium
page and replays same-origin `fetch()` calls, as the El Corte Inglés transport does. When
Carrefour answers with a challenge instead of the listing, the run goes on without offers:
nothing here tries to pass it.

Each listed product carries its name, shelf price and promotion badges with their dates. Its
offers go to the RadarSuper product with the same name (letters and digits, case and accents
aside) and the same price; a product whose price differs keeps none, since the offer may be for
another size or a price RadarSuper has not seen yet.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import time
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Protocol

from smart_basket.ingestion.base import (
    Observation,
    OfferError,
    OfferObservation,
    ProductObservation,
    RawResponse,
)

BASE_URL = "https://www.carrefour.es"
OFFERS_HUB = "/supermercado/ofertas/cat20968591/c"
API_PREFIX = "/cloud-api/plp-food-papi/v1"
PAGE_SIZE = 24
MAX_PAGES_PER_SECTION = 80
PERCENT_STEP = Decimal("0.01")
PRICE_STEP = Decimal("0.01")

#: «Ofertas en <sección>» listings, used when the hub page lists none.
DEFAULT_SECTIONS: tuple[str, ...] = (
    "/supermercado/productos-frescos-promocion/F-10flZ13rjo/c",
    "/supermercado/la-despensa-promocion/F-13ji8Z13rjo/c",
    "/supermercado/bebidas-promocion/F-1086Z13rjo/c",
    "/supermercado/congelados-promocion/F-12r0pZ13rjo/c",
    "/supermercado/limpieza-y-hogar-promocion/F-10gcZ13rjo/c",
    "/supermercado/perfumeria-e-higiene-promocion/F-107gZ13rjo/c",
    "/supermercado/bebe-promocion/F-10caZ13rjo/c",
    "/supermercado/mascotas-promocion/F-105jZ13rjo/c",
    "/supermercado/parafarmacia-promocion/F-10qnZ13rjo/c",
)

_FETCH_TEXT_JS = """
async (u) => {
  const r = await fetch(u, { signal: AbortSignal.timeout(30000) });
  return [r.status, await r.text()];
}
"""

_SECTION_RE = re.compile(
    r'href="(?:https://www\.carrefour\.es)?(/supermercado/[a-z0-9-]+-promocion/F-[A-Za-z0-9]+/c)"'
)
# Normal Cloudflare pages also load `/cdn-cgi/challenge-platform/` scripts, so only the
# interstitial's own title counts as a challenge.
_CHALLENGE_RE = re.compile(r"<title>\s*Just a moment", re.I)
_DAY_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_NXM_RE = re.compile(r"^(\d{1,2})\s*x\s*(\d{1,2})$", re.I)
_SECOND_UNIT_RE = re.compile(r"^2\s*ª\s*unidad\s*-\s*(\d{1,3})\s*%$", re.I)
_PERCENT_RE = re.compile(r"^-\s*(\d{1,2})\s*%$")
_DEFERRED_RE = re.compile(
    r"\b(?:acumula(?:ci[oó]n|d[ao]s?|r[áa]s?)?|cheque\s*ahorro|pr[oó]xima compra)\b",
    re.I,
)
_PAIR_PERCENT_RE = re.compile(r"^Comprando\s+2\s+-\s*(\d{1,2})\s*%$", re.I)
_PAIR_PRICE_BADGE_RE = re.compile(r"^Comprando\s+2$", re.I)
_PAIR_PRICE_TEXT_RE = re.compile(
    r"^Comprando 2\b.*?\b(?:la unidad|el pack|cada (?:pack|unidad))"
    r"\s+sale a\s+(\d+(?:,\d{1,2})?)\s*€",
    re.I | re.S,
)
_CHECKOUT_PERCENT_TEXT_RE = re.compile(r"^\d{1,2}\s*% dto\. en estos productos", re.I)


class CarrefourOffersTransport(Protocol):
    """Injectable transport for carrefour.es; unit tests use a fake."""

    def fetch_text(self, path_and_query: str) -> tuple[int, str]: ...

    def close(self) -> None: ...


class CarrefourChallenged(RuntimeError):
    """Carrefour answered with a bot challenge; the crawl does not try to pass it."""


class PlaywrightCarrefourTransport:
    """Replays same-origin fetches inside one Chromium page opened on the offers hub."""

    def __init__(self, *, delay_seconds: float = 0.5, headless: bool | None = None) -> None:
        self._delay_seconds = delay_seconds
        self._headless = headless
        self._playwright: Any = None
        self._browser: Any = None
        self._page: Any = None

    def _headless_flag(self) -> bool:
        if self._headless is not None:
            return self._headless
        return not (os.environ.get("DISPLAY") or sys.platform == "win32")

    def _open_hub(self) -> tuple[int, str]:
        """Use the navigation itself as the hub read, including its actual HTTP status."""
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(headless=self._headless_flag())
            context = self._browser.new_context(locale="es-ES")
            page = context.new_page()
            response = page.goto(
                f"{BASE_URL}{OFFERS_HUB}", wait_until="domcontentloaded", timeout=60_000
            )
            status = response.status if response is not None else 0
            self._page = page
            return status, page.content() if status == 200 else ""
        except Exception:
            self.close()
            raise

    def fetch_text(self, path_and_query: str) -> tuple[int, str]:
        if path_and_query == OFFERS_HUB:
            return self._open_hub()
        if self._page is None:
            raise RuntimeError("open the offers hub first")
        if self._delay_seconds:
            time.sleep(self._delay_seconds)
        status, text = self._page.evaluate(_FETCH_TEXT_JS, f"{BASE_URL}{path_and_query}")
        return int(status), str(text)

    def close(self) -> None:
        page, browser, playwright = self._page, self._browser, self._playwright
        self._page = self._browser = self._playwright = None
        if page is not None:
            with contextlib.suppress(Exception):
                page.context.close()
        if browser is not None:
            with contextlib.suppress(Exception):
                browser.close()
        if playwright is not None:
            with contextlib.suppress(Exception):
                playwright.stop()


def normalized_name(name: str) -> str:
    """The letters and digits of `name`, lower case and without accents."""
    decomposed = unicodedata.normalize("NFKD", name)
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", plain.casefold())


def carrefour_price(value: object) -> Decimal | None:
    """A Carrefour price string («9,99 €», «25 €», «1.234,50 €») as a Decimal."""
    text = str(value or "").replace("€", "").replace("\xa0", "").strip()
    if not text:
        return None
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        price = Decimal(text).quantize(PRICE_STEP, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None
    return price if price.is_finite() and price > 0 else None


def _iso_day(value: object) -> str | None:
    match = _DAY_RE.match(str(value or "").strip())
    if not match:
        return None
    day, month, year = (int(part) for part in match.groups())
    return f"{year:04d}-{month:02d}-{day:02d}"


def _percent(value: Decimal) -> Decimal:
    return value.quantize(PERCENT_STEP, rounding=ROUND_HALF_UP)


def carrefour_offer(
    badge: str,
    text: str,
    price: Decimal,
    *,
    valid_from: str | None = None,
    valid_until: str | None = None,
) -> OfferObservation | None:
    """The offer one Carrefour promotion badge states on a product sold at `price`.

    «NxM» buys N and pays M. Ignore credit paid later into the Club Carrefour ChequeAhorro
    even when only the fine print mentions it. «2ª unidad -N%» is the second unit at N %
    off; «-N%» («N% dto. en estos productos») is taken off at the checkout, as the listed price
    does not include it; «Comprando 2 -N%» takes N % off both units of a pair, which is the
    second unit at 2N % off; «Comprando 2» with «la unidad sale a X €» sells the pair at 2X.
    Free delivery, basket thresholds, coupons for a later purchase, gifts and badges without a
    mechanic («Super Precio») are not product prices and are left out. Dates are the badge's
    own `dd/mm/yyyy` ends, both included.
    """
    badge = " ".join(badge.split())
    text = " ".join(text.split())
    if price <= 0 or _DEFERRED_RE.search(badge) or _DEFERRED_RE.search(text):
        return None
    dates = {"valid_from": _iso_day(valid_from), "valid_until": _iso_day(valid_until)}

    def offer(label: str, **values: Any) -> OfferObservation:
        return OfferObservation(source="web", label=label, **dates, **values)

    if match := _NXM_RE.match(badge):
        buy, pay = int(match.group(1)), int(match.group(2))
        if 1 <= pay < buy:
            return offer(badge, kind="nxm", buy_n=buy, pay_m=pay)
        return None
    if match := _SECOND_UNIT_RE.match(badge):
        percent = Decimal(match.group(1))
        if percent == 100:
            return offer(badge, kind="nxm", buy_n=2, pay_m=1)
        if 0 < percent < 100:
            return offer(badge, kind="second_unit", percent=percent)
        return None
    if (match := _PERCENT_RE.match(badge)) and _CHECKOUT_PERCENT_TEXT_RE.match(text):
        percent = Decimal(match.group(1))
        if 0 < percent < 100:
            return offer(f"{badge} en caja", kind="percent_off", percent=percent)
        return None
    if match := _PAIR_PERCENT_RE.match(badge):
        percent = Decimal(match.group(1)) * 2
        if 0 < percent < 100:
            return offer(
                f"Comprando 2, -{match.group(1)} % en las dos",
                kind="second_unit",
                percent=percent,
            )
        return None
    if _PAIR_PRICE_BADGE_RE.match(badge) and (match := _PAIR_PRICE_TEXT_RE.match(text)):
        each = carrefour_price(match.group(1))
        if each is None or each >= price:
            return None
        percent = _percent((2 * price - 2 * each) / price * 100)
        if 0 < percent < 100:
            return offer(
                f"Comprando 2, cada una a {match.group(1)} €",
                kind="second_unit",
                percent=percent,
            )
    return None


@dataclass
class OfferIndex:
    """Offers of the listed products by normalized name, each with the price it was seen at."""

    entries: dict[str, list[tuple[Decimal, tuple[OfferObservation, ...]]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    matched: int = 0
    price_mismatch: int = 0

    def __len__(self) -> int:
        return sum(len(rows) for rows in self.entries.values())

    def attach(self, product: ProductObservation) -> ProductObservation:
        """`product` with the offers of the listed product of the same name and price."""
        rows = self.entries.get(normalized_name(product.name))
        if not rows:
            return product
        for price, offers in rows:
            if price == product.price:
                self.matched += 1
                return replace(product, offers=(*product.offers, *offers))
        self.price_mismatch += 1
        return product


def build_offer_index(items: Iterable[Mapping[str, Any]]) -> OfferIndex:
    """Index the offers of listing items (`name`, `price`, `badge_map.promotions`).

    A «Comprando 2 … sale a X €» text often names one product of a group and is shown on its
    dearer siblings too, where X would be a far larger discount than the one they get. It is
    kept only on the items of that text with the group's lowest price.
    """
    rows = list(items)
    lowest_pair_price: dict[str, Decimal] = {}
    for item in rows:
        price = carrefour_price(item.get("price"))
        for promo in _promotions(item):
            text = " ".join(str(promo.get("pdp_text") or "").split())
            if price is not None and _PAIR_PRICE_BADGE_RE.match(str(promo.get("name") or "")):
                lowest_pair_price[text] = min(price, lowest_pair_price.get(text, price))

    index = OfferIndex()
    seen: set[tuple[str, Decimal]] = set()
    for item in rows:
        name = " ".join(str(item.get("name") or "").split())
        price = carrefour_price(item.get("price"))
        if not name or price is None:
            continue
        offers: list[OfferObservation] = []
        for promo in _promotions(item):
            badge = str(promo.get("name") or "")
            text = " ".join(str(promo.get("pdp_text") or "").split())
            if _PAIR_PRICE_BADGE_RE.match(" ".join(badge.split())) and (
                lowest_pair_price.get(text) != price
            ):
                continue
            found = carrefour_offer(
                badge,
                text,
                price,
                valid_from=promo.get("start_date"),
                valid_until=promo.get("end_date"),
            )
            if found is not None and found not in offers:
                offers.append(found)
        key = normalized_name(name)
        if not offers or (key, price) in seen:
            continue
        seen.add((key, price))
        index.entries[key].append((price, tuple(offers)))
    return index


def _promotions(item: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    badge_map = item.get("badge_map") or {}
    promotions = badge_map.get("promotions") if isinstance(badge_map, Mapping) else None
    if not isinstance(promotions, list):
        return []
    return [promo for promo in promotions if isinstance(promo, Mapping)]


def parse_offer_sections(hub_html: str) -> list[str]:
    """The «Ofertas en <sección>» listing paths the offers hub links to, in order."""
    sections: list[str] = []
    for path in _SECTION_RE.findall(hub_html):
        if path not in sections:
            sections.append(path)
    return sections


class CarrefourOffers:
    """Collects the promotion listings of carrefour.es into an `OfferIndex`."""

    def __init__(
        self,
        transport: CarrefourOffersTransport,
        *,
        max_pages: int = MAX_PAGES_PER_SECTION,
        max_sections: int | None = None,
    ) -> None:
        self._transport = transport
        self._max_pages = max_pages
        self._max_sections = max_sections

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._transport.close()

    def collect(
        self,
        index: OfferIndex,
        *,
        max_sections: int | None = None,
        max_pages: int | None = None,
    ) -> Iterator[Observation]:
        """Fill `index` with every listed offer; yield the raw pages and any error."""
        max_sections = max_sections if max_sections is not None else self._max_sections
        max_pages = max_pages if max_pages is not None else self._max_pages
        items: list[Mapping[str, Any]] = []
        try:
            status, hub = self._transport.fetch_text(OFFERS_HUB)
        except CarrefourChallenged:
            yield OfferError(url=f"{BASE_URL}{OFFERS_HUB}", error="offers skipped: challenge")
            return
        except Exception:
            yield OfferError(url=f"{BASE_URL}{OFFERS_HUB}", error="offers skipped: transport error")
            return
        if status != 200 or _CHALLENGE_RE.search(hub):
            reason = "challenge" if status == 200 else f"HTTP {status}"
            yield OfferError(url=f"{BASE_URL}{OFFERS_HUB}", error=f"{reason}; offers stop")
            return
        sections = parse_offer_sections(hub)
        if not sections:
            sections = list(DEFAULT_SECTIONS)
        if max_sections is not None:
            sections = sections[:max_sections]
        for section in sections:
            offset = 0
            for _page in range(max_pages):
                path = f"{API_PREFIX}{section}?offset={offset}&platform=Desktop&preview=false"
                try:
                    status, body = self._transport.fetch_text(path)
                except CarrefourChallenged:
                    yield OfferError(url=f"{BASE_URL}{path}", error="challenge; offers stop")
                    index.entries.update(build_offer_index(items).entries)
                    return
                except Exception:
                    yield OfferError(url=f"{BASE_URL}{path}", error="listing transport error")
                    break
                yield RawResponse(f"{BASE_URL}{path}", status, body.encode("utf-8"))
                if status != 200 or _CHALLENGE_RE.search(body[:2000]):
                    reason = "challenge" if status == 200 else f"HTTP {status}"
                    yield OfferError(url=f"{BASE_URL}{path}", error=f"{reason}; offers stop")
                    index.entries.update(build_offer_index(items).entries)
                    return
                try:
                    results = json.loads(body).get("results")
                except ValueError, AttributeError:
                    yield OfferError(url=f"{BASE_URL}{path}", error="not a JSON listing")
                    break
                rows = results.get("items") if isinstance(results, Mapping) else None
                if not isinstance(rows, list):
                    yield OfferError(url=f"{BASE_URL}{path}", error="invalid listing items")
                    break
                page_items = [row for row in rows if isinstance(row, Mapping)]
                items.extend(page_items)
                if len(page_items) != len(rows):
                    yield OfferError(url=f"{BASE_URL}{path}", error="invalid listing item")
                    break
                pagination = results.get("pagination")
                total = pagination.get("total_results") if isinstance(pagination, Mapping) else None
                if not re.fullmatch(r"[0-9]{1,10}", str(total)):
                    yield OfferError(url=f"{BASE_URL}{path}", error="invalid listing pagination")
                    break
                offset += len(rows)
                if offset >= int(total):
                    break
                if not rows:
                    yield OfferError(url=f"{BASE_URL}{path}", error="listing ended early")
                    break
        index.entries.update(build_offer_index(items).entries)
