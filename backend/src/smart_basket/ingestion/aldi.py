"""Aldi adapter: the public Algolia peninsula index and the weekly offers (ADR 0006).

Aldi Spain exposes its whole assortment through one public Algolia index
(`an_prd_es_es_pen_products2`): the `hierarchicalCategories.lvl0`/`lvl1` facets carry the
category tree and a facet-filtered `query` returns the products of each leaf, so no browser and
no zone are needed and the chain uses one chain-wide zone. The weekly offers come from
`GET /api/offer/es/current`, whose `algoliaDataMap` holds priced products that the index does
not list yet. All prices and quantities stay `Decimal` (decision 0016); the parsers are pure and
are exercised with synthetic payloads (NFR-07).
"""

from __future__ import annotations

import contextlib
import json
import re
import time
import unicodedata
from collections.abc import Iterator, Mapping
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from smart_basket.ingestion.base import (
    CategoryObservation,
    CrawlError,
    Observation,
    OfferError,
    OfferObservation,
    ProductObservation,
    RawResponse,
)
from smart_basket.ingestion.dia import parse_dia_size
from smart_basket.ingestion.offers import multibuy_offer

ALGOLIA_APP_ID = "L9KNU74IO7"
ALGOLIA_API_KEY = "83df5acd172c42ab174afa4583232b5d"
ALGOLIA_INDEX = "an_prd_es_es_pen_products2"
ALGOLIA_QUERY_URL = f"https://{ALGOLIA_APP_ID}-dsn.algolia.net/1/indexes/{ALGOLIA_INDEX}/query"
OFFERS_CURRENT_URL = "https://www.aldi.es/api/offer/es/current"
BASE_WEB_URL = "https://www.aldi.es"
HITS_PER_PAGE = 100

PRICE_STEP = Decimal("0.01")
PER_UNIT_STEP = Decimal("0.0001")
MADRID = ZoneInfo("Europe/Madrid")
#: Aldi quotes a lasting price as valid until the end of 2030.
PERMANENT_YEAR = 2030
#: A price at most this long, with nothing after it, belongs to a special on sale that long.
SPECIAL_MAX_SECONDS = 31 * 24 * 3600

#: Products without a category in `hierarchicalCategories.lvl1` land in a synthetic "Otros" node.
FALLBACK_L1_CODE = "lvl0:otros"
FALLBACK_L2_CODE = "lvl1:otros/general"

_PRICE_FILTER = "currentPrice.priceValue > 0"
# Algolia's default of 100 omitted small departments from both discovery lists.
_FACET_LIMIT = 1000
_FACETS_QUERY: dict[str, Any] = {
    "query": "",
    "hitsPerPage": 0,
    "maxValuesPerFacet": _FACET_LIMIT,
    "numericFilters": [_PRICE_FILTER],
    "facets": [
        "hierarchicalCategories.lvl0",
        "hierarchicalCategories.lvl1",
        "categoryIDs",
    ],
}
_KILO_SCALES = frozenset({"kg", "kilo", "kilogramo"})
_LITRE_SCALES = frozenset({"l", "litro"})
_UNIT_SCALES = frozenset({"ud", "unidad", "lavado"})
_HUNDRED_GRAM_SCALES = frozenset({"100 g", "100g", "100 gr"})
_HUNDRED_ML_SCALES = frozenset({"100 ml", "100ml"})
_SECOND_UNIT_RE = re.compile(r"\b2[ªa]\.? ?(?:ud|unidad)", re.IGNORECASE)
_FIRST_UNIT_RE = re.compile(r"1[ªa]\.? ?unidad a (\d+,\d{2}) ?€", re.IGNORECASE)
_BRAND_PREFIX = "Marcas >"
#: Toilet and kitchen paper is counted by the roll; Aldi gives its sheets (`3 x 80`).
_PAPER_ROLLS = re.compile(
    r"\bpapel\s+(?:higi[ée]nico(?!\s+h[úu]medo)|(?:de\s+)?cocina)\b", re.IGNORECASE
)
MAX_ROLLS = 48


def parse_aldi_categories(payload: Mapping[str, Any]) -> list[CategoryObservation]:
    """Build the L1/L2 tree from the Algolia facet counts of one facets query.

    `hierarchicalCategories.lvl0` lists the roots and `hierarchicalCategories.lvl1` lists
    `"Parent > Child"` leaves. A synthetic `Otros`/`General` pair is always added so a product
    or weekly offer without a known category still has somewhere to go.
    """
    facets = payload.get("facets")
    facets = facets if isinstance(facets, Mapping) else {}
    level_zero = _facet_names(facets.get("hierarchicalCategories.lvl0"))
    level_one = _facet_names(facets.get("hierarchicalCategories.lvl1"))

    roots: list[str] = []
    pairs: list[tuple[str, str]] = []
    for name in level_zero:
        if name not in roots:
            roots.append(name)
    for value in level_one:
        parent, child = _split_lvl1(value)
        if parent is None:
            if value not in roots:
                roots.append(value)
            continue
        if parent not in roots:
            roots.append(parent)
        pairs.append((parent, child))

    out: list[CategoryObservation] = []
    seen: set[str] = set()

    def _add(code: str, name: str, parent_code: str | None) -> None:
        if code in seen:
            return
        seen.add(code)
        out.append(CategoryObservation(code=code, name=name, parent_code=parent_code))

    for name in roots:
        _add(f"lvl0:{_slug(name)}", name, None)
    for parent, child in pairs:
        _add(f"lvl1:{_slug(parent)}/{_slug(child)}", child, f"lvl0:{_slug(parent)}")
    _add(FALLBACK_L1_CODE, "Otros", None)
    _add(FALLBACK_L2_CODE, "General", FALLBACK_L1_CODE)
    return out


def parse_aldi_products(
    payload: Mapping[str, Any],
    *,
    default_category_code: str = FALLBACK_L2_CODE,
    valid_category_codes: set[str] | None = None,
) -> list[ProductObservation]:
    """Parse the `hits` of one Algolia page, dropping unpriced or unavailable entries."""
    hits = payload.get("hits")
    if not isinstance(hits, list):
        return []
    products: list[ProductObservation] = []
    for raw in hits:
        if not isinstance(raw, Mapping):
            continue
        observation = parse_aldi_product(
            raw,
            default_category_code=default_category_code,
            valid_category_codes=valid_category_codes,
        )
        if observation is not None:
            products.append(observation)
    return products


def parse_aldi_product(
    raw: Mapping[str, Any],
    *,
    default_category_code: str = FALLBACK_L2_CODE,
    valid_category_codes: set[str] | None = None,
) -> ProductObservation | None:
    """Turn one Algolia hit (or weekly-offer entry) into a `ProductObservation`."""
    if raw.get("isRecall") is True or raw.get("isAvailable") is False:
        return None
    sku = str(raw.get("objectID") or "").strip()
    name_raw = str(raw.get("name") or "").strip()
    current_price = raw.get("currentPrice")
    if not sku or not name_raw or not isinstance(current_price, Mapping):
        return None
    price = _decimal(current_price.get("priceValue"), PRICE_STEP)
    if price is None or price <= 0:
        return None
    # `priceValue` and `basePrice` belong together; with «2ª ud al -50%» both quote the second
    # unit, so a single pack is sold at the first unit's price.
    listed = price
    first_unit = _first_unit_price(current_price)
    second_unit = first_unit is not None and first_unit > price
    if first_unit is not None and second_unit:
        price = first_unit
    promotion_prices = raw.get("promotionPrices")
    if not isinstance(promotion_prices, list):
        promotion_prices = []
    strike = _strike_price(current_price)
    on_offer = second_unit or bool(promotion_prices) or (strike is not None and strike > price)
    valid_from, valid_until = (
        _offer_window(current_price, promotion_prices) if on_offer else (None, None)
    )
    regular_price = strike if strike is not None and strike > price else None
    offers: tuple[OfferObservation, ...] = ()
    if second_unit:
        offers = _second_unit_offer(current_price, price, listed, valid_from, valid_until)
    # A special sold at its only price, for a month at most and with no price after it, is
    # on the shelf just while its offer lasts.
    temporary = (
        valid_until is not None
        and regular_price is None
        and not second_unit
        and _is_special(current_price, promotion_prices)
    )

    brand_raw = str(raw.get("brandName") or "").replace("®", "").replace("™", "").strip()
    if brand_raw and brand_raw.casefold() not in name_raw.casefold():
        name = f"{name_raw} {brand_raw}"
    else:
        name = name_raw

    category_code = _resolve_category_code(raw, default_category_code, valid_category_codes)

    sales_unit = str(raw.get("salesUnit") or "").strip() or None
    ppu, scale_unit = _base_price(current_price.get("basePrice"))
    base_quantity, base_unit, pack_count = parse_dia_size(sales_unit or name_raw)
    packaging = None
    if (
        sku == "420500"
        and name == "Infusión menta poleo WESTMINSTER"
        and sales_unit == "pack de 25x2.25 g"
    ):
        # Preserve the exact label for the secondary mass. Rounding each bag
        # to 2.3 g before multiplying would overstate the box by 1.25 g.
        packaging = sales_unit
        base_quantity, base_unit, pack_count = Decimal(25), "ud", 1
        ppu = None
    if base_quantity is None and scale_unit is None:
        checked = _checked_bare_pack(sku, name, sales_unit, listed, current_price.get("basePrice"))
        if checked is not None:
            base_quantity, base_unit, pack_count = checked
    if _PAPER_ROLLS.search(name):
        rolls = _rolls_in_metered_pack(sales_unit, raw.get("shortDescription"))
        if rolls is not None:
            base_quantity, base_unit, pack_count = rolls, "ud", 1
            ppu = None  # The printed rate is per metre, not per roll.
    # One purchase at a shared price. A piece count or rate for just one
    # alternative cannot describe the whole assortment.
    description = raw.get("shortDescription")
    if _different_box_counts(sales_unit, description) or _verified_assortment(
        sku, name, sales_unit, description
    ):
        base_quantity, base_unit, pack_count = Decimal(1), "ud", 1
        ppu = None
    if base_quantity is None and ppu is not None and ppu > 0 and scale_unit is not None:
        inferred_qty = (listed / ppu).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        if inferred_qty > 0:
            base_quantity, base_unit = inferred_qty, scale_unit
    if base_quantity is None or base_unit is None or base_quantity <= 0:
        base_quantity, base_unit = None, None
    elif base_unit == "ud" and base_quantity * pack_count > MAX_ROLLS and _PAPER_ROLLS.search(name):
        base_quantity, base_unit, pack_count = None, None, 1
    if price != listed:
        ppu = None
    if ppu is None and base_quantity is not None and base_unit is not None:
        total = base_quantity * pack_count
        if total > 0:
            ppu = (price / total).quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP)

    slug = str(raw.get("productSlug") or "").strip()
    return ProductObservation(
        sku=sku,
        name=name,
        packaging=packaging,
        url=f"{BASE_WEB_URL}/productos/{slug}.html" if slug else None,
        category_code=category_code,
        base_quantity=base_quantity,
        base_unit=base_unit,
        pack_count=pack_count,
        price=price,
        price_per_unit=ppu,
        image_url=_primary_asset(raw.get("assets")),
        regular_price=regular_price,
        is_temporary=temporary,
        valid_from=valid_from,
        valid_until=valid_until,
        offers=offers,
    )


# A few Aldi labels carry a bare number and the base rate has no scale. Use
# only verified article/label pairs, and only while the published arithmetic
# still agrees. The four flavours under article 6013147 are counted bags.
_BARE_GRAMS = {
    "443403": ("Caprichos crujientes con pipas y pasas BISCOTTO", "200"),
    "601451800": ("Mini tostas EL HORNO", "350"),
    "828302": ("Strudel de cereza FLETE", "500"),
    "896805": ("Hamburguesa vegana ecológica con champiñones GUTBIO", "140"),
}
_TEA_BAGS = {
    "601314701": "Infusión de jengibre con limón WESTMINSTER",
    "601314702": "Infusión de jengibre con cúrcuma WESTMINSTER",
    "601314703": "Infusión de jengibre con naranja WESTMINSTER",
    "601314704": "Infusión de jengibre 100% WESTMINSTER",
}


def _checked_bare_pack(
    sku: str, name: str, label: str | None, listed: Decimal, rates: object
) -> tuple[Decimal, str, int] | None:
    if not isinstance(rates, list) or len(rates) != 1 or not isinstance(rates[0], Mapping):
        return None
    rate = rates[0]
    if rate.get("basePriceScale") or rate.get("basePriceAdditionalInformation"):
        return None
    if label == "25" and _TEA_BAGS.get(sku) == name:
        quantity, unit, count = Decimal(1), "ud", 25
    elif label and _BARE_GRAMS.get(sku) == (name, label):
        quantity, unit, count = Decimal(label) / 1000, "kg", 1
    else:
        return None
    expected = (listed / (quantity * count)).quantize(PRICE_STEP, rounding=ROUND_HALF_UP)
    if expected <= 0 or _decimal(rate.get("basePriceValue"), PER_UNIT_STEP) != expected:
        return None
    return quantity, unit, count


def _rolls_in_metered_pack(label: str | None, description: object) -> Decimal | None:
    """Only take a standalone count of rolls for a pack sold by total length."""
    if not isinstance(description, str) or not re.fullmatch(
        r"pack de [1-9]\d*(?:[,.]\d+)? metros", (label or "").casefold()
    ):
        return None
    text = description.casefold()
    if len(re.findall(r"\brollos?\b", text)) != 1:
        return None
    count = re.search(r"(?m)^[ \t]*([1-9]\d?) rollos?\.?[ \t\r]*$", text)
    return Decimal(count[1]) if count and int(count[1]) <= MAX_ROLLS else None


# Exact labels and identifying text from the same sale. Slashes alone can
# also denote fractions or dimensions, so do not generalize to other packs.
_ASSORTMENTS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "602034000": (
        "Cepillo para fregadero/ recambio de esponjas HOME CREATION",
        "pack de 1/3 unidades",
        ("Cepillo con depósito para jabón integrado según modelo.",),
    ),
    "601295100": (
        "Cajas de almacenaje HOME CREATION",
        "pack de 2 / 3 / 4 unidades",
        ("Pack de 2:", "Pack de 3:", "Pack de 4:"),
    ),
    "601610100": (
        "Puzle infantil RAVENSBURGER",
        "pack de 2/3/4 unidades",
        ("Pack de 2.", "Pack de 3.", "Pack de 4."),
    ),
    "600738700": (
        "Bandejas de clasificación / Herramientas minimundo TOYLINO",
        "1/6/7 unidades unidad / set",
        ("Bandeja redonda.", "incluye 6 piezas.", "incluye 7 piezas."),
    ),
    "601623400": (
        "Juguete arcoíris TOYLINO",
        "8/12/20/30/73  unidad / pack",
        tuple(f"contiene {n} piezas" for n in (8, 12, 20, 30, 73)),
    ),
}


def _verified_assortment(sku: str, name: str, label: str | None, description: object) -> bool:
    rule = _ASSORTMENTS.get(sku)
    if not rule or (name, label) != rule[:2] or not isinstance(description, str):
        return False
    return all(fragment in description for fragment in rule[2])


def _different_box_counts(label: str | None, description: object) -> bool:
    if not isinstance(description, str):
        return False
    match = re.fullmatch(
        r"pack de ([1-9]\d{0,3})\s*/\s*([1-9]\d{0,3}) (?:cápsulas|comprimidos)",
        (label or "").casefold(),
    )
    if not match or match[1] == match[2]:
        return False
    counts = re.findall(
        r"(?m)^[^\n:]+:\s*(\d+) (?:cápsulas|comprimidos)\s*$", description.casefold()
    )
    return set(counts) == set(match.groups())


def _strike_price(current_price: Mapping[str, Any]) -> Decimal | None:
    strike = current_price.get("strikePrice")
    if isinstance(strike, Mapping):
        return _decimal(strike.get("strikePriceValue"), PRICE_STEP)
    return None


def _offer_window(
    current_price: Mapping[str, Any], promotion_prices: list[Any]
) -> tuple[str | None, str | None]:
    """The first and last day of the price on offer, in Madrid; no last day when it lasts.

    `validFrom`/`validUntil` are epoch seconds. A next week at the same price in
    `promotionPrices` carries the offer on, and a price valid past `PERMANENT_YEAR` is a
    regular one.
    """
    start = _epoch(current_price.get("validFrom"))
    end = _epoch(current_price.get("validUntil"))
    first = _local_day(start)
    if end is None:
        return first, None
    value = current_price.get("priceValue")
    periods = sorted(
        (
            (_epoch(entry.get("validFrom")), _epoch(entry.get("validUntil")))
            for entry in promotion_prices
            if isinstance(entry, Mapping) and entry.get("priceValue") == value
        ),
        key=lambda period: period[0] or 0,
    )
    for begins, ends in periods:
        if begins is not None and ends is not None and begins <= end + 1 < ends + 1:
            end = max(end, ends)
    last = datetime.fromtimestamp(end, MADRID).date()
    if last.year >= PERMANENT_YEAR:
        return first, None
    return first, last.isoformat()


def _is_special(current_price: Mapping[str, Any], promotion_prices: list[Any]) -> bool:
    """Whether the price runs a month at most and no later period sells the product on."""
    start = _epoch(current_price.get("validFrom"))
    end = _epoch(current_price.get("validUntil"))
    if start is None or end is None:
        return False
    for entry in promotion_prices:
        if not isinstance(entry, Mapping):
            continue
        begins = _epoch(entry.get("validFrom"))
        ends = _epoch(entry.get("validUntil"))
        if begins is not None and ends is not None and ends > end:
            if entry.get("priceValue") != current_price.get("priceValue"):
                return False
            end = max(end, ends)
    return end - start <= SPECIAL_MAX_SECONDS


def _second_unit_offer(
    current_price: Mapping[str, Any],
    price: Decimal,
    listed: Decimal,
    valid_from: str | None,
    valid_until: str | None,
) -> tuple[OfferObservation, ...]:
    """The «2ª ud al -50%» an Aldi price quotes, on the first unit's price."""
    labels = current_price.get("priceTagLabels")
    label = str(labels.get("promoText1") or "") if isinstance(labels, Mapping) else ""
    offer = multibuy_offer(
        label, price, source="web", valid_from=valid_from, valid_until=valid_until
    )
    if offer is None and price > 0:
        percent = ((price - listed) / price * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        offer = OfferObservation(
            kind="second_unit",
            source="web",
            percent=percent,
            valid_from=valid_from,
            valid_until=valid_until,
            label=label or None,
        )
    return (offer,) if offer is not None else ()


def _epoch(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return int(value)


def _local_day(value: int | None) -> str | None:
    return datetime.fromtimestamp(value, MADRID).date().isoformat() if value else None


class AldiAdapter:
    """Crawls the Aldi peninsula catalog through its public Algolia index and offers API."""

    chain_code = "aldi"
    zone_kind = "chain"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        delay: float = 0.2,
        hits_per_page: int = HITS_PER_PAGE,
        include_offers: bool = True,
    ) -> None:
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=30.0,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; SmartBasket/0.1)",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "x-algolia-application-id": ALGOLIA_APP_ID,
                "x-algolia-api-key": ALGOLIA_API_KEY,
            },
        )
        self._delay = delay
        self._hits_per_page = hits_per_page
        self._include_offers = include_offers
        self._requests = 0

    def close(self) -> None:
        if self._owns_client:
            with contextlib.suppress(Exception):
                self._client.close()

    def _pause(self) -> None:
        if self._requests and self._delay:
            time.sleep(self._delay)
        self._requests += 1

    def crawl(self, zone_code: str, *, max_categories: int | None = None) -> Iterator[Observation]:
        """Yield the facets, the category tree, every leaf listing and, in full runs, the offers.

        `zone_code` is accepted for the `ChainAdapter` contract but ignored: the index is the
        peninsula catalog, so every zone sees the same assortment.
        """
        self._pause()
        try:
            facets_resp = self._client.post(ALGOLIA_QUERY_URL, json=_FACETS_QUERY)
        except httpx.HTTPError as exc:
            yield CrawlError(url=ALGOLIA_QUERY_URL, error=str(exc))
            return
        yield RawResponse(ALGOLIA_QUERY_URL, facets_resp.status_code, facets_resp.content)
        if facets_resp.status_code != 200:
            yield CrawlError(url=ALGOLIA_QUERY_URL, error=f"HTTP {facets_resp.status_code}")
            return
        facets_payload = _json(facets_resp.content)
        if facets_payload is None:
            yield CrawlError(url=ALGOLIA_QUERY_URL, error="invalid JSON")
            return

        categories = parse_aldi_categories(facets_payload)
        yield from categories
        valid_codes = {c.code for c in categories if c.parent_code is not None}

        listings = _lvl1_listings(facets_payload)
        if max_categories is not None:
            listings = listings[:max_categories]

        seen_skus: set[str] = set()
        observed: dict[str, set[str]] = {key: set() for key in _FACETS_QUERY["facets"]}
        for lvl1_value, category_code in listings:
            yield from self._crawl_listing(
                filter_value=f"hierarchicalCategories.lvl1:{lvl1_value}",
                category_label=lvl1_value,
                default_category_code=category_code,
                valid_category_codes=valid_codes,
                seen_skus=seen_skus,
                observed=observed,
            )

        if max_categories is None:
            yield from self._crawl_orphan_categories(
                facets_payload, valid_codes, seen_skus, observed
            )
            yield from _facet_errors(facets_payload, observed)
            if self._include_offers:
                yield from self._crawl_offers(valid_codes, seen_skus)

    def _crawl_listing(
        self,
        *,
        filter_value: str,
        category_label: str,
        default_category_code: str,
        valid_category_codes: set[str],
        seen_skus: set[str],
        observed: dict[str, set[str]],
    ) -> Iterator[Observation]:
        page = 0
        while True:
            archive_url = f"{ALGOLIA_QUERY_URL}?category={_slug(category_label)}&page={page}"
            self._pause()
            try:
                resp = self._client.post(
                    ALGOLIA_QUERY_URL,
                    json={
                        "query": "",
                        "page": page,
                        "hitsPerPage": self._hits_per_page,
                        "numericFilters": [_PRICE_FILTER],
                        "facetFilters": [[filter_value]],
                    },
                )
            except httpx.HTTPError as exc:
                yield CrawlError(url=archive_url, error=str(exc))
                return
            yield RawResponse(archive_url, resp.status_code, resp.content)
            if resp.status_code != 200:
                yield CrawlError(url=archive_url, error=f"HTTP {resp.status_code}")
                return
            payload = _json(resp.content)
            if payload is None:
                yield CrawlError(url=archive_url, error="invalid JSON")
                return
            hits = payload.get("hits")
            if isinstance(hits, list):
                _record_facets(hits, observed)
            for product in parse_aldi_products(
                payload,
                default_category_code=default_category_code,
                valid_category_codes=valid_category_codes,
            ):
                if product.sku not in seen_skus:
                    seen_skus.add(product.sku)
                    yield product
            page += 1
            if not isinstance(hits, list) or not hits or page >= _int(payload.get("nbPages"), 1):
                return

    def _crawl_orphan_categories(
        self,
        payload: Mapping[str, Any],
        valid_category_codes: set[str],
        seen_skus: set[str],
        observed: dict[str, set[str]],
    ) -> Iterator[Observation]:
        """Sweep the `categoryIDs` facets for products the L1 listings do not surface."""
        facets = payload.get("facets")
        category_ids = facets.get("categoryIDs") if isinstance(facets, Mapping) else None
        if not isinstance(category_ids, Mapping):
            return
        for raw_id in category_ids:
            category_id = str(raw_id).strip()
            if not category_id:
                continue
            yield from self._crawl_listing(
                filter_value=f"categoryIDs:{category_id}",
                category_label=category_id,
                default_category_code=FALLBACK_L2_CODE,
                valid_category_codes=valid_category_codes,
                seen_skus=seen_skus,
                observed=observed,
            )

    def _crawl_offers(
        self, valid_category_codes: set[str], seen_skus: set[str]
    ) -> Iterator[Observation]:
        """Merge the weekly offers; a broken offers API never fails an otherwise good crawl."""
        self._pause()
        try:
            resp = self._client.get(OFFERS_CURRENT_URL)
        except httpx.HTTPError:
            yield OfferError(url=OFFERS_CURRENT_URL, error="transport error")
            return
        if resp.status_code != 200:
            yield OfferError(url=OFFERS_CURRENT_URL, error=f"HTTP {resp.status_code}")
            return
        payload = _json(resp.content)
        if payload is None:
            yield OfferError(url=OFFERS_CURRENT_URL, error="invalid JSON object")
            return
        offers = payload.get("algoliaDataMap")
        if not isinstance(offers, Mapping):
            yield OfferError(url=OFFERS_CURRENT_URL, error="missing or invalid algoliaDataMap")
            return
        yield RawResponse(OFFERS_CURRENT_URL, resp.status_code, resp.content)
        for object_id, raw in offers.items():
            if not isinstance(raw, Mapping):
                continue
            entry = dict(raw)
            if not str(entry.get("objectID") or "").strip():
                entry["objectID"] = str(object_id)
            product = parse_aldi_product(
                entry,
                default_category_code=FALLBACK_L2_CODE,
                valid_category_codes=valid_category_codes,
            )
            if product is None or product.sku in seen_skus:
                continue
            seen_skus.add(product.sku)
            yield product


def _record_facets(hits: list[Any], observed: dict[str, set[str]]) -> None:
    """A hit found via its brand can reveal a leaf missing from the discovery query."""
    for hit in hits:
        if not isinstance(hit, Mapping):
            continue
        hierarchy = hit.get("hierarchicalCategories")
        for key, values in observed.items():
            if key == "categoryIDs":
                labels = hit.get(key)
            elif isinstance(hierarchy, Mapping):
                labels = hierarchy.get(key.rsplit(".", 1)[1])
            else:
                continue
            if isinstance(labels, list):
                values.update(str(v).strip() for v in labels if v is not None and str(v).strip())


def _facet_errors(
    payload: Mapping[str, Any], observed: dict[str, set[str]]
) -> Iterator[CrawlError]:
    """Keep the available products, but inhibit removals if discovery looks incomplete.

    Exhaustive counts need not include all labels. Comparing nbHits with unique accepted
    SKUs would also count unavailable products, duplicates and the separate weekly feed.
    """
    facets = payload.get("facets")
    for key, seen in observed.items():
        names = _facet_names(facets.get(key)) if isinstance(facets, Mapping) else []
        missing = seen.difference(names)
        if len(names) >= _FACET_LIMIT or missing:
            yield CrawlError(
                url=ALGOLIA_QUERY_URL,
                error=(
                    f"possible facet truncation: {key} returned {len(names)} values "
                    f"(limit {_FACET_LIMIT}), {len(missing)} more seen in listings"
                ),
            )


def _facet_names(value: object) -> list[str]:
    if not isinstance(value, Mapping):
        return []
    return [str(key).strip() for key in value if str(key).strip()]


def _lvl1_listings(payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Return each `(facet value, category code)` pair of the L2 leaves, in facet order."""
    facets = payload.get("facets")
    level_one = facets.get("hierarchicalCategories.lvl1") if isinstance(facets, Mapping) else None
    listings: list[tuple[str, str]] = []
    for value in _facet_names(level_one):
        parent, child = _split_lvl1(value)
        if parent is None:
            continue
        listings.append((value, f"lvl1:{_slug(parent)}/{_slug(child)}"))
    return listings


def _resolve_category_code(
    raw: Mapping[str, Any],
    default_category_code: str,
    valid_category_codes: set[str] | None,
) -> str:
    """Prefer the product's own L2, ignoring Aldi's synthetic `Marcas > ...` marketing branch."""
    hierarchical = raw.get("hierarchicalCategories")
    level_one = hierarchical.get("lvl1") if isinstance(hierarchical, Mapping) else None
    if not isinstance(level_one, list):
        return default_category_code
    chosen = _first_non_brand(level_one)
    if chosen is None:
        return default_category_code
    parent, child = _split_lvl1(chosen)
    if parent is None:
        return default_category_code
    code = f"lvl1:{_slug(parent)}/{_slug(child)}"
    if valid_category_codes is None or code in valid_category_codes:
        return code
    return default_category_code


def _first_non_brand(values: list[Any]) -> str | None:
    fallback: str | None = None
    for value in values:
        text = str(value).strip() if value is not None else ""
        if not text:
            continue
        if fallback is None:
            fallback = text
        if not text.startswith(_BRAND_PREFIX):
            return text
    return fallback


def _first_unit_price(current_price: Mapping[str, Any]) -> Decimal | None:
    """The price of one pack when the listed price is a second-unit offer, else None.

    Aldi prints `promoText1: "2ª ud al -50%"` and, in the base price notes, «1ª unidad a 2,99 €
    2ª unidad a 1,49 €»; the struck price is the first unit's too."""
    labels = current_price.get("priceTagLabels")
    label = str(labels.get("promoText1") or "") if isinstance(labels, Mapping) else ""
    notes = " ".join(
        str(entry.get("basePriceAdditionalInformation") or "")
        for entry in current_price.get("basePrice") or []
        if isinstance(entry, Mapping)
    )
    if not _SECOND_UNIT_RE.search(f"{label} {notes}"):
        return None
    first = _FIRST_UNIT_RE.search(notes)
    if first is not None:
        return _decimal(first.group(1).replace(",", "."), PRICE_STEP)
    strike = current_price.get("strikePrice")
    if isinstance(strike, Mapping):
        return _decimal(strike.get("strikePriceValue"), PRICE_STEP)
    return None


def _base_price(base_price: object) -> tuple[Decimal | None, str | None]:
    """Read Aldi's `basePrice` list into a per-unit price and the unit it is quoted in."""
    if not isinstance(base_price, list):
        return None, None
    for entry in base_price:
        if not isinstance(entry, Mapping):
            continue
        value = _decimal(entry.get("basePriceValue"), PER_UNIT_STEP)
        scale = str(entry.get("basePriceScale") or "").strip().lower()
        if scale in _KILO_SCALES:
            return value, "kg"
        if scale in _LITRE_SCALES:
            return value, "l"
        if scale in _UNIT_SCALES:
            return value, "ud"
        if scale in _HUNDRED_GRAM_SCALES:
            per_kilo = (value * 10).quantize(PER_UNIT_STEP) if value else None
            return per_kilo, "kg"
        if scale in _HUNDRED_ML_SCALES:
            per_litre = (value * 10).quantize(PER_UNIT_STEP) if value else None
            return per_litre, "l"
    return None, None


def _primary_asset(assets: object) -> str | None:
    if not isinstance(assets, list):
        return None
    fallback: str | None = None
    for asset in assets:
        if not isinstance(asset, Mapping):
            continue
        url = asset.get("url")
        if not isinstance(url, str) or not url.startswith("http"):
            continue
        if asset.get("type") == "primary":
            return url
        if fallback is None:
            fallback = url
    return fallback


def _split_lvl1(value: str) -> tuple[str | None, str]:
    """Split `"Parent > Child"`; a facet value without a child has no parent either."""
    parent, _, child = value.partition(" > ")
    parent, child = parent.strip(), child.strip()
    if not parent or not child:
        return None, value
    return parent, child


def _slug(value: str) -> str:
    text = unicodedata.normalize("NFKD", str(value))
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")
    return text or "sin-nombre"


def _int(value: object, default: int) -> int:
    if isinstance(value, str | int | float):
        try:
            return int(value)
        except TypeError, ValueError:
            return default
    return default


def _json(body: bytes) -> Mapping[str, Any] | None:
    try:
        data = json.loads(body)
    except TypeError, ValueError:
        return None
    return data if isinstance(data, Mapping) else None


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
