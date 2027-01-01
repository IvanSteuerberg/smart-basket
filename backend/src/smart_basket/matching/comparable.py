"""One comparable size per product: the measure its canonical is compared by (decision 0029).

Chains state the size of the same product in different measures: mayonnaise by weight or by
volume, coffee capsules by count or by weight, detergent by washes or by litres. A canonical
holds them all and is compared in one unit, the one most of its products state. Each product
keeps every measure its size and its name give (`measures`); its `base_quantity`, `base_unit`
and `pack_count` are the size the chain states or, when the canonical is compared in another
unit the product also states, the size in that unit. Only then `stated_*` keeps the size the
chain states, so the columns are null for every product compared as it is sold. A product that
does not state the unit of its canonical keeps its own size: it is listed with its canonical
but not compared by unit price, and no measure is ever estimated.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.ingestion.sizes import (
    SIZE_STEP,
    comparable_size,
    states_no_size,
)
from smart_basket.ingestion.verified_sizes import measures_for_sku

_UNITS = ("kg", "l", "ud")


@dataclass(frozen=True, slots=True)
class SizeSync:
    """What one synchronization changed, and how many products stay apart from their canonical."""

    #: Products whose stated measures were read again.
    measures: int
    #: Canonicals whose unit changed.
    canonicals: int
    #: Products whose comparable size changed.
    products: int
    #: Active sized products that do not state the unit of their canonical.
    off_unit: int

    def message(self) -> str:
        """The summary a CLI prints."""
        return (
            f"comparable sizes: {self.measures} measures read again, {self.canonicals} canonical "
            f"units changed, {self.products} product sizes changed, {self.off_unit} products "
            "do not state the unit of their canonical"
        )


def comparable_unit(
    measured: list[tuple[Mapping[str, Decimal], str | None]],
    *,
    leaf_unit: str | None,
    current: str,
) -> str:
    """The unit most of a canonical's products state; `current` when none states any.

    `measured` holds, per active product, its measures and the unit of its stated size. Ties
    go to the count when the leaf is covered by the piece and every product that states a
    count is one whole piece (a lettuce head that also states its weight is still bought by
    the piece), then to the unit more products are sold by, then to the unit of the leaf, then
    to the current one, so a canonical whose products all share one stated unit never changes.
    """
    votes: Counter[str] = Counter()
    stated: Counter[str] = Counter()
    for measures, stated_unit in measured:
        votes.update(measures.keys())
        if stated_unit is not None:
            stated[stated_unit] += 1
    if not votes:
        return current
    pieces = leaf_unit == "ud" and all(
        measures["ud"] == 1 for measures, _ in measured if "ud" in measures
    )
    return min(
        votes,
        key=lambda unit: (
            -votes[unit],
            not (pieces and unit == "ud"),
            -stated[unit],
            unit != leaf_unit,
            unit != current,
            _UNITS.index(unit),
        ),
    )


def sync_comparable_sizes(session: Session, *, products: Sequence[int] | None = None) -> SizeSync:
    """Bring measures, canonical units, comparable sizes and unit prices in line.

    Reads the measures of every product again, sets every live canonical to the unit most of
    its active products state, writes each active matched product's size in that unit, and derives
    again the unit prices of the products whose size changed (the history is scaled by the same
    factor, so a series never mixes two units). Running it twice changes nothing the second
    time. With `products`, only those are brought in line with the unit their canonical has
    now: the step after assigning a product, which must not move a canonical's unit by itself.
    """
    only = "" if products is None else "where p.id = any(:products) "
    rows = session.execute(
        text(
            "select p.id, p.chain_sku, p.name, p.packaging, p.image_url, ch.code as chain, "
            "  p.canonical_id, p.is_active, "
            "  coalesce(p.stated_quantity, p.base_quantity) as stated_quantity, "
            "  coalesce(p.stated_unit, p.base_unit) as stated_unit, "
            "  coalesce(p.stated_pack_count, p.pack_count) as stated_pack_count, "
            "  p.base_quantity, p.base_unit, p.pack_count, p.measures "
            f"from chain_product p join chain ch on ch.id = p.chain_id {only}order by p.id"
        ),
        {} if products is None else {"products": list(products)},
    ).all()

    measures_of: dict[int, dict[str, Decimal]] = {}
    measure_updates: list[dict[str, Any]] = []
    by_canonical: dict[int, list[tuple[dict[str, Decimal], str | None]]] = defaultdict(list)
    # Products that state no size count as one package, which says nothing about the unit the
    # others are compared by: they decide it only where nobody states one.
    packages: dict[int, list[tuple[dict[str, Decimal], str | None]]] = defaultdict(list)
    for row in rows:
        measures = measures_for_sku(
            row.chain,
            row.chain_sku,
            row.name,
            row.packaging,
            row.stated_quantity,
            row.stated_unit,
            row.stated_pack_count,
            image_url=row.image_url,
        )
        measures_of[row.id] = measures
        stored = {unit: format(quantity, "f") for unit, quantity in measures.items()}
        if stored != (row.measures or {}):
            measure_updates.append({"product": row.id, "measures": json.dumps(stored)})
        if row.canonical_id is not None and row.is_active:
            stated = (row.stated_quantity, row.stated_unit, row.stated_pack_count)
            assumed = states_no_size(stated, row.chain, row.name, row.packaging)
            voters = packages if assumed else by_canonical
            voters[row.canonical_id].append((measures, row.stated_unit))
    if measure_updates:
        session.execute(
            text(
                "update chain_product set measures = cast(:measures as jsonb) where id = :product"
            ),
            measure_updates,
        )

    units: dict[int, str] = {}
    unit_updates: list[dict[str, Any]] = []
    # A single assignment should only read the target card, not the entire catalog.
    restrict = "" if products is None else " where c.id = any(:targets)"
    params = {}
    if products is not None:
        params["targets"] = sorted({r.canonical_id for r in rows if r.canonical_id is not None})
    for canonical in session.execute(
        text(
            "select c.id, c.base_unit, c.merged_into, l.base_unit as leaf_unit "
            "from canonical_product c join category l on l.id = c.category_id" + restrict
        ),
        params,
    ):
        unit = canonical.base_unit
        if canonical.merged_into is None and products is None:
            unit = comparable_unit(
                by_canonical.get(canonical.id) or packages.get(canonical.id, []),
                leaf_unit=canonical.leaf_unit,
                current=canonical.base_unit,
            )
        units[canonical.id] = unit
        if unit != canonical.base_unit:
            unit_updates.append({"canonical": canonical.id, "unit": unit})
    if unit_updates:
        session.execute(
            text("update canonical_product set base_unit = :unit where id = :canonical"),
            unit_updates,
        )

    size_updates: list[dict[str, Any]] = []
    history_updates: list[dict[str, Any]] = []
    off_unit = 0
    for row in rows:
        if not row.is_active:
            continue  # the ingestion settles its size if it is ever seen again
        stated = (row.stated_quantity, row.stated_unit, row.stated_pack_count)
        unit = units.get(row.canonical_id) if row.canonical_id is not None else None
        size = comparable_size(stated, measures_of[row.id], unit)
        if size[1] is not None and unit is not None and size[1] != unit:
            off_unit += 1
        if size == (row.base_quantity, row.base_unit, row.pack_count):
            continue
        kept = (None, None, None) if size == stated else stated
        size_updates.append(
            {
                "product": row.id,
                "quantity": size[0],
                "unit": size[1],
                "pack_count": size[2],
                "stated_quantity": kept[0],
                "stated_unit": kept[1],
                "stated_pack_count": kept[2],
            }
        )
        before = _total(row.base_quantity, row.pack_count)
        after = _total(size[0], size[2])
        if before is not None and after is not None:
            history_updates.append({"product": row.id, "factor": before / after})
    if size_updates:
        session.execute(
            text(
                "update chain_product set base_quantity = :quantity, base_unit = :unit, "
                "pack_count = :pack_count, stated_quantity = :stated_quantity, "
                "stated_unit = :stated_unit, stated_pack_count = :stated_pack_count "
                "where id = :product"
            ),
            size_updates,
        )
        session.execute(
            text(
                "update price_current pc set price_per_unit = case "
                "  when p.base_quantity is null then null "
                "  else round(pc.price / (p.base_quantity * p.pack_count), 4) end "
                "from chain_product p "
                "where p.id = pc.chain_product_id and p.id = any(:products)"
            ),
            {"products": [update["product"] for update in size_updates]},
        )
    if history_updates:
        session.execute(
            text(
                "update price_history set price_per_unit = round(price_per_unit * :factor, 4) "
                "where chain_product_id = :product and price_per_unit is not null"
            ),
            history_updates,
        )
    return SizeSync(
        measures=len(measure_updates),
        canonicals=len(unit_updates),
        products=len(size_updates),
        off_unit=off_unit,
    )


def _total(quantity: Decimal | None, pack_count: int) -> Decimal | None:
    if quantity is None:
        return None
    total = (quantity * max(pack_count, 1)).quantize(SIZE_STEP, rounding=ROUND_HALF_UP)
    return total if total > 0 else None
