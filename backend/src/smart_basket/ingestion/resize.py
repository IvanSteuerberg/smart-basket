"""Fill the sizes of active products whose name allows it, and their per-unit prices (I20 E1).

`parse_size` reads the size from the name; the price and the outlier guard of `quality.py` decide
whether it is believable for each zone. A product whose name gives no size is left alone and
counted as still missing; one whose size the guard rejects is counted as rejected and nothing is
written. Existing sizes are never overwritten.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from smart_basket.db import session_scope
from smart_basket.ingestion.quality import derived_price_per_unit, sanitize_unit_pricing
from smart_basket.ingestion.sizes import parse_size

#: Chains whose adapters read the size from structured fields, not from the product name.
NAME_SIZE_EXCLUDED = ("mercadona", "elcorteingles")


@dataclass(slots=True)
class ResizeSummary:
    """What one resize run did, per chain, for the caller to log and for idempotency."""

    filled: dict[str, int] = field(default_factory=dict)
    rejected: dict[str, int] = field(default_factory=dict)
    still_missing: dict[str, int] = field(default_factory=dict)
    examples: dict[str, list[str]] = field(default_factory=dict)
    dry_run: bool = False
    #: True for `resize_count_sizes`: `filled` then counts counts turned into weight or volume.
    counts: bool = False

    def message(self) -> str:
        """The summary the CLI prints, one line per chain plus a few sample sizes."""
        chains = sorted(set(self.filled) | set(self.rejected) | set(self.still_missing))
        name = "resize-counts" if self.counts else "resize"
        if not chains:
            return f"{name}: nothing to resize"
        prefix = f"{name} (dry run)" if self.dry_run else name
        if self.counts:
            done, left = "converted", "kept as a count"
        else:
            done, left = "filled", "still without size"
        lines = [
            f"{prefix}: {_total(self.filled)} {done}, {_total(self.rejected)} rejected, "
            f"{_total(self.still_missing)} {left}"
        ]
        for chain in chains:
            lines.append(
                f"  {chain}: {self.filled.get(chain, 0)} {done}, "
                f"{self.rejected.get(chain, 0)} rejected, "
                f"{self.still_missing.get(chain, 0)} {left}"
            )
            for example in self.examples.get(chain, []):
                lines.append(f"    {example}")
        return "\n".join(lines)


def resize_missing_sizes(
    database_url: str | None = None, *, dry_run: bool = False
) -> ResizeSummary:
    """Fill `base_quantity`, `base_unit` and `pack_count` of active products that have none.

    The size comes from the product name (`parse_size`) and is written only when
    `sanitize_unit_pricing` accepts it in every zone; `price_current.price_per_unit` is then
    recomputed for those zones. `price` and `price_history` are never touched, a product that
    already had a size is never rewritten, and running it twice changes nothing the second
    time. With `dry_run` the counters are filled but no row is written.
    """
    summary = ResizeSummary(dry_run=dry_run)
    with session_scope(database_url) as session:
        rows = session.execute(
            text(
                "select p.id as product_id, p.name, ch.code as chain_code, "
                "c.zone_id, c.price, c.price_per_unit "
                "from chain_product p "
                "join chain ch on ch.id = p.chain_id "
                "left join price_current c on c.chain_product_id = p.id "
                "where p.is_active and p.base_quantity is null "
                "order by p.id, c.zone_id"
            )
        ).all()
        grouped: dict[int, list[Any]] = {}
        for row in rows:
            grouped.setdefault(row.product_id, []).append(row)

        for price_rows in grouped.values():
            first = price_rows[0]
            chain = first.chain_code
            quantity, unit, pack_count = parse_size(first.name)
            if quantity is None or unit is None:
                _bump(summary.still_missing, chain)
                continue
            rejected, updates, size = _zone_updates(
                first.name, quantity, unit, pack_count, price_rows
            )
            if rejected:
                _bump(summary.rejected, chain)
                continue
            quantity, unit, pack_count = size
            _bump(summary.filled, chain)
            _add_example(summary, chain, first.name, quantity, unit, pack_count)
            if dry_run:
                continue
            session.execute(
                text(
                    "update chain_product set base_quantity = :quantity, base_unit = :unit, "
                    "pack_count = :pack_count where id = :product and base_quantity is null"
                ),
                {
                    "product": first.product_id,
                    "quantity": quantity,
                    "unit": unit,
                    "pack_count": pack_count,
                },
            )
            for zone_id, price_per_unit in updates:
                session.execute(
                    text(
                        "update price_current set price_per_unit = :price_per_unit "
                        "where chain_product_id = :product and zone_id = :zone"
                    ),
                    {
                        "product": first.product_id,
                        "zone": zone_id,
                        "price_per_unit": price_per_unit,
                    },
                )
    return summary


def resize_count_sizes(database_url: str | None = None, *, dry_run: bool = False) -> ResizeSummary:
    """Turn a size stored as a unit count into the weight or volume its name gives.

    `"Atún pack 3 uds x 52 g"` was stored as 3 `ud`, so it could not be compared per kilogram
    with the rest of its canonical. The ingestion now reads the weight (`parse_size` and the
    RadarSuper adapter); this applies the same reading to the products already stored, so the
    next ingestion does not flip them back. Chains whose adapters take the size from structured
    fields rather than the name (`NAME_SIZE_EXCLUDED`) are left alone. The outlier guard decides
    per zone as in `resize_missing_sizes`; running it twice changes nothing the second time.
    """
    summary = ResizeSummary(dry_run=dry_run, counts=True)
    with session_scope(database_url) as session:
        rows = session.execute(
            text(
                "select p.id as product_id, p.name, ch.code as chain_code, "
                "  c.zone_id, c.price, c.price_per_unit "
                "from chain_product p "
                "join chain ch on ch.id = p.chain_id "
                "left join price_current c on c.chain_product_id = p.id "
                "where p.is_active and p.base_unit = 'ud' and ch.code <> all(:excluded) "
                "order by p.id, c.zone_id"
            ),
            {"excluded": list(NAME_SIZE_EXCLUDED)},
        ).all()
        grouped: dict[int, list[Any]] = {}
        for row in rows:
            grouped.setdefault(row.product_id, []).append(row)

        for price_rows in grouped.values():
            first = price_rows[0]
            chain = first.chain_code
            quantity, unit, pack_count = parse_size(first.name)
            if quantity is None or unit not in ("kg", "l"):
                _bump(summary.still_missing, chain)
                continue
            rejected, updates, size = _zone_updates(
                first.name, quantity, unit, pack_count, price_rows
            )
            if rejected:
                _bump(summary.rejected, chain)
                continue
            quantity, unit, pack_count = size
            _bump(summary.filled, chain)
            _add_example(summary, chain, first.name, quantity, unit, pack_count)
            if dry_run:
                continue
            session.execute(
                text(
                    "update chain_product set base_quantity = :quantity, base_unit = :unit, "
                    "pack_count = :pack_count where id = :product and base_unit = 'ud'"
                ),
                {
                    "product": first.product_id,
                    "quantity": quantity,
                    "unit": unit,
                    "pack_count": pack_count,
                },
            )
            for zone_id, price_per_unit in updates:
                session.execute(
                    text(
                        "update price_current set price_per_unit = :price_per_unit "
                        "where chain_product_id = :product and zone_id = :zone"
                    ),
                    {
                        "product": first.product_id,
                        "zone": zone_id,
                        "price_per_unit": price_per_unit,
                    },
                )
    return summary


def _zone_updates(
    name: str,
    quantity: Decimal,
    unit: str,
    pack_count: int,
    price_rows: list[Any],
) -> tuple[bool, list[tuple[int, Decimal | None]], tuple[Decimal, str, int]]:
    """Per-zone unit prices for one size, or a rejection if the guard nulls it anywhere.

    When the guard repairs the size (a re-derived expression from the name), the repaired size
    replaces the original one and every zone's unit price is re-derived from it.
    """
    evaluated: list[tuple[Any, Any]] = []
    repaired: tuple[Decimal, str, int] | None = None
    for price_row in price_rows:
        if price_row.zone_id is None:
            continue
        derived = derived_price_per_unit(price_row.price, quantity, unit, pack_count)
        pricing = sanitize_unit_pricing(
            name,
            price_row.price,
            quantity,
            unit,
            pack_count,
            price_per_unit=derived,
        )
        if pricing.base_quantity is None or pricing.base_unit is None:
            return (True, [], (quantity, unit, pack_count))
        if repaired is None and pricing.repaired:
            repaired = (pricing.base_quantity, pricing.base_unit, pricing.pack_count)
        evaluated.append((price_row, pricing))
    size = repaired or (quantity, unit, pack_count)
    if repaired is None:
        updates = [
            (price_row.zone_id, pricing.price_per_unit)
            for price_row, pricing in evaluated
            if pricing.price_per_unit != price_row.price_per_unit
        ]
    else:
        updates = []
        for price_row, _pricing in evaluated:
            unit_price = derived_price_per_unit(price_row.price, *size)
            if unit_price != price_row.price_per_unit:
                updates.append((price_row.zone_id, unit_price))
    return (False, updates, size)


def _add_example(
    summary: ResizeSummary,
    chain: str,
    name: str,
    quantity: Decimal,
    unit: str,
    pack_count: int,
) -> None:
    """Keep the first few samples per chain so a `--resize` can be reviewed by eye."""
    examples = summary.examples.setdefault(chain, [])
    if len(examples) < 5:
        examples.append(f"{name} -> {quantity} {unit} x {pack_count}")


def _bump(counter: dict[str, int], chain: str) -> None:
    counter[chain] = counter.get(chain, 0) + 1


def _total(counter: dict[str, int]) -> int:
    return sum(counter.values())
