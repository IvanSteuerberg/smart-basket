"""El Corte Inglés adapter: Supermercado catalog via browser navigation (decision 0006).

Use the public delivery selector in a fresh supermarket tab. Check each listing
against the requested postcode, independently of the landing page and advertising.
Parsers are pure and tested on synthetic HTML (NFR-07); prices and quantities stay `Decimal`
(decision 0016).
"""

from __future__ import annotations

import contextlib
import html as hmod
import logging
import os
import re
import sys
import time
from collections.abc import Iterator
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qsl

from smart_basket.ingestion.base import (
    CategoryObservation,
    CrawlError,
    Observation,
    OfferObservation,
    ProductObservation,
    RawResponse,
)
from smart_basket.ingestion.quality import is_unit_price_outlier
from smart_basket.ingestion.sizes import (
    LOOSE_PACKAGING,
    checked_by_unit_price,
    eci_size_name,
    read_size,
)

BASE_URL = "https://www.elcorteingles.es"
STORE_PREFIX = "/supermercado"
INITIAL_URL = f"{BASE_URL}{STORE_PREFIX}/alimentacion-general/"
_DELIVERY_PATH = f"{BASE_URL}/api/food-firefly/set-delivery-cp/"
_AD_POSTS = {
    ("fetch", f"{BASE_URL}/gtgmetrics/gs/ccm/collect"): "measurement",
    ("xhr", f"{BASE_URL}/api/food-firefly/retail-media/ads"): "retail media",
}
_REQUEST_LABELS = {
    _DELIVERY_PATH: "delivery postcode",
    INITIAL_URL: "initial listing",
    f"{BASE_URL}{STORE_PREFIX}/": "supermarket home",
    **{path: label for (_, path), label in _AD_POSTS.items()},
}
PRICE_STEP = Decimal("0.01")
PER_UNIT_STEP = Decimal("0.0001")

#: Level 1 supermarket sections; slugs as they appear in `/supermercado/<slug>/`.
DEFAULT_SECTIONS: tuple[tuple[str, str], ...] = (
    ("frescos", "Frescos"),
    ("alimentacion-general", "Alimentación General"),
    ("desayunos-dulces-y-pan", "Desayunos, dulces y pan"),
    ("lacteos", "Lácteos"),
    ("congelados", "Congelados"),
    ("nutricion-y-bienestar", "Nutrición y bienestar"),
    ("bebidas", "Bebidas"),
    ("bebes", "Bebés"),
    ("cuidado-personal-y-belleza", "Cuidado personal y belleza"),
    ("drogueria-y-limpieza", "Droguería y limpieza"),
    ("mascotas", "Mascotas"),
)

_TOTAL_PAGES_RE = re.compile(
    r'data-lr-plp-total-pages="(\d+)"(?:[^>]*>\s*<p[^>]*>\s*\(\s*([\d.]+)\s*\))?'
)
_SPACE = r"(?:\s|&nbsp;|&#0*160;|&#x0*a0;)"
_DELIVERY_RE = re.compile(
    # Shipping markup in a comment or client template is not a displayed selection.
    r"<!--.*?(?:-->|\Z)|<(?P<block>script|style|template|noscript)\b.*?(?:</(?P=block)\s*>|\Z)"
    rf"|<span\b[^>]*>{_SPACE}*Env(?:í|&iacute;)o{_SPACE}+a{_SPACE}*</span>{_SPACE}*"
    rf"<span\b[^>]*>{_SPACE}*(?P<zip>[0-9]{{5}}){_SPACE}*</span>",
    re.IGNORECASE | re.DOTALL,
)
_POSTCODE_LABEL = re.compile(r"^(?:tu )?c[oó]digo postal(?: de entrega)?\s*[:*]?$", re.I)
_APPLY_POSTCODE = re.compile(
    r"^(?:comprobar|aplicar|cambiar c[oó]digo postal|confirmar c[oó]digo postal)$", re.I
)
_DELIVERY_TIMEOUT = 4_000
_CONFIRMATION_TIMEOUT = 12_000
# Only a completed selection can return to the supermarket home. Always check
# both the delivery response and each listing before using its prices.
_STOREFRONT = f"{BASE_URL}{STORE_PREFIX}/"
_CONFIRMATION_PAGES = {INITIAL_URL, _STOREFRONT}
_DENIALS = (401, 403, 429)
_LOG = logging.getLogger(__name__)
_ARTWORK_RE = re.compile(r'<div\b[^>]*\sclass="artwork\s+product(?:\s[^"]*)?"[^>]*>', re.I)
_ITEM_SPLIT_RE = re.compile(
    r'(?=<div[^>]*class="[^"]*\bfood-product-preview-responsive__image_block\b)', re.IGNORECASE
)
_SOLD_OUT_RE = re.compile(
    r"""<[\w-]+\b[^>]*\sclass\s*=\s*["'](?:[^"']*\s)?"""
    r"""food-product-preview-responsive__status_flow(?:\s[^"']*)?["'][^>]*>"""
    rf"(?:{_SPACE}|<[\w!-][^>]*>)*Agotado{_SPACE}+temporalmente\b",
    re.I,
)
_LINK_RE = re.compile(
    r'<a[^>]*class="[^"]*food-product-preview-responsive__description[^"]*"[^>]*'
    r'href="([^"]+)"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_TO_PDP_RE = re.compile(r'data-lr-plp-to-pdp="([^"]+)"')
_URL_SKU_RE = re.compile(r"/supermercado/([A-Za-z0-9]+)-")
_BV_ID_RE = re.compile(r'data-bv-product-id="([^"_]+)')
_PRODUCT_ID_RE = re.compile(r'data-product-id="([^"]+)"')
_EURO = r"(?:€|&euro;)"
_PRICE_RE = re.compile(
    r'<div[^>]*class="[^"]*food-prices__(?:offer|price(?!\s*--original)(?:--sale)?)\b[^"]*"[^>]*>'
    rf"\s*([0-9]+(?:[.,][0-9]{{1,2}})?)\s*{_EURO}"
)
# `"2,29 € / Kg"` as the price itself, with no brackets: the product is weighed at the counter.
_LOOSE_PRICE_RE = re.compile(_PRICE_RE.pattern + r"\s*/\s*Kg\b", re.IGNORECASE)
# `"( 59,88 € / Kg )"`: what the shop says the kilogram or the litre of the package costs.
_UNIT_PRICE_RE = re.compile(
    r'<div[^>]*class="[^"]*food-prices__measurement-unit"[^>]*>\s*(?:<span[^>]*>[^<]*</span>)?'
    rf"\s*([0-9]+(?:[.,][0-9]{{1,2}})?)\s*{_EURO}\s*/\s*(Kg|Litro|L)\b",
    re.IGNORECASE,
)
# A missing amount must never capture a promotion threshold, a crossed-out
# price or a unit price from another node lower in the same card.
_PRICE_FALLBACK_RE = re.compile(
    rf'<div[^>]*class="(?:[^"]*\s)?food-prices(?:\s[^"]*)?"[^>]*>'
    rf"\s*([0-9]+(?:[.,][0-9]{{1,2}})?)\s*{_EURO}",
    re.IGNORECASE | re.DOTALL,
)
# The sale type wraps its separator in a nested `<span class="lighter-gray">|</span>`,
# so the capture must cross one nested span before the outer closing tag.
_SALE_TYPE_RE = re.compile(
    r'<span[^>]*class="[^"]*food-product-preview-responsive__sale_type[^"]*"[^>]*>'
    r"((?:<span[^>]*>[^<]*</span>|(?!</span>).)*?)</span>",
    re.IGNORECASE | re.DOTALL,
)
_IMG_RE = re.compile(
    r'<div[^>]*class="[^"]*food-product-preview-responsive__image[^"]*"[^>]*>\s*'
    r'<img[^>]*src="([^"]+)"',
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")
_ORIGINAL_PRICE_RE = re.compile(
    r'<div[^>]*class="[^"]*food-prices__price--original\b[^"]*"[^>]*>'
    rf"\s*([0-9]+(?:[.,][0-9]{{1,2}})?)\s*{_EURO}",
    re.IGNORECASE,
)
_PROMO_TITLE_RE = re.compile(
    r'<p[^>]*class="[^"]*food-promotional-actions__content__title[^"]*"[^>]*>(.*?)</p>',
    re.IGNORECASE | re.DOTALL,
)
_AMOUNT = r"(\d+(?:[.,]\d{1,2})?)"
_NTH_UNIT_RE = re.compile(rf"^Comprando (\d+), la (\d+)\s*ª unidad sale a {_AMOUNT}", re.I)
_EACH_UNIT_RE = re.compile(rf"^Comprando (\d+), la unidad sale a {_AMOUNT}", re.I)
_GROUP_PRICE_RE = re.compile(rf"^Lleva (\d+) unidades por {_AMOUNT}", re.I)
_PERCENT_OFF_RE = re.compile(r"^(\d{1,2})\s*% de descuento$", re.I)


class ElCorteInglesTransport(Protocol):
    """Injectable transport for El Corte Inglés; unit tests use a fake."""

    def open_listing(self) -> RawResponse: ...

    def check_opening(self) -> None: ...

    def select_delivery(self, zone_code: str) -> bool: ...

    def fetch_html(self, path_and_query: str) -> tuple[int, bytes]: ...

    def close(self) -> None: ...


# Never log query strings, identifiers, dynamic route segments or arbitrary paths.
_FOOD_API = f"{BASE_URL}/api/food-firefly/"
_ROUTE_WORDS = frozenset(
    [
        "ad",
        "ads",
        "available",
        "availability",
        "basket",
        "cart",
        "categories",
        "category",
        "check",
        "checkout",
        "context",
        "cp",
        "current",
        "customer",
        "data",
        "delivery",
        "details",
        "discounts",
        "favorites",
        "food",
        "get",
        "guest",
        "header",
        "home",
        "info",
        "is",
        "list",
        "location",
        "login",
        "media",
        "menu",
        "methods",
        "mini",
        "minicart",
        "mode",
        "offers",
        "order",
        "orders",
        "pickup",
        "postal",
        "product",
        "products",
        "promotions",
        "recommendations",
        "retail",
        "search",
        "service",
        "session",
        "settings",
        "shipping",
        "slots",
        "status",
        "stock",
        "store",
        "stores",
        "summary",
        "time",
        "times",
        "type",
        "user",
        "validation",
        "zone",
    ]
)


def _public_route(path: str) -> str | None:
    """Only emit known routes or grocery operations composed of fixed public words."""
    if path in _REQUEST_LABELS:
        return path
    if path.startswith(_FOOD_API):
        parts = path.removeprefix(_FOOD_API).removesuffix("/").split("/")
        if (
            1 <= len(parts) <= 4
            and len(path) < 140
            and all(word in _ROUTE_WORDS for part in parts for word in part.split("-"))
        ):
            return path
    if path.startswith(_STOREFRONT):
        section, separator, page = path.removeprefix(_STOREFRONT).partition("/")
        if (
            separator
            and section in dict(DEFAULT_SECTIONS)
            and re.fullmatch(r"(?:[1-9][0-9]{0,2}/)?", page)
        ):
            return path
    return None


def _operation_pattern(path: str) -> str | None:
    """Keep useful grocery operation words without recording arbitrary URL segments."""
    if (
        not path.startswith(_FOOD_API)
        or path.startswith(_FOOD_API + "retail-media/")
        or len(path) > 400
    ):
        return None
    parts = path.removeprefix(_FOOD_API).strip("/").split("/")
    if not 1 <= len(parts) <= 6:
        return None
    safe = []
    for part in parts:
        tokens = part.split("-")
        if not part or len(tokens) > 6:
            safe.append("*")
            continue
        safe.append("-".join(t if t in _ROUTE_WORDS else "*" for t in tokens))
    if not any(re.search("[a-z]", part) for part in safe):
        return None
    return _FOOD_API + "/".join(safe)


def _report_refusal_document(raw: RawResponse, stage: str) -> str | None:
    """Distinguish a server denial page from a failed postcode check without logging bodies."""
    if raw.status_code not in _DENIALS:
        return None
    body = raw.body[:16384].lower()
    denied = b"access denied" in body and b"you don't have permission" in body
    url = f"{BASE_URL}{raw.url}" if raw.url.startswith("/") else raw.url
    _LOG.warning(
        "ECI GET %s HTTP %d: access_denied_page=%s, support_reference=%s",
        _public_route(url) or "listing",
        raw.status_code,
        denied,
        denied and b"reference" in body,
    )
    context = f"GET during {stage} (document)"
    if denied:
        context += " access denied"
        if b"reference" in body:
            context += " with support reference"
    return context


class _RequestRefused(RuntimeError):
    def __init__(self, status: int, url: str | None, context: str | None) -> None:
        super().__init__(f"HTTP {status}")
        self.url = url or BASE_URL
        self.context = context


def _refusal_label(path: str, request: Any) -> str:
    """Describe a failed response with fixed labels, never request or session data."""
    method = request.method
    if method not in ("GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"):
        method = "other"
    if path in _REQUEST_LABELS:
        route = _REQUEST_LABELS[path]
    elif public := _public_route(path):
        route = public.removeprefix(BASE_URL)
    elif path.startswith(f"{BASE_URL}/api/food-firefly/retail-media/"):
        route = "other retail media"
    elif pattern := _operation_pattern(path):
        route = pattern.removeprefix(BASE_URL)
    elif path.startswith(f"{BASE_URL}/api/food-firefly/"):
        route = "other food API"
    elif path.startswith(f"{BASE_URL}/api/"):
        route = "other API"
    elif path.startswith(f"{BASE_URL}{STORE_PREFIX}/"):
        route = "other supermarket"
    else:
        route = "other first-party"
    redirect = "redirected " if request.redirected_from is not None else ""
    return f"{redirect}{route} {method}"


class _DeliveryError(RuntimeError):
    """Keep the request identifiable in ingest_run without any URL parameters."""

    url = _DELIVERY_PATH


class PlaywrightElCorteInglesTransport:
    """Visit public listings as documents in the same guest tab as the delivery form."""

    def __init__(
        self,
        *,
        delay_seconds: float = 0.4,
        headless: bool | None = None,
        profile_dir: Path | None = None,
    ) -> None:
        self._profile_dir = profile_dir
        self._context: Any = None
        self._delay_seconds = delay_seconds
        self._headless = headless
        self._playwright: Any = None
        self._browser: Any = None
        self._page: Any = None
        self._initial: RawResponse | None = None
        self._requests = 0
        self._denied: int | None = None
        self._denied_url: str | None = None
        self._denied_context: str | None = None
        self._stage = "opening page"
        self._failed_ads: set[str] = set()
        self._delivery_target: str | None = None
        self._delivery_result: tuple[int, bool] | None = None

    def _headless_flag(self) -> bool:
        if self._headless is not None:
            return self._headless
        return not (os.environ.get("DISPLAY") or sys.platform == "win32")

    def open_listing(self) -> RawResponse:
        if self._initial is not None:
            return self._initial
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        try:
            chromium = self._playwright.chromium
            if self._profile_dir is None:
                self._browser = chromium.launch(headless=self._headless_flag())
                self._context = self._browser.new_context(locale="es-ES")
                self._page = self._context.new_page()
            else:
                # Chromium owns the exclusive profile lock. Never remove its lock or
                # fall back to another identity on an open failure.
                self._profile_dir.mkdir(mode=0o700, exist_ok=True)
                try:
                    self._context = chromium.launch_persistent_context(
                        user_data_dir=str(self._profile_dir),
                        headless=self._headless_flag(),
                        locale="es-ES",
                    )
                except Exception:
                    raise RuntimeError("ECI guest profile unavailable or in use") from None
                pages = self._context.pages
                self._page = pages[0] if pages else self._context.new_page()
            self._stage = "opening page"
            self._page.on("response", self._observe_status)
            response = self._page.goto(
                INITIAL_URL,
                wait_until="domcontentloaded",
                timeout=60_000,
            )
            if response is None:
                raise RuntimeError("Initial supermarket navigation returned no HTTP response")
            self._initial = RawResponse(INITIAL_URL, response.status, response.body())
            if response.status == 200:
                self._stage = "page setup"
                self._page.wait_for_timeout(2500)
            return self._initial
        except Exception:
            # A failed navigation can also prevent Playwright from reading the body.
            # Preserve the refusal for the scheduler before closing resets it.
            try:
                self._check_denial()
            finally:
                self.close()
            raise

    def _observe_status(self, response: Any) -> None:
        if self._delivery_target and self._delivery_result is None:
            path, _, query = response.url.partition("?")
            if path == _DELIVERY_PATH and response.request.method == "GET":
                # Only keep the status and whether a whole parameter value matches.
                matches = any(value == self._delivery_target for _, value in parse_qsl(query))
                self._delivery_result = (response.status, matches)
        if (
            self._denied is None
            and response.status in _DENIALS
            and response.request.resource_type in ("document", "xhr", "fetch")
            and response.url.startswith(f"{BASE_URL}/")
        ):
            # The page sends two advertising POSTs before delivery selection. Each
            # can fail independently of the grocery document. Never replay either.
            # Redirects, rate limits and unknown failures remain fatal.
            path = response.url.partition("?")[0].partition("#")[0]
            ad = _AD_POSTS.get((response.request.resource_type, path))
            if (
                response.status == 403
                and ad
                and response.request.method == "POST"
                and response.request.redirected_from is None
            ):
                if ad not in self._failed_ads:
                    _LOG.warning("ECI %s POST returned HTTP 403 during %s", ad, self._stage)
                    self._failed_ads.add(ad)
                return
            self._denied = response.status
            # Record when the browser observed the first refusal. A background
            # request can finish during a later step. Never log its URL or payload.
            self._denied_url = _public_route(path) or _operation_pattern(path)
            label = _refusal_label(path, response.request)
            self._denied_context = (
                f"{label} during {self._stage} ({response.request.resource_type})"
            )
            _LOG.warning(
                "ECI %s returned HTTP %d during %s (%s)",
                label,
                response.status,
                self._stage,
                response.request.resource_type,
            )

    def _check_denial(self) -> None:
        # A first-party denial may come from the page itself, before we request a section.
        # Keep the error for the scheduler without inventing a raw section response.
        if self._denied is not None:
            raise _RequestRefused(self._denied, self._denied_url, self._denied_context)

    def check_opening(self) -> None:
        # Check only after archiving the opening response, before interpreting
        # its shipping label. An incomplete document may lack the label entirely.
        self._check_denial()

    def decline_optional_cookies(self, *, listing_url: str = INITIAL_URL) -> bool:
        page = self._page
        # Only decline optional cookies in this dedicated, signed-out context.
        # Do not accept consent or interact with the checkout or a user profile.
        reject = page.get_by_role("button", name=re.compile(r"^Rechazar todas$", re.I))
        if reject.count() == 1 and reject.evaluate(
            """button => {
                if (button.form || button.closest('form')) return false;
                for (let p = button.parentElement; p && p !== document.body;
                     p = p.parentElement) {
                    if (/configurar cookies/i.test(p.innerText) &&
                        /aceptar todas/i.test(p.innerText) &&
                        !p.querySelector('.food-delivery')) return true;
                }
                return false;
            }"""
        ):
            self._check_denial()
            if page.url != listing_url:
                return False
            self._stage = "optional cookies"
            reject.click(timeout=_DELIVERY_TIMEOUT)
            self._check_denial()
            reject.wait_for(state="hidden", timeout=_DELIVERY_TIMEOUT)
            self._check_denial()
        return True

    def select_delivery(self, zone_code: str) -> bool:
        """Use only the public postcode form in this fresh supermarket tab, at most once."""
        from playwright.sync_api import Error

        page = self._page

        def ready() -> bool:
            self._check_denial()
            return page.url == INITIAL_URL

        if not re.fullmatch(r"[0-9]{5}", zone_code) or not ready():
            return False
        self._stage = "delivery header"
        self._delivery_result = None
        try:
            heading = page.locator(".food-delivery__header__wrapper__title:visible")
            # Playwright's regex filter uses untrimmed text, unlike inner_text().strip().
            expected = re.compile(rf"^\s*Envío\s+a\s*{zone_code}\s*$", re.I)
            heading.first.wait_for(state="visible", timeout=_DELIVERY_TIMEOUT)
            if heading.count() != 1:
                return False
            current = heading.inner_text(timeout=_DELIVERY_TIMEOUT).strip()
            if expected.fullmatch(current):
                return ready()
            if not re.fullmatch(r"Envío\s+a\s*[0-9]{5}", current, re.I):
                return False
            if not self.decline_optional_cookies():
                return False
            self._stage = "delivery panel"
            toggle = page.locator("button.food-delivery__header__change__toggle:visible")
            toggles = toggle.count()
            if toggles > 1 or not ready():
                return False
            panel_id = (
                toggle.get_attribute("aria-controls", timeout=_DELIVERY_TIMEOUT)
                if toggles
                else None
            )
            expanded = toggles and toggle.get_attribute("aria-expanded", timeout=_DELIVERY_TIMEOUT)
            if toggles and expanded != "true":
                if not ready():
                    return False
                toggle.click(timeout=_DELIVERY_TIMEOUT)
            if not ready():
                return False
            form = page.locator(
                '.food-delivery form:visible, :is(dialog, [role="dialog"], .modal-dialog__content)'
                ':has-text("entrega") form:visible, '
                '.modal-dialog__content:visible:has-text("Entrega planificada") '
                "div.set-postal-code-modal__content:visible"
            )
            # Desktop exposes the delivery action directly. The compact header first
            # expands an identified panel. The separate time picker is never a match.
            if not toggles or (
                panel_id and re.fullmatch(r"food-delivery-panel-[a-zA-Z0-9-]+", panel_id)
            ):
                scope = f"#{panel_id}:visible" if toggles else ".food-delivery__header:visible"
                change = page.locator(
                    f".food-delivery {scope} "
                    'button[data-fs-identifier="header.delivery.change"]:visible'
                ).filter(has_text=re.compile(r"^\s*Cambiar entrega\s*$", re.I))
                form.or_(change).first.wait_for(state="visible", timeout=_DELIVERY_TIMEOUT)
                if form.count() == 0:
                    if (
                        change.count() != 1
                        or (
                            toggles
                            and toggle.get_attribute("aria-expanded", timeout=_DELIVERY_TIMEOUT)
                            != "true"
                        )
                        or not change.evaluate("button => !button.form && !button.closest('form')")
                        or not ready()
                    ):
                        return False
                    self._stage = "change delivery"
                    change.click(timeout=_DELIVERY_TIMEOUT)
                    if not ready():
                        return False
            self._stage = "delivery options"
            guest = page.locator(
                ".food-identify-user-modal__content:visible "
                "button.food-identify-user-modal__content-link:visible"
            ).filter(has_text=re.compile(r"^\s*Continuar sin identificarme\s*$", re.I))
            options = page.locator(".modal-dialog__content:visible").filter(
                has_text=re.compile(r"Elige forma de entrega", re.I)
            )
            next_step = form.or_(options)
            next_step.or_(guest).first.wait_for(state="visible", timeout=_DELIVERY_TIMEOUT)
            if guest.count():
                if (
                    guest.count() != 1
                    or form.count() != 0
                    or options.count() != 0
                    or not guest.evaluate("button => !button.form && !button.closest('form')")
                    or not ready()
                ):
                    return False
                self._stage = "guest delivery"
                guest.click(timeout=_DELIVERY_TIMEOUT)
                if not ready():
                    return False
                next_step.first.wait_for(state="visible", timeout=_DELIVERY_TIMEOUT)
            if options.count():
                # Both delivery and pickup say "Elegir". Scope the button to the
                # closest container of the exact shipping label, irrespective of order.
                self._stage = "shipping choice"
                shipping = options.get_by_text(re.compile(r"^\s*Envío\s*$", re.I))
                card = shipping.locator("xpath=ancestor::*[.//button][1]")
                choose = card.locator("button.select-delivery-type-modal__select-button:visible")
                if (
                    options.count() != 1
                    or form.count()
                    or shipping.count() != 1
                    or card.get_by_text(re.compile(r"^\s*Recogida\s*$", re.I)).count()
                    or choose.count() != 1
                    or choose.inner_text(timeout=_DELIVERY_TIMEOUT).strip().lower() != "elegir"
                    or not choose.evaluate("button => !button.form && !button.closest('form')")
                    or not ready()
                ):
                    return False
                choose.click(timeout=_DELIVERY_TIMEOUT)
                if not ready():
                    return False
            self._stage = "postcode form"
            form.wait_for(state="visible", timeout=_DELIVERY_TIMEOUT)
            fields = form.locator("input:visible, select:visible, textarea:visible")
            if not ready() or fields.count() != 1:
                return False
            controls = _postcode_controls(form)
            if controls is None:
                return False
            field, submit, guest_widget = controls
            if not ready():
                return False
            field.fill(zone_code, timeout=_DELIVERY_TIMEOUT)
            if field.input_value(timeout=_DELIVERY_TIMEOUT) != zone_code or not field.evaluate(
                "el => el.validity.valid"
            ):
                _LOG.warning("ECI postcode input did not retain a valid value")
                return False
            if not ready():
                return False
            confirmed = self._confirm_postcode(
                submit, heading, expected, zone_code, guest_widget=guest_widget
            )
            self._check_denial()
            return confirmed and page.url in _CONFIRMATION_PAGES
        except Error:
            # Missing/ambiguous controls, blocked dialogs and timeouts leave prices unchanged.
            if self._denied is None:
                _LOG.warning("ECI delivery selection stopped at %s", self._stage)
            return False
        finally:
            # Even an early return on an absent control must preserve the scheduler's
            # exact HTTP refusal instead of diagnosing a postcode mismatch.
            self._check_denial()
            if self._delivery_result is not None:
                status, _ = self._delivery_result
                if not 200 <= status < 300:
                    raise _DeliveryError(f"Delivery service HTTP {status}")

    def _confirm_postcode(
        self,
        submit: Any,
        heading: Any,
        expected: re.Pattern[str],
        zone_code: str,
        *,
        guest_widget: bool = False,
    ) -> bool:
        """Check the guest request if issued, even when the heading updates early."""
        from playwright.sync_api import Error

        page = self._page
        pending = None

        def watch(request: Any) -> None:
            nonlocal pending
            if request.method == "GET" and request.url.partition("?")[0] == _DELIVERY_PATH:
                pending = request

        started = time.monotonic()
        self._stage = "postcode confirmation"
        self._delivery_target = zone_code
        self._delivery_result = None
        page.on("request", watch)
        try:
            submit.click(timeout=_DELIVERY_TIMEOUT)
            self._check_denial()
            if page.url not in _CONFIRMATION_PAGES:
                return False
            # The guest widget can update the label before starting the GET.
            # Traditional HTML forms need not use that endpoint.
            if (guest_widget or pending is not None) and self._delivery_result is None:
                page.wait_for_event(
                    "response",
                    predicate=lambda response: (
                        response.request == pending
                        if pending is not None
                        else response.url.partition("?")[0] == _DELIVERY_PATH
                        and response.request.method == "GET"
                    ),
                    timeout=_CONFIRMATION_TIMEOUT,
                )
                self._check_denial()
                if self._delivery_result is None:
                    return False
            if self._delivery_result is not None:
                status, matched = self._delivery_result
                if not 200 <= status < 300 or not matched:
                    return False
            heading.filter(has_text=expected).wait_for(
                state="visible", timeout=_CONFIRMATION_TIMEOUT
            )
            self._check_denial()
        except Error:
            self._check_denial()
            if guest_widget and self._delivery_result is None:
                raise _DeliveryError("Unverified delivery postcode after submission") from None
            raise
        finally:
            # Inspect only the rendered heading after a refusal, without waiting,
            # navigating or sending another request. Never log query strings.
            self._delivery_target = None
            state = "unavailable"
            with contextlib.suppress(Error):
                page.remove_listener("request", watch)
                labels = heading.all_inner_texts()
                if len(labels) == 1:
                    state = "matched" if expected.fullmatch(labels[0]) else "different"
            status, matched = self._delivery_result or (None, None)
            _LOG.info(
                "ECI postcode confirmation: HTTP %s, exact query value=%s, header=%s, "
                "landing=%s, elapsed_ms=%d",
                status,
                matched,
                state,
                {INITIAL_URL: "category", _STOREFRONT: "storefront"}.get(page.url, "unexpected"),
                (time.monotonic() - started) * 1000,
            )
        return state == "matched"

    def _pause(self) -> None:
        if self._requests and self._delay_seconds:
            time.sleep(self._delay_seconds)
        self._requests += 1

    def fetch_html(self, path_and_query: str) -> tuple[int, bytes]:
        if self._initial is None or self._initial.status_code != 200:
            raise RuntimeError("Section requested without a successful initial navigation")
        self._check_denial()
        self._pause()
        self._stage = "catalog listing"
        if not re.fullmatch(r"/supermercado/[a-z-]+/(?:[1-9][0-9]*/)?", path_and_query):
            raise ValueError("Expected a supermarket listing path")
        url = f"{BASE_URL}{path_and_query}"
        try:
            response = self._page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            if response is None or response.url != url:
                raise RuntimeError("Unexpected ECI listing navigation")
            status = response.status
            body = response.body()
        except Exception:
            self._check_denial()
            raise
        if status not in _DENIALS:
            # A parallel first-party refusal can arrive even on the last listing.
            self._check_denial()
        return status, body

    def close(self) -> None:
        context, browser, playwright = self._context, self._browser, self._playwright
        self._page = self._context = self._browser = self._playwright = None
        self._initial = None
        self._denied = None
        self._denied_url = None
        self._denied_context = None
        self._delivery_target = None
        self._delivery_result = None
        self._failed_ads.clear()
        if context is not None:
            with contextlib.suppress(Exception):
                context.close()
        if browser is not None:
            with contextlib.suppress(Exception):
                browser.close()
        if playwright is not None:
            with contextlib.suppress(Exception):
                playwright.stop()


def _postcode_controls(form: Any) -> tuple[Any, Any, bool] | None:
    """Only a standalone postcode widget or a same-origin delivery form may submit."""
    is_form = form.evaluate("el => el.tagName === 'FORM'")
    if is_form:
        if not form.evaluate(
            """form => new URL(form.action).origin === location.origin && !form.target
              && !form.querySelector('input[type=password], [form], [formaction], [formtarget]')"""
        ):
            return None
        field = (
            form.get_by_label(_POSTCODE_LABEL)
            .or_(form.get_by_placeholder(_POSTCODE_LABEL))
            .or_(form.locator('input[autocomplete="postal-code"]'))
        )
        submit = form.get_by_role("button", name=_APPLY_POSTCODE)
    else:
        # The guest path renders a standalone input and a JS button, without a
        # form. "Enviar" is not a safe selector outside this particular widget.
        if not form.evaluate(
            """el => el.matches('div.set-postal-code-modal__content') && !el.closest('form')
                && !el.querySelector('form, [form], [formaction], [formtarget]')
                && !el.querySelector('input[type=password]')
                && el.querySelectorAll('input, select, textarea').length === 1
                && el.querySelectorAll('button').length === 1"""
        ):
            return None
        label = form.locator("label.set-postal-code-modal__content__input__label:visible")
        if label.count() != 1:
            return None
        caption = label.inner_text(timeout=_DELIVERY_TIMEOUT).strip().lower()
        if caption != "indícanos tu código postal":
            return None
        field = form.locator('input.set-postal-code-modal__content__input__input[type="text"]')
        submit = form.locator(
            "button.set-postal-code-modal__content__input__button:visible"
        ).filter(has_text=re.compile(r"^\s*Enviar\s*$", re.I))
    if field.count() != 1 or submit.count() != 1 or not field.is_visible():
        return None
    return field, submit, not is_form


def parse_eci_categories(
    page_html: str, *, l1_code: str, l1_name: str
) -> list[CategoryObservation]:
    """Emit the L1 root, its linked L2 sections and a `<l1>/general` fallback.

    The fallback keeps products parsed straight from the L1 listing (no matched L2 link)
    inside a valid level-2 `category_code`. Numeric pagination links (`/<l1>/2/`) are skipped.
    """
    categories: dict[str, CategoryObservation] = {
        l1_code: CategoryObservation(code=l1_code, name=l1_name, parent_code=None)
    }
    link_re = re.compile(
        rf'<a[^>]*href="/supermercado/{re.escape(l1_code)}/([a-z0-9-]+)/?"[^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    for sub_slug, raw_label in link_re.findall(page_html):
        if sub_slug.isdigit():
            continue
        name = _clean_text(raw_label)
        if not name:
            continue
        code = f"{l1_code}/{sub_slug}"
        categories.setdefault(code, CategoryObservation(code=code, name=name, parent_code=l1_code))
    categories.setdefault(
        f"{l1_code}/general",
        CategoryObservation(
            code=f"{l1_code}/general", name=f"{l1_name} general", parent_code=l1_code
        ),
    )
    return list(categories.values())


def parse_eci_total_pages(page_html: str) -> int:
    """Read the listing's page-count badge; a page without it counts as a single page."""
    match = _TOTAL_PAGES_RE.search(page_html)
    return int(match.group(1)) if match else 1


def _section_totals(page_html: str) -> tuple[int, int] | None:
    """A missing page count cannot prove completeness, even on a short listing."""
    badge = _TOTAL_PAGES_RE.search(page_html)
    if not badge or not int(badge[1]) or not badge[2]:
        return None
    if not re.fullmatch(r"[1-9][0-9]*(?:\.[0-9]{3})*", badge[2]):
        return None
    return int(badge[1]), int(badge[2].replace(".", ""))


def add_eci_product(products: dict[str, ProductObservation], product: ProductObservation) -> None:
    """Keep the first category and any photo, but require stock in every appearance."""
    previous = products.setdefault(product.sku, product)
    if previous.price != product.price:
        raise ValueError(f"Conflicting prices for {product.sku}")
    if previous is not product:
        products[product.sku] = replace(
            previous,
            image_url=previous.image_url or product.image_url,
            price_is_current=previous.price_is_current and product.price_is_current,
        )


def parse_eci_products(page_html: str, *, category_code: str) -> list[ProductObservation]:
    """Parse `.artwork.product` cards from one listing page."""
    products: dict[str, ProductObservation] = {}
    # A status above the image belongs to this artwork, never to the preceding SKU.
    # Some fragments have only the inner image blocks, without the outer artwork.
    for index, block in enumerate(_ARTWORK_RE.split(page_html)):
        prefix, *chunks = _ITEM_SPLIT_RE.split(block)
        if index and chunks:
            chunks[0] = prefix + chunks[0]
        for chunk in chunks:
            if product := _parse_product_card(chunk, category_code):
                add_eci_product(products, product)
    return list(products.values())


def _parse_product_card(chunk: str, category_code: str) -> ProductObservation | None:
    link = _LINK_RE.search(chunk)
    if link is None:
        pdp_m = _TO_PDP_RE.search(chunk)
        if pdp_m is None:
            return None
        url, raw_name = pdp_m.group(1), ""
    else:
        url, raw_name = link.group(1), link.group(2)
    sku = _extract_sku(chunk, url)
    name = _capitalize(_clean_text(raw_name))
    if not sku or not name:
        return None
    price = _card_price(chunk)
    if price is None:
        return None

    stated = _UNIT_PRICE_RE.search(chunk)
    original_m = _ORIGINAL_PRICE_RE.search(chunk)
    return build_eci_product(
        sku=sku,
        name=name,
        packaging=_card_packaging(chunk),
        url=url,
        category_code=category_code,
        price=price,
        loose=bool(_LOOSE_PRICE_RE.search(chunk)),
        stated_price=_decimal(stated.group(1), PRICE_STEP) if stated else None,
        stated_unit=("kg" if stated.group(2).lower() == "kg" else "l") if stated else None,
        original=_decimal(original_m.group(1), PRICE_STEP) if original_m else None,
        titles=[_clean_text(m.group(1)) for m in _PROMO_TITLE_RE.finditer(chunk)],
        image_url=_card_image(chunk),
        available=_SOLD_OUT_RE.search(chunk) is None,
    )


def build_eci_product(
    *,
    sku: str,
    name: str,
    packaging: str | None,
    url: str,
    category_code: str,
    price: Decimal,
    loose: bool,
    stated_price: Decimal | None,
    stated_unit: str | None,
    original: Decimal | None,
    titles: list[str],
    image_url: str | None,
    available: bool = True,
) -> ProductObservation:
    """Apply the same price, promotion and pack rules to HTML and visible cards."""
    # The 24001 pet listing puts a "/ Kg" suffix on individual accessories
    # (including toys and LED tags), even on blisters labelled "1 Unidad".
    pet_accessory = category_code.startswith("mascotas/") and re.search(
        r"\b(?:juguete|luz led|dispensador para bolsas|comedero|rascador|igloo|"
        r"bolso transportín)\b",
        name,
        re.I,
    )
    # Birthday candles are sold on a blister, even when the price card
    # incorrectly marks each one as a loose kilogram.
    candles = bool(
        packaging
        and re.fullmatch(r"blister\s*\|\s*\d+\s+unidades", packaging, re.I)
        and re.search(r"\bvelitas?\b.*\bcumpleaños\b", name, re.I)
    )
    if loose and not (pet_accessory or candles) and not _closed_package(name, packaging, price):
        packaging = LOOSE_PACKAGING
    # The bottle and its shelf rate agree on 950 ml. The card misprints cl.
    if (sku, name, packaging) == (
        "B001018002004325",
        "Caldo vegano a la leña EL PAELLER",
        "Botella | 950 Cl",
    ):
        packaging = "Botella | 950 Ml"
    base_quantity, base_unit, pack_count = read_size("elcorteingles", name, packaging)
    separate_amounts = eci_size_name(name, packaging) != name
    if candles and re.search(r"\bvelita y números\b", name, re.I):
        # The candle and the numbers together are one kit.
        base_quantity, base_unit, pack_count = Decimal(1), "ud", 1
        stated_unit = None
    if not packaging and not separate_amounts and base_quantity is None:
        # Some guest cards put the count only in their own product URL.
        # Avoid mistaking a potency, range or a model number for a count.
        container = re.search(
            rf"/{re.escape(sku)}-[\w-]*?-(?:envase|caja)-([1-9]\d{{0,2}})-(perlas|sobres)/?$",
            url,
        )
        if container and (
            (container[2] == "perlas" and re.search(r"\bperlas\b", name, re.I))
            or (container[2] == "sobres" and re.search(rf"\bcaja {container[1]}\b", name, re.I))
        ):
            base_quantity, base_unit, pack_count = Decimal(container[1]), "ud", 1
            stated_unit = None
    if not packaging and separate_amounts:
        # The public listing can show only side dishes in the title. Require
        # the same SKU and an explicit meat weight before those extras.
        main = re.search(
            rf"/{re.escape(sku)}-[\w-]*?-(?:pack|bandeja)-(\d+)-g--\d+-ml-salsa-", url, re.I
        )
        if main:
            base_quantity, base_unit, pack_count = Decimal(main[1]) / 1000, "kg", 1
    if (
        (base_quantity, base_unit, pack_count) == (Decimal("0.02"), "kg", 1)
        and name.casefold().startswith("tarrito de multifrutas con mango")
        and name.casefold().endswith("hero solo")
        and stated_unit == "kg"
        and stated_price
        and (price / stated_price).quantize(Decimal("0.001")) == Decimal("0.120")
    ):
        # The listing drops the leading 1. Both the producer and the printed
        # unit price confirm 120 g for this jar.
        base_quantity = Decimal("0.120")
    # Pricing can use the gross bundle weight or the drink's mass instead of
    # the explicit meat weight or bottle volume. Keep the primary measure.
    # This SKU's product details and pack both state 1 kg. Its shelf unit
    # price implies a different size and belongs to neither measure.
    if separate_amounts or (
        sku == "B001020677002873" and base_quantity == 1 and base_unit == "kg" and pack_count == 1
    ):
        stated_unit = None
    # Archived packaging and product photos agree for these two sizes.
    # A changed package must go through the ordinary checks again.
    if (sku, base_quantity, base_unit, pack_count) in {
        ("B001018031701214", Decimal("0.380"), "kg", 1),
        ("B001018009301062", Decimal("0.113"), "kg", 1),
    }:
        stated_unit = None
    if stated_unit is not None and packaging != LOOSE_PACKAGING:
        labelled = base_quantity, base_unit, pack_count
        base_quantity, base_unit, pack_count = checked_by_unit_price(
            (base_quantity, base_unit, pack_count),
            price,
            stated_price,
            stated_unit,
            f"{name} {packaging or ''}",
        )
        # If the inferred weight would be rejected, retain the explicit
        # count instead of defaulting to a single piece.
        if (
            labelled[1] == "ud"
            and labelled[0]
            and labelled[0] > 1
            and re.fullmatch(
                r"(?:bote|envase)\s*\|\s*\d+\s+(?:comprimidos|unidades)", packaging or "", re.I
            )
            and is_unit_price_outlier(price, base_quantity, base_unit, pack_count)
        ):
            base_quantity, base_unit, pack_count = labelled
    # Eight rolls of fifteen bags. A changed listing must supply its own size.
    if (
        sku == "B001049511603737"
        and name == "Bolsas higiénicas biodegradables"
        and packaging is None
        and base_quantity is None
        and "8-rollos" in url
    ):
        base_quantity, base_unit, pack_count = Decimal(15), "ud", 8
    if base_quantity is None or base_unit is None or base_quantity <= 0:
        base_quantity = base_unit = None
    ppu: Decimal | None = None
    if base_quantity is not None and base_unit is not None:
        total = base_quantity * pack_count
        if total > 0:
            ppu = (price / total).quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP)

    regular = original if original is not None and original > price else None
    offers = tuple(
        offer
        for title in titles
        if (offer := eci_offer(title, price, discounted=regular is not None)) is not None
    )

    return ProductObservation(
        sku=sku,
        name=name,
        packaging=packaging,
        url=_absolute_url(url),
        category_code=category_code,
        base_quantity=base_quantity,
        base_unit=base_unit,
        pack_count=pack_count,
        price=price,
        price_per_unit=ppu,
        image_url=image_url,
        regular_price=regular,
        offers=offers,
        price_is_current=available,
    )


def eci_offer(text: str, price: Decimal, *, discounted: bool) -> OfferObservation | None:
    """The offer one El Corte Inglés promotional line states on a product sold at `price`.

    «Comprando 2, la 2ª unidad sale a X €» is the second unit at the discount that makes it
    cost X. «Comprando N, la unidad sale a X €» and «Lleva N unidades por X €» sell N units for
    a whole number of units (N x M); with two units any pair price is a second-unit discount.
    «N% de descuento» is taken off at the checkout unless the price is already struck down
    (`discounted`). Gifts, draws and basket codes are not product prices and are left out, as
    is a group price that is not a whole number of units (its leftover units would cost the
    full price, which no mechanic here can say).
    """
    label = text[:120]

    def offer(**values: object) -> OfferObservation:
        return OfferObservation(source="web", label=label, **values)  # type: ignore[arg-type]

    if price <= 0:
        return None
    if match := _NTH_UNIT_RE.match(text):
        units, nth = int(match.group(1)), int(match.group(2))
        amount = _decimal(match.group(3), PRICE_STEP)
        if amount is None or units != nth:
            return None
        if amount == 0:
            return offer(kind="nxm", buy_n=units, pay_m=units - 1)
        if units == 2 and amount < price:
            percent = ((price - amount) / price * 100).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            return offer(kind="second_unit", percent=percent)
        return None
    group: tuple[int, Decimal | None, Decimal] | None = None
    if match := _EACH_UNIT_RE.match(text):
        units = int(match.group(1))
        amount = _decimal(match.group(2), PRICE_STEP)
        # A unit price is rounded to the cent, so a whole number of units can be off by that.
        group = (units, amount * units if amount is not None else None, Decimal("0.006") * units)
    elif match := _GROUP_PRICE_RE.match(text):
        # A group price is the exact total: «3 por 1,99 €» at 0,99 € is not a 3x2.
        group = (int(match.group(1)), _decimal(match.group(2), PRICE_STEP), Decimal(0))
    if group is not None:
        units, total, tolerance = group
        if total is None or units < 2 or total >= price * units:
            return None
        pay = round(total / price)
        if 1 <= pay < units and abs(total - price * pay) <= tolerance:
            return offer(kind="nxm", buy_n=units, pay_m=pay)
        if units == 2:
            percent = ((2 * price - total) / price * 100).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            # A pair dearer than one unit is the only thing a second-unit discount can say.
            if 0 < percent < 100:
                return offer(kind="second_unit", percent=percent)
        return None
    if not discounted and (match := _PERCENT_OFF_RE.match(text)):
        percent = Decimal(match.group(1))
        if 0 < percent < 100:
            return offer(kind="percent_off", percent=percent)
    return None


def _extract_sku(chunk: str, url: str) -> str | None:
    match = _URL_SKU_RE.search(url)
    if match is None:
        match = _BV_ID_RE.search(chunk) or _PRODUCT_ID_RE.search(chunk)
    return match.group(1).strip() if match else None


def _card_price(chunk: str) -> Decimal | None:
    match = _PRICE_RE.search(chunk) or _PRICE_FALLBACK_RE.search(chunk)
    return None if match is None else _decimal(match.group(1), PRICE_STEP)


def _closed_package(name: str, packaging: str | None, price: Decimal) -> bool:
    """Whether a card priced «/ Kg» is a closed package after all, by the size it states.

    A 35 g tin of mints is not weighed at the counter and no ham costs 850 € a kilo: that is the
    price of its case. What is really weighed says «peso aproximado» or is a whole piece.
    """
    weight, unit, packs = read_size("elcorteingles", "", packaging)
    if weight is None or unit != "kg" or "aproximado" in name.lower():
        return False
    return weight * packs < Decimal("0.2") or price >= 300


def _card_packaging(chunk: str) -> str | None:
    match = _SALE_TYPE_RE.search(chunk)
    if match is None:
        return None
    packaging = _clean_text(match.group(1))
    return packaging or None


def _card_image(chunk: str) -> str | None:
    match = _IMG_RE.search(chunk)
    if match is None:
        return None
    return _absolute_url(match.group(1).strip())


def _absolute_url(value: str) -> str | None:
    if value.startswith(("http://", "https://")):
        return value
    if value.startswith("//"):
        return f"https:{value}"
    if value.startswith("/"):
        return f"{BASE_URL}{value}"
    return None


def eci_delivery_postcode(page: str) -> str | None:
    """Return a single delivery area shared by all shipping labels on a listing."""
    codes = {match["zip"] for match in _DELIVERY_RE.finditer(page) if match["zip"]}
    return codes.pop() if len(codes) == 1 else None


def _delivery_error(
    page: str,
    url: str,
    zone_code: str,
    *,
    initial_transport: ElCorteInglesTransport | None = None,
) -> CrawlError | None:
    """Verify every product listing against one unambiguous delivery postcode."""
    postcode = eci_delivery_postcode(page)
    if postcode is None:
        return CrawlError(url, f"Unverified delivery postcode for zone {zone_code}")
    if postcode != zone_code:
        # Only the landing page may offer a different default. Its products are discarded.
        if initial_transport is not None and initial_transport.select_delivery(zone_code):
            return None
        return CrawlError(url, f"Delivery postcode {postcode} differs from zone {zone_code}")
    return None


def online_listing_zone(target: str, label: str | None) -> str:
    """The project treats these two online destinations as one price market."""
    return "28224" if target == "24001" and label == "28224" else target


class ElCorteInglesAdapter:
    """Read one consistent online catalog, preserving the original page labels."""

    chain_code = "elcorteingles"
    zone_kind = "postal_code"

    def __init__(
        self,
        *,
        transport: ElCorteInglesTransport | None = None,
        profile_dir: Path | None = None,
        delay: float = 0.4,
        exact_delivery: bool = False,
        # The 24001 grocery section alone advertised 4,210 products (176 pages).
        # The site's page count controls normal termination, this is a safety bound.
        max_pages: int = 500,
        sections: tuple[tuple[str, str], ...] | None = None,
    ) -> None:
        self._transport = transport or PlaywrightElCorteInglesTransport(
            delay_seconds=delay, profile_dir=profile_dir
        )
        self._exact_delivery = exact_delivery
        self._max_pages = max_pages
        self._sections = DEFAULT_SECTIONS if sections is None else sections

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._transport.close()

    def crawl(self, zone_code: str, *, max_categories: int | None = None) -> Iterator[Observation]:
        try:
            yield from self._read_catalog(zone_code, max_categories=max_categories)
        except _RequestRefused as refusal:
            # Keep the exact HTTP reason for the scheduler. Only the redacted
            # label and the phase of the first refusal survive a worker restart.
            yield CrawlError(refusal.url, str(refusal), request_context=refusal.context)

    def _read_catalog(self, zone_code: str, *, max_categories: int | None) -> Iterator[Observation]:
        sections = list(self._sections)
        if max_categories is not None:
            sections = sections[:max_categories]
        # A bounded run stays bounded: one listing page per section, no pagination.
        max_pages = 1 if max_categories is not None else self._max_pages

        if not sections:
            return
        initial = self._transport.open_listing()
        yield initial
        if initial.status_code != 200:
            context = _report_refusal_document(initial, "opening page")
            yield CrawlError(
                initial.url,
                f"Initial navigation HTTP {initial.status_code}",
                request_context=context,
            )
            return
        self._transport.check_opening()
        initial_html = initial.body.decode("utf-8", errors="replace")
        _LOG.info(
            "ECI opening delivery=%s requested=%s",
            eci_delivery_postcode(initial_html),
            zone_code,
        )
        # Select a single source for the entire run. Never switch after an error.
        listing_zone = (
            zone_code
            if self._exact_delivery
            else online_listing_zone(zone_code, eci_delivery_postcode(initial_html))
        )
        if error := _delivery_error(
            initial_html, initial.url, listing_zone, initial_transport=self._transport
        ):
            yield error
            return

        yield from self._read_sections(
            sections, listing_zone, max_pages, limited=max_categories is not None
        )

    def _read_sections(
        self,
        sections: list[tuple[str, str]],
        listing_zone: str,
        max_pages: int,
        *,
        limited: bool,
    ) -> Iterator[Observation]:
        # A partial replacement could combine unrelated or incomplete listings.
        incomplete = False
        pending: list[CategoryObservation] = []
        catalog: dict[str, ProductObservation] = {}
        for l1_slug, l1_name in sections:
            path = f"{STORE_PREFIX}/{l1_slug}/"
            section_skus: set[str] = set()
            totals = None
            for page_num in range(1, max_pages + 1):
                page_path = path if page_num == 1 else f"{path}{page_num}/"
                status, body = self._transport.fetch_html(page_path)
                listing = RawResponse(page_path, status, body)
                yield listing
                if status != 200:
                    context = _report_refusal_document(listing, "catalog listing")
                    incomplete = True
                    yield CrawlError(url=page_path, error=f"HTTP {status}", request_context=context)
                    if status in _DENIALS:
                        return
                    break
                page_html = body.decode("utf-8", errors="replace")
                if error := _delivery_error(page_html, page_path, listing_zone):
                    yield error
                    return
                counts = _section_totals(page_html)
                if page_num == 1:
                    totals = counts
                    pending.extend(
                        parse_eci_categories(page_html, l1_code=l1_slug, l1_name=l1_name)
                    )
                try:
                    products = parse_eci_products(page_html, category_code=f"{l1_slug}/general")
                    for product in products:
                        add_eci_product(catalog, product)
                except ValueError as exc:
                    yield CrawlError(page_path, str(exc))
                    return
                skus = {product.sku for product in products}
                if not skus - section_skus:
                    incomplete = True
                    yield CrawlError(page_path, "Empty or repeated listing page")
                    break
                section_skus.update(skus)
                if not totals or totals != counts:
                    incomplete = True
                    yield CrawlError(page_path, "Missing or inconsistent listing totals")
                    break
                pages, advertised = totals
                if page_num == pages:
                    # The site sometimes adds featured cards. A surplus is not a missing item.
                    _LOG.info(
                        "ECI %s: %d pages, %d distinct products, %d advertised",
                        l1_slug,
                        pages,
                        len(section_skus),
                        advertised,
                    )
                    if len(section_skus) < advertised:
                        incomplete = True
                        yield CrawlError(
                            path, f"Only {len(section_skus)} of {advertised} products found"
                        )
                    break
                if page_num == max_pages and not limited:
                    incomplete = True
                    yield CrawlError(page_path, f"Page limit reached after {max_pages} of {pages}")
                    break
        if not incomplete or limited:
            yield from pending
            yield from catalog.values()


def _clean_text(value: str) -> str:
    return " ".join(hmod.unescape(_TAG_RE.sub(" ", value)).split())


def _capitalize(name: str) -> str:
    return name[:1].upper() + name[1:]


def _decimal(value: str, step: Decimal) -> Decimal | None:
    try:
        number = Decimal(value.strip().replace(",", "."))
    except InvalidOperation, ValueError:
        return None
    if not number.is_finite() or number < 0:
        return None
    return number.quantize(step, rounding=ROUND_HALF_UP)
