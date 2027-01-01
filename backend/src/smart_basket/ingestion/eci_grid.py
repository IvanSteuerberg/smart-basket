"""Read the public ECI grid as it grows in a single signed-out browser tab."""

from __future__ import annotations

import contextlib
import json
import logging
import re
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from smart_basket.ingestion.base import (
    CrawlError,
    Observation,
    RawResponse,
)
from smart_basket.ingestion.eci_visible import VisibleCatalog, same_grid, section_heading_matches
from smart_basket.ingestion.elcorteingles import (
    BASE_URL,
    INITIAL_URL,
    STORE_PREFIX,
    ElCorteInglesAdapter,
    PlaywrightElCorteInglesTransport,
    _report_refusal_document,
    parse_eci_categories,
)

_LOG = logging.getLogger(__name__)
_GRID = "ul.food-plp-main-content-grid"
_LINK = _GRID + " a.food-product-preview-responsive__description"
# Keep the tab small. The listing changes its own address when scrolling.
# Reload only at that address and require an overlap before continuing.
_WINDOW = 720
_WAIT = 20_000
_SETTLE_MS = 1250
_REPOSITION_MS = 2500

# Read only the storefront heading and product grid. Neither below-the-fold upsells
# nor data from the account, cart, cookies or application state belong to a capture.
_CARDS = r"""
(start) => {
    const text = node => node?.innerText.trim() || "";
    const clean = node => text(node).replace(/\s+/g, " ");
    // innerText falls back to textContent on display:none templates. Require
    // layout, not viewport intersection or opacity (off-screen and hover cards).
    const rendered = node => !node.closest('[hidden], [aria-hidden="true" i]') &&
        node.checkVisibility({visibilityProperty: true});
    const visible = (root, selector) => [...root.querySelectorAll(selector)].filter(rendered);
    const unique = selector => {
        const nodes = visible(document, selector);
        return nodes.length === 1 ? nodes[0] : null;
    };
    const headings = new Set(visible(document, "h1").map(clean).filter(Boolean));
    if (headings.size !== 1) return null;
    // Keep the same link offsets as the scroll locator, even on responsive pages.
    const grids = document.querySelectorAll("ul.food-plp-main-content-grid");
    if (grids.length !== 1) return null;
    const grid = grids[0];
    const zone = clean(unique(".food-delivery__header__wrapper__title"))
        .match(/^Envío\s+a\s*([0-9]{5})$/i);
    const count = clean(unique("[data-lr-plp-total-pages] p"))
        .match(/^\(\s*([1-9][0-9]*(?:\.[0-9]{3})*)\s*\)$/);
    if (!count) return null;
    const rows = [];
    const links = grid.querySelectorAll("a.food-product-preview-responsive__description");
    for (let i = start; i < links.length; i++) {
        const link = links[i];
        const card = link.closest("li");
        if (!card || !grid.contains(card)) return null;
        // A responsive template can precede the displayed price. Never take
        // innerText from a hidden copy or choose between two visible prices.
        const prices = visible(card, ".food-prices");
        const packs = visible(card, ".food-product-preview-responsive__sale_type");
        const rates = visible(card, ".food-prices__measurement-unit");
        if (prices.length !== 1 || packs.length > 1 || rates.length > 1) return null;
        const statuses = visible(card, ".food-product-preview-responsive__status_flow");
        if (statuses.length > 1) return null;
        const status = clean(statuses[0]);
        const add = visible(card, "button:enabled").some(
            b => b.getAttribute("aria-disabled") !== "true" && /^Añadir$/i.test(clean(b)));
        if (!(add && !status) && !(!add && /^Agotado temporalmente$/i.test(status))) {
            return null;
        }
        const img = card.querySelector(".food-product-preview-responsive__link img");
        const photo = img?.src.startsWith("https://cdn.grupoelcorteingles.es/SGFM/")
            ? img.src.split(/[?#]/)[0] : "";
        const price = text(prices[0]);
        if (!price || !clean(link)) return null;
        rows.push([
            link.href.split(/[?#]/)[0], clean(link),
            clean(packs[0]), price,
            clean(rates[0]).replace(/^\(\s*|\s*\)$/g, ""),
            visible(card, ".food-promotional-actions__content__title")
                .map(clean).filter(Boolean),
            photo, add
        ]);
    }
    if (!rows.length) return null;
    return {
        zone: zone?.[1] ?? null, section: [...headings][0],
        total: Number(count[1].replaceAll(".", "")),
        count: rows.length, rows, url: location.origin + location.pathname
    };
}
"""


class _GridError(ValueError):
    """Only fixed messages may be copied into an ingest error."""


def _check_zone(data: dict, expected: str) -> None:
    # Keep one no-retry reason for a change between polls, fragments or sections.
    if data.get("zone") != expected:
        raise _GridError("Unverified delivery postcode in ECI grid")


class GridTransport(PlaywrightElCorteInglesTransport):
    """Use the supermarket menu and its lazy loader without synthesizing page requests."""

    _refused_document: Any = None
    _last_read: tuple[int, dict] | None = None
    _finished_url: str | None = None

    def _observe_status(self, response: Any) -> None:
        previous = self._denied
        super()._observe_status(response)
        if previous is not None or self._denied is None:
            return
        if response.request.resource_type in {"xhr", "fetch"}:
            # A denied scroll is not a document navigation. Classify the response
            # before closing the tab, without waiting for a body or storing headers.
            if self._denied_context:
                headers = getattr(response, "headers", {})
                mime = headers.get("content-type", "").partition(";")[0].strip().lower()
                kind = {
                    "text/html": "html",
                    "application/json": "json",
                    "application/problem+json": "problem json",
                    "text/plain": "text",
                }.get(mime, "unknown")
                self._denied_context += f" response={kind}"
                if "retry-after" in headers:
                    self._denied_context += " retry-after present"
            # A pending Playwright click keeps waiting for overlays to disappear.
            # Cancel it on the first refusal, before it can navigate. The opening
            # document itself must remain available for the normal archive path.
            if self._page is not None and self._stage not in {"opening page", "page setup"}:
                from playwright.sync_api import Error

                with contextlib.suppress(Error):
                    self._page.close(run_before_unload=False)
            return
        if (
            response.request.resource_type == "document"
            and response.request.method == "GET"
            and self._stage in {"section menu", "grid reload"}
        ):
            self._refused_document = response

    def _check_denial(self) -> None:
        if self._refused_document is not None:
            from playwright.sync_api import Error

            response, self._refused_document = self._refused_document, None
            try:
                raw = RawResponse(self._denied_url or BASE_URL, self._denied, response.body())
            except Error:
                pass  # The first refusal still stands if navigation discarded the body.
            else:
                self._denied_context = _report_refusal_document(raw, self._stage)
        super()._check_denial()

    def _pause_grid(self) -> None:
        # Keep handling the tab's response events throughout the configured delay.
        self._page.wait_for_timeout(self._delay_seconds * 1000)
        self._check_denial()

    def _open_section(self, slug: str) -> None:
        page = self._page
        finished, self._finished_url = self._finished_url, None
        path = f"{STORE_PREFIX}/{slug}/"
        url = BASE_URL + path
        self._check_denial()
        if finished is None and page.url == INITIAL_URL and not self.decline_optional_cookies():
            raise _GridError("Unexpected ECI landing page")
        if page.url != url:
            self._pause_grid()
            # The optional cookie banner can appear after scrolling or a reload.
            # Only act on the exact listing just verified, before leaving its tab.
            if finished is not None and page.url == finished:
                if not self.decline_optional_cookies(listing_url=finished):
                    raise _GridError("Unexpected ECI listing during cookie choice")
                self._check_denial()
            self._stage = "section menu"
            link = page.locator(
                f'ul.food-supersections__sections a:is([href="{path}"],[href="{url}"]):visible'
            )
            link.wait_for(state="visible", timeout=_WAIT)
            self._check_denial()
            if link.get_attribute("target") not in (None, "", "_self"):
                raise _GridError("Unexpected ECI section target")
            self._check_denial()
            link.click(timeout=_WAIT)
            self._check_denial()
            page.wait_for_url(url, wait_until="domcontentloaded", timeout=_WAIT)
            self._check_denial()
        self._stage = "catalog grid"
        page.locator(_LINK).first.wait_for(state="attached", timeout=_WAIT)
        self._check_denial()

    def _poll_cards(self, start: int, began: float) -> dict | None:
        # A missing destination is conclusive only on an otherwise loaded listing
        # at the original deadline. Do not start a second wait or navigate again.
        while True:
            self._check_denial()
            data = self._page.evaluate(_CARDS, start)
            self._check_denial()
            if not data or data["zone"] or time.monotonic() - began >= _WAIT / 1000:
                return data
            self._page.wait_for_timeout(250)

    def _read_rows(self, previous: int, slug: str) -> dict:
        start = max(previous - 1, 0)
        began = time.monotonic()
        repositioned = False
        while time.monotonic() - began < _WAIT / 1000:
            self._check_denial()
            links = self._page.locator(_LINK)
            count = links.count()
            self._check_denial()
            if count > previous:
                fragment = self._poll_cards(start, began)
                # Navigation may change the URL before replacing the old section.
                # Wait in this tab within the same deadline, without navigating again.
                if (
                    fragment
                    and fragment["count"] > bool(previous)
                    and section_heading_matches(slug, fragment["section"])
                ):
                    if not fragment["zone"]:
                        raise _GridError("Unverified delivery postcode in ECI grid")
                    # The storefront can append cards before updating the address,
                    # product links and stock. Include that wait in our pacing.
                    at = datetime.now(UTC).isoformat()
                    self._page.wait_for_timeout(max(_SETTLE_MS, self._delay_seconds * 1000))
                    self._check_denial()
                    settled = self._poll_cards(start, began)
                    if settled and (
                        settled["zone"] or section_heading_matches(slug, settled["section"])
                    ):
                        _check_zone(settled, fragment["zone"])
                    if same_grid(fragment, settled):
                        self._last_read = start, settled
                        return {**settled, "at": at}
                    continue
            elif (
                previous
                and not repositioned
                and (time.monotonic() - began) * 1000 >= _REPOSITION_MS
            ):
                # A scroll while the lazy loader is busy can go unnoticed. Move
                # within the same document once. Never navigate or repeat a GET.
                repositioned = True
                self._check_denial()
                self._page.mouse.wheel(0, -1800)
                self._page.wait_for_timeout(250)
                self._check_denial()
                count = links.count()
                self._check_denial()
                if count == previous:
                    links.nth(previous - 1).scroll_into_view_if_needed(timeout=_WAIT)
                    self._check_denial()
            self._page.wait_for_timeout(250)
        # A refusal delivered during the last polling interval takes precedence.
        self._check_denial()
        raise _GridError("No complete new ECI cards with explicit stock and listing totals")

    def fragments(self, slug: str, limit: int) -> Iterator[dict]:
        """Yield one public fragment per change, with a one-card overlap after scrolling."""
        from playwright.sync_api import Error

        try:
            self._last_read = None
            self._open_section(slug)
            previous = 0
            last = None
            resume: set[str] = set()
            # A section root or a stale address cannot safely restore this window.
            # Keep scrolling until the storefront publishes a fresh page URL.
            refreshed = {f"{BASE_URL}{STORE_PREFIX}/{slug}/"}
            for index in range(limit):
                fragment = self._read_rows(previous, slug)
                url = fragment["url"]
                if not re.fullmatch(
                    re.escape(f"{BASE_URL}{STORE_PREFIX}/{slug}/") + r"(?:[1-9][0-9]*/)?", url
                ):
                    raise _GridError("Unexpected ECI grid address")
                rows = fragment["rows"]
                if last is not None and last != rows[0][0]:
                    raise _GridError("ECI grid lost its preceding card")
                if resume and not resume.intersection(row[0] for row in rows):
                    raise _GridError("ECI grid reload has no overlapping products")
                resume.clear()
                previous += len(rows) - int(last is not None)
                last = rows[-1][0]
                yield fragment
                self._check_denial()
                if index + 1 == limit:
                    break
                if previous >= _WINDOW and url not in refreshed:
                    if self._page.url != url:
                        raise _GridError("Unstable ECI grid address")
                    refreshed.add(url)
                    resume = {row[0] for row in rows}
                    self._stage = "grid reload"
                    self._page.reload(wait_until="domcontentloaded", timeout=60_000)
                    self._check_denial()
                    previous, last = 0, None
                else:
                    self._stage = "grid scroll"
                    # The live last locator could point to a later, unread batch.
                    link = self._page.locator(_LINK).nth(previous - 1)
                    link.scroll_into_view_if_needed(timeout=_WAIT)
                    self._check_denial()
            raise _GridError("ECI grid exceeded its page limit")
        except _GridError:
            self._check_denial()
            raise
        except Error:
            self._check_denial()
            raise _GridError(f"Browser failed during ECI {self._stage}") from None

    def finish_grid(self) -> None:
        from playwright.sync_api import Error

        try:
            began = time.monotonic()
            self._pause_grid()
            if self._last_read is None:
                raise _GridError("Missing ECI grid")
            start, expected = self._last_read
            actual = self._poll_cards(start, began)
        except Error:
            self._check_denial()
            raise _GridError("ECI grid unavailable at section end") from None
        self._check_denial()
        if actual and (actual["zone"] or actual["section"] == expected["section"]):
            _check_zone(actual, expected["zone"])
        if not same_grid(expected, actual):
            raise _GridError("ECI grid changed at section end")
        self._finished_url = expected["url"]
        self._last_read = None


class EciGridAdapter(ElCorteInglesAdapter):
    """Collect all sections before releasing any product to the price store."""

    def __init__(
        self,
        *,
        profile_dir: Path | None = None,
        delay: float = 1.5,
        transport: GridTransport | None = None,
    ) -> None:
        self.captured_at: datetime | None = None
        self._grid = transport or GridTransport(profile_dir=profile_dir, delay_seconds=delay)
        super().__init__(transport=self._grid)

    def _read_sections(
        self,
        sections: list[tuple[str, str]],
        listing_zone: str,
        max_pages: int,
        *,
        limited: bool,
    ) -> Iterator[Observation]:
        if listing_zone not in {"24001", "28224"}:
            yield from super()._read_sections(sections, listing_zone, max_pages, limited=limited)
            return
        self.captured_at = None
        catalog = VisibleCatalog()
        madrid = ZoneInfo("Europe/Madrid")
        today = datetime.now(madrid).date()
        # The opening tab is already in general groceries. Keep the usual category
        # order at publication, including for products listed in several departments.
        order = sorted(sections, key=lambda section: section[0] != "alimentacion-general")
        for slug, _ in order:
            path = f"{STORE_PREFIX}/{slug}/"
            try:
                for data in self._grid.fragments(slug, max_pages):
                    _check_zone(data, listing_zone)
                    report = catalog.add(data)
                    if report.slug != slug:
                        raise _GridError("Unexpected ECI section")
                    if (
                        not catalog.captured_at
                        or catalog.captured_at.astimezone(madrid).date() != today
                    ):
                        raise _GridError("Unexpected ECI observation date")
                    yield RawResponse(
                        data["url"], None, json.dumps(data, ensure_ascii=False).encode()
                    )
                    if report.total is not None and report.distinct > report.total:
                        raise _GridError("ECI grid exceeds its section total")
                    if limited or report.complete:
                        _LOG.info(
                            "ECI %s: %d grid fragments, %d distinct products, %d advertised",
                            slug,
                            report.fragments,
                            report.distinct,
                            report.total,
                        )
                        break
                else:
                    raise _GridError("Incomplete ECI grid")
                self._grid.finish_grid()
            except ValueError as exc:
                yield CrawlError(path, str(exc))
                return

        try:
            products = catalog.products()
        except ValueError as exc:
            yield CrawlError(INITIAL_URL, str(exc))
            return
        self.captured_at = catalog.captured_at
        for slug, name in sections:
            yield from parse_eci_categories("", l1_code=slug, l1_name=name)
        yield from products.values()
