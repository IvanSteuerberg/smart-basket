"""Covering a line's quantity with a store's packs (decision 0010, details in decision 0013).

Use all four decimal places of catalog quantities and integer cents for prices.
Rounding each pack to whole grams before comparing it with the requested total
can turn two 850.4 g packs into a purchase of three.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from fractions import Fraction

from smart_basket.optimizer.models import (
    UNIT_TO_BASE,
    BaseUnit,
    CoverRule,
    Line,
    OptimizerConfig,
    PackPurchase,
    Product,
    Store,
    Unit,
)
from smart_basket.optimizer.pricing import PricedLine, PricingContext, candidate_promotions
from smart_basket.optimizer.pricing import best_price as price_with

QUANTITY_SCALE = Decimal(10_000)
COMPARABLE_STEP = Decimal("0.0001")


@dataclass(frozen=True, slots=True)
class LineOption:
    """The best way to buy one line in one store."""

    store_id: int
    rule: CoverRule
    base_unit: BaseUnit
    quantity_requested: Decimal | None
    quantity_bought: Decimal
    cost: Decimal
    comparable_cost: Decimal
    packs: tuple[PackPurchase, ...]


def _scaled_quantity(q: Decimal) -> int:
    return max(1, int((q * QUANTITY_SCALE).to_integral_value(rounding=ROUND_HALF_UP)))


def _ceil_div(a: int, b: int) -> int:
    return -(-a // b)


def _cents(value: Decimal) -> int:
    return int((value * 100).to_integral_value(rounding=ROUND_HALF_UP))


@dataclass(frozen=True, slots=True)
class _PackCap:
    """At most `packs` packs for the line, unless every pack is a piece of `piece` or less."""

    packs: int
    piece: int


class _Priced:
    """Lazily priced pack counts of one product in one store."""

    __slots__ = ("_cache", "_promos", "product", "size")

    def __init__(self, product: Product, store: Store, ctx: PricingContext) -> None:
        self.product = product
        self.size = _scaled_quantity(product.net_quantity)
        self._promos = candidate_promotions(store, product, ctx)
        self._cache: dict[int, tuple[int, PricedLine]] = {}

    def cost(self, units: int) -> int:
        return self.priced(units)[0]

    def priced(self, units: int) -> tuple[int, PricedLine]:
        hit = self._cache.get(units)
        if hit is None:
            line = price_with(self.product, units, self._promos)
            hit = self._cache[units] = (_cents(line.cost), line)
        return hit


def eligible_products(line: Line, store: Store) -> tuple[BaseUnit | None, list[Product]]:
    """Products of the store that can satisfy the line, and the base unit they share."""
    prefs = line.preferences
    products = [
        p
        for p in store.products
        if p.canonical_id == line.canonical_id
        and (prefs.brand_id is None or p.brand_id == prefs.brand_id)
        and (prefs.private_label_ok or not p.is_private_label)
        and (prefs.pack_quantity is None or p.net_quantity == prefs.pack_quantity)
    ]
    if not products:
        return None, []
    line_base = UNIT_TO_BASE[line.unit][0]
    units_present = {p.base_unit for p in products}
    weighed = units_present - {BaseUnit.UD}
    if line.unit is Unit.UD and line.default_quantity is not None and weighed:
        # Units of a product sold by weight or volume: the packs that state it are compared
        # with each other. A pack sized only by count cannot be, so it does not take the line.
        base = min(weighed, key=lambda u: u.value)
    elif line_base in units_present:
        base = line_base
    elif line.unit is Unit.UD:
        base = min(units_present, key=lambda u: u.value)
    else:
        return None, []
    return base, sorted((p for p in products if p.base_unit == base), key=lambda p: p.product_id)


def cover_line(
    line: Line, store: Store, ctx: PricingContext, config: OptimizerConfig
) -> LineOption | None:
    """Best purchase of `line` in `store`, or None if the store has no eligible product.

    A purchase with a near product is compared as if it cost `near_penalty` more.
    """
    option = _best_purchase(line, store, ctx, config)
    if option is None:
        return None
    near = {product.product_id for product in store.products if product.near}
    if near.isdisjoint(pack.product_id for pack in option.packs):
        return option
    return replace(option, comparable_cost=option.comparable_cost + config.near_penalty)


def _best_purchase(
    line: Line, store: Store, ctx: PricingContext, config: OptimizerConfig
) -> LineOption | None:
    base, products = eligible_products(line, store)
    if base is None:
        return None
    priced = [_Priced(p, store, ctx) for p in products]
    line_base, factor = UNIT_TO_BASE[line.unit]
    if line.retail_packs and line.unit is Unit.UD:
        return _pack_count(line, store, base, priced)

    cap = None
    if line_base is base is BaseUnit.UD and line.pack_units is not None:
        requested = line.quantity * line.pack_units
        packs = int(line.quantity.to_integral_value(rounding=ROUND_CEILING))
        cap = _PackCap(packs=packs, piece=_scaled_quantity(line.pack_units) // 2)
    elif line_base is base:
        requested = line.quantity * factor
    elif line.default_quantity is not None:  # units of a product sold by weight or volume
        requested = line.quantity * line.default_quantity
        if line.default_is_pack or line.one_pack_each:
            # The usual quantity is a guessed pack: a unit asked is one pack, never two. Two
            # packs that together stay within it are loose pieces, which still add up.
            cap = _PackCap(
                packs=int(line.quantity.to_integral_value(rounding=ROUND_CEILING)),
                piece=0 if line.one_pack_each else _scaled_quantity(line.default_quantity) // 2,
            )

    else:
        return _pack_count(line, store, base, priced)

    if line.preferences.exact:
        return _exact(store, base, requested, priced)
    return _cover(store, base, requested, priced, config, cap, family=cap is not None) or _fallback(
        store, base, requested, priced, cap
    )


# Rules ----------------------------------------------------------------------


def _option(
    store: Store,
    rule: CoverRule,
    base: BaseUnit,
    requested: Decimal | None,
    chosen: list[tuple[_Priced, int]],
    comparable: Decimal | None = None,
) -> LineOption:
    packs = []
    for item, units in sorted(chosen, key=lambda c: c[0].product.product_id):
        _, line = item.priced(units)
        packs.append(
            PackPurchase(
                product_id=item.product.product_id,
                packs=units,
                quantity=item.product.net_quantity * units,
                cost=line.cost,
                promotion_id=line.promotion.promotion_id if line.promotion else None,
                promotion_kind=line.promotion.kind if line.promotion else None,
            )
        )
    cost = sum((p.cost for p in packs), Decimal("0.00"))
    return LineOption(
        store_id=store.store_id,
        rule=rule,
        base_unit=base,
        quantity_requested=requested,
        quantity_bought=sum((p.quantity for p in packs), Decimal(0)),
        cost=cost,
        comparable_cost=(cost if comparable is None else comparable).quantize(COMPARABLE_STEP),
        packs=tuple(packs),
    )


def _cheapest_single(
    priced: list[_Priced], units_for: dict[int, int], target: int | None
) -> tuple[_Priced, int]:
    """Lowest cost; ties to the least excess over `target`, then the lowest product id."""

    def key(item: _Priced) -> tuple[int, int, int]:
        units = units_for[item.product.product_id]
        excess = units * item.size - target if target is not None else 0
        return (item.cost(units), excess, item.product.product_id)

    best = min(priced, key=key)
    return best, units_for[best.product.product_id]


def _pack_count(line: Line, store: Store, base: BaseUnit, priced: list[_Priced]) -> LineOption:
    units = int(line.quantity.to_integral_value(rounding=ROUND_CEILING))
    best, n = _cheapest_single(priced, {p.product.product_id: units for p in priced}, None)
    return _option(store, CoverRule.PACK_COUNT, base, None, [(best, n)])


def _exact(store: Store, base: BaseUnit, requested: Decimal, priced: list[_Priced]) -> LineOption:
    # A request in g or ml can be finer than the catalog. Never round it down to a pack.
    target = int((requested * QUANTITY_SCALE).to_integral_value(rounding=ROUND_CEILING))
    units = {p.product.product_id: max(1, _ceil_div(target, p.size)) for p in priced}
    best, n = _cheapest_single(priced, units, target)
    return _option(store, CoverRule.EXACT, base, requested, [(best, n)])


def _fallback(
    store: Store,
    base: BaseUnit,
    requested: Decimal,
    priced: list[_Priced],
    cap: _PackCap | None = None,
) -> LineOption:
    demand = requested * QUANTITY_SCALE
    target = int(demand.to_integral_value(rounding=ROUND_CEILING))
    units = {p.product.product_id: max(1, _ceil_div(target, p.size)) for p in priced}
    if cap is not None:
        # No pack of the store is near the usual size: the one nearest to it, then the cheapest.
        for item in priced:
            if item.size > cap.piece:
                pid = item.product.product_id
                units[pid] = min(units[pid], cap.packs)

        def nearest(item: _Priced) -> tuple[Decimal, int, int]:
            n = units[item.product.product_id]
            return (abs(n * item.size - demand), item.cost(n), item.product.product_id)

        best = min(priced, key=nearest)
        n = units[best.product.product_id]
        total = n * best.size
        if total < target:
            # The nearest pack falls short of the usual quantity: it is compared by its price
            # per base unit times that quantity, as a covered line is (decision 0013, point 1),
            # or a store with only a small pack would always look cheaper than one reaching it.
            comparable = best.cost(n) * demand / total / 100
            return _option(
                store,
                CoverRule.FALLBACK,
                base,
                requested,
                [(best, n)],
                comparable.quantize(COMPARABLE_STEP, rounding=ROUND_HALF_UP),
            )
    else:
        best, n = _cheapest_single(priced, units, target)
    return _option(store, CoverRule.FALLBACK, base, requested, [(best, n)])


def _combinations(
    priced: list[_Priced], lo: int, hi: int, max_distinct: int, cap: _PackCap | None = None
) -> Iterator[tuple[int, int, tuple[tuple[int, int], ...]]]:
    """(total, cost, ((index, units), ...)) for every mix within [lo, hi].

    `cap` limits the packs of the whole mix, except a mix made only of pieces; None leaves it
    to the band.
    """

    def walk(
        start: int,
        left: int,
        total: int,
        cost: int,
        chosen: tuple[tuple[int, int], ...],
        count: int,
        pieces_only: bool,
    ):
        for i in range(start, len(priced)):
            item = priced[i]
            most = (hi - total) // item.size
            still_pieces = pieces_only and (cap is None or item.size <= cap.piece)
            if cap is not None and not still_pieces:
                most = min(most, cap.packs - count)
            for units in range(1, most + 1):
                new_total = total + units * item.size
                new_cost = cost + item.cost(units)
                new_chosen = (*chosen, (i, units))
                if new_total >= lo:
                    yield new_total, new_cost, new_chosen
                if left > 1:
                    yield from walk(
                        i + 1,
                        left - 1,
                        new_total,
                        new_cost,
                        new_chosen,
                        count + units,
                        still_pieces,
                    )

    yield from walk(0, max_distinct, 0, 0, (), 0, True)


def _pairs(
    priced: list[_Priced], lo: int, hi: int, tie: Fraction
) -> Iterator[tuple[int, int, tuple[tuple[int, int], ...]]]:
    """Bound two-product mixes by the lowest unit price achieved with one product.

    A winner cannot exceed that price times the near-tie factor, even if a mix sets a
    better minimum later. At this ceiling the excess of a pack count is its actual cost
    minus the allowed cost for its quantity. Two counts can compete only if their excesses
    sum to zero or less. Calculate in integer cents scaled by the common denominator.
    """
    counts = []
    best_cost = best_total = 0
    for i, item in enumerate(priced):
        choices = []
        for n in range(1, hi // item.size + 1):
            total, cost = n * item.size, item.cost(n)
            choices.append((total, cost, n))
            if total >= lo:
                yield total, cost, ((i, n),)
                if not best_total or cost * best_total < best_cost * total:
                    best_cost, best_total = cost, total
        counts.append(choices)

    # Without a feasible single, both factors are zero and every pair is considered.
    numerator = best_cost * tie.numerator
    denominator = best_total * tie.denominator
    ranked = [
        sorted(
            (cost * denominator - total * numerator, total, cost, n) for total, cost, n in choices
        )
        for choices in counts
    ]
    for i, first in enumerate(ranked):
        for j in range(i + 1, len(ranked)):
            second = ranked[j]
            if not second:
                continue
            for excess, total, cost, n in first:
                if excess + second[0][0] > 0:
                    break
                for extra, amount, price, m in second:
                    if excess + extra > 0:
                        break
                    if lo <= total + amount <= hi:
                        yield total + amount, cost + price, ((i, n), (j, m))


def _family_if_cheaper(
    candidates: list[tuple[int, int, tuple[tuple[int, int], ...]]], hi: int, near_tie: Decimal
) -> list[tuple[int, int, tuple[tuple[int, int], ...]]]:
    """The candidates past `hi` only if the cheapest of them per base unit beats the cheapest
    within `hi` by more than `near_tie`; otherwise only those within."""
    normal = [c for c in candidates if c[0] <= hi]
    larger = [c for c in candidates if c[0] > hi]
    if not larger or not normal:
        # Nothing of the usual size: the fallback picks as it always did.
        return normal

    def cheapest(group: list[tuple[int, int, tuple[tuple[int, int], ...]]]) -> Fraction:
        return min(Fraction(cost, total) for total, cost, _ in group)

    if cheapest(larger) * (1 + Fraction(near_tie)) < cheapest(normal):
        return candidates
    return normal


def _prune_dominated(priced: list[_Priced], max_distinct: int) -> list[_Priced]:
    """Drop unpromoted products that another one of the same size beats on price.

    A product without promotions costs linearly, so a pack of the same size that is strictly
    cheaper replaces it in any mix with the same total and a lower cost. Among the cheapest
    equals only `max_distinct` (lowest product ids) can appear in a mix, which keeps the
    tie-break by product id intact. Promoted products are never pruned.
    """
    cheapest: dict[int, int] = {}
    for item in priced:
        if not item._promos:
            cost = item.cost(1)
            if item.size not in cheapest or cost < cheapest[item.size]:
                cheapest[item.size] = cost
    kept_equal: dict[int, int] = {}
    kept: list[_Priced] = []
    for item in sorted(priced, key=lambda p: p.product.product_id):
        if not item._promos:
            if item.cost(1) > cheapest[item.size]:
                continue
            count = kept_equal.get(item.size, 0)
            if count >= max_distinct:
                continue
            kept_equal[item.size] = count + 1
        kept.append(item)
    return kept


def _cover(
    store: Store,
    base: BaseUnit,
    requested: Decimal,
    priced: list[_Priced],
    config: OptimizerConfig,
    cap: _PackCap | None = None,
    *,
    family: bool = False,
) -> LineOption | None:
    """Cover the line within the band, at the lowest price per base unit.

    With `family` (a line without quantity, whose usual pack is guessed) packs up to
    `family_band_max` times the usual one also compete, but only when they save beyond the
    near tie per base unit against the best within the normal band: the author prefers a
    family pack when it is cheaper per kilo, not just bigger (2026-12-08).
    """
    target = requested * QUANTITY_SCALE
    lo = int((config.band_min * target).to_integral_value(rounding=ROUND_CEILING))
    hi = int((config.band_max * target).to_integral_value(rounding=ROUND_FLOOR))
    top = (
        int((config.family_band_max * target).to_integral_value(rounding=ROUND_FLOOR))
        if family
        else hi
    )
    priced = _prune_dominated(priced, config.max_distinct_products)
    tie = Fraction(1) + Fraction(config.near_tie)
    if cap is None and config.max_distinct_products == 2 and len(priced) > 1:
        candidates = list(_pairs(priced, lo, top, tie))
    else:
        candidates = list(_combinations(priced, lo, top, config.max_distinct_products, cap))
    if top > hi:
        candidates = _family_if_cheaper(candidates, hi, config.near_tie)
    if not candidates:
        return None

    # Lowest price per base unit: cost_a / total_a < cost_b / total_b, compared exactly.
    best_total, best_cost, _ = candidates[0]
    for total, cost, _ in candidates[1:]:
        if cost * best_total < best_cost * total:
            best_total, best_cost = total, cost

    denominator = best_total * tie.denominator
    numerator = best_cost * tie.numerator
    near = [c for c in candidates if c[1] * denominator <= c[0] * numerator]

    def product_key(c: tuple[int, int, tuple[tuple[int, int], ...]]) -> tuple[tuple[int, int], ...]:
        return tuple((priced[i].product.product_id, units) for i, units in c[2])

    # Break a full tie by how many different products the shopper has to find.
    # A mix may still win on quantity, price or the total number of packs.
    total, cost, chosen = min(
        [c for c in near if c[0] >= target] or near,
        key=lambda c: (
            abs(c[0] - target),
            c[1],
            sum(n for _, n in c[2]),
            len(c[2]),
            product_key(c),
        ),
    )

    comparable = cost * target / total / 100
    comparable = comparable.quantize(COMPARABLE_STEP, rounding=ROUND_HALF_UP)
    return _option(
        store,
        CoverRule.COVER,
        base,
        requested,
        [(priced[i], units) for i, units in chosen],
        comparable,
    )
