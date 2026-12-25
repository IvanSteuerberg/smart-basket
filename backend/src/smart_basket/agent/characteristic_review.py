"""Correct stored characteristics that a reviewer found false, and undo it (decision 0031).

The reviewer reads every product with the values it holds and names only the false ones. This
module checks each correction against the closed lists of the family, writes the ones that hold,
and returns the rows as they were, so a whole review can be taken back. Regrouping the canonicals
whose products no longer share their values is the next step (`characteristic_audit`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

#: Answers of a reviewer that are not a value of the list.
NOT_APPLICABLE = "no_aplica"
UNKNOWN = "desconocido"


@dataclass(slots=True)
class ReviewReport:
    """What a review changed, what it could not and the rows as they were before."""

    corrected: int = 0
    unchanged: int = 0
    refused: Counter[str] = field(default_factory=Counter)
    #: `(characteristic key, old value, new value)` -> products.
    changes: Counter[tuple[str, str, str]] = field(default_factory=Counter)
    before: list[dict[str, Any]] = field(default_factory=list)


def apply_corrections(
    session: Session, corrections: Iterable[Mapping[str, Any]], model: str
) -> ReviewReport:
    """Write `{"id", "c", "v"}` corrections: product, characteristic key and its true value.

    `v` is a value key, `no_aplica` when the characteristic makes no sense in that product, or
    `desconocido` when the stored value is false and the true one is not known: then the value
    of a name that says nothing takes its place, or `unknown` where the family has none.
    """
    report = ReviewReport()
    wanted = {(int(item["id"]), str(item["c"])): str(item["v"]) for item in corrections}
    rows = session.execute(
        _STORED, {"products": sorted({product for product, _ in wanted})}
    ).mappings()
    stored = {(row["chain_product_id"], row["key"]): row for row in rows}
    values: dict[int, set[str]] = {}
    for row in session.execute(text("select characteristic_id, key from characteristic_value")):
        values.setdefault(row.characteristic_id, set()).add(row.key)
    for (product, key), answer in sorted(wanted.items()):
        row = stored.get((product, key))
        if row is None:
            report.refused["the product holds no such characteristic"] += 1
            continue
        known = values.get(row["characteristic_id"], set())
        status, value = "value", answer
        if answer == NOT_APPLICABLE:
            status, value = "not_applicable", None
        elif answer == UNKNOWN:
            silent = row["silent"]
            if silent in known and silent != row["value_key"]:
                value = silent
            else:
                status, value = "unknown", None
        elif answer not in known:
            report.refused["not a value of its list"] += 1
            continue
        if (status, value) == (row["status"], row["value_key"]):
            report.unchanged += 1
            continue
        report.before.append(
            {
                "chain_product_id": product,
                "characteristic_id": row["characteristic_id"],
                "value_key": row["value_key"],
                "status": row["status"],
                "source": row["source"],
                "models": list(row["models"]),
            }
        )
        session.execute(
            _WRITE,
            {
                "chain_product_id": product,
                "characteristic_id": row["characteristic_id"],
                "value_key": value,
                "status": status,
                "source": "tiebreak",
                "models": [model],
            },
        )
        report.corrected += 1
        report.changes[key, row["value_key"] or row["status"], value or status] += 1
    return report


def undo_corrections(session: Session, before: Iterable[Mapping[str, Any]]) -> int:
    """Put back the rows a review replaced; returns how many were still there."""
    return sum(session.execute(_WRITE, dict(row)).rowcount for row in before)


_STORED = text(
    "select pc.chain_product_id, pc.characteristic_id, ch.key, ch.silent, pc.value_key, "
    "pc.status, pc.source, pc.models "
    "from product_characteristic pc join characteristic ch on ch.id = pc.characteristic_id "
    "where pc.chain_product_id = any(:products)"
)

_WRITE = text(
    "update product_characteristic set value_key = :value_key, status = :status, "
    "source = :source, models = :models "
    "where chain_product_id = :chain_product_id and characteristic_id = :characteristic_id"
)
