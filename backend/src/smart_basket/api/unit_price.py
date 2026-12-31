"""Use the whole pack for comparisons, even if a retailer rounds its unit price to zero."""

from decimal import ROUND_HALF_UP, Decimal

from smart_basket.packet_counts import PACKETS_SQL
from smart_basket.recommender.explanation import decimal_text

# Rank before rounding. A piece without a stated size costs the shelf price.
# A kilo or litre without a stated size cannot be compared.
PACKAGE_QUANTITY_SQL = (
    # A price per pocket packet cannot participate in a ranking per tissue.
    f"(case when {PACKETS_SQL} then null "
    "when cp.base_quantity > 0 then cp.base_quantity * greatest(cp.pack_count, 1) "
    "when cp.base_unit = 'ud' then 1 end)"
)
UNIT_PRICE_SQL = f"pc.price / {PACKAGE_QUANTITY_SQL}"
UNIT_PRICE_QUANTUM = Decimal("0.0001")


def display_unit_price(value: Decimal) -> str:
    return decimal_text(value.quantize(UNIT_PRICE_QUANTUM, rounding=ROUND_HALF_UP))


def pack_quantity(quantity: Decimal | None, pack_count: int | None) -> Decimal | None:
    """Total declared content of one retail pack in its base unit."""
    if quantity is None or quantity <= 0:
        return None
    return quantity * max(pack_count or 1, 1)


def unit_price_text(
    price: Decimal,
    quantity: Decimal | None,
    unit: str | None,
    pack_count: int | None = 1,
) -> str | None:
    """Same rule as UNIT_PRICE_SQL, rounded to four decimals for display."""
    total = pack_quantity(quantity, pack_count)
    if total is None:
        return decimal_text(price) if unit == "ud" else None
    return display_unit_price(price / total)
