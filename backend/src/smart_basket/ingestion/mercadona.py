"""Mercadona adapter: the site's public JSON catalog API, no login needed (decision 0006).

The catalog is a category tree (level 1 and level 2 in one response) whose level 2 pages hold
the level 3 sections with the products. Prices are strings and sizes may come in g, ml or cl,
so both are normalized here.
"""

from collections.abc import Iterator, Mapping
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

import httpx

from smart_basket.ingestion.base import (
    BaseUnit,
    CategoryObservation,
    CrawlError,
    Observation,
    ProductObservation,
    RawResponse,
    SkippedProduct,
)
from smart_basket.ingestion.http import Fetcher, FetchError

API_URL = "https://tienda.mercadona.es/api"
QUANTITY_STEP = Decimal("0.0001")
PRICE_STEP = Decimal("0.01")
PER_UNIT_STEP = Decimal("0.0001")

# Divisor to reach the base unit of each size format. Unknown formats stay unnormalized.
SIZE_FACTORS: dict[str, tuple[Decimal, BaseUnit]] = {
    "g": (Decimal(1000), "kg"),
    "kg": (Decimal(1), "kg"),
    "ml": (Decimal(1000), "l"),
    "cl": (Decimal(100), "l"),
    "l": (Decimal(1), "l"),
    "ud": (Decimal(1), "ud"),
}


def normalize_size(size: object, size_format: str | None) -> tuple[Decimal | None, BaseUnit | None]:
    """Convert `unit_size` and `size_format` to (`base_quantity`, `base_unit`)."""
    quantity = _decimal(size, QUANTITY_STEP)
    if quantity is None or quantity == 0 or size_format is None:
        return (None, None)
    factor = SIZE_FACTORS.get(size_format.strip().lower())
    if factor is None:
        return (None, None)
    divisor, unit = factor
    return ((quantity / divisor).quantize(QUANTITY_STEP, rounding=ROUND_HALF_UP), unit)


def valid_image_url(value: object) -> str | None:
    """Keep only an absolute https photo URL; anything else stores null."""
    if isinstance(value, str) and value.startswith("https://"):
        return value
    return None


def parse_product(raw: Mapping[str, Any], category_code: str) -> ProductObservation | None:
    """Turn one API product into an observation, or None when it is unpublished or unusable."""
    return parse_product_or_reason(raw, category_code)[0]


def parse_product_or_reason(
    raw: Mapping[str, Any], category_code: str
) -> tuple[ProductObservation | None, str | None]:
    """Parse one product and, when it is skipped, say why.

    An unpublished product is skipped without a reason: it is not an error. A product missing
    its id, its name or a valid price is a parser error the crawl has to report.
    """
    if raw.get("published") is False:
        return (None, None)
    sku = raw.get("id")
    name = raw.get("display_name") or raw.get("name")
    instructions = raw.get("price_instructions") or {}
    price = _decimal(instructions.get("unit_price"), PRICE_STEP)
    if sku is None:
        return (None, "missing id")
    if not name:
        return (None, "missing name")
    if price is None:
        return (None, "missing or invalid price")
    base_quantity, base_unit = normalize_size(
        instructions.get("unit_size"), instructions.get("size_format")
    )
    pack_count = _pack_count(instructions)
    bulk_price = _decimal(instructions.get("bulk_price"), PER_UNIT_STEP)
    if price > 0 and bulk_price == 0:
        # A cent-rounded zero cannot establish a pack count. For explicitly counted
        # pieces the API also quotes the price to the nearest thousandth of a euro.
        bulk_price = None
        if (
            base_unit == "ud"
            and base_quantity is not None
            and base_quantity > 1
            and base_quantity == base_quantity.to_integral_value()
            and not instructions.get("is_pack")
            and instructions.get("reference_format") == "ud"
        ):
            each = price / base_quantity
            reference = _decimal(instructions.get("reference_price"), PER_UNIT_STEP)
            if (
                reference is not None
                and reference > 0
                and each.quantize(PRICE_STEP, rounding=ROUND_HALF_UP) == 0
                and each.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP) == reference
            ):
                bulk_price = each.quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP)
    if base_unit == "ud" and base_quantity == 1 and pack_count == 1 and bulk_price is not None:
        # A box of 40 bags arrives as one unit, with the bags in `total_units`. The unit price
        # tells them from the 375 sheets of a roll, which is sold as one.
        total = _total_units(instructions)
        if abs(price / total - bulk_price) <= PRICE_STEP:
            base_quantity = Decimal(total)
    announced_previous_price = _announced_previous_price(instructions, price)
    per_pack = base_quantity is not None and _size_is_per_pack(
        base_quantity, pack_count, price, bulk_price
    )
    drained = _drained_pricing(instructions, price, bulk_price, base_quantity, pack_count)
    if drained is not None:
        base_quantity, bulk_price = drained
        base_unit = "kg"
    elif base_quantity is not None and per_pack:
        # `unit_size` is the whole pack (6 x 125 g arrives as 0.75 kg), while `base_quantity`
        # is the size of one item. A lone `pack_size` cannot establish a drained weight.
        base_quantity = (base_quantity / pack_count).quantize(QUANTITY_STEP, rounding=ROUND_HALF_UP)
    observation = ProductObservation(
        sku=str(sku),
        name=str(name),
        packaging=raw.get("packaging"),
        url=raw.get("share_url"),
        category_code=category_code,
        base_quantity=base_quantity,
        base_unit=base_unit,
        pack_count=pack_count,
        price=price,
        price_per_unit=bulk_price,
        image_url=valid_image_url(raw.get("thumbnail")),
        announced_previous_price=announced_previous_price,
    )
    return (observation, None)


def parse_tree(payload: Mapping[str, Any]) -> Iterator[CategoryObservation]:
    """Yield level 1 and level 2 categories from the tree response."""
    for top in payload.get("results") or []:
        top_code = top.get("id")
        if top_code is None or not top.get("name"):
            continue
        top_code = str(top_code)
        yield CategoryObservation(code=top_code, name=str(top["name"]), parent_code=None)
        for child in top.get("categories") or []:
            code = child.get("id")
            if code is None or not child.get("name"):
                continue
            yield CategoryObservation(code=str(code), name=str(child["name"]), parent_code=top_code)


def parse_section(
    payload: Mapping[str, Any], parent_code: str, *, page_url: str | None = None
) -> Iterator[CategoryObservation | ProductObservation | CrawlError]:
    """Yield the level 3 sections of a level 2 page and their products.

    With `page_url`, products the parser has to drop are reported as `SkippedProduct` so the run
    records them without becoming partial unless there are too many; unpublished products are
    skipped silently.
    """
    for section in _sections(payload):
        code = str(section["id"])
        yield CategoryObservation(code=code, name=str(section["name"]), parent_code=parent_code)
        for raw in _products(section):
            product, reason = parse_product_or_reason(raw, code)
            if product is not None:
                yield product
            elif reason is not None and page_url is not None:
                sku = raw.get("id") if isinstance(raw, Mapping) else None
                yield SkippedProduct(
                    url=page_url,
                    error=f"product {sku if sku is not None else '?'} skipped: {reason}",
                )


def iter_raw_products(payload: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    """Yield every product object of a level 2 page, whether it parses or not.

    The backfill reads archived responses with it: a product kept from an earlier run may lack a
    price in this response and still carry the photo.
    """
    for section in _sections(payload):
        for raw in _products(section):
            if isinstance(raw, Mapping):
                yield raw


def iter_product_images(payload: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """Yield (`sku`, `photo url`) of the products of a level 2 page that have a usable thumbnail."""
    for raw in iter_raw_products(payload):
        sku = raw.get("id")
        image = valid_image_url(raw.get("thumbnail"))
        if sku is not None and image is not None:
            yield (str(sku), image)


def _sections(payload: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    for section in payload.get("categories") or []:
        if section.get("id") is not None and section.get("name"):
            yield section


def _products(section: Mapping[str, Any]) -> Iterator[Any]:
    yield from section.get("products") or []


class MercadonaAdapter:
    """Crawls the Mercadona catalog for one warehouse (zone) at a time."""

    chain_code = "mercadona"

    def __init__(self, *, delay: float = 1.5, fetcher: Fetcher | None = None) -> None:
        self._fetcher = fetcher or Fetcher(delay=delay)
        self._owns_fetcher = fetcher is None

    def close(self) -> None:
        if self._owns_fetcher:
            self._fetcher.close()

    def crawl(self, zone_code: str, *, max_categories: int | None = None) -> Iterator[Observation]:
        tree_url = _url("/categories/", zone_code)
        response = self._fetcher.get(tree_url)
        yield RawResponse(tree_url, response.status_code, response.content)

        level_two: list[CategoryObservation] = []
        for category in parse_tree(_json(response, tree_url)):
            yield category
            if category.parent_code is not None:
                level_two.append(category)
        if max_categories is not None:
            level_two = level_two[:max_categories]

        for category in level_two:
            url = _url(f"/categories/{category.code}/", zone_code)
            try:
                response = self._fetcher.get(url)
            except FetchError as exc:
                yield CrawlError(url=url, error=exc.error)
                continue
            yield RawResponse(url, response.status_code, response.content)
            try:
                payload = _json(response, url)
                yield from parse_section(payload, parent_code=category.code, page_url=url)
            except FetchError as exc:
                yield CrawlError(url=url, error=exc.error)
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                yield CrawlError(url=url, error=f"malformed category: {exc}")


def _url(path: str, warehouse: str) -> str:
    return f"{API_URL}{path}?lang=es&wh={warehouse}"


def _json(response: httpx.Response, url: str) -> Mapping[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise FetchError(url, f"invalid JSON: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise FetchError(url, "expected a JSON object")
    return payload


def _decimal(value: object, step: Decimal) -> Decimal | None:
    if value is None:
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation, ValueError:
        return None
    if not number.is_finite() or number < 0:
        return None
    return number.quantize(step, rounding=ROUND_HALF_UP)


def _drained_pricing(
    instructions: Mapping[str, Any],
    price: Decimal,
    bulk_price: Decimal | None,
    net: Decimal | None,
    count: int,
) -> tuple[Decimal, Decimal] | None:
    """Return kilograms per item and the drained rate for a corroborated fixed pack."""
    if (
        not instructions.get("drained_weight")
        or instructions.get("size_format") != "kg"
        or instructions.get("reference_format") != "kg"
        or instructions.get("approx_size")
        or price <= 0
        or not bulk_price
    ):
        return None
    drained = _decimal(instructions["drained_weight"], QUANTITY_STEP)
    if not drained or drained != Decimal(str(instructions["drained_weight"])):
        return None
    # bulk_price uses the entire net pack, except on fixed frozen goods that
    # declare only the unglazed weight. There both rates must use that weight.
    if net is None:
        if (
            instructions.get("unit_size") is not None
            or instructions.get("approx_size") is not False
        ):
            return None
    elif drained >= net:
        return None
    if (price / (net or drained)).quantize(PRICE_STEP, rounding=ROUND_HALF_UP) != bulk_price:
        return None
    # Mercadona rounds the reference rate *up* to a thousandth (1.65 / 0.36 = 4.584).
    rate = price / drained
    reference = _decimal(instructions.get("reference_price"), PER_UNIT_STEP)
    if rate.quantize(Decimal("0.001"), rounding=ROUND_CEILING) != reference:
        return None
    if instructions.get("is_pack"):
        each = _decimal(instructions.get("pack_size"), QUANTITY_STEP)
        if (
            count <= 1
            or instructions.get("total_units") != count
            or each is None
            or each != Decimal(str(instructions["pack_size"]))
            or each * count != drained
        ):
            return None
    else:
        if instructions.get("total_units") not in (None, 1) or instructions.get("pack_size"):
            return None
        each = drained
    return each, rate.quantize(PER_UNIT_STEP, rounding=ROUND_HALF_UP)


def _announced_previous_price(instructions: Mapping[str, Any], price: Decimal) -> Decimal | None:
    """The previous price Mercadona announces on a cut, only when it is really above the price."""
    if instructions.get("price_decreased") is not True:
        return None
    previous = _decimal(instructions.get("previous_unit_price"), PRICE_STEP)
    if previous is None or previous <= price:
        return None
    return previous


def _size_is_per_pack(
    size: Decimal, pack_count: int, price: Decimal, bulk_price: Decimal | None
) -> bool:
    """Whether the size of a pack covers the whole pack rather than one of its items.

    Mercadona sends the whole pack (408 of 433 packs on 2026-12-01, none per item). When the
    price per kilo or litre says otherwise, its implied total (`price / bulk_price`) decides.
    """
    if pack_count <= 1:
        return False
    if bulk_price is None or bulk_price <= 0:
        return True
    total = price / bulk_price
    return abs(size - total) <= abs(size * pack_count - total)


def _pack_count(instructions: Mapping[str, Any]) -> int:
    return _total_units(instructions) if instructions.get("is_pack") else 1


def _total_units(instructions: Mapping[str, Any]) -> int:
    try:
        total = int(instructions.get("total_units"))
    except TypeError, ValueError:
        return 1
    return max(total, 1)
