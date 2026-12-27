"""Fill the sizes of active products whose name allows it, and their per-unit prices (I20 E1).

`parse_size` reads the size from the name; the price and the outlier guard of `quality.py` decide
whether it is believable for each zone. A product whose name gives no size is left alone and
counted as still missing; one whose size the guard rejects is counted as rejected and nothing is
written. The separate range and pack repairs require evidence for changing an existing size.

A product compared in another measure than the one it states (`stated_quantity` is set,
decision 0029) is left alone: its size is derived by `sync_comparable_sizes`, which the CLI
runs after these repairs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.db import session_scope
from smart_basket.ingestion.quality import derived_price_per_unit, sanitize_unit_pricing
from smart_basket.ingestion.sizes import (
    NAME_AND_PACKAGING,
    confirmed_pack_count,
    differing_gift_weight,
    grade_numbers,
    has_sized_pack,
    has_weight_range,
    one_package,
    parse_size,
    piece_range_endpoint,
    promo_pack_size,
    read_size,
    size_text,
    sold_by_the_kilo,
)

#: Chains whose adapters read the size from structured fields, not from the product name.
NAME_SIZE_EXCLUDED = ("mercadona",)

__all__ = [
    "NAME_AND_PACKAGING",
    "NAME_SIZE_EXCLUDED",
    "ResizeSummary",
    "resize_count_sizes",
    "resize_missing_sizes",
    "resize_packs",
    "resize_sold_by_kilo",
    "resize_weight_ranges",
]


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
    #: True for `resize_weight_ranges`: `filled` counts sizes read again without the range.
    ranges: bool = False
    #: True for `resize_packs`: `filled` counts single units read again as the pack they are.
    packs: bool = False
    #: True for `resize_sold_by_kilo`: `filled` counts products stored again as one kilogram.
    kilos: bool = False

    def message(self) -> str:
        """The summary the CLI prints, one line per chain plus a few sample sizes."""
        chains = sorted(set(self.filled) | set(self.rejected) | set(self.still_missing))
        if self.packs:
            name = "resize-packs"
        elif self.kilos:
            name = "resize-kilos"
        else:
            name = "resize-ranges" if self.ranges else "resize-counts" if self.counts else "resize"
        if not chains:
            return f"{name}: nothing to resize"
        prefix = f"{name} (dry run)" if self.dry_run else name
        if self.packs:
            done, left = "read as a pack", "left as they were"
        elif self.kilos:
            done, left = "stored as one kilogram", "left as they were"
        elif self.ranges:
            done, left = "read again", "left without size"
        elif self.counts:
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

    The size comes from the text its chain writes it in (`size_text`) and is written only when
    `sanitize_unit_pricing` accepts it in every zone; `price_current.price_per_unit` is then
    recomputed for those zones. `price` and `price_history` are never touched, a product that
    already had a size is never rewritten, and running it twice changes nothing the second
    time. With `dry_run` the counters are filled but no row is written.
    """
    summary = ResizeSummary(dry_run=dry_run)
    with session_scope(database_url) as session:
        rows = session.execute(
            text(
                "select p.id as product_id, p.name, p.packaging, ch.code as chain_code, "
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
            size_name = _size_text(first)
            quantity, unit, pack_count = read_size(chain, first.name, first.packaging)
            updates: list[tuple[int, Decimal | None]] = []
            rejected = False
            if quantity is not None and unit is not None:
                rejected, updates, size = _zone_updates(
                    size_name, quantity, unit, pack_count, price_rows
                )
                quantity, unit, pack_count = size
            if quantity is None or unit is None or rejected:
                # Nothing to read, or nothing to believe: one package, as the crawl stores it.
                _bump(summary.rejected if rejected else summary.still_missing, chain)
                quantity, unit, pack_count = one_package()
                updates = [
                    (row.zone_id, row.price) for row in price_rows if row.zone_id is not None
                ]
            else:
                _bump(summary.filled, chain)
            _add_example(summary, chain, first.name, quantity, unit, pack_count)
            if dry_run:
                continue
            _write_size(session, first.product_id, quantity, unit, pack_count, updates)
    return summary


def resize_count_sizes(database_url: str | None = None, *, dry_run: bool = False) -> ResizeSummary:
    """Turn a size stored as a unit count into the weight or volume its name gives.

    `"Atún pack 3 uds x 52 g"` was stored as 3 `ud`, so it could not be compared per kilogram
    with the rest of its canonical. The ingestion now reads the weight (`parse_size` and the
    RadarSuper adapter); this applies the same reading to the products already stored, so the
    next ingestion does not flip them back. Chains whose adapters take the size from structured
    fields rather than the name (`NAME_SIZE_EXCLUDED`) are left alone, and those that read the
    name followed by the packaging (`NAME_AND_PACKAGING`) are read the same way. The outlier
    guard decides
    per zone as in `resize_missing_sizes`; running it twice changes nothing the second time.
    """
    summary = ResizeSummary(dry_run=dry_run, counts=True)
    with session_scope(database_url) as session:
        rows = session.execute(
            text(
                "select p.id as product_id, p.name, p.packaging, ch.code as chain_code, "
                "  c.zone_id, c.price, c.price_per_unit "
                "from chain_product p "
                "join chain ch on ch.id = p.chain_id "
                "left join price_current c on c.chain_product_id = p.id "
                "where p.is_active and p.base_unit = 'ud' and p.stated_quantity is null "
                "  and ch.code <> all(:excluded) "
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
            quantity, unit, pack_count = parse_size(_size_text(first))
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
            if unit not in ("kg", "l"):
                # The price guard fell back to the count (saffron by the gram): nothing changes.
                _bump(summary.still_missing, chain)
                continue
            _bump(summary.filled, chain)
            _add_example(summary, chain, first.name, quantity, unit, pack_count)
            if dry_run:
                continue
            _write_size(session, first.product_id, quantity, unit, pack_count, updates)
    return summary


def resize_weight_ranges(
    database_url: str | None = None, *, dry_run: bool = False
) -> ResizeSummary:
    """Read again the size of products whose stored weight came from a weight range.

    `"Pañales T4 (9-14 kg) 60 ud."` was stored as 14 kg and `"Pulpo (1-2 kg) kilo"` as 2 kg.
    `parse_size` now drops the range first; this applies the same reading to the products
    already stored. The same goes for a size that came from a grade or from a fraction:
    `"Cordero 6/7 kilo"` stored as 7 kg, `"Café intensidad 7 cápsulas ... 18 cápsulas"` as
    7 units, `"Mantequilla rulo 1/2 kilo"` as 2 kg. A count copied from a piece range
    without another size means one tray, as in the live ingestion. A name left
    without any size loses its size and its unit price; any other goes through the outlier
    guard as in `resize_missing_sizes`. Chains with structured sizes are left alone, and
    running it twice changes nothing the second time.
    """
    summary = ResizeSummary(dry_run=dry_run, ranges=True)
    with session_scope(database_url) as session:
        rows = session.execute(
            text(
                "select p.id as product_id, p.name, p.packaging, ch.code as chain_code, "
                "  p.base_quantity, p.base_unit, p.pack_count, "
                "  c.zone_id, c.price, c.price_per_unit "
                "from chain_product p "
                "join chain ch on ch.id = p.chain_id "
                "left join price_current c on c.chain_product_id = p.id "
                "where p.is_active and p.base_quantity is not null "
                "  and p.stated_quantity is null and ch.code <> all(:excluded) "
                "  and (p.base_unit = 'kg' and p.name ~* '[0-9] *(kg|kilos)' "
                "       or p.base_unit = 'ud' and p.name ~* '[0-9] *[–—/a-] *[0-9]' "
                "       or p.name ~* '(calibre|intensidad) +[0-9]' "
                r"       or p.name ~* '[0-9] *[/-] *[0-9]+ *(kg|kilo|l\M|litro)' "
                r"       or p.base_unit = 'kg' and p.name ~* '\([0-9]+ *- *[0-9]+ *g') "
                "order by p.id, c.zone_id"
            ),
            {"excluded": list(NAME_SIZE_EXCLUDED)},
        ).all()
        grouped: dict[int, list[Any]] = {}
        for row in rows:
            if _stored_from_range(row):
                grouped.setdefault(row.product_id, []).append(row)

        for price_rows in grouped.values():
            first = price_rows[0]
            chain = first.chain_code
            quantity, unit, pack_count = read_size(chain, first.name, first.packaging)
            if quantity is None and _copied_piece_count(first):
                quantity, unit, pack_count = one_package()
            if quantity is None and chain in ("alcampo", "carrefour"):
                # The adapter can check the structured weight against the original
                # printed rate. This offline pass only has the derived unit price.
                continue
            if (quantity, unit, pack_count) == (
                first.base_quantity,
                first.base_unit,
                first.pack_count,
            ):
                continue
            if quantity is None or unit is None:
                _bump(summary.still_missing, chain)
                if not dry_run:
                    session.execute(
                        text(
                            "update chain_product set base_quantity = null, base_unit = null, "
                            "pack_count = 1 where id = :product"
                        ),
                        {"product": first.product_id},
                    )
                    session.execute(
                        text(
                            "update price_current set price_per_unit = null "
                            "where chain_product_id = :product"
                        ),
                        {"product": first.product_id},
                    )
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
            _write_size(session, first.product_id, quantity, unit, pack_count, updates)
    return summary


def resize_packs(database_url: str | None = None, *, dry_run: bool = False) -> ResizeSummary:
    """Read again as a pack the products stored with the size of one of its units.

    `"Pepsi pack de 12 latas de 33 cl"` was stored as 0.33 l, twelve times its price per litre.
    `parse_size` now keeps the size of each unit and the count; this applies the same reading
    to the products already stored. An existing multiplier is revised only when the label
    confirms the total or describes inner groups. A gift of a different weight changes the
    total when the stored multiplier counted it as a full unit. As in `resize_missing_sizes`,
    the outlier guard checks every zone. A second run changes nothing.
    """
    summary = ResizeSummary(dry_run=dry_run, packs=True)
    with session_scope(database_url) as session:
        rows = session.execute(
            text(
                "select p.id as product_id, p.name, p.packaging, ch.code as chain_code, "
                "  p.base_quantity, p.base_unit, p.pack_count, "
                "  c.zone_id, c.price, c.price_per_unit "
                "from chain_product p "
                "join chain ch on ch.id = p.chain_id "
                "left join price_current c on c.chain_product_id = p.id "
                "where p.is_active and p.base_unit in ('kg', 'l') and p.stated_quantity is null "
                "  and ch.code <> all(:excluded) "
                "order by p.id, c.zone_id"
            ),
            {"excluded": list(NAME_SIZE_EXCLUDED)},
        ).all()
        grouped: dict[int, list[Any]] = {}
        for row in rows:
            if row.pack_count > 1 or has_sized_pack(row.chain_code, row.name, row.packaging):
                grouped.setdefault(row.product_id, []).append(row)

        for price_rows in grouped.values():
            first = price_rows[0]
            chain = first.chain_code
            quantity, unit, pack_count = read_size(chain, first.name, first.packaging)
            if (quantity, unit) != (first.base_quantity, first.base_unit):
                continue
            if pack_count == first.pack_count:
                continue
            gift = differing_gift_weight(first.name, unit, first.pack_count)
            if gift and first.pack_count > pack_count > 1:
                quantity, unit, pack_count = gift
            elif first.pack_count > 1 and not confirmed_pack_count(
                first.name, first.packaging, quantity, unit, pack_count
            ):
                continue
            rejected, updates, size = _zone_updates(
                first.name, quantity, unit, pack_count, price_rows
            )
            if rejected or size != (quantity, unit, pack_count):
                # The guard would null it or read another size from the name: left as it was.
                _bump(summary.rejected, chain)
                continue
            _bump(summary.filled, chain)
            _add_example(summary, chain, first.name, quantity, unit, pack_count)
            if dry_run:
                continue
            _write_size(session, first.product_id, quantity, unit, pack_count, updates)
    return summary


def resize_sold_by_kilo(database_url: str | None = None, *, dry_run: bool = False) -> ResizeSummary:
    """Store as one kilogram the products whose name says they are priced per kilogram.

    `"Pimiento rojo kg"` was stored with the weight of one piece (0.367 kg, from Froiz's own
    field) and `"Langostino cocido 40-60 piezas/kg"` as 60 units, though their price is the one
    of a kilogram: the unit price came out several times too high. Only a name that ends in its
    selling unit and gives no other number is read again (`sold_by_the_kilo`), and only when
    that unit is `kg`, which the parser did not read before: a name that ends in `kilo` or `al
    peso` and was stored with another weight took it from the chain on purpose (Alcampo sells
    `"Mandarina al peso."` by 0.75 kg). The outlier guard decides per zone as in
    `resize_missing_sizes`. Running it twice changes nothing.
    """
    summary = ResizeSummary(dry_run=dry_run, kilos=True)
    one_kilo = (Decimal(1).quantize(Decimal("0.0001")), "kg", 1)
    with session_scope(database_url) as session:
        rows = session.execute(
            text(
                "select p.id as product_id, p.name, p.packaging, ch.code as chain_code, "
                "  p.base_quantity, p.base_unit, p.pack_count, "
                "  c.zone_id, c.price, c.price_per_unit "
                "from chain_product p "
                "join chain ch on ch.id = p.chain_id "
                "left join price_current c on c.chain_product_id = p.id "
                "where p.is_active and p.base_quantity is not null "
                "  and p.stated_quantity is null and ch.code <> all(:excluded) "
                r"  and p.name ~* '\mkg\.? *$' "
                "order by p.id, c.zone_id"
            ),
            {"excluded": list(NAME_SIZE_EXCLUDED)},
        ).all()
        grouped: dict[int, list[Any]] = {}
        for row in rows:
            if (row.base_quantity, row.base_unit, row.pack_count) == one_kilo:
                continue
            if sold_by_the_kilo(row.name) and parse_size(_size_text(row)) == one_kilo:
                grouped.setdefault(row.product_id, []).append(row)

        for price_rows in grouped.values():
            first = price_rows[0]
            chain = first.chain_code
            rejected, updates, size = _zone_updates(first.name, *one_kilo, price_rows)
            if rejected or size != one_kilo:
                _bump(summary.rejected, chain)
                continue
            _bump(summary.filled, chain)
            _add_example(summary, chain, first.name, *one_kilo)
            if dry_run:
                continue
            _write_size(session, first.product_id, *one_kilo, updates)
    return summary


#: `"Huevos L (63-73 g) 12 unidades"` was stored as 73 g: what one egg weighs.
_GRAM_RANGE = re.compile(r"\(\s*\d+\s*-\s*\d+\s*g", re.IGNORECASE)


def _copied_piece_count(row: Any) -> bool:
    return (
        row.base_unit == "ud"
        and row.pack_count == 1
        and row.base_quantity > 1
        and piece_range_endpoint(row.name, row.base_quantity)
    )


def _stored_from_range(row: Any) -> bool:
    """Whether the stored size of the row came from a weight range, a grade or a fraction."""
    size_source = _size_text(row)
    if _copied_piece_count(row):
        return True
    if "+" in row.name and promo_pack_size(
        row.name, (row.base_quantity, row.base_unit, row.pack_count)
    ):
        # "+1 kg" in "3 kg + 1 kg gratis" adds to the pack, unlike "+15 kg" on nappies.
        return False
    if row.base_unit == "kg" and has_weight_range(size_source):
        return True
    if row.base_unit == "kg" and _GRAM_RANGE.search(size_source):
        return True
    return row.base_quantity * row.pack_count in grade_numbers(size_source)


def _write_size(
    session: Session,
    product_id: int,
    quantity: Decimal,
    unit: str,
    pack_count: int,
    updates: list[tuple[int, Decimal | None]],
) -> None:
    """Store a size read again, with the unit prices that follow from it."""
    session.execute(
        text(
            "update chain_product set base_quantity = :quantity, base_unit = :unit, "
            "pack_count = :pack_count where id = :product and stated_quantity is null"
        ),
        {"product": product_id, "quantity": quantity, "unit": unit, "pack_count": pack_count},
    )
    for zone_id, price_per_unit in updates:
        session.execute(
            text(
                "update price_current set price_per_unit = :price_per_unit "
                "where chain_product_id = :product and zone_id = :zone"
            ),
            {"product": product_id, "zone": zone_id, "price_per_unit": price_per_unit},
        )


def _size_text(row: Any) -> str:
    """The text the chain's adapter reads the size from."""
    return size_text(row.chain_code, row.name, row.packaging)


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
