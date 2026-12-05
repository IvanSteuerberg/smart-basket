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


@dataclass(slots=True)
class ResizeSummary:
    """What one resize run did, per chain, for the caller to log and for idempotency."""

    filled: dict[str, int] = field(default_factory=dict)
    rejected: dict[str, int] = field(default_factory=dict)
    still_missing: dict[str, int] = field(default_factory=dict)
    dry_run: bool = False

    def message(self) -> str:
        """The summary the CLI prints, one line per chain."""
        chains = sorted(set(self.filled) | set(self.rejected) | set(self.still_missing))
        if not chains:
            return "resize: no active products without size"
        prefix = "resize (dry run)" if self.dry_run else "resize"
        lines = [
            f"{prefix}: {_total(self.filled)} filled, {_total(self.rejected)} rejected, "
            f"{_total(self.still_missing)} still without size"
        ]
        for chain in chains:
            lines.append(
                f"  {chain}: {self.filled.get(chain, 0)} filled, "
                f"{self.rejected.get(chain, 0)} rejected, "
                f"{self.still_missing.get(chain, 0)} still without size"
            )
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
            rejected, updates = _zone_updates(first.name, quantity, unit, pack_count, price_rows)
            if rejected:
                _bump(summary.rejected, chain)
                continue
            _bump(summary.filled, chain)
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


def _zone_updates(
    name: str,
    quantity: Decimal,
    unit: str,
    pack_count: int,
    price_rows: list[Any],
) -> tuple[bool, list[tuple[int, Decimal | None]]]:
    """Per-zone unit prices for one size, or a rejection if the guard nulls it anywhere."""
    updates: list[tuple[int, Decimal | None]] = []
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
            return (True, [])
        if pricing.price_per_unit != price_row.price_per_unit:
            updates.append((price_row.zone_id, pricing.price_per_unit))
    return (False, updates)


def _bump(counter: dict[str, int], chain: str) -> None:
    counter[chain] = counter.get(chain, 0) + 1


def _total(counter: dict[str, int]) -> int:
    return sum(counter.values())
