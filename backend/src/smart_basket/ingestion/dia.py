"""Dia adapter: the `plp-insight` catalog through a real browser, no login needed (decision 0006).

Dia sits behind a WAF that rejects plain HTTP clients, so the transport drives Chromium, binds
the zone's postal code and replays the same JSON requests the listing pages make. The parsers
are pure and are exercised with synthetic payloads (NFR-07); prices and quantities stay
`Decimal` all the way (decision 0016).
"""

import contextlib
import json
import os
import re
import sys
import time
from collections.abc import Iterator, Mapping
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, NamedTuple, Protocol
from urllib.parse import urlencode

from smart_basket.ingestion.base import (
    CategoryObservation,
    CrawlError,
    Observation,
    OfferObservation,
    ProductObservation,
    RawResponse,
)
from smart_basket.ingestion.offers import multibuy_offer
from smart_basket.ingestion.sizes import parse_size as parse_dia_size
from smart_basket.loyalty import LOYALTY_PROGRAMS

BASE_URL = "https://www.dia.es"
API_ROOT = "/api/v1/plp-insight/initial_analytics"
PLP_API_ROOT = "/api/v1/plp-back/reduced"
#: Any product listing of the site carries the whole `menu_analytics` tree; `L1_todo` 404s.
BOOTSTRAP_URL = f"{API_ROOT}/quesos/curado/c/L2007?navigation=L2007&page=1"
IMAGE_URL = "https://www.dia.es/product_images/{sku}/{sku}_ISO_0_ES.jpg?imwidth=384"

LOYALTY_PROGRAM = LOYALTY_PROGRAMS["dia"]
PRICE_STEP = Decimal("0.01")
PER_UNIT_STEP = Decimal("0.0001")
_DENIALS = (401, 403, 429)

_MENU_KEYS = ("menu", "categories", "items", "children", "results", "menu_items")
_CHILD_KEYS = ("children", "child_categories", "subcategories", "submenu", "categories", "items")
_CODE_KEYS = ("code", "navigation_code", "navigation_id", "id", "slug")
_NAME_KEYS = ("name", "label", "title", "display_name")
_PARENT_CODE_KEYS = ("parent_code", "parent_id")
_PARENT_NAME_KEYS = ("parent_name", "parent_label", "parent_title")
_CHILD_CODE_KEYS = ("child_code", "child_id")
_CHILD_NAME_KEYS = ("child_name", "child_label")
_SKU_KEYS = ("item_id", "object_id", "id", "sku", "product_id")
_PRODUCT_NAME_KEYS = ("item_name", "display_name", "name", "title")
_PRICE_KEYS = ("prices_price", "price", "unit_price", "price_value")
_URL_KEYS = ("url", "share_url", "link")


class _MenuEntry(NamedTuple):
    """One menu node: the navigation code and PLP path Dia pages it with, plus the category."""

    navigation: str
    path: str | None
    observation: CategoryObservation


class DiaTransportError(RuntimeError):
    """The browser session could not reach Dia or bind the postal code."""


class _AccessDenied(CrawlError):
    """A refusal ends all category reads for this host."""


class _OpeningError(DiaTransportError):
    """Keep the original navigation status even if Chromium cannot read its body."""

    def __init__(self, response: Any) -> None:
        super().__init__(f"Initial navigation HTTP {response.status}")
        self.raw: RawResponse | None = None
        with contextlib.suppress(Exception):
            self.raw = RawResponse(f"{BASE_URL}/", response.status, response.body())


class DiaTransport(Protocol):
    """What the adapter needs from a Dia session; tests inject a fake (decision 0016)."""

    def set_postal_code(self, postal_code: str) -> None: ...

    def fetch_json(self, path_and_query: str) -> tuple[int, bytes]: ...

    def close(self) -> None: ...


_SET_POSTAL_CODE_JS = """
async (cp) => {
  const url = '/api/v1/common-aggregator/save-shipping-address'
    + '?new_postal_code=' + encodeURIComponent(cp) + '&skip_dry_run=true';
  const r = await fetch(url, { method: 'PUT', signal: AbortSignal.timeout(30000) });
  return r.status;
}
"""

_FETCH_JSON_JS = """
async (u) => {
  const r = await fetch(u, { signal: AbortSignal.timeout(30000) });
  return [r.status, await r.text()];
}
"""


class PlaywrightDiaTransport:
    """Drives the real Dia site in Chromium and replays its JSON requests (decision 0006).

    Playwright is imported lazily so the unit-test image, which has no browser installed, can
    import this module. The browser runs headed when a `DISPLAY` exists or on Windows, where a
    WAF sees a normal desktop session, unless `headless` is passed explicitly.
    """

    def __init__(self, *, delay_seconds: float = 1.0, headless: bool | None = None) -> None:
        self._delay_seconds = delay_seconds
        self._headless = headless
        self._playwright: Any = None
        self._browser: Any = None
        self._page: Any = None
        self._requests = 0

    def _ensure_page(self) -> Any:
        if self._page is not None:
            return self._page
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(headless=self._headless_flag())
            context = self._browser.new_context(locale="es-ES")
            self._page = context.new_page()
            response = self._page.goto(
                f"{BASE_URL}/", wait_until="domcontentloaded", timeout=60_000
            )
            if response is None:
                raise DiaTransportError("Initial navigation returned no HTTP response")
            if response.status >= 400:
                raise _OpeningError(response)
        except Exception:
            self.close()
            raise
        return self._page

    def _headless_flag(self) -> bool:
        if self._headless is not None:
            return self._headless
        return not (os.environ.get("DISPLAY") or sys.platform == "win32")

    def _pause(self) -> None:
        if self._requests and self._delay_seconds:
            time.sleep(self._delay_seconds)
        self._requests += 1

    def set_postal_code(self, postal_code: str) -> None:
        """Bind the zone so Dia serves the assortment of that postal code."""
        page = self._ensure_page()
        self._pause()
        status = int(page.evaluate(_SET_POSTAL_CODE_JS, postal_code))
        if status >= 400:
            raise DiaTransportError(f"could not bind postal code {postal_code}: HTTP {status}")

    def fetch_json(self, path_and_query: str) -> tuple[int, bytes]:
        """Fetch one JSON endpoint inside the browser session and return its status and body."""
        page = self._ensure_page()
        self._pause()
        url = (
            path_and_query
            if path_and_query.startswith(("http://", "https://"))
            else f"{BASE_URL}{path_and_query}"
        )
        status, text = page.evaluate(_FETCH_JSON_JS, url)
        return int(status), str(text).encode("utf-8")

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


def parse_dia_menu(payload: Mapping[str, Any]) -> list[CategoryObservation]:
    """Yield the level 1 and level 2 categories of a `plp-insight` payload.

    Dia's menu mixes both levels, repeats the level 1 node as its own child and adds a
    "todo ..." umbrella link; those self-links are dropped. In the real payload
    `menu_analytics` is keyed by level 1 code and each node carries its display name in
    `parameter` (`"L1_quesos"` -> `"quesos"`); the older nested and flat shapes are still
    accepted.
    """
    return [entry.observation for entry in _menu_entries_with_codes(payload)]


def parse_dia_products(
    payload: Mapping[str, Any], *, category_code: str
) -> list[ProductObservation]:
    """Parse the products of one listing page, dropping out-of-stock or unusable entries."""
    products: list[ProductObservation] = []
    for raw in _product_rows(payload):
        observation = _parse_dia_product(raw, category_code)
        if observation is not None:
            products.append(observation)
    return products


class DiaAdapter:
    """Crawls the Dia catalog for one postal code (zone) at a time."""

    chain_code = "dia"
    zone_kind = "postal_code"

    def __init__(
        self,
        *,
        transport: DiaTransport | None = None,
        delay_seconds: float = 1.0,
        max_pages: int = 50,
        delay: float | None = None,
    ) -> None:
        # `delay` is the name the CLI uses for every adapter; `delay_seconds` is the Dia name.
        effective_delay = delay if delay is not None else delay_seconds
        self._transport = transport or PlaywrightDiaTransport(delay_seconds=effective_delay)
        self._max_pages = max_pages

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._transport.close()

    def crawl(self, zone_code: str, *, max_categories: int | None = None) -> Iterator[Observation]:
        try:
            self._transport.set_postal_code(zone_code)
        except _OpeningError as exc:
            if exc.raw is not None:
                yield exc.raw
            yield CrawlError(url=f"{BASE_URL}/", error=str(exc))
            return
        status, body = self._transport.fetch_json(BOOTSTRAP_URL)
        yield RawResponse(BOOTSTRAP_URL, status, body)
        if status != 200:
            yield CrawlError(url=BOOTSTRAP_URL, error=f"HTTP {status}")
            return
        payload = _payload(body)
        if payload is None:
            yield CrawlError(url=BOOTSTRAP_URL, error="invalid JSON")
            return

        entries = _menu_entries_with_codes(payload)
        sources = {
            (entry.observation.parent_code, entry.observation.code): entry for entry in entries
        }
        categories = [entry.observation for entry in entries]
        yield from categories

        level_two = [category for category in categories if category.parent_code is not None]
        if max_categories is not None:
            level_two = level_two[:max_categories]
        for category in level_two:
            entry = sources.get((category.parent_code, category.code))
            if entry is None:
                navigation, path = _navigation_code(category), None
            else:
                navigation, path = entry.navigation, entry.path
            for observation in self._crawl_category(category, navigation, zone_code, path):
                yield observation
                if isinstance(observation, _AccessDenied):
                    return

    def _crawl_category(
        self,
        category: CategoryObservation,
        navigation: str,
        zone_code: str,
        path: str | None = None,
    ) -> Iterator[Observation]:
        seen: set[str] = set()
        expected: int | None = None
        previous_html: Mapping[str, Any] | None = None
        next_link = None
        for page in range(1, self._max_pages + 1):
            url = next_link or _plp_url(navigation, page, path)
            next_link = None
            for attempt in range(2):
                status, body = self._transport.fetch_json(url)
                yield RawResponse(url, status, body)
                if status != 200:
                    error = _AccessDenied if status in _DENIALS else CrawlError
                    yield error(url=url, error=f"HTTP {status}")
                    return
                payload = _payload(body)
                embedded = payload is None
                if embedded:
                    payload = _embedded_listing(body)
                # Some HTTP 200 pages contain only the Vike shell. Others repeat the
                # previous HTML slice for the same postcode instead of advancing. Neither
                # supplied a new price. Keep the same URL and at most one second read.
                if attempt or not embedded or not payload:
                    break
                empty_shell = (
                    payload["plp_items"] == []
                    and payload["total_items"] is None
                    and payload["selected_category_id"] in (None, navigation)
                    and payload["postal_code"] in (None, zone_code)
                )
                if not empty_shell and not _repeated_html_page(
                    payload, previous_html, page, navigation, zone_code
                ):
                    break
            if payload is None:
                yield CrawlError(url=url, error="invalid JSON")
                return

            selected = payload.get("selected_category_id")
            postal = payload.get("postal_code")
            # Partial runs still publish the products they saw. Check the context of
            # an embedded page before emitting any price from it.
            if embedded and (postal is None or selected is None):
                yield CrawlError(url=url, error="unverified listing postal code or category")
                return
            if selected is not None and selected != navigation:
                yield CrawlError(url=url, error="unexpected listing category")
                return
            if postal is not None and str(postal) != zone_code:
                yield CrawlError(url=url, error="unexpected listing postal code")
                return

            # Count raw SKUs, including out-of-stock rows, but never silently drop a
            # malformed price from a page that would authorize withdrawals.
            fresh = set(_raw_skus(payload)) - seen
            products = parse_dia_products(payload, category_code=category.code)
            for product in products:
                if product.sku in fresh:
                    yield product

            total = payload.get("total_items")
            if embedded and total is None:
                yield CrawlError(url=url, error="missing listing total")
                return
            if total is not None or expected is not None or "pagination" in payload:
                if total == 0:
                    # An unexpectedly empty department cannot authorize withdrawals.
                    yield CrawlError(url=url, error="listing reports zero products")
                    return
                if (
                    selected != navigation
                    or (expected is not None and total != expected)
                    or not _page_matches(payload, page, len(seen), len(fresh), len(products))
                ):
                    count = len(seen) + len(fresh)
                    stated = total if type(total) is int else "unknown"
                    pages = payload.get("pagination")
                    number = pages.get("page_number") if isinstance(pages, Mapping) else None
                    mismatch = (
                        f" (requested page {page}, received {number})"
                        if type(number) is int and number != page
                        else ""
                    )
                    yield CrawlError(
                        url=url,
                        error=(
                            f"inconsistent listing or pagination: {count} distinct of {stated}"
                            f"{mismatch}"
                        ),
                    )
                    return
                expected = total
                previous_html = payload if embedded else None
                if embedded and len(seen) + len(fresh) < total:
                    next_link = _next_listing_link(body, navigation, page + 1)
            elif "page_product_analytics" not in payload and not isinstance(
                payload.get("plp_items"), list
            ):
                yield CrawlError(url=url, error="unrecognized listing")
                return
            seen.update(fresh)
            if not fresh or len(seen) == expected:
                return
        yield CrawlError(
            url=_plp_url(navigation, self._max_pages, path), error="listing reached the page limit"
        )


def _next_listing_link(body: bytes, navigation: str, page: int) -> str | None:
    """A redirected HTML listing may ignore ?page= and publish its own canonical path."""
    suffix = f"/pag-{page}/c/{navigation}"
    links = {
        link
        for link in re.findall(
            r'(?i)\shref=["\'](/[-a-z0-9_/]+)["\']', body.decode("utf-8", "ignore")
        )
        if link.endswith(suffix) and "//" not in link
    }
    return links.pop() if len(links) == 1 else None


def _repeated_html_page(
    payload: Mapping[str, Any],
    previous: Mapping[str, Any] | None,
    page: int,
    navigation: str,
    zone_code: str,
) -> bool:
    """Only the complete, previously verified page can trigger a pagination re-read."""
    if previous is None or page < 2:
        return False
    pagination = payload.get("pagination")
    return (
        isinstance(pagination, Mapping)
        and pagination.get("page_number") == page - 1
        and payload.get("selected_category_id") == navigation
        and str(payload.get("postal_code")) == zone_code
        and payload == previous
    )


def _page_matches(
    payload: Mapping[str, Any], page: int, seen: int, fresh: int, parsed: int
) -> bool:
    """Check that the reported slice is contiguous, distinct and fully accounted for."""
    total = payload.get("total_items")
    pagination = payload.get("pagination")
    rows = payload.get("plp_items")
    if not isinstance(pagination, Mapping) or not isinstance(rows, list):
        return False
    size = pagination.get("page_size")
    if type(total) is not int or total <= 0 or type(size) is not int or size <= 0:
        return False
    unavailable = sum(row.get("stock_availability") is False for row in _product_rows(payload))
    return (
        pagination.get("page_number") == page
        and pagination.get("total_pages") == (total + size - 1) // size
        and seen == (page - 1) * size
        and fresh == len(rows) == min(size, total - seen)
        and parsed + unavailable == fresh
    )


def _raw_skus(payload: Mapping[str, Any]) -> list[str]:
    skus: list[str] = []
    for row in _product_rows(payload):
        sku = _first(row, _SKU_KEYS)
        if sku is not None:
            skus.append(str(sku))
    return skus


def _plp_url(navigation: str, page: int, path: str | None = None) -> str:
    query = urlencode({"navigation": navigation, "page": page})
    base = f"{PLP_API_ROOT}{path}" if path else API_ROOT
    return f"{base}?{query}"


def _navigation_code(category: CategoryObservation) -> str:
    """Rebuild the site's navigation code when the payload did not provide a raw one."""
    prefix = "L1_" if category.parent_code is None else "L2_"
    return category.code if category.code.startswith(prefix) else f"{prefix}{category.code}"


def _payload(body: bytes) -> Mapping[str, Any] | None:
    try:
        payload = json.loads(body)
    except TypeError, ValueError:
        return None
    return payload if isinstance(payload, Mapping) else None


_PAGE_CONTEXT = re.compile(
    rb'<script id="vike_pageContext" type="application/json">(.*?)</script>', re.DOTALL
)


def _embedded_listing(body: bytes) -> Mapping[str, Any] | None:
    """The listing a category's web page embeds (`INITIAL_STATE.l2.plp_items`), as a payload."""
    match = _PAGE_CONTEXT.search(body or b"")
    if match is None:
        return None
    context = _payload(match.group(1))
    state = context.get("INITIAL_STATE") if context else None
    if not isinstance(state, Mapping):
        return None
    listing = state.get("l2")
    items = listing.get("plp_items") if isinstance(listing, Mapping) else None
    if not isinstance(items, list):
        return None
    # l2.total_items is a placeholder (zero) even on full pages. The actual count
    # and pagination live at the root of INITIAL_STATE.
    header = state.get("header")
    cart = header.get("cartData") if isinstance(header, Mapping) else None
    categories = header.get("categoriesData") if isinstance(header, Mapping) else None
    pages = state.get("pagination")
    return {
        # A Vike page can carry a layout marker in addition to the stated products.
        "plp_items": [item for item in items if item != {"type": "PaginationDivider"}],
        "total_items": state.get("total_items"),
        "pagination": pages.get("pagination") if isinstance(pages, Mapping) else None,
        "selected_category_id": categories.get("selected_id")
        if isinstance(categories, Mapping)
        else None,
        "postal_code": cart.get("postal_code") if isinstance(cart, Mapping) else None,
    }


def _menu_entries_with_codes(payload: Mapping[str, Any]) -> list[_MenuEntry]:
    """Return each category next to the navigation code and PLP path Dia pages it with."""
    menu = payload.get("menu_analytics")
    if _is_keyed_menu(menu):
        return _keyed_menu_entries(menu)
    rows = _menu_rows(payload)
    if any(_first(row, _CHILD_CODE_KEYS) is not None for row in rows if isinstance(row, Mapping)):
        return _flat_menu_entries(rows)
    return _nested_menu_entries(rows)


def _is_keyed_menu(menu: object) -> bool:
    """True for the real shape: `{l1_code: {parameter, path, children: {l2_code: ...}}}`."""
    if not isinstance(menu, Mapping) or not menu:
        return False
    if any(key in menu for key in _MENU_KEYS):
        return False
    return all(
        isinstance(value, Mapping)
        and any(field in value for field in ("parameter", "path", "children"))
        for value in menu.values()
    )


def _keyed_menu_entries(menu: Mapping[str, Any]) -> list[_MenuEntry]:
    """Parse the dict-keyed menu of the live `plp-insight` endpoint."""
    entries: list[_MenuEntry] = []
    for parent_raw, node in menu.items():
        if not isinstance(node, Mapping):
            continue
        parent_name = _parameter_name(node)
        if not parent_name:
            continue
        parent_code = _clean_code(parent_raw)
        entries.append(
            _MenuEntry(
                str(parent_raw),
                _menu_path(node),
                CategoryObservation(parent_code, parent_name, None),
            )
        )
        children = node.get("children")
        if not isinstance(children, Mapping):
            continue
        for child_raw, child in children.items():
            if not isinstance(child, Mapping):
                continue
            child_name = _parameter_name(child)
            if not child_name or _is_self_link(parent_raw, child_raw):
                continue
            entries.append(
                _MenuEntry(
                    str(child_raw),
                    _menu_path(child),
                    CategoryObservation(_clean_code(child_raw), child_name, parent_code),
                )
            )
    return entries


def _parameter_name(node: Mapping[str, Any]) -> str | None:
    """Display name of a keyed menu node: `parameter` without its `L1_`/`L2_` prefix."""
    parameter = _first(node, (*_NAME_KEYS, "parameter"))
    if parameter is None:
        return None
    name = _clean_code(parameter)
    return name or None


def _menu_path(node: Mapping[str, Any]) -> str | None:
    path = node.get("path")
    return path if isinstance(path, str) and path.startswith("/") else None


def _menu_rows(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    menu = payload.get("menu_analytics")
    if isinstance(menu, list):
        return [row for row in menu if isinstance(row, Mapping)]
    if not isinstance(menu, Mapping):
        return []
    for key in _MENU_KEYS:
        value = menu.get(key)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, Mapping)]
        if isinstance(value, Mapping):
            for inner_key in _MENU_KEYS:
                nested = value.get(inner_key)
                if isinstance(nested, list):
                    return [row for row in nested if isinstance(row, Mapping)]
    return [menu] if _first(menu, _CODE_KEYS) is not None else []


def _flat_menu_entries(rows: list[Mapping[str, Any]]) -> list[_MenuEntry]:
    """Parse the flat `parent_code`/`child_code` menu rows Dia returns for some payloads."""
    entries: list[_MenuEntry] = []
    parents: set[str] = set()
    for row in rows:
        parent_raw = _first(row, _PARENT_CODE_KEYS)
        parent_name = _first(row, _PARENT_NAME_KEYS)
        if parent_raw is None or not parent_name:
            continue
        parent_code = _clean_code(parent_raw)
        if parent_code not in parents:
            parents.add(parent_code)
            entries.append(
                _MenuEntry(
                    str(parent_raw),
                    None,
                    CategoryObservation(parent_code, str(parent_name), None),
                )
            )
        child_raw = _first(row, _CHILD_CODE_KEYS)
        child_name = _first(row, _CHILD_NAME_KEYS)
        if child_raw is None or not child_name or _is_self_link(parent_raw, child_raw):
            continue
        entries.append(
            _MenuEntry(
                str(child_raw),
                None,
                CategoryObservation(_clean_code(child_raw), str(child_name), parent_code),
            )
        )
    return entries


def _nested_menu_entries(rows: list[Mapping[str, Any]]) -> list[_MenuEntry]:
    """Parse the nested menu where each level 1 node carries its level 2 children."""
    entries: list[_MenuEntry] = []
    for node in rows:
        parent_raw = _first(node, _CODE_KEYS)
        parent_name = _first(node, _NAME_KEYS)
        if parent_raw is None or not parent_name:
            continue
        parent_code = _clean_code(parent_raw)
        entries.append(
            _MenuEntry(
                str(parent_raw),
                None,
                CategoryObservation(parent_code, str(parent_name), None),
            )
        )
        for child in _children(node):
            child_raw = _first(child, _CODE_KEYS)
            child_name = _first(child, _NAME_KEYS)
            if child_raw is None or not child_name or _is_self_link(parent_raw, child_raw):
                continue
            entries.append(
                _MenuEntry(
                    str(child_raw),
                    None,
                    CategoryObservation(_clean_code(child_raw), str(child_name), parent_code),
                )
            )
    return entries


def _children(node: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    for key in _CHILD_KEYS:
        value = node.get(key)
        if isinstance(value, list):
            yield from (child for child in value if isinstance(child, Mapping))
            return


def _is_self_link(parent_raw: object, child_raw: object) -> bool:
    parent = str(parent_raw)
    child = str(child_raw)
    return child == parent or child.startswith("L2_todo") or _clean_code(child).startswith("todo")


def _clean_code(value: object) -> str:
    code = str(value).strip()
    for prefix in ("L1_", "L2_"):
        if code.startswith(prefix):
            return code[len(prefix) :]
    return code


def _first(mapping: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None and value != "":
            return value
    return None


def _product_rows(payload: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    plp_items = payload.get("plp_items")
    if isinstance(plp_items, list):
        yield from (row for row in plp_items if isinstance(row, Mapping))
        return
    analytics = payload.get("page_product_analytics")
    rows: object = None
    if isinstance(analytics, Mapping):
        for key in ("products", "plp_items", "items", "results"):
            if isinstance(analytics.get(key), list):
                rows = analytics[key]
                break
        else:
            # Real payload: the mapping itself is keyed by SKU.
            values = list(analytics.values())
            if values and all(isinstance(value, Mapping) for value in values):
                rows = values
    elif isinstance(analytics, list):
        rows = analytics
    if not isinstance(rows, list):
        return
    yield from (row for row in rows if isinstance(row, Mapping))


def _parse_dia_product(raw: Mapping[str, Any], category_code: str) -> ProductObservation | None:
    if raw.get("stock_availability") is False:
        return None
    sku = _first(raw, _SKU_KEYS)
    name = _first(raw, _PRODUCT_NAME_KEYS)
    price = _price(raw)
    if sku is None or not name or price is None:
        return None
    sku = str(sku)
    name = str(name)
    base_quantity, base_unit, pack_count = parse_dia_size(name)
    price, regular_price, offers = dia_price_and_offers(raw, price)
    return ProductObservation(
        sku=sku,
        name=name,
        packaging=None,
        url=_absolute_url(_first(raw, _URL_KEYS)),
        category_code=category_code,
        base_quantity=base_quantity,
        base_unit=base_unit,
        pack_count=pack_count,
        price=price,
        price_per_unit=_price_per_unit(price, base_quantity, base_unit, pack_count),
        image_url=IMAGE_URL.format(sku=sku),
        regular_price=regular_price,
        offers=offers,
    )


def dia_price_and_offers(
    raw: Mapping[str, Any], price: Decimal
) -> tuple[Decimal, Decimal | None, tuple[OfferObservation, ...]]:
    """The price everyone pays, its regular price when it is an offer, and the offers apart.

    With `is_club_price` the listed price is the Club Dia one and `strikethrough_price` the
    price without the card. With `is_promo_price` the promotion is already in the price, and
    the struck-through price above it is the regular one the shelf price came down from (the
    store records it as the reference of an undated offer). Without either flag a promotion
    is not in the price and needs several units: «2ª UD AL 50% DTO.», «3X2», «2 UD A 3 EURO»;
    `only_club_dia` says whether it needs the card. Any other text («3 EUR DTO COMPRANDO 12
    EUR», a basket threshold) is left out rather than guessed.
    """
    prices = raw.get("prices")
    if not isinstance(prices, Mapping):
        return price, None, ()
    struck = _decimal(prices.get("strikethrough_price"), PRICE_STEP)
    if prices.get("is_club_price") is True:
        if struck is not None and struck > price:
            offer = OfferObservation(
                kind="loyalty_price",
                source="web",
                promo_price=price,
                requires_loyalty=True,
                label=LOYALTY_PROGRAM,
            )
            return struck, None, (offer,)
        return price, None, ()
    if prices.get("is_promo_price") is True:
        regular = struck if struck is not None and struck > price else None
        return price, regular, ()
    offers = []
    for promotion in raw.get("promotions") or []:
        if not isinstance(promotion, Mapping):
            continue
        offer = dia_multibuy_offer(
            str(promotion.get("description") or ""),
            price,
            loyalty=promotion.get("only_club_dia") is True,
        )
        if offer is not None:
            offers.append(offer)
    return price, None, tuple(offers)


def dia_multibuy_offer(text: str, price: Decimal, *, loyalty: bool) -> OfferObservation | None:
    """One Dia multi-buy text as an offer on the product, or None when it reads otherwise."""
    return multibuy_offer(text, price, source="web", requires_loyalty=loyalty)


def _price(raw: Mapping[str, Any]) -> Decimal | None:
    for key in _PRICE_KEYS:
        price = _decimal(raw.get(key), PRICE_STEP)
        if price is not None:
            return price
    prices = raw.get("prices")
    if isinstance(prices, Mapping):
        for key in ("price", "unit_price", "value"):
            price = _decimal(prices.get(key), PRICE_STEP)
            if price is not None:
                return price
    return None


def _price_per_unit(
    price: Decimal,
    base_quantity: Decimal | None,
    base_unit: str | None,
    pack_count: int,
) -> Decimal | None:
    if base_quantity is None or base_unit is None:
        return None
    total = base_quantity * pack_count
    if total <= 0:
        return None
    return (price / total).quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP)


def _absolute_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    if value.startswith(("http://", "https://")):
        return value
    if value.startswith("/"):
        return f"{BASE_URL}{value}"
    return None


def _decimal(value: object, step: Decimal) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip().replace("€", "").replace("\xa0", "").replace(" ", "")
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", ".")
    try:
        number = Decimal(text)
    except InvalidOperation, ValueError:
        return None
    if not number.is_finite() or number < 0:
        return None
    return number.quantize(step, rounding=ROUND_HALF_UP)
