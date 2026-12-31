"""Packet counts where the number of items inside is unknown.

A pocket pack may contain seven, eight, nine or ten tissues. A packet count
can satisfy another packet count but cannot cover a request for individual
tissues. Keep the SKU guard at ingestion and share the same reviewed labels
with the catalog queries, which can run without chain or product IDs.
"""

from collections.abc import Mapping
from typing import Any

# Exact retailer title, packaging, count and the unambiguous shelf label.
POCKET_PACKS: dict[tuple[str, str], tuple[str, str | None, int, str]] = {
    ("elcorteingles", "B001028022401401"): (
        "Pañuelos originales 3 capas EL CORTE INGLES",
        "Paquete | 15 Unidades",
        15,
        "Pañuelos originales 3 capas EL CORTE INGLES 15 paquetes",
    ),
    ("elcorteingles", "B001028022401013"): (
        "Pañuelos de bolsillo 4 capas SCOTTEX",
        "Paquete | 15 Unidades",
        15,
        "Pañuelos de bolsillo 4 capas SCOTTEX 15 paquetes",
    ),
    ("elcorteingles", "B001028022401849"): (
        "Pañuelos Extrasuaves 4 capas EL CORTE INGLES",
        "Paquete | 10 Unidades",
        10,
        "Pañuelos Extrasuaves 4 capas EL CORTE INGLES 10 paquetes",
    ),
    ("gadis", "3150599"): (
        "Pañuelos SCOTTEX pack 12 unidades",
        None,
        12,
        "Pañuelos SCOTTEX 12 paquetes",
    ),
    ("froiz", "33898"): (
        "Pañuelos de bolsillo Scottex 12 u",
        None,
        12,
        "Pañuelos de bolsillo Scottex 12 paquetes",
    ),
    ("carrefour", "panuelo-mini-confort-carrefour-soft-paquete-15-ud-carrefour"): (
        "Pañuelo mini confort Carrefour Soft paquete 15 ud.",
        None,
        15,
        "Pañuelo mini confort Carrefour Soft 15 paquetes",
    ),
    ("carrefour", "panuelos-3-capas-original-scottex-15-ud-carrefour"): (
        "Pañuelos original Scottex paquete de 15 ud.",
        None,
        15,
        "Pañuelos original Scottex 15 paquetes",
    ),
}

NAIL_FILE_PACK = "Limas para manicura Alimerka, envase completo"
_PACKET_COUNTS = {label: n for _, _, n, label in POCKET_PACKS.values()}
_PACKET_COUNTS[NAIL_FILE_PACK] = 1


def counts_packets(row: Mapping[str, Any]) -> bool:
    """A reviewed lot of N packets without an individual piece count."""
    return (
        row.get("base_unit") == "ud"
        and row.get("base_quantity") == 1
        and _PACKET_COUNTS.get(row.get("name", ""), 0) == row.get("pack_count")
    )


def whole_lot_only(row: Mapping[str, Any]) -> bool:
    """A single retail pack without a piece count cannot replace loose pieces."""
    return row.get("pack_count") == 1 and counts_packets(row)


# Static, reviewed literals only. Match all fields including pack_count so
# a later observation with a known inner quantity returns to unit pricing.
_PACKET_LABELS = ", ".join(
    "('" + label.replace("'", "''") + f"', {count})"
    for label, count in sorted(_PACKET_COUNTS.items())
)
PACKETS_SQL = (
    "(cp.base_unit = 'ud' and cp.base_quantity = 1 "
    f"and (cp.name, cp.pack_count) in ({_PACKET_LABELS}))"
)
