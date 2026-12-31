"""Carrefour adapter: public server-rendered catalog via RadarSuper (decision 0006, NFR-07).

Direct automated requests to `carrefour.es/supermercado` hit a Cloudflare 403 block with no
solvable interactive challenge (verified in T1 on 2026-11-21). RadarSuper (`radarsuper.com`)
publishes Carrefour Spain's daily-updated online catalog across 152 leaf categories as plain
server-rendered HTML (`/carrefour/c/<slug>` and `/pagina/<n>`), explicitly allowed by its
`robots.txt` (`Allow: /`; `/api/`, `/cuenta/`, `/buscar?` and `/alternativas/` are disallowed
and never touched by this adapter).

All prices and quantities stay `Decimal` (decision 0016).
"""

from __future__ import annotations

import contextlib
import html as html_lib
import json
import re
import time
from collections.abc import Iterator, Mapping
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

import httpx

from smart_basket.ingestion.base import (
    CategoryObservation,
    CrawlError,
    Observation,
    ProductObservation,
    RawResponse,
    SkippedProduct,
)
from smart_basket.ingestion.carrefour_offers import (
    CarrefourOffers,
    OfferIndex,
    PlaywrightCarrefourTransport,
)
from smart_basket.ingestion.dia import parse_dia_size
from smart_basket.ingestion.sizes import (
    fraction_instead_of_denominator,
    has_weight_range,
    parse_size,
    piece_range_endpoint,
    single_label_quantity,
)

BASE_URL = "https://radarsuper.com"
INDEX_URL = f"{BASE_URL}/carrefour"
USER_AGENT = "SmartBasket-Academic-Research/1.0"

PRICE_STEP = Decimal("0.01")
PER_UNIT_STEP = Decimal("0.0001")

#: Category IDs 1..26 on RadarSuper are level-1 parents; IDs >= 27 are the 152 leaf categories.
MIN_LEAF_CATEGORY_ID = 27
MAX_PAGES_PER_CATEGORY = 60

_RSC_ITEM_RE = re.compile(r'\\?"item\\?":(\{[^\}]+?\})')
# Since December 2026 the category pages render each product as an HTML card instead.
_CARD_RE = re.compile(r'<article class="rs-tp">(.*?)</article>', re.DOTALL)
_CARD_LINK_RE = re.compile(r'<a class="rs-tp-enl" href="([^"]+)">(.*?)</a>', re.DOTALL)
_CARD_SIZE_RE = re.compile(r'</p>\s*<span class="rs-ud">([^<]*)</span>')
_CARD_PRICE_RE = re.compile(r'<span class="rs-precio">([^<]*)</span>')
# The price per kilo or litre the chain prints next to the price («8,95 €/kg»).
_CARD_UNIT_PRICE_RE = re.compile(
    r'<span class="rs-precio">[^<]*</span>\s*<span class="rs-ud">((?:[^<]|<!-- -->)*)</span>'
)
_UNIT_PRICE_TEXT_RE = re.compile(r"(\d+(?:\.\d{3})*(?:,\d+)?)\s*€\s*/\s*(kg|l)\b", re.IGNORECASE)
_CARD_IMG_RE = re.compile(r'<img src="([^"]+)"')
# A card whose price RadarSuper no longer sees says so under it; the price is not current.
_CARD_STALE_RE = re.compile(
    r'<span class="rs-tp-fecha">[^<]*(?:<!-- -->)?\s*[ÚúUu]ltimo precio conocido', re.IGNORECASE
)
_SIZE_TEXT_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*([^\d\s]+)\s*$")
_PRICE_TEXT_RE = re.compile(r"(\d+(?:\.\d{3})*(?:,\d+)?)")
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_HOME_CANONICAL_RE = re.compile(
    r"""<link\b(?=[^>]*\brel=["']canonical["'])[^>]*\bhref=["']https://radarsuper\.com/?["']""",
    re.IGNORECASE,
)


def _is_radar_home(html: str) -> bool:
    """Some advertised category pages return the cross-chain homepage with HTTP 200."""
    return ('id="hero-title"' in html or 'id="t-ofertas"' in html) and bool(
        _HOME_CANONICAL_RE.search(html)
    )


def parse_radarsuper_category_links(html: str, chain_slug: str) -> list[tuple[str, str]]:
    """Extract unique leaf category `(slug_with_id, path)` pairs from `/<chain_slug>` HTML."""
    pattern = re.compile(rf'href="(/{re.escape(chain_slug)}/c/([^"?#]+)-(\d+))"')
    found: dict[int, tuple[str, str]] = {}
    for path, slug, id_str in pattern.findall(html):
        cat_id = int(id_str)
        if cat_id < MIN_LEAF_CATEGORY_ID:
            continue
        found.setdefault(cat_id, (f"{slug}-{cat_id}", path))
    return [found[cid] for cid in sorted(found)]


def parse_carrefour_category_links(html: str) -> list[tuple[str, str]]:
    """Extract unique leaf category `(slug_with_id, path)` pairs from `/carrefour` HTML."""
    return parse_radarsuper_category_links(html, "carrefour")


def _humanize_slug(slug_with_id: str) -> str:
    base = re.sub(r"-\d+$", "", slug_with_id).replace("-", " ").strip()
    return (base[0].upper() + base[1:]) if base else slug_with_id


def parse_category_title(html: str, fallback_slug: str) -> str:
    """Read the page `<h1>` title when present, falling back to the humanized slug."""
    match = _H1_RE.search(html)
    if match:
        title = " ".join(_TAG_RE.sub(" ", match.group(1)).split()).strip()
        title = re.sub(r"\s+en\s+(?:Carrefour|Alcampo).*$", "", title, flags=re.IGNORECASE).strip()
        if title:
            return title
    return _humanize_slug(fallback_slug)


def parse_radarsuper_rsc_items(html: str, chain_slug: str) -> list[dict[str, Any]]:
    """Extract structured product dicts from Next.js RSC `\"item\":{...}` payloads."""
    prefix = f"/{chain_slug}/p/"
    items: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for raw_obj in _RSC_ITEM_RE.findall(html):
        unescaped = raw_obj.replace('\\"', '"')
        try:
            obj = json.loads(unescaped)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        key = str(obj.get("key") or obj.get("url") or "").strip()
        if not key or prefix not in key or key in seen_keys:
            continue
        seen_keys.add(key)
        items.append(obj)
    return items


def parse_radarsuper_card_items(html: str, chain_slug: str) -> list[dict[str, Any]]:
    """Extract product dicts, shaped as the RSC items, from the product cards of a page.

    A card holds the product link and name, its size («2 L», «500 g»), its price and its photo;
    the photo keeps its version but not the width the card asks for, as the RSC items did.
    """
    prefix = f"/{chain_slug}/p/"
    items: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for card in _CARD_RE.findall(html):
        link = _CARD_LINK_RE.search(card)
        price = _CARD_PRICE_RE.search(card)
        if link is None or price is None:
            continue
        key = html_lib.unescape(link.group(1)).strip()
        if not key.startswith(prefix) or key in seen_keys:
            continue
        amount = _PRICE_TEXT_RE.search(html_lib.unescape(price.group(1)))
        if amount is None:
            continue
        seen_keys.add(key)
        item: dict[str, Any] = {
            "key": key,
            "url": key,
            "name": html_lib.unescape(_TAG_RE.sub("", link.group(2))),
            "price": amount.group(1).replace(".", "").replace(",", "."),
        }
        size = _CARD_SIZE_RE.search(card)
        size_text = _SIZE_TEXT_RE.match(html_lib.unescape(size.group(1))) if size else None
        if size_text is not None:
            item["size"] = size_text.group(1).replace(",", ".")
            item["unit"] = size_text.group(2)
        image = _CARD_IMG_RE.search(card)
        if image is not None:
            item["image"] = re.sub(r"&w=\d+$", "", html_lib.unescape(image.group(1)))
        unit_price = _CARD_UNIT_PRICE_RE.search(card)
        per = (
            _UNIT_PRICE_TEXT_RE.search(
                html_lib.unescape(unit_price.group(1).replace("<!-- -->", ""))
            )
            if unit_price
            else None
        )
        if per is not None:
            item["unit_price"] = per.group(1).replace(".", "").replace(",", ".")
            item["unit_price_unit"] = per.group(2).lower()
        if _CARD_STALE_RE.search(card):
            item["stale"] = True
        items.append(item)
    return items


def _card_paths(html: str, chain_slug: str) -> set[str]:
    """Include linked cards with no usable price. A hidden price must not replace a dash."""
    prefix = f"/{chain_slug}/p/"
    return {
        key.rstrip("/")
        for link in _CARD_LINK_RE.finditer(html)
        if (key := html_lib.unescape(link.group(1)).strip()).startswith(prefix)
    }


def _item_path(item: Mapping[str, Any]) -> str:
    return str(item.get("key") or item.get("url") or "").strip().removeprefix(BASE_URL).rstrip("/")


def parse_radarsuper_items(html: str, chain_slug: str) -> list[dict[str, Any]]:
    """Prefer visible cards, retaining products available only in the RSC payload."""
    if _is_radar_home(html):
        return []
    cards = parse_radarsuper_card_items(html, chain_slug)
    structured = parse_radarsuper_rsc_items(html, chain_slug)
    if not structured:
        return cards
    # Some pages render both formats. Only the visible card tells us when the price
    # is historical and what the store prints per kilo or litre. Never splice prices
    # or sizes across versions of a listing.
    linked = _card_paths(html, chain_slug)
    for item in structured:
        if _item_path(item) not in linked:
            cards.append(item)
    return cards


def parse_carrefour_rsc_items(html: str) -> list[dict[str, Any]]:
    """Extract Carrefour product dicts from Next.js RSC `\"item\":{...}` payloads."""
    return parse_radarsuper_rsc_items(html, "carrefour")


def _product_sku(key: str, chain_slug: str) -> str:
    return key.removeprefix(f"/{chain_slug}/p/").strip("/")[:200]


def has_next_page(html: str, category_path: str, current_page: int) -> bool:
    """Whether the HTML contains a pagination link to `current_page + 1`."""
    target = f"{category_path}/pagina/{current_page + 1}"
    return re.search(re.escape(target) + r"(?!\d)", html) is not None


def _normalize_size(
    raw_size: Any, raw_unit: Any, name: str
) -> tuple[str | None, Decimal | None, int]:
    """Return `(base_unit, per-unit size, pack count)` for one RadarSuper item.

    A multipack expression in the name (`"12 x 100 g"`) wins for the per-unit size and the pack
    count, because the raw `size` of a multipack may already be the total; a name that declares
    only the count (`"Actimel pack 6"`) keeps the raw per-unit size and the parsed pack.
    """
    name_qty, name_unit, name_pack = parse_dia_size(name)
    unit_text = str(raw_unit or "").strip().lower()
    size_dec: Decimal | None = None
    if raw_size is not None and str(raw_size).strip():
        with contextlib.suppress(InvalidOperation):
            val = Decimal(str(raw_size).replace(",", "."))
            if val.is_finite() and val > 0:
                size_dec = val
    if size_dec is not None and unit_text:
        if unit_text in ("kg", "kilo", "kilos", "kilogramo", "kilogramos"):
            unit, qty = "kg", size_dec.quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP)
        elif unit_text in ("g", "gr", "gramo", "gramos"):
            kg_qty = (size_dec / Decimal("1000")).quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP)
            unit, qty = "kg", kg_qty
        elif unit_text in ("l", "lt", "litro", "litros"):
            unit, qty = "l", size_dec.quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP)
        elif unit_text == "cl":
            unit, qty = (
                "l",
                (size_dec / Decimal("100")).quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP),
            )
        elif unit_text == "ml":
            unit, qty = (
                "l",
                (size_dec / Decimal("1000")).quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP),
            )
        elif unit_text in ("ud", "uds", "u", "unidad", "unidades", "lavado", "lavados"):
            unit, qty = "ud", size_dec.quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP)
        else:
            unit, qty = name_unit, name_qty
        # A baby's weight bracket is not the weight of the package. RadarSuper
        # sometimes copies either endpoint as the structured size of the diapers.
        if (
            unit == "kg"
            and re.search(r"\b(?:pañal(?:es)?|dodot|drynites)\b", name, re.I)
            and has_weight_range(name)
        ):
            count, base, times = parse_size(name)
            if base == "ud" and count and count > 1:
                return base, count, times
        if name_pack > 1 and name_qty is not None and name_unit in ("kg", "l"):
            return name_unit, name_qty, name_pack
        # `"pack 3 unidades 129 g"` arrives as 3 `ud`: the weight in the name is comparable.
        if unit == "ud" and name_qty is not None and name_unit in ("kg", "l"):
            return name_unit, name_qty, max(name_pack, 1)
        # A structured "1 ud" can describe the sale package. Prefer an explicit final
        # count of pieces when the parser agrees, never a range or a promotional sum.
        if (
            unit == "ud"
            and qty == 1
            and unit_text in ("ud", "uds", "u", "unidad", "unidades")
            and name_unit == "ud"
            and name_pack == 1
            and name_qty is not None
            and name_qty > 1
            and "+" not in name
            and not piece_range_endpoint(name, name_qty)
            and (pieces := re.search(r"\b(\d{1,3})\s*(?:uds?|unidades)\.?\s*$", name, re.I))
            and int(pieces[1]) == name_qty
        ):
            return unit, name_qty, 1
        return unit, qty, max(name_pack, 1)
    return name_unit, name_qty, max(name_pack, 1)


def parse_radarsuper_product(
    raw: Mapping[str, Any], *, category_code: str, chain_slug: str
) -> ProductObservation | None:
    """Parse one RadarSuper product item into a `ProductObservation`."""
    key = _item_path(raw)
    name = " ".join(str(raw.get("name") or "").split()).strip()
    if not key or not name:
        return None
    sku = _product_sku(key, chain_slug)
    if not sku:
        return None
    raw_price = raw.get("price")
    if raw_price is None:
        return None
    try:
        price = Decimal(str(raw_price).replace(",", ".")).quantize(
            PRICE_STEP, rounding=ROUND_HALF_UP
        )
    except InvalidOperation:
        return None
    if not price.is_finite() or price <= 0:
        return None

    base_unit, unit_qty, pack_count = _normalize_size(raw.get("size"), raw.get("unit"), name)
    copied_endpoint = (
        base_unit == "ud"
        and pack_count == 1
        and unit_qty is not None
        and piece_range_endpoint(name, unit_qty)
        and parse_dia_size(name)[0] is None
    )
    if copied_endpoint:
        # The card gives a tray of "6–8 uds", not a guarantee of eight pieces.
        unit_qty = Decimal(1)
    if unit_qty and base_unit in ("kg", "l") and pack_count == 1 and "/" in name:
        # A structured denominator is not a second, independent weight.
        unit_qty = fraction_instead_of_denominator(name, base_unit, unit_qty) or unit_qty
    printed = _printed_rate(raw)
    unit_price: Decimal | None = None
    if printed is not None:
        unit, rate = printed
        if raw.get("size") is None or copied_endpoint:
            # A placeholder such as «al peso» stands for a kilo unless the price says otherwise.
            quantity = (price / rate).quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP)
            stated = unit_qty * pack_count if unit_qty is not None else None
            if quantity > 0 and (
                base_unit != unit
                or stated is None
                or abs(stated - quantity) > quantity * WEIGHED_SLACK
            ):
                base_unit, unit_qty, pack_count = unit, quantity, 1
        elif (
            base_unit == unit == "kg"
            and pack_count == 1
            and price == rate
            and unit_qty != 1
            and re.search(r"\blote\b", name, re.IGNORECASE)
            and has_weight_range(name)
            and parse_dia_size(name)[0] is None
        ):
            # The card copied an endpoint of a range and labels the whole lot's price
            # as a kilo price. Neither gives the exact weight of what the shopper buys.
            base_unit, unit_qty, pack_count = "ud", Decimal(1), 1
        elif (
            chain_slug == "alcampo"
            and sku == "natreen-granulado-sobres-50-gr-alcampo"
            and name == "NATREEN Granulado en sobres 50 gr,"
            and base_unit == unit == "kg"
            and unit_qty == Decimal("0.050")
            and pack_count == 1
            and (price / Decimal("0.090")).quantize(PRICE_STEP, rounding=ROUND_HALF_UP) == rate
        ):
            # The photographed 50 + 40 sachets only apply while the shelf rate
            # independently confirms the bonus pack, even if the title stays.
            unit_qty = Decimal("0.090")
        elif base_unit == unit and pack_count == 1 and unit_qty:
            portion = None
            if (
                chain_slug == "alcampo"
                and not raw.get("stale")
                and unit == "kg"
                and raw.get("unit") in ("kg", "g")
            ):
                portion = _counter_portion(name, unit_qty, price, rate)
            if portion is not None:
                # The amount paid is rounded to cents. Dividing it back by the
                # portion would turn the printed 8.99/kg into 9.00/kg.
                unit_qty, unit_price = portion, rate
            else:
                unit_qty = _confirmed_label_quantity(name, unit, unit_qty, price, rate)
    if unit_price is None and unit_qty is not None and unit_qty * pack_count > 0:
        unit_price = (price / (unit_qty * pack_count)).quantize(
            PER_UNIT_STEP, rounding=ROUND_HALF_UP
        )

    img = str(raw.get("image") or "").strip()
    image_url = f"{BASE_URL}{img}" if img.startswith("/") else (img or None)
    url_val = str(raw.get("url") or key).strip()
    source_url = f"{BASE_URL}{url_val}" if url_val.startswith("/") else url_val

    return ProductObservation(
        sku=sku,
        name=name,
        packaging=None,
        url=source_url,
        category_code=category_code,
        base_quantity=unit_qty,
        base_unit=base_unit if unit_qty is not None else None,
        pack_count=pack_count,
        price=price,
        price_per_unit=unit_price,
        image_url=image_url,
        price_is_current=not raw.get("stale"),
    )


#: How far a size may be from the weight the printed price per kilo implies and still agree.
WEIGHED_SLACK = Decimal("0.05")


_COUNTER_SALE = re.compile(
    r"\b(?:al peso|al corte|mostrador)\b|"
    r" - (?:loncha (?:fina|normal|gruesa)|tapeo) \d+(?: a \d+)? mm\.?$",
    re.IGNORECASE,
)
_PACK_OR_SIZE = re.compile(
    r"\b(?:packs?|lotes?|bolsas?|cajas?|envases?|escurrid[oa]s?|unidad(?:es)?|uds?|piezas?)\b|"
    r"\d\s*(?:kgs?|g|grs?|gramos?|kilos?|kilogramos?|ml|cl|l|uds?|unidad(?:es)?|piezas?)\b|"
    r"\d\s*[x×]|[x×]\s*\d|\+",
    re.IGNORECASE,
)


def is_counter_sale(name: str) -> bool:
    """Identify loose or sliced products without a fixed pack or a weight range."""
    return bool(
        _COUNTER_SALE.search(name) and not _PACK_OR_SIZE.search(name) and not has_weight_range(name)
    )


def _counter_portion(name: str, quantity: Decimal, price: Decimal, rate: Decimal) -> Decimal | None:
    """Confirm an Alcampo counter portion against both the amount and the size field.

    For example, 112.5 g is the lower endpoint shown for 150 g of sliced
    pastrami at 27.50/kg and 4.13 per order. Only accept a portion in whole
    tens of grams independently implied by the price and the printed rate.
    """
    if not is_counter_sale(name):
        return None
    portion = (price / rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if (
        portion > 0
        and quantity == portion * Decimal("0.75")
        and (portion * rate).quantize(PRICE_STEP, rounding=ROUND_HALF_UP) == price
    ):
        return portion
    return None


def _printed_rate(raw: Mapping[str, Any]) -> tuple[str, Decimal] | None:
    """The card's printed price per kilo or litre, when present."""
    per, unit = raw.get("unit_price"), raw.get("unit_price_unit")
    if per is None or unit not in ("kg", "l"):
        return None
    try:
        per_unit = Decimal(str(per))
    except InvalidOperation:
        return None
    if not per_unit.is_finite() or per_unit <= 0:
        return None
    return str(unit), per_unit


def _confirmed_label_quantity(
    name: str, unit: str, quantity: Decimal, price: Decimal, rate: Decimal
) -> Decimal:
    """Resolve stale size fields only when the name and the printed rate agree to the cent."""
    if (price / quantity).quantize(PRICE_STEP, rounding=ROUND_HALF_UP) == rate:
        return quantity
    named = single_label_quantity(name, unit)
    # Counts may refer to a single bar of a pack. A tenfold jump may be a unit typo
    # in the name itself, copied into the published rate (e.g. 2.8 g of cat food).
    if (
        named
        and quantity / 10 < named < quantity * 10
        and (price / named).quantize(PRICE_STEP, rounding=ROUND_HALF_UP) == rate
    ):
        return named
    return quantity


def parse_carrefour_product(
    raw: Mapping[str, Any], *, category_code: str
) -> ProductObservation | None:
    """Parse one RadarSuper Carrefour product item into a `ProductObservation`."""
    return parse_radarsuper_product(raw, category_code=category_code, chain_slug="carrefour")


def _read_listing(
    html: str, chain_slug: str, category_code: str
) -> tuple[dict[str, ProductObservation], set[str]]:
    """Keep distinct products and identify linked cards missing a readable name or price."""
    listed = {_product_sku(path, chain_slug) for path in _card_paths(html, chain_slug)}
    products: dict[str, ProductObservation] = {}
    for item in parse_radarsuper_items(html, chain_slug):
        obs = parse_radarsuper_product(item, category_code=category_code, chain_slug=chain_slug)
        if obs is None:
            listed.add(_product_sku(_item_path(item), chain_slug))
        else:
            products.setdefault(obs.sku, obs)
    return products, listed - products.keys()


class RadarSuperAdapter:
    """Plain-HTTP adapter for a Spanish chain mirrored daily on RadarSuper."""

    chain_code = "carrefour"
    chain_slug = "carrefour"
    zone_kind = "salepoint"
    default_zone = "0000GV"

    def __init__(
        self,
        *,
        delay: float = 0.5,
        max_categories: int | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self._delay_seconds = delay
        self._max_categories = max_categories
        self._external_client = client

    def close(self) -> None:
        """Close owned resources (none held between crawls)."""

    def crawl(
        self, zone: str | None = None, *, max_categories: int | None = None
    ) -> Iterator[Observation]:
        del zone  # National online Spain catalog mirrored daily by RadarSuper.
        limit = max_categories if max_categories is not None else self._max_categories
        if self._external_client is not None:
            yield from self._crawl_with_client(self._external_client, max_categories=limit)
            return
        with httpx.Client(
            timeout=25.0,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        ) as client:
            yield from self._crawl_with_client(client, max_categories=limit)

    def _crawl_with_client(
        self, client: httpx.Client, *, max_categories: int | None = None
    ) -> Iterator[Observation]:
        # One extra GET for the entire crawl. A slow page should not cost a whole category,
        # and a slow site should not double the number of requests.
        retry_available = True

        def read(url: str) -> tuple[int, str] | CrawlError:
            nonlocal retry_available
            while True:
                try:
                    # Check the status before reading the body. A slow denial is still final.
                    with client.stream("GET", url) as response:
                        if response.status_code != 200:
                            return response.status_code, ""
                        response.read()
                        return response.status_code, response.text
                except httpx.ReadTimeout as exc:
                    if not retry_available:
                        return CrawlError(url=url, error=f"Read timeout: {exc}")
                    retry_available = False
                    if self._delay_seconds > 0:
                        time.sleep(self._delay_seconds)
                except httpx.HTTPError as exc:
                    return CrawlError(url=url, error=str(exc))

        index_url = f"{BASE_URL}/{self.chain_slug}"
        idx_res = read(index_url)
        if isinstance(idx_res, CrawlError):
            yield idx_res
            return
        status, index_html = idx_res
        if status != 200:
            yield CrawlError(url=index_url, error=f"HTTP {status}")
            return
        yield RawResponse(url=index_url, status_code=status, body=index_html.encode("utf-8"))

        categories = parse_radarsuper_category_links(index_html, self.chain_slug)
        if not categories:
            yield CrawlError(url=index_url, error="index has no readable category links")
            return
        if max_categories is not None:
            categories = categories[:max_categories]

        seen_skus: set[str] = set()
        for cat_idx, (cat_code, cat_path) in enumerate(categories):
            if cat_idx > 0 and self._delay_seconds > 0:
                time.sleep(self._delay_seconds)
            seen_pages: set[frozenset[str]] = set()
            for page in range(1, MAX_PAGES_PER_CATEGORY + 1):
                url = (
                    f"{BASE_URL}{cat_path}" if page == 1 else f"{BASE_URL}{cat_path}/pagina/{page}"
                )
                if page > 1 and self._delay_seconds > 0:
                    time.sleep(self._delay_seconds)
                res = read(url)
                if isinstance(res, CrawlError):
                    yield res
                    break
                p_status, html = res
                if p_status != 200:
                    yield CrawlError(url=url, error=f"HTTP {p_status}")
                    if p_status in (401, 403, 429):
                        return
                    break
                # Keep the source of every price and size, including a partial last page.
                yield RawResponse(url=url, status_code=p_status, body=html.encode("utf-8"))
                # Keep the original, but never let homepage deals win SKU deduplication
                # before the real category is visited. Continue with the next category.
                if _is_radar_home(html):
                    yield CrawlError(url=url, error="category replaced by RadarSuper homepage")
                    break
                if page == 1:
                    cat_name = parse_category_title(html, cat_code)
                    yield CategoryObservation(code=cat_code, name=cat_name, parent_code=None)
                products, skipped = _read_listing(html, self.chain_slug, cat_code)
                more = has_next_page(html, cat_path, page)
                if not products:
                    # A titled, empty category is legitimate. A broken listing cannot
                    # confirm withdrawals, even when other categories are readable.
                    if (
                        page > 1
                        or more
                        or skipped
                        or _CARD_RE.search(html)
                        or f"/{self.chain_slug}/p/" in html
                        or not _H1_RE.search(html)
                        or cat_name.casefold() != _humanize_slug(cat_code).casefold()
                    ):
                        yield CrawlError(url=url, error="advertised page has no readable items")
                    break
                # Categories may share products. Only detect loops within a category.
                fingerprint = frozenset(products)
                if fingerprint in seen_pages:
                    yield CrawlError(url=url, error="repeated category page")
                    break
                seen_pages.add(fingerprint)
                for sku, obs in products.items():
                    if sku not in seen_skus:
                        seen_skus.add(sku)
                        yield obs
                for sku in sorted(skipped - seen_skus):
                    yield SkippedProduct(
                        url=url, error=f"product {sku} skipped: invalid name or price"
                    )
                if not more:
                    break
                if page == MAX_PAGES_PER_CATEGORY:
                    yield CrawlError(url=url, error="category exceeds the page limit")
                    break


class CarrefourAdapter(RadarSuperAdapter):
    """Carrefour Spain via RadarSuper's public category pages, with carrefour.es offers.

    The catalog and shelf prices come from RadarSuper over plain HTTP. Before it, the
    promotion listings of carrefour.es are read through `CarrefourOffers` (a browser session,
    see `carrefour_offers`) and their offers are attached to the products of the same name and
    price. Without a browser, or when Carrefour challenges it, the catalog is crawled alone.
    """

    chain_code = "carrefour"
    chain_slug = "carrefour"
    zone_kind = "salepoint"
    default_zone = "0000GV"

    def __init__(
        self,
        *,
        delay: float = 0.5,
        max_categories: int | None = None,
        client: httpx.Client | None = None,
        offers: CarrefourOffers | None = None,
    ) -> None:
        super().__init__(delay=delay, max_categories=max_categories, client=client)
        if offers is None and client is None:
            offers = CarrefourOffers(PlaywrightCarrefourTransport(delay_seconds=delay))
        self._offers = offers
        self.offer_index: OfferIndex | None = None

    def close(self) -> None:
        if self._offers is not None:
            self._offers.close()

    def crawl(
        self, zone: str | None = None, *, max_categories: int | None = None
    ) -> Iterator[Observation]:
        index = OfferIndex()
        self.offer_index = index
        if self._offers is not None:
            # A bounded run stays bounded: one listing page of one section.
            bounded = max_categories if max_categories is not None else self._max_categories
            yield from self._offers.collect(
                index,
                max_sections=1 if bounded is not None else None,
                max_pages=1 if bounded is not None else None,
            )
            self._offers.close()
        for observation in super().crawl(zone, max_categories=max_categories):
            if isinstance(observation, ProductObservation):
                yield index.attach(observation)
            else:
                yield observation
