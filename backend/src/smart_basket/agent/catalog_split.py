"""Split broad canonicals that mix incomparable products into narrower children (I20).

A canonical is broad when the products it gathers use several units (`kg`, `l`, `ud`, or none)
or show a wide price-per-unit spread (p90/p10 above `PRICE_SPREAD_RATIO`). Detection reads the
matched products and classifies each canonical as `mixed_units`, `price_spread` or `ok`.
A `SplitPlan` groups the products by unit or by an LLM-proposed segment, `validate_plan` checks
the minimums, and `apply_split` creates the child canonicals, moves the products and records a
row in `canonical_split` so `undo_split`/`undo_run` can put them back.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from sqlalchemy.orm import Session

MIN_PRODUCTS_PER_CHILD = 3  # a child canonical needs at least this many products
PRICE_SPREAD_RATIO = 5.0  # p90/p10 of price per unit above this is "price_spread"
MIN_PRODUCTS_FOR_SPREAD = 6  # fewer products: never flagged as price_spread


class SplitKind(StrEnum):
    UNIT = "unit"
    SEGMENT = "segment"


class BroadClass(StrEnum):
    MIXED_UNITS = "mixed_units"
    PRICE_SPREAD = "price_spread"
    OK = "ok"


@dataclass(frozen=True, slots=True)
class BroadCanonical:
    canonical_id: int
    name: str
    product_count: int
    units: dict[str, int]  # unit -> products ("kg": 12, "l": 3, "ud": 2, "none": 5)
    price_ratio: Decimal | None  # p90/p10 of price per unit in the main unit
    classification: BroadClass


@dataclass(frozen=True, slots=True)
class SplitGroup:
    label: str  # child canonical name suffix or segment name
    product_ids: tuple[int, ...]
    target_canonical_id: int | None = None  # None: a new canonical is created
    keeps_source: bool = False  # True: the group stays in the source canonical


@dataclass(frozen=True, slots=True)
class SplitPlan:
    source_canonical_id: int
    kind: SplitKind
    groups: tuple[SplitGroup, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class SplitResult:
    split_id: int | None  # canonical_split.id; None in dry-run
    plan: SplitPlan
    created_canonical_ids: tuple[int, ...]
    moved_products: int
    conflicts: tuple[str, ...] = ()  # why something was not moved (protected review, ean...)


def detect_broad_canonicals(session: Session, *, limit: int | None = None) -> list[BroadCanonical]:
    """Classify canonicals whose products mix units or span a wide price-per-unit ratio."""
    raise NotImplementedError("I20 E2")


def plan_unit_split(session: Session, canonical_id: int) -> SplitPlan | None:
    """Group a canonical's products by unit into a plan, or return None if nothing splits."""
    raise NotImplementedError("I20 E2")


def validate_plan(session: Session, plan: SplitPlan) -> list[str]:
    """Return the reasons the plan cannot be applied; an empty list means it is valid."""
    raise NotImplementedError("I20 E2")


def apply_split(
    session: Session,
    plan: SplitPlan,
    *,
    run_id: UUID | None = None,
    dry_run: bool = False,
) -> SplitResult:
    """Create the child canonicals, move the products and record the reversible split."""
    raise NotImplementedError("I20 E2")


def undo_split(session: Session, split_id: int) -> int:
    """Reverse one split and return how many products went back to the source canonical."""
    raise NotImplementedError("I20 E2")


def undo_run(session: Session, run_id: UUID) -> int:
    """Reverse every split of one run and return how many products went back."""
    raise NotImplementedError("I20 E2")


def run_unit_splits(
    session: Session, *, limit: int | None = None, dry_run: bool = False
) -> list[SplitResult]:
    """Detect broad canonicals, plan and apply a unit split for each one."""
    raise NotImplementedError("I20 E2")
